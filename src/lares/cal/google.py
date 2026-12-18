"""Google Calendar, read-only, through the calendar's private .ics address.

Google gives each calendar a "Secret address in iCal format" (Settings › your calendar › Integrate
calendar). It can only read, needs no Google sign-in or app access, and you can reset it any time,
which cuts Lares off. Lares keeps the address in the Keychain, GETs it (nothing about you is sent),
and saves the calendar as `LARES_DATA_DIR/calendar/google-<n>.ics`, where trips, Today, Coming up,
event prep and chat read it like any other calendar file. The audit log records the size and event
count, never the address.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from ..audit import AuditLog
from . import ics

HOST = "calendar.google.com"
KEYCHAIN_ITEM = "google_calendar_ics_urls"  # the Keychain entry name; the addresses live there
PATH = re.compile(r"^/calendar/ical/[A-Za-z0-9._%@+-]{3,200}/(private-[0-9a-f]{16,64}|public)/basic\.ics$")
MAX_BYTES = 8_000_000


class CalendarError(RuntimeError):
    pass


def check_url(url: str) -> str:
    """The address if it's a Google Calendar .ics address; raises otherwise (no other host is ever fetched)."""
    u = urlsplit(url.strip())
    if u.scheme != "https" or u.hostname != HOST or u.port not in (None, 443) or u.query or u.fragment \
            or u.username or not PATH.match(u.path):
        raise CalendarError("that isn't a Google Calendar .ics address (https://calendar.google.com/calendar/ical/"
                            "…/basic.ics)")
    return f"https://{HOST}{u.path}"


def calendar_dir(data_dir: Path) -> Path:
    return data_dir / "calendar"


@dataclass
class SyncResult:
    calendars: int = 0
    events: int = 0
    failed: int = 0


class GoogleCalendar:
    def __init__(self, urls: list[str], audit: AuditLog, transport: httpx.BaseTransport | None = None):
        self.urls = [check_url(u) for u in urls if u.strip()]
        self.audit = audit
        self.http = httpx.Client(transport=transport, timeout=20, follow_redirects=False,
                                 headers={"User-Agent": "Lares-calendar"})

    def fetch(self, url: str) -> str:
        r = self.http.get(check_url(url))
        if r.status_code != 200:
            raise CalendarError(f"Google Calendar answered {r.status_code} (was the address reset?)")
        body = r.content[:MAX_BYTES + 1]
        if len(body) > MAX_BYTES or not body.lstrip().startswith(b"BEGIN:VCALENDAR"):
            raise CalendarError("that address didn't return a calendar")
        return body.decode("utf-8", errors="replace")

    def sync(self, data_dir: Path, today: date) -> SyncResult:
        out = calendar_dir(data_dir)
        out.mkdir(parents=True, exist_ok=True, mode=0o700)
        res = SyncResult()
        for i, url in enumerate(self.urls, 1):
            try:
                text = self.fetch(url)
            except (CalendarError, httpx.HTTPError) as exc:
                res.failed += 1
                self.audit.append("calendar", "calendar_sync_failed", calendar=i, error=type(exc).__name__)
                continue
            n = len(ics.parse(text, today - timedelta(days=7), today + timedelta(days=120)))
            path = out / f"google-{i}.ics"
            tmp = path.with_suffix(".tmp")
            tmp.write_text(text, encoding="utf-8")
            tmp.chmod(0o600)
            tmp.replace(path)
            res.calendars += 1
            res.events += n
            self.audit.append("calendar", "egress", host=HOST, calendar=i, bytes=len(text), events=n)
        for extra in out.glob("google-*.ics"):  # an address you removed: its copy goes too
            m = re.fullmatch(r"google-(\d+)\.ics", extra.name)
            if m and int(m.group(1)) > len(self.urls):
                extra.unlink()
        (out / "synced_at").write_text(datetime.now().isoformat(timespec="seconds"))
        return res


def urls_from_keychain(settings) -> list[str]:
    from ..broker.secrets import get_secret

    return [u for u in (get_secret(settings, KEYCHAIN_ITEM) or "").splitlines() if u.strip()]


def synced_files(data_dir: Path) -> list[Path]:
    d = calendar_dir(data_dir)
    return sorted(d.glob("*.ics")) if d.is_dir() else []


def synced_at(data_dir: Path) -> str:
    p = calendar_dir(data_dir) / "synced_at"
    return p.read_text().strip() if p.exists() else ""
