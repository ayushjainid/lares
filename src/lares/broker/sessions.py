"""Sign-in sessions for the Lares pages (Today app and chat app share them).

- A session starts after Face ID / a passkey or the 6-digit code, and ends after `idle_minutes` with no
  activity (default 15, changeable on Settings) or 12 hours after sign-in, whichever comes first.
- Only a SHA-256 of the cookie value is stored, in `sessions.db` next to the broker database (mode 600).
- The cookie is HttpOnly and SameSite=Lax; Secure on every address except the Mac's own loopback.
- Each page also runs a small script that locks the screen after the same idle time, so a page left open on
  the phone doesn't stay readable.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from pathlib import Path
from urllib.parse import quote

from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse

from .. import db
from ..config import IDLE_CHOICES, Settings

COOKIE = "lares_session"
MAX_AGE = 12 * 3600
SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY, created REAL NOT NULL, last_seen REAL NOT NULL, method TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""
LOOPBACK = ("127.0.0.1", "localhost", "::1", "[::1]")


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Sessions:
    def __init__(self, settings: Settings, now=time.time):
        self.settings = settings
        self.now = now
        self.path: Path = settings.broker_db_path.with_name("sessions.db")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(SCHEMA)

    def _conn(self):
        return _Conn(self.path)

    @property
    def enabled(self) -> bool:
        return self.settings.access.signin

    def idle_minutes(self) -> int:
        with self._conn() as c:
            row = c.execute("select value from meta where key='idle_minutes'").fetchone()
        try:
            return int(row[0]) if row else self.settings.access.idle_minutes
        except ValueError:
            return self.settings.access.idle_minutes

    def set_idle_minutes(self, minutes: int) -> None:
        if minutes not in IDLE_CHOICES:
            raise ValueError("choose one of " + ", ".join(map(str, IDLE_CHOICES)))
        with self._conn() as c:
            c.execute("insert or replace into meta values('idle_minutes', ?)", (str(minutes),))

    def start(self, method: str) -> str:
        token = secrets.token_urlsafe(32)
        t = self.now()
        with self._conn() as c:
            c.execute("delete from sessions where last_seen < ? or created < ?",
                      (t - self.idle_minutes() * 60, t - MAX_AGE))
            c.execute("insert into sessions values(?,?,?,?)", (_h(token), t, t, method[:12]))
        return token

    def check(self, token: str | None, touch: bool = True) -> bool:
        if not token or len(token) > 100:
            return False
        t = self.now()
        with self._conn() as c:
            row = c.execute("select created, last_seen from sessions where id=?", (_h(token),)).fetchone()
            if row is None:
                return False
            if t - row[1] > self.idle_minutes() * 60 or t - row[0] > MAX_AGE:
                c.execute("delete from sessions where id=?", (_h(token),))
                return False
            if touch:
                c.execute("update sessions set last_seen=? where id=?", (t, _h(token)))
        return True

    def recent(self, token: str | None, seconds: int = 300) -> bool:
        """Signed in (by passkey or code) within the last `seconds`: counts as a fresh check, e.g. to add a
        passkey without typing another code."""
        if not self.check(token, touch=False):
            return False
        with self._conn() as c:
            row = c.execute("select created from sessions where id=?", (_h(token),)).fetchone()
        return row is not None and self.now() - row[0] <= seconds

    def end(self, token: str | None) -> None:
        if token:
            with self._conn() as c:
                c.execute("delete from sessions where id=?", (_h(token),))

    def end_all(self) -> int:
        with self._conn() as c:
            return c.execute("delete from sessions").rowcount

    def count(self) -> int:
        t = self.now()
        with self._conn() as c:
            return c.execute("select count(*) from sessions where last_seen >= ? and created >= ?",
                             (t - self.idle_minutes() * 60, t - MAX_AGE)).fetchone()[0]


class _Conn:
    def __init__(self, path: Path):
        self.path = path

    def __enter__(self):
        self.c = db.connect(self.path, timeout=10)
        return self.c

    def __exit__(self, exc_type, *_):
        if exc_type is None:
            self.c.commit()
        self.c.close()


def set_cookie(response, request: Request, token: str) -> None:
    secure = (request.url.hostname or "") not in LOOPBACK
    response.set_cookie(COOKIE, token, max_age=MAX_AGE, httponly=True, samesite="lax", secure=secure, path="/")


def clear_cookie(response) -> None:
    response.delete_cookie(COOKIE, path="/")


def safe_next(value: str | None) -> str:
    """Only paths on this site: '/...' but not '//' or backslashes (no open redirects)."""
    v = (value or "/")[:300]
    if not v.startswith("/") or v.startswith("//") or "\\" in v or any(ord(ch) < 32 for ch in v):
        return "/"
    return v


class SignInGate:
    """ASGI middleware: every request needs a live session, except the open paths (sign-in itself, icons,
    and the iPhone endpoints that carry their own key). Pages redirect to sign-in; anything else gets 401."""

    def __init__(self, app, sessions: Sessions, open_paths: tuple[str, ...], open_prefixes: tuple[str, ...] = (),
                 signin_url: str = "/signin", next_prefix: str = ""):
        self.app = app
        self.sessions = sessions
        self.open_paths = set(open_paths)
        self.open_prefixes = open_prefixes
        self.signin_url = signin_url
        self.next_prefix = next_prefix

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not self.sessions.enabled:
            return await self.app(scope, receive, send)
        path = scope["path"]
        if path in self.open_paths or path.startswith(self.open_prefixes):
            return await self.app(scope, receive, send)
        request = Request(scope)
        if self.sessions.check(request.cookies.get(COOKIE)):
            return await self.app(scope, receive, send)
        nxt = path if not self.next_prefix or path.startswith(self.next_prefix) else self.next_prefix + path
        if request.url.query:
            nxt += "?" + request.url.query
        target = f"{self.signin_url}?next={quote(safe_next(nxt), safe='/')}"
        page = request.method == "GET" and ("text/html" in request.headers.get("accept", "")
                                            or request.headers.get("sec-fetch-dest") == "document")
        if page:
            response = RedirectResponse(target, status_code=303, headers={"Cache-Control": "no-store"})
        else:
            response = JSONResponse({"error": "signed out", "signin": target}, status_code=401,
                                    headers={"Cache-Control": "no-store"})
        await response(scope, receive, send)


def idle_script(minutes: int, signin_url: str = "/signin", next_prefix: str = "") -> str:
    """Locks the page after `minutes` with no taps, keys or scrolling; tells the server about activity
    at most once a minute so a long read or a long chat keeps the session."""
    cfg = json.dumps({"idle": minutes * 60000, "signin": signin_url, "prefix": next_prefix})
    return r"""
(function () {
  "use strict";
  var C = """ + cfg + r""", last = Date.now(), told = Date.now();
  function here() {
    var p = location.pathname + location.search;
    if (C.prefix && p.indexOf(C.prefix) !== 0) p = C.prefix + p;
    return p;
  }
  function lock(why) { location.replace(C.signin + "?why=" + why + "&next=" + encodeURIComponent(here())); }
  function act() { last = Date.now(); }
  ["pointerdown", "keydown", "scroll", "touchstart", "input", "wheel"].forEach(function (e) {
    window.addEventListener(e, act, {passive: true, capture: true});
  });
  function tick() {
    var n = Date.now();
    if (n - last >= C.idle) { document.body.style.visibility = "hidden"; lock("idle"); return; }
    if (last > told && n - told >= 60000) {
      told = n;
      fetch("/session/ping", {method: "POST", credentials: "same-origin", headers: {"X-Lares-Ping": "1"}})
        .then(function (r) { if (r.status === 401) lock("expired"); }).catch(function () {});
    }
  }
  setInterval(tick, 10000);
  document.addEventListener("visibilitychange", function () { if (!document.hidden) tick(); });
  window.addEventListener("pageshow", function () { tick(); });
})();
"""
