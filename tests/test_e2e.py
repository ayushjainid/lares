"""End-to-end: start the real servers as separate processes on loopback ports, talk to them over
HTTP the way Open WebUI and the iPhone do, then stop them. Uses a private copy of the fixtures."""

import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import anyio
import httpx
import pyotp
import pytest

from .conftest import TOTP_SECRET

pytestmark = pytest.mark.e2e
BIN = Path(sys.executable).parent / "lares"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(port: int, proc: subprocess.Popen, timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"process exited early: {proc.args}\n{proc.stdout.read().decode()[-2000:]}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.2)
    raise TimeoutError(f"port {port} never opened for {proc.args}")


@pytest.fixture(scope="module")
def stack(fixture_root, tmp_path_factory):
    data = tmp_path_factory.mktemp("e2e") / "data"
    shutil.copytree(fixture_root / "data", data)
    ports = {name: free_port() for name in ("finance", "health", "documents", "lifestyle", "approval")}
    cfg = data / "config.toml"
    cfg.write_text(cfg.read_text().replace("port = 8710", f"port = {ports['approval']}"))
    env = {**os.environ, "LARES_DATA_DIR": str(data), "LARES_SECRET_BACKEND": "env", "LARES_TODAY": "2026-12-13",
           "LARES_SECRET_APPROVAL_TOTP_SECRET": TOTP_SECRET, "LARES_SECRET_SPLITWISE_API_KEY": "dev-fake-key",
           "LARES_SECRET_VAULT_AGE_IDENTITY": (data / "documents" / "dev-identity.txt").read_text().strip()}
    procs = []
    try:
        for name in ("finance", "health", "documents", "lifestyle"):
            procs.append((name, subprocess.Popen([str(BIN), "mcp", name, "--http", f"127.0.0.1:{ports[name]}"],
                                                 env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)))
        procs.append(("approval", subprocess.Popen([str(BIN), "broker", "serve"], env=env,
                                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT)))
        for name, p in procs:
            wait_for(ports[name], p)
        yield ports
    finally:
        for _, p in procs:
            p.terminate()
        for _, p in procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(timeout=10)
            if p.stdout:
                p.stdout.close()


CALLS = {
    "finance": ("get_budget_status", {}),
    "health": ("get_lab_flags", {}),
    "documents": ("expiring_documents", {}),
    "lifestyle": ("get_wellbeing_status", {}),
}


@pytest.mark.parametrize("server", sorted(CALLS))
def test_mcp_over_http(stack, server):
    from mcp.client import Client

    tool, args = CALLS[server]

    async def go():
        async with Client(f"http://127.0.0.1:{stack[server]}/mcp") as c:
            names = {t.name for t in (await c.list_tools()).tools}
            r = await c.call_tool(tool, args)
            return names, r

    names, r = anyio.run(go)
    assert tool in names and not r.is_error and r.structured_content


def test_approval_pages_over_http(stack):
    base = f"http://127.0.0.1:{stack['approval']}"
    assert httpx.get(f"{base}/healthz").text == "ok"
    locked = httpx.get(base + "/reports", headers={"Accept": "text/html"})
    assert locked.status_code == 303 and locked.headers["location"] == "/signin?next=/reports"
    assert httpx.get(base + "/finance/transactions.csv").status_code == 401
    c = httpx.Client(base_url=base)
    nonce = re.search(r"name=nonce value='([^']+)'", c.get("/signin").text).group(1)
    r = c.post("/signin/code", data={"nonce": nonce, "code": pyotp.TOTP(TOTP_SECRET).now(), "next": "/"})
    assert r.status_code == 303 and "lares_session" in c.cookies
    for path in ("/", "/reports", "/checkin"):
        r = c.get(path)
        assert r.status_code == 200, path
        assert "Content-Security-Policy" in r.headers and "<script" not in r.text.replace('<script src="/static/passkey.js"></script>', "").replace('<script src="/static/shell.js" defer></script>', "").replace("<script src=/static/session.js defer></script>", "").replace("<script src=/static/charts.js defer></script>", "")  # noqa: E501
    assert httpx.get(base + "/", headers={"Host": "evil.example"}).status_code == 400
