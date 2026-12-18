"""What changed since last time: a daily snapshot of a few numbers, compared by code with the day before.

The brief leads with these changes instead of restating everything. Snapshots hold numbers and short
code-made labels only (net worth, month's spending, counts of flags and open items, Today's progress
rows), one small JSON file per day in data/changes/, kept for 30 days. Health and wellbeing changes are
worded by area, never with values, as the rest of the brief is.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from .config import Settings

KEEP_DAYS = 30
LOOKBACK = 7  # compare with the latest snapshot from the last week


@dataclass
class Change:
    text: str
    link: str = ""
    area: str = ""


def _dir(settings: Settings) -> Path:
    return settings.data_dir / "changes"


def snapshot(settings: Settings, day: date, today_view=None) -> dict:
    """Numbers for `day`. Each source is optional; a missing one is simply left out."""
    snap: dict = {"day": day.isoformat()}
    try:
        from .finance import analytics as A
        from .finance.ledger import Ledger

        if settings.ledger_path.exists():
            led = Ledger.load(settings.ledger_path)
            nw = A.net_worth(led, 1, day)["series"]
            if nw:
                snap["net_worth"] = float(nw[-1]["net_worth"])
            ms = A.monthly_summary(led, None, day)
            snap["month"], snap["spent_month"] = ms["month"], float(ms["spent"])
    except Exception:  # noqa: BLE001, S110 - no ledger is fine
        pass
    try:
        from .health import analysis as H
        from .health.store import HealthStore

        if settings.health_db_path.exists():
            snap["lab_flags"] = len(H.lab_flags(HealthStore(settings.health_db_path)))
    except Exception:  # noqa: BLE001, S110
        pass
    try:
        from . import joblog

        snap["failed_jobs"] = len(joblog.open_items(settings))
    except Exception:  # noqa: BLE001, S110
        pass
    if today_view is not None:
        from . import today as T

        snap["needs_you"] = sum(1 for i in today_view.section(T.NOW) if i.area != "System")
        try:
            snap["progress"] = {f"{p.area}|{p.label}": p.value for p in T.momentum(settings, day)}
        except Exception:  # noqa: BLE001, S110
            pass
    return snap


def save(settings: Settings, snap: dict) -> None:
    d = _dir(settings)
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    p = d / f"{snap['day']}.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(snap, indent=1), encoding="utf-8")
    tmp.replace(p)
    p.chmod(0o600)
    cutoff = date.fromisoformat(snap["day"]) - timedelta(days=KEEP_DAYS)
    for old in d.glob("*.json"):
        try:
            if date.fromisoformat(old.stem) < cutoff:
                old.unlink()
        except ValueError:
            continue


def previous(settings: Settings, day: date) -> dict | None:
    """The latest snapshot before `day`, within LOOKBACK days."""
    for n in range(1, LOOKBACK + 1):
        p = _dir(settings) / f"{(day - timedelta(days=n)).isoformat()}.json"
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
    return None


def _money(v: float) -> str:
    return f"${abs(v):,.0f}"


def diff(prev: dict | None, cur: dict) -> list[Change]:
    """Meaningful differences, most important first. Nothing before there is a previous snapshot."""
    if not prev:
        return []
    when = "since yesterday" if (date.fromisoformat(cur["day"]) - date.fromisoformat(prev["day"])).days == 1 \
        else f"since {date.fromisoformat(prev['day']).strftime('%A')}"
    out: list[Change] = []
    a, b = prev.get("needs_you"), cur.get("needs_you")
    if a is not None and b is not None and a != b:
        out.append(Change(f"{b - a} new thing{'s' if b - a != 1 else ''} need{'' if b - a != 1 else 's'} you {when}"
                          if b > a else f"You cleared {a - b} item{'s' if a - b != 1 else ''} {when}", "/", "Today"))
    a, b = prev.get("failed_jobs"), cur.get("failed_jobs")
    if a is not None and b is not None and b > a:
        out.append(Change(f"{b - a} file{'s' if b - a != 1 else ''} didn't finish importing", "/#inbox", "Inbox"))
    a, b = prev.get("lab_flags"), cur.get("lab_flags")
    if a is not None and b is not None and a != b:
        out.append(Change("Health: a new lab result to look at" if b > a else "Health: one fewer lab flag than before",
                          "/health", "Health"))
    a, b = prev.get("net_worth"), cur.get("net_worth")
    if a is not None and b is not None and abs(b - a) >= max(100.0, abs(a) * 0.005):
        out.append(Change(f"Net worth {'up' if b > a else 'down'} {_money(b - a)} {when}", "/finance", "Money"))
    a, b = prev.get("spent_month"), cur.get("spent_month")
    if a is not None and b is not None and prev.get("month") == cur.get("month") and b - a >= 25:
        out.append(Change(f"Spent {_money(b - a)} {when}", "/finance/transactions", "Money"))
    pa, pb = prev.get("progress") or {}, cur.get("progress") or {}
    for k, v in pb.items():
        if k in pa and pa[k] != v:
            area, label = k.split("|", 1)
            out.append(Change(f"{label}: {v} (was {pa[k]})", "", area))
    return out


def since_last(settings: Settings, day: date, today_view=None, keep: bool = True) -> list[Change]:
    cur = snapshot(settings, day, today_view)
    out = diff(previous(settings, day), cur)
    if keep:
        save(settings, cur)
    return out
