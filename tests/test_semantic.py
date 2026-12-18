"""Meaning-based search: local-only embeddings, identifiers masked, identity docs as cards, journal
results private and starting the cloud pause, incremental rebuilds."""

from datetime import UTC, datetime

import anyio
import httpx
import pytest
from mcp.client import Client
from starlette.testclient import TestClient

from lares import memory as M
from lares import privacy
from lares.dev.fake_ollama import fake_ollama_transport
from lares.dev.fake_paperless import FAKE_PAPERLESS_TOKEN, create_fake_paperless
from lares.documents.paperless import PaperlessClient
from lares.mcp_memory import build_memory_server
from lares.semantic import LocalEmbedder, SemanticError, SemanticIndex, chunks, mask_identifiers

T0 = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)


def paperless():
    tc = TestClient(create_fake_paperless(), base_url="http://127.0.0.1:8797")

    def handler(req):
        r = tc.request(req.method, str(req.url), headers=dict(req.headers))
        return httpx.Response(r.status_code, content=r.content, headers=dict(r.headers))
    return PaperlessClient("http://127.0.0.1:8797", FAKE_PAPERLESS_TOKEN, transport=httpx.MockTransport(handler))


@pytest.fixture
def calls():
    return []


@pytest.fixture
def index(settings, calls):
    M.remember(settings, "Prefers aisle seats on long flights", ["travel"], T0, "preference")
    idx = SemanticIndex(settings, LocalEmbedder("fake-embed", transport=fake_ollama_transport(calls=calls)))
    idx.rebuild(paperless_client=paperless(), now=T0)
    return idx


def stored_text(idx) -> str:
    with idx.conn() as c:
        return "\n".join(r[0] for r in c.execute("select text from chunks"))


def test_mask_identifiers():
    t = mask_identifiers("card 4111 1111 1111 1111, mail a@b.example, ssn 123-45-6789, passport X12345678")  # guard:allow
    assert t == "card [NUMBER], mail [EMAIL], ssn [ID], passport [ID]"


def test_chunks_split_long_text():
    text = "\n\n".join(f"Paragraph {i}. " + "word " * 120 for i in range(12))
    parts = chunks(text)
    assert 5 < len(parts) <= 40 and all(len(p) <= 1000 for p in parts)
    assert chunks("") == [] and chunks("short") == ["short"]


def test_embedder_is_local_only():
    with pytest.raises(SemanticError):
        LocalEmbedder("embeddinggemma:cloud")
    with pytest.raises(SemanticError):
        LocalEmbedder("nomic-embed-text", transport=fake_ollama_transport(remote=True))
    with pytest.raises(SemanticError):
        LocalEmbedder("nomic-embed-text", base_url="http://192.168.1.20:11434")
    with pytest.raises(SemanticError):
        LocalEmbedder("nomic-embed-text", base_url="https://127.0.0.1:11434")


def test_meaning_search_finds_the_right_items(index):
    assert index.search("which seat do I like on a plane")[0].source == "memory"
    top = index.search("when does my apartment lease end")[0]
    assert (top.source, top.title) == ("paperless", "Lease renewal letter")
    assert index.search("power bill")[0].title == "Electricity bill November 2026"


def test_private_and_identity_content_never_indexed(index):
    text = stored_text(index)
    assert "X12345678" not in text  # identity docs: card only, and numbers are masked anyway
    assert "must never reach the model" not in text  # Paperless doc tagged private
    assert "Passport (passport), expires" in text
    hits = index.search("passport")
    assert hits[0].title == "Passport" and "X1234" not in hits[0].text


def test_journal_only_when_asked_and_marked_private(index):
    assert all(h.source != "journal" for h in index.search("feeling drained and tired"))
    hits = index.search("feeling drained and tired", sources=["journal"])
    assert hits and all(h.local_only and h.source == "journal" for h in hits)


def test_rebuild_is_incremental_and_removes_stale(settings, index, calls):
    before = sum(len(b["input"]) for p, b in calls if p == "/api/embed")
    r = index.rebuild(paperless_client=paperless(), now=T0)
    assert r["embedded"] == 0 and not r["errors"]
    m = M.remember(settings, "Allergic to shellfish", ["food"], T0)
    r = index.rebuild(paperless_client=paperless(), now=T0)
    assert r["embedded"] == 1
    M.forget(settings, m.id)
    r = index.rebuild(paperless_client=paperless(), now=T0)
    assert r["removed"] == 1 and all(h.ref != m.id for h in index.search("shellfish"))
    assert sum(len(b["input"]) for p, b in calls if p == "/api/embed") == before + 2  # the new memory, then one query


def test_query_identifiers_masked_before_embedding(index, calls):
    index.search("bill for account 4111111111111111")  # guard:allow (test card)
    sent = [b["input"] for p, b in calls if p == "/api/embed"][-1]
    assert sent == ["bill for account [NUMBER]"]


def test_failed_source_keeps_its_old_chunks(settings, index):
    def broken(req):
        return httpx.Response(500)
    bad = PaperlessClient("http://127.0.0.1:8797", "x", transport=httpx.MockTransport(broken))
    r = index.rebuild(paperless_client=bad, now=T0)
    assert "paperless" in r["errors"] and r["removed"] == 0
    assert index.status()["by_source"]["paperless"] == 4


def test_mcp_search_starts_cloud_pause_for_journal_hits(settings, index):
    server = build_memory_server(settings, now=lambda: T0, index=index)

    async def go(args):
        async with Client(server) as c:
            r = await c.call_tool("search_by_meaning", args)
            return r.structured_content
    out = anyio.run(go, {"query": "lease renewal"})
    assert out["results"][0]["title"] == "Lease renewal letter"
    assert privacy.lockout_until(settings, datetime.now(UTC)) is None  # nothing private returned
    out = anyio.run(go, {"query": "feeling drained", "sources": ["journal"]})
    assert out["results"] and all(r["local_only"] for r in out["results"])
    assert privacy.lockout_until(settings, datetime.now(UTC)) is not None  # cloud requests now paused
    log = settings.audit_log_path.read_text()
    assert "drained" not in log and "lease renewal" not in log  # audit: sizes, not text


def test_search_off_without_model(settings):
    with pytest.raises(SemanticError, match="off"):
        SemanticIndex(settings).rebuild()


def test_cli_index(settings, monkeypatch, capsys):
    import lares.semantic as S
    from lares import cli

    monkeypatch.setenv("LARES_DATA_DIR", str(settings.data_dir))
    real = S.LocalEmbedder.__init__

    def init(self, model, base_url="http://127.0.0.1:11434", transport=None):
        real(self, model, base_url, fake_ollama_transport())
    monkeypatch.setattr(S.LocalEmbedder, "__init__", init)
    cfg = settings.data_dir / "config.toml"
    cfg.write_text(cfg.read_text().replace("enabled = true", "enabled = false") + '\n[semantic]\nmodel = "fake-embed"\n')
    with pytest.raises(SystemExit) as e:
        cli.main(["index", "rebuild"])
    assert e.value.code == 0
    cli.main(["index", "search", "hospital", "discharge"])
    out = capsys.readouterr().out
    assert "documents/" in out and "Hospital discharge summary" in out
