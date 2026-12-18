"""The one narrow IMAP client: login, open ONE folder read-only, fetch recent messages, log out.

- Hosts: only the four providers listed in egress.py, on port 993 with TLS and certificate checks.
  Loopback (any port, no TLS) is allowed for the fake server in tests.
- Read-only: the folder is opened with EXAMINE and messages are fetched with BODY.PEEK, so nothing
  is marked read, moved, flagged or deleted. The client has no other commands.
- The password is an app-specific password from the Keychain, never a file.
- Audited: counts and sizes only.
"""

from __future__ import annotations

import imaplib
import re
import ssl
from dataclasses import dataclass
from datetime import date, timedelta

from ..egress import ALLOWED_HOSTS

LOOPBACK = ("127.0.0.1", "localhost", "::1")
MAX_BYTES = 2_000_000  # skip anything larger (big attachments)
FOLDER = re.compile(r"^[A-Za-z0-9 _./\[\]-]{1,80}$")
EMAIL_SECRET = "email_app_password"  # noqa: S105 (Keychain item name, not a secret)


class MailError(RuntimeError):
    pass


@dataclass
class Fetched:
    uid: int
    raw: bytes


def check_host(host: str, port: int) -> bool:
    """True for TLS (a provider host on 993), False for the loopback fake; raises otherwise."""
    if host in LOOPBACK:
        return False
    if ALLOWED_HOSTS.get(host, ("",))[0] != "mail.imap":
        raise MailError(f"{host!r} isn't an allowed mail host; use one listed in egress.py")
    if port != 993:
        raise MailError("mail is read over TLS on port 993 only")
    return True


def _ok(typ: str, what: str) -> None:
    if typ != "OK":
        raise MailError(f"the mail server refused {what}")


class IMAPReader:
    def __init__(self, host: str, port: int, user: str, password: str, folder: str, timeout: float = 30):
        if not FOLDER.match(folder):
            raise MailError("folder name has unexpected characters")
        self.tls = check_host(host, port)
        self.host, self.port, self.user, self.password, self.folder, self.timeout = \
            host, port, user, password, folder, timeout

    def fetch(self, since: date, after_uid: int = 0, uidvalidity: str = "", limit: int = 300) -> tuple[str, list[Fetched], int]:
        """(uidvalidity, messages newer than after_uid, skipped for size). Starts over if UIDVALIDITY changed."""
        if self.tls:
            conn = imaplib.IMAP4_SSL(self.host, self.port, ssl_context=ssl.create_default_context(), timeout=self.timeout)
        else:
            conn = imaplib.IMAP4(self.host, self.port, timeout=self.timeout)
        skipped = 0
        try:
            try:
                typ, _ = conn.login(self.user, self.password)
            except imaplib.IMAP4.error:
                raise MailError("the mail server refused the login (check the user and app password)") from None
            _ok(typ, "the login")
            try:
                typ, _ = conn.select(f'"{self.folder}"', readonly=True)  # EXAMINE: nothing can change
            except imaplib.IMAP4.error:
                typ = "NO"
            _ok(typ, f"opening {self.folder!r}")
            typ, data = conn.response("UIDVALIDITY")
            validity = (data[0].decode() if data and data[0] else "")
            if validity != uidvalidity:
                after_uid = 0
            typ, data = conn.uid("SEARCH", None, "SINCE", since.strftime("%d-%b-%Y"))
            _ok(typ, "the search")
            uids = sorted(int(u) for u in (data[0] or b"").split() if int(u) > after_uid)[-limit:]
            out: list[Fetched] = []
            for uid in uids:
                typ, data = conn.uid("FETCH", str(uid), "(RFC822.SIZE)")
                _ok(typ, "a size check")
                m = re.search(rb"RFC822\.SIZE (\d+)", data[0] if data and isinstance(data[0], bytes) else b"")
                if m and int(m.group(1)) > MAX_BYTES:
                    skipped += 1
                    continue
                typ, data = conn.uid("FETCH", str(uid), "(BODY.PEEK[])")  # PEEK: doesn't mark it read
                _ok(typ, "a fetch")
                raw = next((part[1] for part in data if isinstance(part, tuple) and len(part) == 2), b"")
                if raw:
                    out.append(Fetched(uid, raw[:MAX_BYTES]))
            return validity, out, skipped
        except imaplib.IMAP4.error as exc:
            raise MailError(f"the mail server returned an error ({type(exc).__name__})") from None
        finally:
            try:
                conn.logout()
            except (imaplib.IMAP4.error, OSError):
                pass


def since(today: date, days: int) -> date:
    return today - timedelta(days=days)
