"""Passkeys (Face ID / Touch ID) as the approval factor, with the 6-digit code as fallback.

- Adding a passkey needs a valid 6-digit code first, so a stolen page session can't enrol one.
- Every approval challenge is bound to one action ("p:<proposal>:approve", ...), single-use, and
  expires after 2 minutes; user verification (Face ID / device passcode) is required.
- The relying party is the host the page is served on: `localhost` on the Mac or the Mac's
  Tailscale name on the iPhone. Passkeys are stored per host; the IP 127.0.0.1 can't hold one.
"""

from __future__ import annotations

import json
import secrets
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

import webauthn
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from .. import db

SCHEMA = """
CREATE TABLE IF NOT EXISTS passkeys (
  id TEXT PRIMARY KEY, rp_id TEXT NOT NULL, public_key BLOB NOT NULL, sign_count INTEGER NOT NULL,
  label TEXT NOT NULL, created_at TEXT NOT NULL, last_used TEXT
);
"""
CHALLENGE_TTL = 120
USER_ID = b"lares-owner"


class PasskeyError(RuntimeError):
    pass


@dataclass
class _Challenge:
    value: bytes
    action: str
    rp_id: str
    expires: float


def rp_and_origin(origin_header: str | None, allowed_hosts: list[str]) -> tuple[str, str]:
    """The relying-party id is the host in the browser's Origin; it must be one this page serves."""
    if not origin_header:
        raise PasskeyError("missing origin")
    o = urlparse(origin_header)
    rp_id = (o.hostname or "").lower()
    if rp_id not in allowed_hosts or rp_id in ("127.0.0.1", "::1"):
        raise PasskeyError("open this page via localhost (on the Mac) or its Tailscale name to use passkeys")
    if o.scheme != "https" and rp_id != "localhost":
        raise PasskeyError("passkeys need https (tailscale serve) away from the Mac")
    return rp_id, origin_header


class Passkeys:
    def __init__(self, db_path: Path, now=time.time):
        self.db_path = Path(db_path)
        self.now = now
        self._challenges: dict[str, _Challenge] = {}
        with self._conn() as c:
            c.executescript(SCHEMA)

    def _conn(self):
        return _Conn(self.db_path)

    def count(self, rp_id: str | None = None) -> int:
        with self._conn() as c:
            if rp_id:
                return c.execute("select count(*) from passkeys where rp_id=?", (rp_id,)).fetchone()[0]
            return c.execute("select count(*) from passkeys").fetchone()[0]

    def list(self) -> list[dict]:
        with self._conn() as c:
            return [dict(r) for r in c.execute("select id, rp_id, label, created_at, last_used from passkeys")]

    def _issue(self, action: str, rp_id: str) -> bytes:
        t = self.now()
        self._challenges = {k: v for k, v in self._challenges.items() if v.expires > t}
        value = secrets.token_bytes(32)
        self._challenges[bytes_to_base64url(value)] = _Challenge(value, action, rp_id, t + CHALLENGE_TTL)
        return value

    def _take(self, client_data_challenge: str, action: str, rp_id: str) -> bytes:
        ch = self._challenges.pop(client_data_challenge, None)
        if ch is None or ch.expires < self.now() or ch.action != action or ch.rp_id != rp_id:
            raise PasskeyError("passkey challenge expired or doesn't match this approval; try again")
        return ch.value

    # ---------------------------------------------------------------- registration
    def registration_options(self, rp_id: str) -> str:
        with self._conn() as c:
            existing = [PublicKeyCredentialDescriptor(id=base64url_to_bytes(r[0]))
                        for r in c.execute("select id from passkeys where rp_id=?", (rp_id,))]
        opts = webauthn.generate_registration_options(
            rp_id=rp_id, rp_name="Lares approvals", user_name="owner", user_id=USER_ID,
            user_display_name="Lares owner", challenge=self._issue("register", rp_id),
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.PREFERRED, user_verification=UserVerificationRequirement.REQUIRED),
            exclude_credentials=existing)
        return webauthn.options_to_json(opts)

    def finish_registration(self, credential_json: str, rp_id: str, origin: str, label: str) -> str:
        cred = json.loads(credential_json)
        expected = self._take(_client_challenge(cred), "register", rp_id)
        try:
            v = webauthn.verify_registration_response(credential=cred, expected_challenge=expected,
                                                      expected_rp_id=rp_id, expected_origin=origin,
                                                      require_user_verification=True)
        except Exception as exc:  # noqa: BLE001 - library raises several types; message is what matters
            raise PasskeyError(f"passkey not accepted: {type(exc).__name__}") from None
        cid = bytes_to_base64url(v.credential_id)
        with self._conn() as c:
            c.execute("insert into passkeys values(?,?,?,?,?,?,NULL)",
                      (cid, rp_id, v.credential_public_key, v.sign_count, label[:40] or "passkey",
                       datetime.now(UTC).isoformat(timespec="seconds")))
        return cid

    # ---------------------------------------------------------------- approvals
    def authentication_options(self, rp_id: str, action: str) -> str:
        with self._conn() as c:
            creds = [PublicKeyCredentialDescriptor(id=base64url_to_bytes(r[0]))
                     for r in c.execute("select id from passkeys where rp_id=?", (rp_id,))]
        if not creds:
            raise PasskeyError("no passkey registered for this address")
        opts = webauthn.generate_authentication_options(
            rp_id=rp_id, challenge=self._issue(action, rp_id), allow_credentials=creds,
            user_verification=UserVerificationRequirement.REQUIRED)
        return webauthn.options_to_json(opts)

    def verify(self, assertion_json: str, rp_id: str, origin: str, action: str) -> None:
        try:
            cred = json.loads(assertion_json)
        except ValueError:
            raise PasskeyError("malformed passkey response") from None
        expected = self._take(_client_challenge(cred), action, rp_id)
        with self._conn() as c:
            row = c.execute("select public_key, sign_count from passkeys where id=? and rp_id=?",
                            (cred.get("id", ""), rp_id)).fetchone()
        if row is None:
            raise PasskeyError("unknown passkey")
        try:
            v = webauthn.verify_authentication_response(
                credential=cred, expected_challenge=expected, expected_rp_id=rp_id, expected_origin=origin,
                credential_public_key=row[0], credential_current_sign_count=row[1], require_user_verification=True)
        except Exception as exc:  # noqa: BLE001
            raise PasskeyError(f"passkey check failed: {type(exc).__name__}") from None
        with self._conn() as c:
            c.execute("update passkeys set sign_count=?, last_used=? where id=?",
                      (v.new_sign_count, datetime.now(UTC).isoformat(timespec="seconds"), cred["id"]))


def _client_challenge(cred: dict) -> str:
    try:
        client_data = json.loads(base64url_to_bytes(cred["response"]["clientDataJSON"]))
        return str(client_data["challenge"])
    except (KeyError, TypeError, ValueError):
        raise PasskeyError("malformed passkey response") from None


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
