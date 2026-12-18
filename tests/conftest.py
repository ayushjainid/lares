from __future__ import annotations

import ipaddress
import socket
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pyotp
import pytest
from starlette.testclient import TestClient

from lares.broker.service import Broker
from lares.broker.splitwise import SplitwiseClient
from lares.config import load_settings
from lares.dev.fake_splitwise import FAKE_KEY, create_fake_app
from lares.dev.fixtures import generate
from lares.finance.ledger import Ledger

TODAY = date(2026, 12, 13)
NOW = datetime(2026, 12, 13, 15, 0, tzinfo=UTC)
TOTP_SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"


_real_connect = socket.socket.connect
_real_getaddrinfo = socket.getaddrinfo


def _is_loopback(host) -> bool:
    if host in ("localhost", "testserver") or (isinstance(host, str) and host.startswith("/")):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def no_network(request, monkeypatch):
    """Tests must never reach the internet: every outside service has a fake. Loopback (and Unix
    sockets) stay allowed for the end-to-end tests. Mark a test @pytest.mark.network to opt out."""
    if request.node.get_closest_marker("network"):
        return

    def guarded_connect(sock, address):
        host = address[0] if isinstance(address, tuple) else address
        if sock.family in (socket.AF_INET, socket.AF_INET6) and not _is_loopback(host):
            raise RuntimeError(f"test tried to open a network connection to {host!r}")
        return _real_connect(sock, address)

    def guarded_getaddrinfo(host, *args, **kwargs):
        if host is not None and not _is_loopback(host):
            raise RuntimeError(f"test tried a network lookup of {host!r}")
        return _real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket, "getaddrinfo", guarded_getaddrinfo)


@pytest.fixture(scope="session")
def fixture_root(tmp_path_factory) -> Path:
    root = tmp_path_factory.mktemp("fixture")
    generate(root)
    return root


@pytest.fixture
def data_dir(fixture_root, tmp_path) -> Path:
    """A fresh, writable copy of the synthetic data dir for each test."""
    import shutil

    dst = tmp_path / "data"
    shutil.copytree(fixture_root / "data", dst)
    return dst


@pytest.fixture
def settings(data_dir, monkeypatch):
    monkeypatch.setenv("LARES_SECRET_BACKEND", "env")
    monkeypatch.setenv("LARES_SECRET_SPLITWISE_API_KEY", FAKE_KEY)
    monkeypatch.setenv("LARES_SECRET_APPROVAL_TOTP_SECRET", TOTP_SECRET)
    monkeypatch.setenv("LARES_SECRET_VAULT_AGE_IDENTITY",
                       (data_dir / "documents" / "dev-identity.txt").read_text().strip())
    from dataclasses import replace

    s = load_settings(data_dir)
    return replace(s, access=replace(s.access, signin=False))  # tests/test_signin.py covers it switched on


@pytest.fixture
def ledger(settings) -> Ledger:
    return Ledger.load(settings.ledger_path)


class FakeSplitwise:
    """Routes the broker's httpx calls into the fake Starlette app and records them."""

    def __init__(self):
        self.app_client = TestClient(create_fake_app())
        self.requests: list[httpx.Request] = []
        self.fail_with: Exception | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.fail_with:
            raise self.fail_with
        r = self.app_client.request(request.method, request.url.path, headers=dict(request.headers),
                                    content=request.content)
        return httpx.Response(r.status_code, content=r.content, headers={"content-type": "application/json"})

    def posted(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.method == "POST"]


@pytest.fixture
def fake_sw() -> FakeSplitwise:
    return FakeSplitwise()


@pytest.fixture
def broker(settings, fake_sw) -> Broker:
    b = Broker(
        settings,
        client_factory=lambda: SplitwiseClient("http://127.0.0.1:8799/api/v3.0", FAKE_KEY,
                                               transport=httpx.MockTransport(fake_sw.handler)),
        now=lambda: NOW,
    )
    b.sync_friends()
    return b


def totp_now() -> str:
    return pyotp.TOTP(TOTP_SECRET).at(NOW)


def find_txn(ledger: Ledger, payee_prefix: str, day: date):
    return next(t for t in ledger.transactions if t.payee.startswith(payee_prefix) and t.date == day)


def pytest_collection_modifyitems(config, items):
    """Tests marked `macos` need Apple frameworks: skip them on other systems (CI runs Linux)."""
    if sys.platform == "darwin":
        return
    skip = pytest.mark.skip(reason="needs macOS frameworks")
    for item in items:
        if "macos" in item.keywords:
            item.add_marker(skip)
