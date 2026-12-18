"""A fake Standard Notes server for tests: login with PKCE, session refresh, paged item sync and
conflict detection. Like the real server it only stores what clients send (ciphertext); it can't
read notes. Helpers on the class play the part of "you, writing in the Standard Notes app"."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import uuid as uuidlib

import httpx

from ..standardnotes import crypto as C


class FakeStandardNotes:
    def __init__(self, now_ms: int = 1_797_000_000_000):
        self.accounts: dict[str, dict] = {}
        self.tokens: dict[str, str] = {}  # access token -> email
        self.refresh_tokens: dict[str, str] = {}
        self.clock = now_ms * 1000  # microseconds
        self.requests: list[tuple[str, dict]] = []
        self.expire_next_access = False

    # ------------------------------------------------------------ setup helpers ("the app")
    def create_account(self, email: str, password: str) -> dict:
        kp = {"identifier": email, "pw_nonce": secrets.token_hex(32), "version": "004", "origination": "registration",
              "created": str(self.clock // 1000)}
        root = C.derive_root_key(password, email, kp["pw_nonce"])
        acct = {"kp": kp, "server_password": root.server_password, "master": root.master_key, "items": {},
                "challenge": None, "mfa": None}
        items_key = secrets.token_hex(32)
        ik_uuid = str(uuidlib.uuid4())
        acct["items_key"], acct["items_key_uuid"] = items_key, ik_uuid
        self.accounts[email] = acct
        self._store(email, C.encrypt_item(ik_uuid, "SN|ItemsKey", {"itemsKey": items_key, "version": "004",
                                                                   "isDefault": True}, root.master_key, None, key_params=kp))
        return acct

    def _tick(self) -> int:
        self.clock += 1000
        return self.clock

    def _store(self, email: str, item: dict, created_at: str | None = None) -> dict:
        ts = self._tick()
        old = self.accounts[email]["items"].get(item["uuid"], {})
        stored = {**item, "deleted": bool(item.get("deleted", False)), "updated_at_timestamp": ts,
                  "created_at": old.get("created_at") or created_at or "2026-12-13T09:00:00.000Z",
                  "updated_at": "2026-12-14T09:00:00.000Z"}
        self.accounts[email]["items"][item["uuid"]] = stored
        return stored

    def app_write(self, email: str, content_type: str, content: dict, uuid: str | None = None,
                  created_at: str | None = None) -> str:
        """Create or edit an item as the official app would."""
        a = self.accounts[email]
        u = uuid or str(uuidlib.uuid4())
        self._store(email, C.encrypt_item(u, content_type, content, a["items_key"], a["items_key_uuid"]), created_at)
        return u

    def app_read(self, email: str, uuid: str) -> dict:
        a = self.accounts[email]
        return C.decrypt_item(a["items"][uuid], a["items_key"])

    def app_delete(self, email: str, uuid: str) -> None:
        item = self.accounts[email]["items"][uuid]
        self._store(email, {**item, "content": None, "enc_item_key": None, "deleted": True})

    def find(self, email: str, content_type: str) -> list[dict]:
        a = self.accounts[email]
        out = []
        for i in a["items"].values():
            if i["content_type"] == content_type and not i["deleted"]:
                out.append({"uuid": i["uuid"], **C.decrypt_item(i, a["items_key"])})
        return out

    # ------------------------------------------------------------ HTTP
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def handler(self, req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content or b"{}")
        path = req.url.path
        self.requests.append((path, body))
        if body.get("api") != "20240226":
            return httpx.Response(400, json={"error": {"message": "unsupported api version"}})
        if path == "/v2/login-params":
            a = self.accounts.get(body.get("email", ""))
            if not a:
                return httpx.Response(404, json={"error": {"message": "No account"}})
            if a["mfa"] and body.get("mfa_code") != a["mfa"]:
                return httpx.Response(401 if body.get("mfa_code") else 400,
                                      json={"error": {"tag": "mfa-required", "message": "Please enter your 2FA code"}})
            a["challenge"] = body.get("code_challenge")
            return httpx.Response(200, json={"meta": {}, "data": {"key_params": a["kp"]}})
        if path == "/v2/login":
            a = self.accounts.get(body.get("email", ""))
            verifier = body.get("code_verifier", "")
            expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).hexdigest().encode()).decode().rstrip("=")
            if not a or body.get("password") != a["server_password"] or a["challenge"] != expected:
                return httpx.Response(401, json={"error": {"message": "Invalid email or password"}})
            return httpx.Response(200, json={"meta": {}, "data": {"session": self._new_session(body["email"]),
                                                                   "key_params": a["kp"]}})
        if path == "/v1/sessions/refresh":
            email = self.refresh_tokens.pop(body.get("refresh_token", ""), None)
            if not email:
                return httpx.Response(401, json={"error": {"message": "Invalid refresh token"}})
            self.tokens.pop(body.get("access_token", ""), None)
            return httpx.Response(200, json={"session": self._new_session(email)})
        if path == "/v1/items":
            token = req.headers.get("authorization", "").removeprefix("Bearer ")
            email = self.tokens.get(token)
            if not email or self.expire_next_access:
                self.expire_next_access = False
                return httpx.Response(498, json={"error": {"message": "The provided access token has expired."}})
            return httpx.Response(200, json=self._sync(email, body))
        return httpx.Response(404, json={"error": {"message": "not found"}})

    def _new_session(self, email: str) -> dict:
        access, refresh = secrets.token_hex(16), secrets.token_hex(16)
        self.tokens[access] = email
        self.refresh_tokens[refresh] = email
        ms = self.clock // 1000
        return {"access_token": access, "refresh_token": refresh, "access_expiration": ms + 3_600_000,
                "refresh_expiration": ms + 30 * 86_400_000, "readonly_access": False}

    def _sync(self, email: str, body: dict) -> dict:
        a = self.accounts[email]
        saved, conflicts = [], []
        for incoming in body.get("items", []):
            if not str(incoming.get("content", "")).startswith("004:") or not str(incoming.get("enc_item_key", "")).startswith("004:"):
                raise AssertionError("client sent an unencrypted item")
            existing = a["items"].get(incoming["uuid"])
            if existing and incoming.get("updated_at_timestamp") != existing["updated_at_timestamp"]:
                conflicts.append({"type": "sync_conflict", "server_item": existing, "unsaved_item": incoming})
                continue
            stored = self._store(email, {k: v for k, v in incoming.items()
                                         if k not in ("updated_at_timestamp", "created_at", "updated_at")})
            saved.append({k: stored[k] for k in ("uuid", "content_type", "updated_at_timestamp", "created_at",
                                                 "updated_at", "deleted")})
        limit = int(body.get("limit", 150))
        ordered = sorted(a["items"].values(), key=lambda i: i["updated_at_timestamp"])
        if body.get("sync_token") and not body.get("cursor_token"):
            return {"retrieved_items": [], "saved_items": saved, "conflicts": conflicts,
                    "sync_token": str(self.clock)}
        start = int(body.get("cursor_token") or 0)
        page = ordered[start:start + limit]
        nxt = start + limit if start + limit < len(ordered) else None
        return {"retrieved_items": page, "saved_items": saved, "conflicts": conflicts, "sync_token": str(self.clock),
                **({"cursor_token": str(nxt)} if nxt else {})}
