"""Send-to-self notifications with fixed wording only.

Least-information rule: a notification says *that* something needs attention, never
*what*. Text comes from the fixed NOTICES table plus an optional integer count, so no
amount, merchant, friend name, lab value or model output can leak through a push
service. Details stay behind the tailnet (approval page, reports page, chat).

Backends: "none", "macos" (banner on this Mac), "ntfy" (push to the ntfy iOS app; use a
self-hosted server or a long random topic on ntfy.sh, with an optional access token in
the Keychain under "ntfy_token").
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx

from .audit import AuditLog
from .config import Settings


@dataclass(frozen=True)
class Notice:
    title: str
    body: str  # may contain {n}
    priority: str = "default"  # ntfy: min, low, default, high, urgent


NOTICES: dict[str, Notice] = {
    "split_pending": Notice("Approval needed", "{n} split proposal(s) waiting for your approval.", "high"),
    "document_request": Notice("Approval needed", "{n} document request(s) waiting for your approval.", "high"),
    "cloud_request": Notice("Approval needed", "{n} cloud request(s) waiting for your approval.", "high"),
    "trip_packing": Notice("Trip coming up", "Packing list ready for {n} upcoming trip(s)."),
    "document_expiring": Notice("Document expiring", "{n} document(s) expire within 6 months."),
    "weekly_finance": Notice("Weekly finance report", "Your weekly finance report is ready ({n} item(s) to look at)."),
    "health_flag": Notice("Health check-in", "{n} health item(s) to review."),
    "checkin_due": Notice("Weekly check-in", "Your 2-minute weekly check-in is due."),
    "weekly_lifestyle": Notice("Weekly reflection", "Your weekly reflection is ready ({n} item(s) to look at)."),
    "weekly_digest": Notice("Your week in Lares", "{n} item(s) to look at this week. Open Today for the digest."),
    "backup_failed": Notice("Backup failed", "A Lares backup failed. Check the backup log on the Mac.", "high"),
    "morning_brief": Notice("Good morning", "Your morning brief is ready. Open Today to read it."),
    "weekly_review": Notice("Your week", "Five minutes to look back on the week and pick next week's goals."),
    "test": Notice("Lares", "Test notification. If you can read this, notifications work."),
}

NTFY_TOKEN = "ntfy_token"  # noqa: S105 (Keychain item name, not a secret)


class NotifyError(RuntimeError):
    pass


def render(kind: str, count: int | None = None) -> Notice:
    if kind not in NOTICES:
        raise NotifyError(f"unknown notice kind {kind!r}")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 0):
        raise NotifyError("count must be a non-negative int")
    n = NOTICES[kind]
    return Notice(n.title, n.body.format(n=count if count is not None else "Some"), n.priority)


def _check_ntfy_url(url: str) -> None:
    u = urlparse(url)
    loopback = u.hostname in ("127.0.0.1", "localhost", "::1")
    if u.scheme != "https" and not (u.scheme == "http" and loopback):
        raise NotifyError("ntfy_url must be https (or http on localhost)")
    topic = u.path.strip("/")
    if not loopback and u.hostname == "ntfy.sh" and len(topic) < 20:
        raise NotifyError("on public ntfy.sh use a long random topic (20+ characters); anyone who guesses it can read it")


def send(settings: Settings, kind: str, count: int | None = None, *,
         transport: httpx.BaseTransport | None = None, audit: AuditLog | None = None) -> bool:
    """Send a notice. Never raises for delivery problems: they are audited and False is returned."""
    notice = render(kind, count)
    cfg = settings.notify
    audit = audit or AuditLog(settings.audit_log_path)
    if cfg.backend == "none":
        return False
    try:
        if cfg.backend == "macos":
            _send_macos(notice)
            dest = "macos"
        elif cfg.backend == "ntfy":
            _check_ntfy_url(cfg.ntfy_url or "")
            _send_ntfy(settings, notice, transport)
            dest = urlparse(cfg.ntfy_url).hostname
        else:
            raise NotifyError(f"unknown backend {cfg.backend!r}")
    except Exception as exc:  # delivery must never break the caller
        audit.append("notify", "notify_failed", kind=kind, backend=cfg.backend, error=type(exc).__name__)
        return False
    audit.append("notify", "notify_sent", kind=kind, count=count, backend=cfg.backend, destination=dest)
    return True


def _send_macos(notice: Notice) -> None:
    def q(s: str) -> str:
        return s.replace("\\", "\\\\").replace('"', '\\"')

    script = f'display notification "{q(notice.body)}" with title "Lares" subtitle "{q(notice.title)}"'
    subprocess.run(["/usr/bin/osascript", "-e", script], check=True, capture_output=True, timeout=10)


def _send_ntfy(settings: Settings, notice: Notice, transport: httpx.BaseTransport | None) -> None:
    from .broker.secrets import get_secret

    headers = {"Title": notice.title, "Priority": notice.priority, "Tags": "lock"}
    if settings.notify.click_url:
        headers["Click"] = settings.notify.click_url
    token = get_secret(settings, NTFY_TOKEN) if settings.secret_backend in ("keychain", "env") else None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    with httpx.Client(transport=transport, timeout=10, follow_redirects=False) as client:
        r = client.post(settings.notify.ntfy_url, content=notice.body.encode(), headers=headers)
        r.raise_for_status()
