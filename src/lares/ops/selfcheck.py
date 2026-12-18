"""A self-check that fixes what it safely can and names one fix for the rest.

Runs every half hour from launchd (and `lares selfcheck`). It:
- restarts Lares background services that stopped (only com.lares.* jobs, never anything else);
- checks the Keychain has the secret each feature you turned on needs, and gives the command to add it;
- checks the local model is reachable and installed, the ledger loads, and the disk isn't nearly full.

The result is saved to selfcheck.json (check names and fixed wording only, no data) and the
problems show on Today under "Needs you".
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from ..config import Settings
from . import launchd
from .status import service_down

RESULT = "selfcheck.json"


@dataclass
class Finding:
    name: str
    level: str  # ok | fixed | warn | alert
    detail: str
    fix: str = ""  # one command or step for you, when code couldn't fix it


def _secrets_needed(settings: Settings) -> list[tuple[str, str, str]]:
    """(keychain item, what needs it, command that sets it) for features that are on."""
    out = [("approval_totp_secret", "approvals", "uv run lares broker setup-totp")]
    if settings.finance.simplefin_sync != "off":
        out.append(("simplefin_access_url", "bank sync", "uv run lares finance simplefin-connect"))
    if settings.email.enabled:
        out.append(("email_app_password", "email", "uv run lares email set-password"))
    if settings.fitness.hevy_enabled:
        out.append(("hevy_api_key", "Hevy sync", "uv run lares fitness set-key"))
    if settings.readwise.enabled:
        out.append(("readwise_api_token", "Readwise", "uv run lares readwise set-token"))
    if settings.backup.repositories:
        out.append(("restic_password", "backups", "uv run lares backup init"))
    if (settings.data_dir / "documents" / "recipients.txt").exists():
        out.append(("vault_age_identity", "the document vault", "uv run lares docs init-key"))
    return out


def check_services(agents_dir: Path, fix: bool, runner=launchd._run) -> list[Finding]:
    out = []
    domain = f"gui/{os.getuid()}"
    for label, state in launchd.status(agents_dir, runner=runner):
        if not label.startswith(launchd.PREFIX) or not service_down(state):
            continue
        name = label[len(launchd.PREFIX):]
        if not fix:
            out.append(Finding(f"service {name}", "alert", f"stopped ({state})", "uv run lares services install"))
            continue
        if state == "not loaded":
            r = runner(["launchctl", "bootstrap", domain, str(agents_dir / f"{label}.plist")])
        else:
            r = runner(["launchctl", "kickstart", "-k", f"{domain}/{label}"])
        if r.returncode == 0:
            out.append(Finding(f"service {name}", "fixed", "was stopped; restarted"))
        else:
            out.append(Finding(f"service {name}", "alert", "stopped and couldn't be restarted",
                               "uv run lares services install"))
    return out


def check_secrets(settings: Settings, get_secret=None) -> list[Finding]:
    if get_secret is None:
        from ..broker.secrets import get_secret
    out = []
    for item, what, cmd in _secrets_needed(settings):
        try:
            present = bool(get_secret(settings, item))
        except Exception:  # noqa: BLE001 - a locked Keychain reads as missing
            present = False
        if not present:
            out.append(Finding(f"secret for {what}", "alert", f"{what} is on but its Keychain item is missing", cmd))
    return out


def check_model(settings: Settings, ollama=None) -> list[Finding]:
    from ..chat.models import ChatModelError, Ollama

    try:
        ollama = ollama or Ollama(settings.chat.ollama_url)
        names = {m.name for m in ollama.models(refresh=True)}
    except ChatModelError:
        return [Finding("local model", "alert", "Ollama isn't answering on this Mac", "open the Ollama app")]
    want = settings.finance.model or settings.chat.default_model
    if want and want not in names and f"{want}:latest" not in names:
        return [Finding("local model", "warn", f"{want} isn't installed",
                        "uv run lares chat models (then ollama create, see SETUP section 3)")]
    return []


def check_ledger(settings: Settings) -> list[Finding]:
    if not settings.ledger_path.exists():
        return []
    from ..finance.ledger import Ledger

    errs = Ledger.load(settings.ledger_path).errors
    if errs:
        return [Finding("ledger", "alert", f"{len(errs)} problem(s) in the ledger", "open Fava to see them")]
    return []


def check_disk(settings: Settings) -> list[Finding]:
    free = shutil.disk_usage(settings.data_dir).free
    if free < 5 * 1024**3:
        return [Finding("disk", "warn", f"{free // 1024**3} GB free", "free some space on this Mac")]
    return []


def run(settings: Settings, now: datetime, agents_dir: Path | None = None, fix: bool = True, runner=None,
        get_secret=None, ollama=None) -> list[Finding]:
    agents_dir = agents_dir or Path.home() / "Library" / "LaunchAgents"
    out: list[Finding] = []
    out += check_services(agents_dir, fix, runner or launchd._run)
    out += check_secrets(settings, get_secret)
    out += check_model(settings, ollama)
    out += check_ledger(settings)
    out += check_disk(settings)
    path = settings.data_dir / RESULT
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"at": now.isoformat(timespec="seconds"), "findings": [asdict(f) for f in out]},
                              indent=1), encoding="utf-8")
    tmp.replace(path)
    return out


def last(settings: Settings) -> tuple[str, list[Finding]]:
    path = settings.data_dir / RESULT
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "", []
    found = []
    for f in raw.get("findings", []):
        try:
            found.append(Finding(str(f["name"])[:60], str(f["level"]), str(f["detail"])[:160], str(f.get("fix", ""))[:160]))
        except (KeyError, TypeError):
            continue
    return str(raw.get("at", "")), found
