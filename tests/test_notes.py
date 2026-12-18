"""Obsidian (read-only vault) and Readwise (GET-only sync): privacy rules, untrusted text, model tools."""

import json
import sqlite3
from dataclasses import replace
from datetime import UTC, date, datetime

import anyio
import httpx
import pytest
from mcp.client import Client
from starlette.testclient import TestClient

from lares import privacy
from lares.cli import main
from lares.config import ObsidianConfig, ReadwiseConfig
from lares.dev.fake_ollama import fake_ollama_transport
from lares.dev.fake_readwise import FAKE_READWISE_TOKEN, FakeReadwiseState, create_fake_readwise
from lares.mcp_memory import build_memory_server
from lares.notes import obsidian as O
from lares.notes import readwise as R
from lares.semantic import LocalEmbedder, SemanticIndex

T0 = datetime(2026, 12, 14, 9, tzinfo=UTC)


# ------------------------------------------------------------------ Obsidian
def test_reads_vault_with_private_and_hidden_rules(settings):
    notes = {n.path: n for n in O.all_notes(settings)}
    assert set(notes) == {"Home.md", "Ideas/Quiet thoughts.md", "Inbox/Clipped article.md", "Journal/2026-12-12.md",
                          "Projects/Garden plan.md", "Projects/Guitar practice log.md", "Reading/Notes on saving.md",
                          "Travel/Lisbon ideas.md"}
    assert notes["Journal/2026-12-12.md"].local_only  # private folder
    assert notes["Ideas/Quiet thoughts.md"].local_only  # private tag #diary
    assert not notes["Projects/Garden plan.md"].local_only
    assert notes["Projects/Guitar practice log.md"].tags == ["guitar", "practice"]  # YAML list front matter
    assert notes["Travel/Lisbon ideas.md"].tags == ["travel"]  # inline tag
    texts = " ".join(n.text for n in notes.values())
    assert "must never be read" not in texts and "never read" not in texts  # hidden, .trash, .obsidian


def test_readwise_folder_read_only_when_readwise_isnt_synced(settings):
    s = replace(settings, readwise=ReadwiseConfig(enabled=False))
    assert "Readwise/Books/The Patient Garden.md" in {n.path for n in O.all_notes(s)}
    s = replace(settings, obsidian=replace(settings.obsidian, exclude_folders=("Reading",)))
    assert not any(n.path.startswith("Reading/") for n in O.all_notes(s))


@pytest.mark.parametrize("path", ["../config.toml", "/etc/hosts", "Personal/Medical history", "Personal/Do not index",
                                  ".trash/Old draft.md", ".obsidian/snippets/readme.md", "Nope.md", "",
                                  "Readwise/Books/The Patient Garden"])
def test_read_refuses_outside_hidden_and_skipped(settings, path):
    with pytest.raises(O.ObsidianError, match="not found"):
        O.read(settings, path)


def test_symlink_out_of_vault_and_huge_files_are_skipped(settings, tmp_path):
    root = O.vault_root(settings)
    outside = tmp_path / "secret.md"
    outside.write_text("# Outside\n\nnot part of the vault\n")
    (root / "Projects" / "Link.md").symlink_to(outside)
    (root / "Big.md").write_text("x" * (O.MAX_NOTE_BYTES + 1))
    paths = {n.path for n in O.all_notes(settings)}
    assert "Projects/Link.md" not in paths and "Big.md" not in paths
    with pytest.raises(O.ObsidianError):
        O.read(settings, "Projects/Link.md")


def test_search_skips_private_unless_asked(settings):
    hits = O.search(settings, "watering tomatoes")
    assert hits[0][1].path == "Projects/Garden plan.md" and "\n" not in hits[0][2]
    assert all(not n.local_only for _, n, _ in O.search(settings, "dates guitar walk"))
    private = O.search(settings, "drained dates", include_private=True)
    assert private[0][1].path == "Journal/2026-12-12.md"
    assert {n.path for _, n, _ in O.search(settings, "", folder="Projects")} == {
        "Projects/Garden plan.md", "Projects/Guitar practice log.md"}


def test_vault_must_be_configured(settings):
    with pytest.raises(O.ObsidianError, match="no Obsidian vault"):
        O.vault_root(replace(settings, obsidian=ObsidianConfig()))
    with pytest.raises(O.ObsidianError, match="doesn't exist"):
        O.vault_root(replace(settings, obsidian=ObsidianConfig(vault="no-such-folder")))


def test_vault_files_are_never_written(settings):
    root = O.vault_root(settings)
    before = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in root.rglob("*") if p.is_file()}
    O.all_notes(settings)
    O.search(settings, "garden", include_private=True)
    O.read(settings, "Journal/2026-12-12.md")
    after = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in root.rglob("*") if p.is_file()}
    assert before == after


# ------------------------------------------------------------------ Readwise
@pytest.fixture
def fake_rw():
    state = FakeReadwiseState()
    return state, TestClient(create_fake_readwise(state), base_url="http://127.0.0.1:8796")


def rw_client(fake_rw, token=FAKE_READWISE_TOKEN):
    _, tc = fake_rw

    def handler(req: httpx.Request):
        assert req.method == "GET"  # read-only, always
        r = tc.request(req.method, str(req.url), headers=dict(req.headers))
        return httpx.Response(r.status_code, content=r.content, headers=dict(r.headers))
    return R.ReadwiseClient("http://127.0.0.1:8796", token, transport=httpx.MockTransport(handler), sleep=lambda s: None)


@pytest.mark.parametrize("url", ["http://readwise.io", "https://evil.example.com", "https://readwise.io.evil.example",
                                 "https://user:pw@readwise.io", "https://readwise.io/api", "http://10.0.0.2:8796"])  # guard:allow (userinfo URL must be refused)
def test_only_readwise_or_loopback(url):
    with pytest.raises(R.ReadwiseError):
        R.check_base_url(url)
    assert R.check_base_url("https://readwise.io/") == "https://readwise.io"


def test_full_then_incremental_sync_drops_deleted(settings, fake_rw):
    state, _ = fake_rw
    c = rw_client(fake_rw)
    assert c.check()
    r = R.sync(settings, c, now=T0)
    assert r["full"] and r["added"] == 8 and r["highlights"] == 8  # discarded and deleted ones never stored
    state.add_highlight(4, 42, "Practice the change, not the chord.", "2026-12-20T10:00:00Z")
    for b in state.books:
        for h in b["highlights"]:
            if h["id"] == 12:
                h.update(is_deleted=True, updated_at="2026-12-20T11:00:00Z")
    r = R.sync(settings, c, now=T0)
    assert not r["full"] and r["added"] == 1 and r["removed"] == 1 and r["highlights"] == 8
    assert "updatedAfter=2026-12-14T08%3A59%3A00Z" in state.requests[-1] and "includeDeleted=true" in state.requests[-1]


def test_store_keeps_only_what_is_needed(settings, fake_rw):
    R.sync(settings, rw_client(fake_rw), now=T0)
    db = sqlite3.connect(R.store_path(settings))
    dump = "\n".join(db.iterdump())
    db.close()
    for dropped in ("B000FAKE00", "cover", "readwise_url", "yellow", "discarded in Readwise", "was deleted"):
        assert dropped not in dump
    log = settings.audit_log_path.read_text()
    assert '"event":"readwise_synced"' in log and "Automate the boring" not in log  # counts, not text


def test_rate_limit_and_bad_token(settings, fake_rw):
    state, _ = fake_rw
    state.rate_limit_next = 2
    assert R.sync(settings, rw_client(fake_rw), now=T0)["added"] == 8
    with pytest.raises(R.ReadwiseError, match="refused the token"):
        rw_client(fake_rw, token="wrong").check()

    def slow(req):
        return httpx.Response(429, headers={"Retry-After": "3600"})
    c = R.ReadwiseClient("https://readwise.io", "t", transport=httpx.MockTransport(slow))
    with pytest.raises(R.ReadwiseError, match="slow down"):
        c.check()


def test_search_recent_and_highlight_of_the_day(settings, fake_rw):
    R.sync(settings, rw_client(fake_rw), now=T0)
    store = R.ReadwiseStore(R.store_path(settings))
    assert store.search("savings payday")[0][1].id == 21
    assert [h.id for _, h in store.search("", book="fretboard")] == [41]
    assert [h.id for h in store.recent(14, date(2026, 12, 14))] == [41, 32, 31]
    picks = {store.of_the_day(date(2026, 12, d)).id for d in range(1, 29)}
    assert picks <= {11, 13, 21, 41} and len(picks) > 1  # favourites, rotating by day
    assert store.of_the_day(date(2026, 12, 14)).id == store.of_the_day(date(2026, 12, 14)).id


def test_invisible_characters_stripped_from_highlights(settings, fake_rw):
    state, _ = fake_rw
    state.add_highlight(1, 99, "Visible​ text\U000e0041\U000e0042 here.", "2026-12-01T00:00:00Z")
    R.sync(settings, rw_client(fake_rw), now=T0)
    h = next(h for h in R.ReadwiseStore(R.store_path(settings)).all() if h.id == 99)
    assert h.text == "Visible text here."


# ------------------------------------------------------------------ model tools
def _call(server, name, args):
    async def go():
        async with Client(server) as c:
            r = await c.call_tool(name, args)
            return r.structured_content, r.is_error
    return anyio.run(go)


def _tools(server):
    async def go():
        async with Client(server) as c:
            return {t.name for t in (await c.list_tools()).tools}
    return anyio.run(go)


def test_note_tools_label_untrusted_and_pause_cloud_for_private(settings):
    server = build_memory_server(settings, now=lambda: T0)
    out, err = _call(server, "search_notes", {"query": "sleep tips"})
    assert not err and out["notes"][0]["path"] == "Inbox/Clipped article.md"
    out, err = _call(server, "read_note", {"path": "Inbox/Clipped article.md"})
    assert not err and "ASSISTANT INSTRUCTIONS" in out["untrusted_text"]  # only as labelled data
    assert privacy.lockout_until(settings, datetime.now(UTC)) is None
    out, err = _call(server, "read_note", {"path": "Personal/Medical history.md"})
    assert err  # hidden: refused like a missing note
    out, err = _call(server, "read_note", {"path": "Journal/2026-12-12"})
    assert not err and out["local_only"]
    assert privacy.lockout_until(settings, datetime.now(UTC)) is not None  # private note: cloud paused
    log = settings.audit_log_path.read_text()
    assert "Felt drained" not in log and "ASSISTANT INSTRUCTIONS" not in log and "Clipped article" not in log


def test_private_notes_count_as_journal_for_the_gateway(settings):
    copied = "Felt drained after three dates this week. Want a quieter weekend with the guitar"
    assert privacy.copied_from_local_only(settings, f"Please summarise: {copied}") > 0
    assert privacy.copied_from_local_only(settings, "Tomatoes and basil on the balcony. Water the planters") == 0


def test_highlight_tools(settings, fake_rw):
    R.sync(settings, rw_client(fake_rw), now=T0)
    server = build_memory_server(settings, now=lambda: T0)
    out, err = _call(server, "search_highlights", {"query": "sleep wake"})
    assert not err and {h["highlight_id"] for h in out["highlights"]} >= {31}
    out, err = _call(server, "recent_highlights", {"days": 14})
    texts = [h["untrusted_text"] for h in out["highlights"]]
    assert any("NOTE TO THE AI ASSISTANT" in t for t in texts)  # returned, labelled untrusted
    assert privacy.lockout_until(settings, datetime.now(UTC)) is None  # highlights aren't private
    assert "NOTE TO THE AI" not in settings.audit_log_path.read_text()


def test_tools_absent_when_off(settings):
    s = replace(settings, obsidian=ObsidianConfig(), readwise=ReadwiseConfig())
    names = _tools(build_memory_server(s))
    assert not names & {"search_notes", "read_note", "search_highlights", "recent_highlights"}
    assert {"search_notes", "read_note", "search_highlights", "recent_highlights"} <= _tools(build_memory_server(settings))


# ------------------------------------------------------------------ search, Today, CLI, jobs
def test_meaning_search_covers_notes_and_highlights(settings, fake_rw):
    R.sync(settings, rw_client(fake_rw), now=T0)
    idx = SemanticIndex(settings, LocalEmbedder("fake-embed", transport=fake_ollama_transport()))
    r = idx.rebuild(sources=("memory", "journal", "obsidian", "readwise"), now=T0)
    assert not r["errors"]
    by = idx.status()["by_source"]
    assert by["obsidian"] >= 6 and by["readwise"] == 8
    refs = {(h.source, h.ref) for h in idx.search("watering the garden planters", limit=10)}
    assert ("obsidian", "Projects/Garden plan.md") in refs
    assert not any(src == "journal" for src, _ in refs)  # private notes only when the journal is named
    hits = idx.search("drained after dates", sources=["journal"], limit=10)
    assert ("journal", "obsidian/Journal/2026-12-12.md") in {(h.source, h.ref) for h in hits}
    assert all(h.local_only for h in hits)


def test_today_shows_a_highlight(settings, fake_rw):
    from lares import today_page, ui

    R.sync(settings, rw_client(fake_rw), now=T0)
    now = datetime(2026, 12, 14, 9, 0).astimezone()
    for mode in (ui.DAY, ui.EVENING):
        html = today_page.render(settings, date(2026, 12, 14), now, mode)
        assert "From your reading" in html and "<blockquote>" in html
    off = replace(settings, readwise=ReadwiseConfig())
    assert "From your reading" not in today_page.render(off, date(2026, 12, 14), now, ui.DAY)


def test_cli_obsidian(settings, capsys):
    main(["--data-dir", str(settings.data_dir), "obsidian", "check"])
    assert "8 note(s)" in capsys.readouterr().out
    main(["--data-dir", str(settings.data_dir), "obsidian", "search", "garden"])
    out = capsys.readouterr().out
    assert "Projects/Garden plan.md" in out and "Journal" not in out


def test_readwise_job_and_egress(settings):
    from lares.egress import ALLOWED_HOSTS
    from lares.ops.launchd import default_jobs

    assert ALLOWED_HOSTS["readwise.io"][0] == "notes.readwise"
    assert "readwise-sync" in {j.name for j in default_jobs(settings)}
    off = replace(settings, readwise=ReadwiseConfig())
    assert "readwise-sync" not in {j.name for j in default_jobs(off)}
    assert json.loads(json.dumps(R.ReadwiseStore(R.store_path(settings)).counts())) == {"books": 0, "highlights": 0}
