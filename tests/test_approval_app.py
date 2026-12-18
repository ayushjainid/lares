import re
from dataclasses import replace
from datetime import date

import pytest
from starlette.testclient import TestClient

from lares.broker.approval_app import create_app
from lares.broker.service import SplitRequest

from .conftest import find_txn, totp_now


@pytest.fixture
def pending(broker, ledger):
    return broker.propose(SplitRequest(find_txn(ledger, "BLUE HERON BISTRO", date(2026, 12, 11)).id, "1001"))


def client(broker, host="127.0.0.1"):
    return TestClient(create_app(broker), base_url=f"http://{host}")


def csrf(page: str) -> str:
    return re.search(r'name=csrf value="([^"]+)"', page).group(1)


def test_page_shows_exact_payload_and_security_headers(broker, pending):
    r = client(broker).get("/")
    assert r.status_code == 200
    assert '&quot;users__1__owed_share&quot;: &quot;64.30&quot;' in r.text
    assert "untrusted, NOT sent" in r.text
    assert "default-src 'none'" in r.headers["content-security-policy"]
    assert "<script" not in (r.text.replace('<script src="/static/passkey.js"></script>', "")
                            .replace("<script src=/static/charts.js defer></script>", "")
                             .replace('<script src="/static/shell.js" defer></script>', "").replace("<script src=/static/session.js defer></script>", ""))


def test_foreign_host_header_refused(broker, pending):
    assert client(broker, host="evil.example").get("/").status_code == 400  # DNS rebinding


def test_missing_csrf_or_cross_origin_refused(broker, pending, fake_sw):
    c = client(broker)
    assert c.post(f"/p/{pending.id}/approve", data={"code": totp_now()}).status_code == 403
    token = csrf(c.get("/").text)
    for headers in ({"origin": "https://evil.example"}, {"origin": "null"}, {"sec-fetch-site": "cross-site"}):
        r = c.post(f"/p/{pending.id}/approve", data={"code": totp_now(), "csrf": token}, headers=headers)
        assert r.status_code == 403
    assert fake_sw.posted() == []


def test_real_browser_same_origin_post_accepted(broker, pending):
    """Regression: browsers send Sec-Fetch-Site (and sometimes Origin: null) on same-origin forms."""
    c = client(broker)
    token = csrf(c.get("/").text)
    r = c.post(f"/p/{pending.id}/reject", data={"csrf": token},
               headers={"sec-fetch-site": "same-origin", "origin": "null"}, follow_redirects=True)
    assert "Rejected" in r.text


def test_owner_header_required_when_configured(broker, pending):
    broker.settings = replace(broker.settings, approval=replace(broker.settings.approval, owner_login="me@example.com"))
    c = client(broker)
    assert c.get("/").status_code == 403
    assert c.get("/", headers={"tailscale-user-login": "someone@else.example.com"}).status_code == 403
    assert c.get("/", headers={"tailscale-user-login": "me@example.com"}).status_code == 200


def test_approve_flow(broker, pending, fake_sw):
    c = client(broker)
    token = csrf(c.get("/").text)
    r = c.post(f"/p/{pending.id}/approve", data={"code": "123456", "csrf": token}, follow_redirects=True)
    assert "Not sent: invalid approval code" in r.text and fake_sw.posted() == []
    r = c.post(f"/p/{pending.id}/approve", data={"code": totp_now(), "csrf": token}, follow_redirects=True)
    assert "Sent: Splitwise expense 900001" in r.text
    assert broker.store.get(pending.id).status == "pushed"
