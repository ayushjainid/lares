"""The only code that talks to Standard Notes. Narrow on purpose:

- Hosts: https://api.standardnotes.com, or a loopback fake for tests. Nothing else, no redirects.
- Calls: login parameters, login, session refresh and item sync. No account, settings, sharing,
  subscription or deletion endpoints exist here.
- What is sent: your account email (to log in), the derived server password (never the real
  password, never stored), session tokens, and already-encrypted items. Note text never leaves
  this Mac unencrypted.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx

from .crypto import random_hex

ALLOWED = {"api.standardnotes.com"}
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
API_VERSION = "20240226"  # the version the official web client sends
EMAIL_RE = re.compile(r"[^@\s]{1,64}@[^@\s]{1,190}\.[A-Za-z]{2,24}")


class SNError(RuntimeError):
    pass


class SNAuthError(SNError):
    """The session or login was refused; `lares journal sn-login` fixes it."""


class SNMfaRequired(SNError):
    pass


def check_host(url: str) -> str:
    u = urlparse(url)
    if (u.scheme == "https" and u.hostname in ALLOWED and not u.port) or (u.scheme == "http" and u.hostname in LOOPBACK):
        return url.rstrip("/")
    raise SNError(f"refusing Standard Notes host {url!r}: only https://api.standardnotes.com or localhost")


@dataclass
class Session:
    access_token: str
    refresh_token: str
    access_expiration: int  # ms since epoch
    refresh_expiration: int


def _unwrap(body) -> dict:
    if isinstance(body, dict) and isinstance(body.get("data"), dict) and "meta" in body:
        return body["data"]
    return body if isinstance(body, dict) else {}


def _error(body: dict) -> tuple[str, str]:
    err = body.get("error") or {}
    if not isinstance(err, dict):
        return str(err)[:200], ""
    return str(err.get("message", ""))[:200], str(err.get("tag", ""))[:60]


class StandardNotesClient:
    def __init__(self, host: str = "https://api.standardnotes.com", transport: httpx.BaseTransport | None = None):
        self.base = check_host(host)
        self.http = httpx.Client(transport=transport, timeout=30, follow_redirects=False,
                                 headers={"content-type": "application/json", "accept": "application/json"})

    def _post(self, path: str, payload: dict, token: str | None = None) -> dict:
        headers = {"authorization": f"Bearer {token}"} if token else {}
        try:
            r = self.http.post(f"{self.base}{path}", content=json.dumps({**payload, "api": API_VERSION}), headers=headers)
        except httpx.HTTPError as exc:
            raise SNError(f"couldn't reach Standard Notes ({type(exc).__name__})") from None
        try:
            body = _unwrap(r.json())
        except ValueError:
            body = {}
        if r.status_code in (401, 498):
            msg, _ = _error(body)
            raise SNAuthError(msg or "Standard Notes refused the session")
        if r.status_code != 200:
            msg, tag = _error(body)
            if tag in ("mfa-required", "mfa-invalid") or "mfa" in tag:
                raise SNMfaRequired(msg or "two-factor code needed")
            raise SNError(f"Standard Notes returned HTTP {r.status_code}: {msg or 'error'}")
        return body

    # ------------------------------------------------------------ login (run by the owner, interactively)
    def login_params(self, email: str, mfa_code: str | None = None) -> tuple[dict, str]:
        if not EMAIL_RE.fullmatch(email or ""):
            raise SNError("that doesn't look like an email address")
        verifier = random_hex(256)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).hexdigest().encode()).decode().rstrip("=")
        payload = {"email": email, "code_challenge": challenge}
        if mfa_code:
            if not re.fullmatch(r"\d{6}", mfa_code):
                raise SNError("the two-factor code is 6 digits")
            payload["mfa_code"] = mfa_code
        body = self._post("/v2/login-params", payload)
        kp = body.get("key_params") or body
        if kp.get("version") != "004" or not kp.get("pw_nonce") or not kp.get("identifier"):
            raise SNError("this account uses an older encryption version; sign in once with the Standard Notes app to upgrade it")
        return kp, verifier

    def login(self, email: str, server_password: str, verifier: str) -> Session:
        body = self._post("/v2/login", {"email": email, "password": server_password, "ephemeral": False,
                                        "code_verifier": verifier})
        return _session(body.get("session") or {})

    def refresh(self, s: Session) -> Session:
        body = self._post("/v1/sessions/refresh", {"access_token": s.access_token, "refresh_token": s.refresh_token})
        return _session(body.get("session") or {})

    # ------------------------------------------------------------ sync
    def sync(self, token: str, items: list[dict], sync_token: str | None = None, cursor_token: str | None = None,
             limit: int = 150) -> dict:
        payload: dict = {"items": items, "limit": limit}
        if sync_token:
            payload["sync_token"] = sync_token
        if cursor_token:
            payload["cursor_token"] = cursor_token
        return self._post("/v1/items", payload, token)


def _session(raw: dict) -> Session:
    try:
        return Session(str(raw["access_token"]), str(raw["refresh_token"]), int(raw["access_expiration"]),
                       int(raw["refresh_expiration"]))
    except (KeyError, TypeError, ValueError):
        raise SNError("Standard Notes didn't return a session (cookie-only sign-in isn't supported)") from None
