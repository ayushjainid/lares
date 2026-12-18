"""Minimal Splitwise API client used only by the broker.

Egress allow-list in code: the client refuses any base URL other than Splitwise over
HTTPS, or a loopback address (the local fake server used in development).
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import httpx

SPLITWISE_HOST = "secure.splitwise.com"
LOOPBACK = {"127.0.0.1", "localhost", "::1"}


class SplitwiseError(RuntimeError):
    """Splitwise rejected the request (we know it did NOT create anything)."""


class SplitwiseUncertain(RuntimeError):
    """Network failure mid-request: the expense may or may not exist. Never auto-retry."""


def check_base_url(base_url: str) -> str:
    u = urlparse(base_url)
    if u.hostname == SPLITWISE_HOST and u.scheme == "https":
        return base_url.rstrip("/")
    if u.hostname in LOOPBACK and u.scheme in ("http", "https"):
        return base_url.rstrip("/")
    raise ValueError(f"Refusing Splitwise base URL {base_url!r}: only https://{SPLITWISE_HOST} or loopback allowed")


class SplitwiseClient:
    def __init__(self, base_url: str, api_key: str, transport: httpx.BaseTransport | None = None, timeout: float = 15.0):
        if not api_key:
            raise ValueError("Splitwise API key is missing (run `lares broker set-key`)")
        self._http = httpx.Client(
            base_url=check_base_url(base_url) + "/",
            headers={"Authorization": f"Bearer {api_key}", "User-Agent": "lares-broker/0.1"},
            timeout=timeout,
            transport=transport,
            follow_redirects=False,
        )

    def close(self) -> None:
        self._http.close()

    def _get(self, path: str) -> dict[str, Any]:
        try:
            resp = self._http.get(path)
        except httpx.HTTPError as exc:
            raise SplitwiseError(f"{path}: network error {type(exc).__name__}") from exc
        if resp.status_code != 200:
            raise SplitwiseError(f"{path}: HTTP {resp.status_code}")
        return resp.json()

    def get_current_user(self) -> dict[str, Any]:
        u = self._get("get_current_user")["user"]
        return {"id": int(u["id"]), "first_name": u.get("first_name") or ""}

    def get_friends(self) -> list[dict[str, Any]]:
        # Keep only what we need: id and a display name. Emails etc. are dropped here.
        return [
            {"id": int(f["id"]), "first_name": f.get("first_name") or "", "last_name": f.get("last_name") or ""}
            for f in self._get("get_friends").get("friends", [])
        ]

    def create_expense(self, payload: dict[str, Any]) -> int:
        try:
            resp = self._http.post("create_expense", json=payload)
        except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as exc:
            raise SplitwiseUncertain(f"network error after sending: {type(exc).__name__}") from exc
        except httpx.HTTPError as exc:
            raise SplitwiseError(f"request failed before sending: {type(exc).__name__}") from exc
        if resp.status_code >= 500:
            raise SplitwiseUncertain(f"HTTP {resp.status_code}")
        if resp.status_code != 200:
            raise SplitwiseError(f"HTTP {resp.status_code}")
        body = resp.json()
        # Splitwise: "200 OK does not indicate a successful response" - check `errors`.
        if body.get("errors"):
            raise SplitwiseError(f"Splitwise errors: {body['errors']}")
        expenses = body.get("expenses") or []
        if not expenses:
            raise SplitwiseUncertain("no expense returned")
        return int(expenses[0]["id"])
