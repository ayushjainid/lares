"""One summary of how Lares is doing: services, freshness of each data source, pending
approvals, backups. Used by `lares status` and the Today page. Reads only local state."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

from ..config import Settings

STALE_DAYS = {"bank_import": 35, "hevy_sync": 2, "apple_health": 3, "backup": 2, "journal_sync": 2,
              "semantic_index": 2, "readwise_sync": 2}


@dataclass
class Check:
    name: str
    level: str  # ok | warn | alert | off
    detail: str
    since: str | None = None


@dataclass
class Status:
    as_of: str
    checks: list[Check] = field(default_factory=list)
    pending: dict[str, int] = field(default_factory=dict)

    @property
    def worst(self) -> str:
        order = {"alert": 3, "warn": 2, "ok": 1, "off": 0}
        return max((c.level for c in self.checks), key=order.get, default="ok")

    def as_dict(self) -> dict:
        return {"as_of": self.as_of, "overall": self.worst, "pending": self.pending,
                "checks": [asdict(c) for c in self.checks]}


def last_events(audit_path: Path, events: set[str], max_bytes: int = 4_000_000) -> dict[str, dict]:
    """Most recent audit record for each event name, reading only the tail of the log."""
    found: dict[str, dict] = {}
    if not audit_path.exists():
        return found
    size = audit_path.stat().st_size
    with open(audit_path, "rb") as fh:
        fh.seek(max(0, size - max_bytes))
        lines = fh.read().splitlines()
    for raw in reversed(lines):
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        ev = rec.get("event")
        if ev in events and ev not in found:
            found[ev] = rec
            if len(found) == len(events):
                break
    return found


def _age_days(ts: str | None, now: datetime) -> float | None:
    if not ts:
        return None
    try:
        t = datetime.fromisoformat(ts)
    except ValueError:
        t = datetime.combine(date.fromisoformat(ts[:10]), datetime.min.time(), UTC)
    if t.tzinfo is None:
        t = t.replace(tzinfo=UTC)
    return (now - t).total_seconds() / 86400


def _fresh(name: str, label: str, ts: str | None, now: datetime, enabled: bool = True) -> Check:
    if not enabled:
        return Check(name, "off", f"{label}: not set up")
    age = _age_days(ts, now)
    if age is None:
        return Check(name, "warn", f"{label}: never")
    limit = STALE_DAYS[name]
    level = "ok" if age <= limit else "warn" if age <= limit * 3 else "alert"
    when = "today" if age < 1 else f"{age:.0f} day(s) ago"
    return Check(name, level, f"{label}: {when}", ts)


def service_down(state: str) -> bool:
    """launchd states look like 'running (pid 42)', 'not running, last exit 0', 'not loaded'."""
    if state.startswith("running"):
        return False
    if state == "not loaded":
        return True
    m = re.search(r"last exit (-?\d+)", state)
    return bool(m and m.group(1) != "0")


def collect(settings: Settings, today: date, now: datetime | None = None, service_states=None,
            ollama=None) -> Status:
    now = now or datetime.now(UTC)
    st = Status(as_of=now.isoformat(timespec="minutes"))
    ev = last_events(settings.audit_log_path, {"backup_run", "ingest", "hevy_sync", "notify_failed", "journal_synced",
                                               "index_rebuilt", "readwise_synced"})

    # services (launchd); service_states: list of (label, state) or None when not installed/queried
    if service_states is not None:
        down = [label.removeprefix("com.lares.") for label, state in service_states if service_down(state)]
        if not service_states:
            st.checks.append(Check("services", "off", "Background services: not installed (lares services install)"))
        elif down:
            st.checks.append(Check("services", "alert", f"Services down: {', '.join(down)}"))
        else:
            st.checks.append(Check("services", "ok", f"{len(service_states)} services running"))

    # backups
    b = ev.get("backup_run")
    if not settings.backup.repositories:
        st.checks.append(Check("backup", "off", "Backups: not set up"))
    elif b and not b["details"].get("ok", False):
        st.checks.append(Check("backup", "alert", "Last backup FAILED", b["ts"]))
    else:
        st.checks.append(_fresh("backup", "Last backup", b["ts"] if b else None, now))

    # bank imports: newest imported file
    imports = [p for p in (settings.finance_dir / "imports").glob("*.beancount") if not p.name.startswith("0000-")]
    last_import = max((datetime.fromtimestamp(p.stat().st_mtime, UTC).isoformat() for p in imports), default=None)
    from ..finance import simplefin

    sf = simplefin.load_state(settings) if settings.finance_dir.exists() else {}
    if sf.get("last_sync_date"):
        synced = datetime.fromisoformat(sf["last_sync_date"]).replace(tzinfo=UTC).isoformat()
        last_import = max(filter(None, (last_import, synced)))
    st.checks.append(_fresh("bank_import", "Last bank import", last_import, now))
    if sf.get("balances") and settings.ledger_path.exists():
        from ..finance.ledger import Ledger

        off = simplefin.drift(settings, Ledger.load(settings.ledger_path))
        if off:
            st.checks.append(Check("bank_drift", "warn", "Ledger differs from the bank for "
                                   + ", ".join(f"{d['account'].split(':')[-1]} (${d['difference']})" for d in off)))
        else:
            st.checks.append(Check("bank_drift", "ok", "Ledger matches bank balances"))

    # fitness and Apple Health
    hevy = None
    if settings.health_db_path.exists():
        from ..health.store import HealthStore

        hevy = HealthStore(settings.health_db_path).get_state("hevy_synced_at")
    st.checks.append(_fresh("hevy_sync", "Last Hevy sync", hevy, now, settings.fitness.hevy_enabled))
    js = ev.get("journal_synced")
    st.checks.append(_fresh("journal_sync", "Last Standard Notes journal sync", js["ts"] if js else None, now,
                            settings.standardnotes.enabled))
    if js and js["details"].get("conflicts"):
        st.checks.append(Check("journal_conflicts", "warn",
                               f"{js['details']['conflicts']} journal day(s) changed on both sides; merge by hand", js["ts"]))
    ing = ev.get("ingest")
    st.checks.append(_fresh("apple_health", "Last Apple Health upload", ing["ts"] if ing else None, now,
                            settings.health.receiver_enabled))
    rws = ev.get("readwise_synced")
    st.checks.append(_fresh("readwise_sync", "Last Readwise sync", rws["ts"] if rws else None, now,
                            settings.readwise.enabled))
    if settings.obsidian.enabled:
        from ..notes import obsidian as O

        try:
            O.vault_root(settings)
            st.checks.append(Check("obsidian", "ok", "Obsidian vault readable"))
        except O.ObsidianError as exc:
            st.checks.append(Check("obsidian", "warn", f"Obsidian: {exc}"))
    ix = ev.get("index_rebuilt")
    st.checks.append(_fresh("semantic_index", "Meaning-based search index", ix["ts"] if ix else None, now,
                            bool(settings.semantic.model)))
    if ix and ix["details"].get("failed_sources"):
        st.checks.append(Check("semantic_sources", "warn", "Index couldn't read: "
                               + ", ".join(ix["details"]["failed_sources"]), ix["ts"]))
    nf = ev.get("notify_failed")
    if nf and (_age_days(nf["ts"], now) or 99) < 2:
        st.checks.append(Check("notify", "warn", "A notification failed to send recently", nf["ts"]))

    # pending approvals
    if settings.broker_db_path.exists():
        from ..broker.store import Store

        st.pending["splits"] = len(Store(settings.broker_db_path).list("pending"))
    if (settings.data_dir / "documents" / "recipients.txt").exists():
        from ..documents.vault import Vault

        st.pending["documents"] = len(Vault(settings).releases("pending"))
    gw = settings.data_dir / "gateway" / "gateway.db"
    if gw.exists():
        from ..gateway.store import GatewayStore

        st.pending["cloud_requests"] = len(GatewayStore(gw).list("pending"))
    if any(st.pending.values()):
        st.checks.append(Check("approvals", "warn", f"{sum(st.pending.values())} approval(s) waiting"))

    # database encryption
    from .. import db as dbmod

    dbs = dbmod.find_databases(settings.data_dir)
    plain = [d for d in dbs if dbmod.is_plaintext(d)]
    if dbs and plain:
        st.checks.append(Check("databases", "warn", f"{len(plain)} of {len(dbs)} databases not encrypted "
                                                    "(lares db encrypt)"))
    elif dbs:
        st.checks.append(Check("databases", "ok", f"{len(dbs)} databases encrypted"))

    st.checks += privacy_checks(settings)
    if ollama is not None:  # only `lares status` asks Ollama; the Today page doesn't wait on it
        from .model_checks import checks as model_checks

        st.checks += model_checks(settings, ollama)

    # audit chain
    if settings.audit_log_path.exists() and os.environ.get("LARES_STATUS_SKIP_AUDIT") != "1":
        from ..audit import AuditLog

        v = AuditLog(settings.audit_log_path).verify()
        st.checks.append(Check("audit", "ok" if v.ok else "alert",
                               f"Audit log: {v.records} records, chain intact" if v.ok else
                               f"Audit log chain BROKEN: {v.error}"))
    return st


def render(st: Status) -> str:
    icon = {"ok": "✓", "warn": "!", "alert": "✗", "off": "·"}
    lines = [f"Lares status ({st.worst}) as of {st.as_of}"]
    lines += [f"  {icon[c.level]} {c.detail}" for c in st.checks]
    return "\n".join(lines) + "\n"


def _loopback(url: str) -> bool:
    from urllib.parse import urlparse

    return (urlparse(url).hostname or "") in ("127.0.0.1", "localhost", "::1")


def _resolve(settings: Settings, value: str) -> Path:
    p = Path(value).expanduser()
    return p if p.is_absolute() else settings.data_dir / p


def privacy_checks(settings: Settings) -> list[Check]:
    """Is anything set up that could route journal text to a cloud model?"""
    out = []
    oc = _resolve(settings, settings.privacy.ollama_config)
    try:
        disabled = bool(json.loads(oc.read_text()).get("disable_ollama_cloud")) if oc.exists() else False
    except (OSError, ValueError, AttributeError):
        disabled = False
    if disabled or os.environ.get("OLLAMA_NO_CLOUD") == "1":
        out.append(Check("ollama_cloud", "ok", "Ollama local-only mode is on (no cloud models)"))
    elif oc.parent.exists():
        out.append(Check("ollama_cloud", "warn", "Ollama cloud models are allowed: turn on local-only mode "
                         "(Ollama settings, or disable_ollama_cloud in ~/.ollama/server.json)"))
    else:
        out.append(Check("ollama_cloud", "off", "Ollama: not set up"))

    db = settings.privacy.openwebui_db
    if not db:
        out.append(Check("openwebui", "off", "Open WebUI connections: not checked (set [privacy] openwebui_db)"))
        return out
    path = _resolve(settings, db)
    try:
        c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            row = c.execute("select data from config order by id desc limit 1").fetchone()
        finally:
            c.close()
        cfg = json.loads(row[0]) if row else {}
        if isinstance(cfg, str):
            cfg = json.loads(cfg)
    except (OSError, ValueError, TypeError, sqlite3.Error):
        out.append(Check("openwebui", "warn", "Couldn't read Open WebUI's settings to check its connections"))
        return out
    cloud = []
    oa = cfg.get("openai") or {}
    if oa.get("enable", True):
        keys = list(oa.get("api_keys") or [])
        for i, url in enumerate(oa.get("api_base_urls") or []):
            if not _loopback(url) and i < len(keys) and keys[i]:
                cloud.append(url)
    ol = cfg.get("ollama") or {}
    if ol.get("enable", True):
        cloud += [u for u in (ol.get("base_urls") or []) if not _loopback(u)]
    if (cfg.get("direct") or {}).get("enable"):
        cloud.append("direct connections")
    if cloud:
        from urllib.parse import urlparse

        hosts = sorted({urlparse(u).hostname or u for u in cloud})
        out.append(Check("openwebui", "alert", f"Open WebUI can reach cloud models ({', '.join(hosts)}): "
                         "chats with journal tools could go there. Remove those connections"))
    else:
        out.append(Check("openwebui", "ok", "Open WebUI only uses local models"))
    return out
