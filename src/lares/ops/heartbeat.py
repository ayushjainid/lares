"""A heartbeat from outside the Mac: Healthchecks (hc-ping.com) expects a ping every few minutes and
alerts your phone when they stop, which is the one failure `lares status` can't report: the Mac asleep,
crashed, out of power or stuck at the FileVault screen after a reboot.

What is sent: a GET to https://hc-ping.com/<ping key>/<check name>, with no body. The check names are
fixed ("lares-mac", "lares-<job>"), and a failure adds only "/fail" or the job's exit code. No data,
counts or text. The ping key lives in the Keychain ("heartbeat_ping_key").

- `lares heartbeat ping` (launchd, every 5 minutes): pings "lares-mac", or "lares-mac/fail" when a
  Lares service is down.
- `lares heartbeat wrap <job> -- <command>`: scheduled jobs run through this when heartbeat is on, so a
  bank sync or backup that fails, or stops running, is noticed too.

In Healthchecks, set each check's period (5 minutes for lares-mac, a day for daily jobs) and connect its
alerts to the ntfy topic you already use, or to email.
"""

from __future__ import annotations

import re
import subprocess
import sys

import httpx

from ..audit import AuditLog
from ..config import Settings

HOST = "hc-ping.com"
KEY_NAME = "heartbeat_ping_key"  # noqa: S105 (Keychain item name, not a secret)
SLUG = re.compile(r"^[a-z0-9-]{1,60}$")


class HeartbeatError(RuntimeError):
    pass


def ping_url(key: str, slug: str, status: str | int | None = None) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", key or ""):
        raise HeartbeatError("the ping key doesn't look like a Healthchecks project ping key")
    if not SLUG.match(slug):
        raise HeartbeatError("check names are lowercase letters, digits and dashes")
    tail = "" if status in (None, 0) else "/fail" if status == "fail" else f"/{int(status)}"
    return f"https://{HOST}/{key}/{slug}{tail}?create=1"


def ping(settings: Settings, slug: str, status: str | int | None = None,
         transport: httpx.BaseTransport | None = None) -> bool:
    """One content-free ping. Never raises: a missed ping is exactly what the far side alerts on."""
    from ..broker.secrets import get_secret

    if not settings.heartbeat.enabled:
        return False
    key = get_secret(settings, KEY_NAME)
    ok = False
    try:
        url = ping_url(key or "", slug, status)
        with httpx.Client(transport=transport, timeout=10, follow_redirects=False) as c:
            ok = c.get(url).status_code == 200
    except (HeartbeatError, httpx.HTTPError):
        ok = False
    AuditLog(settings.audit_log_path).append("heartbeat", "heartbeat_ping", check=slug,
                                             status=str(status or "ok"), sent=ok)
    return ok


def machine_ping(settings: Settings, service_states, transport: httpx.BaseTransport | None = None) -> bool:
    from .status import service_down

    down = [label for label, state in (service_states or []) if service_down(state)]
    return ping(settings, "lares-mac", "fail" if down else None, transport)


def wrap(settings: Settings, job: str, cmd: list[str], transport: httpx.BaseTransport | None = None,
         runner=subprocess.run) -> int:
    """Run a scheduled job and report how it ended (exit code only)."""
    if not cmd:
        raise HeartbeatError("nothing to run")
    code = runner(cmd, check=False).returncode  # noqa: S603 - our own launchd job command
    ping(settings, f"lares-{job}", code, transport)
    return code


def main_wrap(settings: Settings, job: str, cmd: list[str]) -> None:
    sys.exit(wrap(settings, job, cmd))
