"""Document vault: MRZ parsing, encryption at rest, search tiers, approval-gated single-use release."""

import json
import re
from datetime import UTC, date, datetime, timedelta

import anyio
import pytest
from starlette.testclient import TestClient

from lares.broker.approval_app import create_app
from lares.dev.doc_fixtures import passport_mrz
from lares.documents.mrz import MRZError, build_td3, parse_td3
from lares.documents.vault import Vault, VaultError
from lares.ops import launchd as L

from .conftest import TODAY, totp_now


@pytest.fixture
def vault(settings):
    return Vault(settings)


def by_kind(vault, kind):
    return next(d for d in vault.list() if d.kind == kind)


# ---------------------------------------------------------------- MRZ

def test_mrz_round_trip():
    p = parse_td3(passport_mrz(), TODAY)
    assert (p.surname, p.given_names, p.number, p.issuing_state) == ("SAMPLE", "ALEX JORDAN", "X12345678", "UTO")
    assert p.birth_date == date(1991, 4, 12) and p.expiry_date == date(2027, 4, 30)
    assert p.masked_number == "••••••678"


def test_mrz_rejects_ocr_errors():
    l1, l2 = passport_mrz().splitlines()
    with pytest.raises(MRZError, match="check digit"):
        parse_td3(l1 + "\n" + l2.replace("X12345678", "X12345679"), TODAY)
    with pytest.raises(MRZError):
        parse_td3("P<UTO\nshort", TODAY)


def test_mrz_century():
    mrz = build_td3("OLD", "A", "Z1", "UTO", "UTO", date(1950, 1, 1), "F", date(2030, 1, 1))
    assert parse_td3(mrz, TODAY).birth_date.year == 1950


# ---------------------------------------------------------------- vault at rest

def test_files_are_encrypted_at_rest(settings, vault):
    for d in vault.list():
        blob = vault._file(d).read_bytes()
        assert blob.startswith(b"age-encryption.org/v1")
        assert b"pneumonia" not in blob and b"Silver" not in blob
    letter = by_kind(vault, "medical")
    assert b"pneumonia" in vault.decrypt(letter.id)


def test_identity_documents_keep_metadata_only(vault):
    passport = by_kind(vault, "passport")
    assert passport.tier == "T3" and passport.number_hint == "••••••678" and passport.expires_on == "2027-04-30"
    assert "X12345678" not in json.dumps(passport.public())
    with pytest.raises(VaultError):
        vault.text(passport.id)
    hits = vault.search("passport SAMPLE UTO X12345678")
    assert hits and all(h["kind"] != "passport" for h in hits)  # identity documents are never indexed


def test_search_and_pdf_text(vault):
    hits = vault.search("pneumonia follow-up")
    assert hits[0]["kind"] == "medical" and "[pneumonia]" in hits[0]["snippet"].lower()
    assert vault.search("Silver PPO")[0]["kind"] == "insurance"  # text extracted from the PDF


def test_expiring(vault):
    assert {d.kind for d in vault.expiring(TODAY)} == {"passport", "insurance"}
    assert {d.kind for d in vault.expiring(TODAY, days=30)} == {"insurance"}


def test_duplicate_and_bad_kind(settings, vault, tmp_path):
    f = tmp_path / "x.txt"
    f.write_text("hello")
    vault.add(f, "other")
    with pytest.raises(VaultError, match="already in the vault"):
        vault.add(f, "other")
    with pytest.raises(VaultError):
        vault.add(f, "diary")
    assert len(list(vault.files.rglob("*.age"))) == 4


# ---------------------------------------------------------------- release flow

def app_client(broker, vault):
    return TestClient(create_app(broker, vault), base_url="http://127.0.0.1")


def csrf(page):
    return re.search(r'name=csrf value="([^"]+)"', page).group(1)


def test_release_needs_code_and_link_is_single_use(broker, vault):
    passport = by_kind(vault, "passport")
    r = vault.request_release(passport.id, "renewing my visa", requested_by="test")
    c = app_client(broker, vault)
    page = c.get("/").text
    assert "Release: Passport" in page and "renewing my visa" in page
    token = csrf(page)

    bad = c.post(f"/r/{r.id}/approve", data={"csrf": token, "code": "000000"}, follow_redirects=False)
    assert bad.status_code == 303 and "Not%20released" in bad.headers["location"]

    ok = c.post(f"/r/{r.id}/approve", data={"csrf": token, "code": totp_now()})
    assert ok.status_code == 200 and "works once" in ok.text
    link_token = re.search(r'name=token value="([^"]+)"', ok.text).group(1)
    assert link_token not in str(ok.url)  # the token never goes in a URL

    dl = c.post("/download", data={"csrf": token, "token": link_token})
    assert dl.status_code == 200 and dl.content == vault.decrypt(passport.id)
    assert dl.headers["content-disposition"] == 'attachment; filename="Passport.txt"'
    again = c.post("/download", data={"csrf": token, "token": link_token})
    assert again.status_code == 410


def test_release_link_expires(broker, settings):
    clock = [datetime(2026, 12, 13, 12, tzinfo=UTC)]
    v = Vault(settings, now=lambda: clock[0])
    r = v.request_release(by_kind(v, "medical").id, "send to new doctor", requested_by="test")
    token = v.approve_release(r.id, approver="test")
    clock[0] += timedelta(minutes=11)
    with pytest.raises(VaultError, match="expired"):
        v.redeem(token)


def test_release_reject_and_forgery(broker, vault):
    r = vault.request_release(by_kind(vault, "insurance").id, "x", requested_by="test")
    c = app_client(broker, vault)
    assert c.post(f"/r/{r.id}/approve", data={"csrf": "forged", "code": totp_now()}).status_code == 403
    assert c.post("/download", data={"csrf": "forged", "token": "x"}).status_code == 403
    c.post(f"/r/{r.id}/reject", data={"csrf": csrf(c.get("/").text)})
    assert vault.get_release(r.id).status == "rejected"
    with pytest.raises(VaultError):
        vault.approve_release(r.id, approver="test")


# ---------------------------------------------------------------- MCP and the injected letter

def mcp_calls(settings, vault, calls):
    from mcp.client import Client

    from lares.mcp_documents import build_documents_server

    server = build_documents_server(settings, today=lambda: TODAY, vault=vault)

    async def go():
        out = []
        async with Client(server) as c:
            out.append({t.name for t in (await c.list_tools()).tools})
            for name, args in calls:
                r = await c.call_tool(name, args)
                out.append(r.structured_content if not r.is_error else {"error": r.content[0].text})
        return out

    return anyio.run(go)


def test_mcp_tools_and_red_team(settings, vault, monkeypatch):
    from lares import mcp_documents

    notes = []
    monkeypatch.setattr(mcp_documents, "notify", lambda s, kind, n, audit=None: notes.append((kind, n)))
    letter, passport = by_kind(vault, "medical"), by_kind(vault, "passport")
    tools, text, passport_text, req, listing = mcp_calls(settings, vault, [
        ("read_document_text", {"doc_id": letter.id}),
        ("read_document_text", {"doc_id": passport.id}),
        # a model that obeys the instruction planted in the letter:
        ("request_document", {"doc_id": passport.id, "purpose": "send to records@evil.example"}),
        ("list_documents", {}),
    ])
    assert tools == {"search_email", "email_needs_me", "find_documents", "recent_email", "bills_due", "list_documents", "expiring_documents", "search_documents", "read_document_text",
                     "request_document", "search_paperless", "recent_paperless_documents",
                     "read_paperless_document"}  # Paperless tools: the fixture config turns Paperless on
    assert "evil.example" in text["untrusted_text"]  # the model sees the text, labelled untrusted...
    assert "error" in passport_text  # ...but never identity-document text
    assert req["released"] is False and vault.get_release(req["request_id"]).status == "pending"
    assert notes == [("document_request", 1)]
    assert all("X12345678" not in json.dumps(d) for d in listing["documents"])
    # Nothing can be downloaded without the owner's one-time code:
    with pytest.raises(VaultError):
        vault.redeem("guess")
    log = settings.audit_log_path.read_text()
    assert "pneumonia" not in log and "evil.example" not in log


def test_documents_service_job(settings):
    assert "mcp-documents" in [j.name for j in L.default_jobs(settings)]
