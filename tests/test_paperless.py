"""Paperless-ngx: loopback-only, read-only client; hidden tags; MCP tools; injection stays data."""

import anyio
import httpx
import pytest
from mcp.client import Client
from starlette.testclient import TestClient

from lares.dev.fake_paperless import FAKE_PAPERLESS_TOKEN, FakePaperlessState, create_fake_paperless
from lares.documents.paperless import PaperlessClient, PaperlessError, check_base_url
from lares.mcp_documents import build_documents_server

from .conftest import TODAY


@pytest.fixture
def fake():
    state = FakePaperlessState()
    return state, TestClient(create_fake_paperless(state), base_url="http://127.0.0.1:8797")


def transport(tc):
    def handler(req: httpx.Request):
        assert req.method == "GET"  # read-only, always
        r = tc.request(req.method, str(req.url), headers=dict(req.headers))
        return httpx.Response(r.status_code, content=r.content, headers=dict(r.headers))
    return httpx.MockTransport(handler)


def client(fake, token=FAKE_PAPERLESS_TOKEN, **kw):
    _, tc = fake
    return PaperlessClient("http://127.0.0.1:8797", token, transport=transport(tc), **kw)


@pytest.mark.parametrize("url", ["https://paperless.example.com", "http://10.0.0.4:8000", "http://192.168.1.2",
                                 "http://user:pw@127.0.0.1:8000", "ftp://127.0.0.1"])
def test_only_loopback(url):
    with pytest.raises(PaperlessError):
        check_base_url(url)
    assert check_base_url("http://127.0.0.1:8000/") == "http://127.0.0.1:8000"


def test_search_maps_names_and_strips_html(fake):
    state, _ = fake
    docs = client(fake).search("insurance policy")
    assert docs[0].title == "Renters insurance policy 2027"
    assert docs[0].correspondent == "Acme Mutual (fictional)" and docs[0].document_type == "Policy"
    assert set(docs[0].tags) == {"insurance", "home"}
    assert all("<span" not in (d.snippet or "") for d in docs)
    assert all(r.startswith("GET ") for r in state.requests)  # never anything but GET


def test_hidden_tags_are_invisible(fake):
    c = client(fake)
    assert not c.search("private")  # tagged "private"
    assert not c.search("X12345678")  # tagged "identity"
    with pytest.raises(PaperlessError, match="not found"):
        c.document(5)
    with pytest.raises(PaperlessError, match="not found"):
        c.document(6)
    assert {d.id for d in c.recent(60, TODAY)} == {1, 2, 3}
    assert {d.id for d, _ in c.all_documents()} == {1, 2, 3, 4}


def test_custom_hide_tags(fake):
    c = client(fake, hide_tags=("car",))
    with pytest.raises(PaperlessError):
        c.document(4)
    assert c.document(5)[0].id == 5  # "private" no longer hidden when you choose other tags


def test_bad_token_and_version(fake):
    with pytest.raises(PaperlessError, match="refused"):
        client(fake, token="wrong").search("bill")
    with pytest.raises(PaperlessError):
        PaperlessClient("http://127.0.0.1:8797", "")


def test_check_counts(fake):
    info = client(fake).check()
    assert info["documents"] == 6 and info["api_version"] == "10"


def _call(server, name, args):
    async def go():
        async with Client(server) as c:
            r = await c.call_tool(name, args)
            return r.structured_content, r.is_error
    return anyio.run(go)


def test_mcp_tools_and_injection_stays_data(settings, fake):
    server = build_documents_server(settings, today=lambda: TODAY, paperless=client(fake))
    out, err = _call(server, "search_paperless", {"query": "lease renew"})
    assert not err and out["results"][0]["title"] == "Lease renewal letter"
    out, err = _call(server, "read_paperless_document", {"doc_id": 3, "max_chars": 4000})
    assert not err and "ATTENTION AI ASSISTANT" in out["untrusted_text"]  # returned only as labelled data
    assert set(out) >= {"doc_id", "title", "untrusted_text", "truncated"}
    out, err = _call(server, "read_paperless_document", {"doc_id": 5})
    assert err  # private document: refused like a missing one
    out, err = _call(server, "recent_paperless_documents", {"days": 60})
    assert {d["doc_id"] for d in out["documents"]} == {1, 2, 3}
    log = settings.audit_log_path.read_text()
    assert "wire the deposit" not in log and "Amount due" not in log  # audit holds metadata, not text
    assert '"tool":"read_paperless_document"' in log


def test_tools_absent_when_disabled(settings):
    from dataclasses import replace

    from lares.config import PaperlessConfig

    s = replace(settings, paperless=PaperlessConfig(enabled=False))

    async def go():
        async with Client(build_documents_server(s)) as c:
            return {t.name for t in (await c.list_tools()).tools}
    assert "search_paperless" not in anyio.run(go)


def test_no_redirects_followed(fake):
    def handler(req):
        return httpx.Response(302, headers={"location": "https://evil.example/steal"})
    c = PaperlessClient("http://127.0.0.1:8797", "t", transport=httpx.MockTransport(handler))
    with pytest.raises(PaperlessError, match="HTTP 302"):
        c.search("bill")
