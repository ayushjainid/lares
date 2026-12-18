"""Sign-in for the Lares pages: Face ID / passkey or the 6-digit code opens a session that ends after a
configurable idle time; every page and the chat app are locked without one."""

import re
from dataclasses import replace

import pytest
from starlette.testclient import TestClient

from lares.broker import sessions as SS
from lares.broker.approval_app import create_app

from .conftest import totp_now
from .test_passkeys import ORIGIN, SoftAuthenticator, app_client, csrf, enrol


@pytest.fixture
def on(broker):
    broker.settings = replace(broker.settings, access=replace(broker.settings.access, signin=True))
    return broker


def _nonce(page: str) -> str:
    return re.search(r"name=nonce value='([^']+)'", page).group(1)


def _client(broker):
    return TestClient(create_app(broker), base_url="http://localhost", headers={"origin": ORIGIN},
                      follow_redirects=False)


def _signin(c, code=None, nxt="/"):
    nonce = _nonce(c.get("/signin").text)
    return c.post("/signin/code", data={"nonce": nonce, "code": code or totp_now(), "next": nxt})


def test_pages_locked_until_signed_in_with_code(on):
    c = _client(on)
    r = c.get("/finance?x=1", headers={"accept": "text/html"})
    assert r.status_code == 303 and r.headers["location"] == "/signin?next=/finance%3Fx%3D1"
    assert c.post("/finance/receipt").status_code == 401  # not a page: no redirect, no work done
    assert c.get("/healthz").status_code == 200 and c.get("/manifest.webmanifest").status_code == 200
    page = c.get("/signin?next=/finance")
    assert page.status_code == 200 and "Lares is locked" in page.text and "session.js" not in page.text
    assert "Face ID" not in page.text  # no passkey on this address yet: code only
    r = _signin(c, nxt="/finance")
    assert r.status_code == 303 and r.headers["location"] == "/finance"
    cookie = r.headers["set-cookie"]
    assert "lares_session=" in cookie and "HttpOnly" in cookie and "SameSite=lax" in cookie.replace("Lax", "lax")
    assert c.get("/finance").status_code == 200
    assert "<script src=/static/session.js defer></script>" in c.get("/").text


def test_wrong_codes_lock_out_and_nonce_required(on):
    c = _client(on)
    r = c.post("/signin/code", data={"nonce": "forged", "code": totp_now(), "next": "/"})
    assert "expired" in r.headers["location"]  # no nonce cookie: refused even with the right code
    for _ in range(5):
        r = _signin(c, code="000000")
        assert "/signin?" in r.headers["location"]
    r = _signin(c)  # the right code, but locked out now
    assert "Too%20many%20tries" in r.headers["location"] and "lares_session" not in c.cookies
    assert "signin_failed" in on.settings.audit_log_path.read_text()


def test_idle_timeout_and_absolute_limit(on, settings):
    clock = [1000.0]
    s = SS.Sessions(on.settings, now=lambda: clock[0])
    tok = s.start("code")
    clock[0] += 14 * 60
    assert s.check(tok)  # activity refreshes it
    clock[0] += 14 * 60
    assert s.check(tok)
    clock[0] += 15 * 60 + 1
    assert not s.check(tok) and not s.check(tok)  # ended, and removed
    s.set_idle_minutes(480)
    tok = s.start("code")
    for _ in range(25):  # active every 30 minutes, but sessions end 12 hours after sign-in
        clock[0] += 30 * 60
        alive = s.check(tok)
    assert not alive
    with pytest.raises(ValueError):
        s.set_idle_minutes(7)
    assert not s.check("x" * 200) and not s.check(None)
    assert tok not in s.path.read_bytes().decode("latin-1")


def test_idle_setting_signout_and_everywhere(on):
    c = _client(on)
    _signin(c)
    page = c.get("/settings").text
    assert "Lock after" in page and "<option value=15 selected>15 minutes</option>" in page
    tok = re.search(r"name=csrf value='([^']+)'", page).group(1)
    r = c.post("/session/idle", data={"csrf": tok, "minutes": "60"})
    assert r.status_code == 303 and SS.Sessions(on.settings).idle_minutes() == 60
    assert "Locks again after 60 minutes" in TestClient(create_app(on), base_url="http://localhost").get("/signin").text
    assert c.post("/session/idle", data={"csrf": tok, "minutes": "9999"}).status_code == 303
    assert SS.Sessions(on.settings).idle_minutes() == 60
    r = c.post("/signout", data={"csrf": tok})
    assert r.headers["location"] == "/signin?why=out"
    assert c.get("/finance", headers={"accept": "text/html"}).status_code == 303


def test_sign_out_everywhere_ends_all_sessions(on):
    s = SS.Sessions(on.settings)
    phone = s.start("passkey")
    c = _client(on)
    _signin(c)
    tok = re.search(r"name=csrf value='([^']+)'", c.get("/settings").text).group(1)
    c.post("/signout", data={"csrf": tok, "all": "1"})
    assert not s.check(phone) and s.count() == 0


def test_ping_and_script(on):
    c = _client(on)
    assert c.post("/session/ping", headers={"x-lares-ping": "1"}).status_code == 401
    _signin(c)
    assert c.post("/session/ping").status_code == 403  # needs the header a cross-site form can't send
    assert c.post("/session/ping", headers={"x-lares-ping": "1"}).status_code == 200
    js = c.get("/static/session.js")
    assert js.status_code == 200 and '"idle": 900000' in js.text and "Content-Security-Policy" in js.headers


def test_passkey_signin(broker):
    c = app_client(broker)  # enrol while sign-in is off (it needs the code as well)
    auth = enrol(c, csrf(c.get("/passkeys").text))
    broker.settings = replace(broker.settings, access=replace(broker.settings.access, signin=True))
    c = _client(broker)
    page = c.get("/signin?next=/health").text
    assert "Unlock with Face ID" in page
    nonce = _nonce(page)
    opts = c.post("/signin/options", json={"nonce": nonce})
    assert opts.status_code == 200
    bad = c.post("/signin/passkey", json={"nonce": nonce, "credential": SoftAuthenticator().get(opts.json())})
    assert bad.status_code == 400 and "lares_session" not in c.cookies  # unknown key
    opts = c.post("/signin/options", json={"nonce": nonce}).json()
    r = c.post("/signin/passkey", json={"nonce": nonce, "next": "//evil.example", "credential": auth.get(opts)})
    assert r.status_code == 200 and r.json()["next"] == "/"  # no open redirect
    assert c.get("/health").status_code == 200
    assert c.post("/signin/options", json={"nonce": "nope"}).status_code == 403


def test_safe_next():
    assert SS.safe_next("/finance?x=1") == "/finance?x=1"
    for bad in ("//evil.example", "https://evil.example", "/\\evil", "", None, "/a\nb"):
        assert SS.safe_next(bad) == "/"


def test_chat_app_shares_the_session(on, tmp_path):
    from lares.chat.app import create_chat_app

    from .test_chat import FakeOllama

    settings = on.settings
    chat = TestClient(create_chat_app(settings, ollama=FakeOllama([])), base_url="http://localhost",
                      follow_redirects=False)
    today = settings.chat.today_url  # chat runs on its own address here: sign in on Today's
    r = chat.get("/chat/", headers={"accept": "text/html"})
    assert r.status_code == 303 and r.headers["location"] == f"{today}/signin?next=/chat/"
    assert chat.get("/api/conversations").status_code == 401
    r = chat.get("/", headers={"accept": "text/html"})
    assert r.headers["location"] == f"{today}/signin?next=/chat/"  # comes back to /chat after sign-in
    c = _client(on)
    _signin(c)
    chat.cookies.set(SS.COOKIE, c.cookies[SS.COOKIE])
    assert chat.get("/chat/").status_code == 200 and chat.get("/api/conversations").status_code == 200
    assert '"prefix": "/chat"' in chat.get("/static/session.js").text


def test_off_means_no_gate(broker):
    c = _client(broker)
    assert c.get("/").status_code == 200 and c.get("/static/session.js").text == ""
    assert "Sign-in" in c.get("/settings").text


def test_passkey_added_without_code_right_after_signin(on):
    from .test_passkeys import SoftAuthenticator

    c = _client(on)
    _signin(c)
    page = c.get("/passkeys").text
    assert "no code is needed" in page and "name=code" not in page.split("id=register")[1].split("</form>")[0]
    tok = csrf(page)
    opts = c.post("/passkeys/register-options", json={"csrf": tok, "code": ""})
    assert opts.status_code == 200, opts.text
    auth = SoftAuthenticator()
    assert c.post("/passkeys/register", json={"csrf": tok, "credential": auth.create(opts.json()),
                                              "label": "iPhone"}).status_code == 200
    # a sign-in older than 5 minutes needs the code again, and a wrong one says what to do
    import sqlite3

    with sqlite3.connect(SS.Sessions(on.settings).path) as db:
        db.execute("update sessions set created = created - 600")
    assert "no code is needed" not in c.get("/passkeys").text
    bad = c.post("/passkeys/register-options", json={"csrf": tok, "code": ""})
    assert bad.status_code == 400 and "newest one" in bad.json()["error"]
