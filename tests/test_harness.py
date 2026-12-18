"""Cross-cutting guarantees: no test touches the network, every outside host is inventoried, and
every tool exposed to the model obeys the safety contract (snapshot-checked)."""

import json
import re
import socket
from pathlib import Path

import anyio
import pytest

from lares.egress import ALLOWED_HOSTS, NOT_CONTACTED

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = ROOT / "tests" / "snapshots" / "mcp_tools.json"


def test_network_is_blocked_in_tests():
    with pytest.raises(RuntimeError, match="network"):
        socket.create_connection(("93.184.216.34", 443), timeout=1)
    with pytest.raises(RuntimeError, match="network"):
        socket.getaddrinfo("example.com", 443)


def test_every_outside_host_is_inventoried():
    hosts = set()
    for f in (ROOT / "src" / "lares").rglob("*.py"):
        for m in re.finditer(r"https?://([a-z0-9.-]+\.[a-z]{2,})", f.read_text(encoding="utf-8")):
            hosts.add(m.group(1).lower())
    unknown = sorted(h for h in hosts if h not in ALLOWED_HOSTS and h not in NOT_CONTACTED)
    assert unknown == [], f"add these to lares/egress.py with what is sent, or remove them: {unknown}"


# ---------------------------------------------------------------- tool contract

FORBIDDEN_VERBS = re.compile(r"(^|_)(approve|confirm|send|pay|transfer|delete|release|download|execute|run_shell)(_|$)")
# Tools allowed to change local state (each documented in its server). Everything else must be read-only.
LOCAL_WRITERS = {
    "lares-splitwise": {"propose_split"},
    "lares-documents": {"request_document"},
    "lares-lifestyle": {"log_interaction", "add_journal_entry"},
    "lares-memory": {"remember", "forget"},
    "lares-gateway": {"propose_cloud_request"},
}


def all_servers(settings, broker):
    from lares.mcp_documents import build_documents_server
    from lares.mcp_finance import build_finance_server
    from lares.mcp_health import build_health_server
    from lares.mcp_lifestyle import build_lifestyle_server
    from lares.mcp_splitwise import build_splitwise_server

    servers = [build_finance_server(settings), build_splitwise_server(broker), build_health_server(settings),
               build_documents_server(settings), build_lifestyle_server(settings)]
    try:
        from lares.mcp_memory import build_memory_server

        servers.append(build_memory_server(settings))
    except ImportError:
        pass
    try:
        from lares.mcp_gateway import build_gateway_server

        servers.append(build_gateway_server(settings))
    except ImportError:
        pass
    return servers


def describe(settings, broker) -> dict:
    from mcp.client import Client

    async def go():
        out = {}
        for s in all_servers(settings, broker):
            async with Client(s) as c:
                tools = (await c.list_tools()).tools
            out[s.name] = {t.name: {"read_only": bool(t.annotations and t.annotations.read_only_hint),
                                    "open_world": bool(t.annotations and t.annotations.open_world_hint),
                                    "params": sorted((t.input_schema or {}).get("properties", {}))}
                           for t in sorted(tools, key=lambda t: t.name)}
        return out

    return anyio.run(go)


def test_tool_contract(settings, broker):
    servers = describe(settings, broker)
    for server, tools in servers.items():
        for name, meta in tools.items():
            assert not FORBIDDEN_VERBS.search(name), f"{server}.{name}: the model must not get an action verb tool"
            if not meta["read_only"]:
                assert name in LOCAL_WRITERS.get(server, set()), f"{server}.{name} writes but isn't allowlisted"


def test_tool_snapshot(settings, broker):
    """Any change to the model-facing surface (new tool, new parameter, read-only flag) must be
    deliberate: regenerate with LARES_UPDATE_SNAPSHOT=1 and review the diff."""
    import os

    current = describe(settings, broker)
    if os.environ.get("LARES_UPDATE_SNAPSHOT") or not SNAPSHOT.exists():
        SNAPSHOT.parent.mkdir(exist_ok=True)
        SNAPSHOT.write_text(json.dumps(current, indent=1, sort_keys=True) + "\n")
    assert current == json.loads(SNAPSHOT.read_text()), "MCP tool surface changed; see test docstring"
