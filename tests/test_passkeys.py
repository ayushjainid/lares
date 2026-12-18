"""Face ID approvals: a software authenticator drives the real WebAuthn checks end to end."""

import hashlib
import json
import re
import struct
from datetime import date
from urllib.parse import unquote

import cbor2
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from starlette.testclient import TestClient
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url

from lares.broker.approval_app import create_app
from lares.broker.passkeys import PasskeyError, Passkeys, rp_and_origin
from lares.broker.service import SplitRequest

from .conftest import find_txn, totp_now

ORIGIN = "http://localhost"


class SoftAuthenticator:
    def __init__(self, rp_id="localhost", uv=True):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.cred_id = b"cred-" + bytes(range(11))
        self.rp_id, self.uv, self.count = rp_id, uv, 0

    def _auth_data(self, attested: bool) -> bytes:
        flags = 0x01 | (0x04 if self.uv else 0) | (0x40 if attested else 0)
        self.count += 1
        data = hashlib.sha256(self.rp_id.encode()).digest() + bytes([flags]) + struct.pack(">I", self.count)
        if attested:
            n = self.key.public_key().public_numbers()
            cose = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: n.x.to_bytes(32, "big"), -3: n.y.to_bytes(32, "big")})
            data += b"\0" * 16 + struct.pack(">H", len(self.cred_id)) + self.cred_id + cose
        return data

    def _client_data(self, kind, options, origin):
        return json.dumps({"type": kind, "challenge": options["challenge"], "origin": origin}).encode()

    def create(self, options, origin=ORIGIN):
        cd = self._client_data("webauthn.create", options, origin)
        att = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": self._auth_data(True)})
        cid = bytes_to_base64url(self.cred_id)
        return {"id": cid, "rawId": cid, "type": "public-key",
                "response": {"clientDataJSON": bytes_to_base64url(cd), "attestationObject": bytes_to_base64url(att)}}

    def get(self, options, origin=ORIGIN):
        cd = self._client_data("webauthn.get", options, origin)
        ad = self._auth_data(False)
        sig = self.key.sign(ad + hashlib.sha256(cd).digest(), ec.ECDSA(hashes.SHA256()))
        cid = bytes_to_base64url(self.cred_id)
        return {"id": cid, "rawId": cid, "type": "public-key",
                "response": {"clientDataJSON": bytes_to_base64url(cd), "authenticatorData": bytes_to_base64url(ad),
                             "signature": bytes_to_base64url(sig)}}


@pytest.fixture
def pending(broker, ledger):
    return broker.propose(SplitRequest(find_txn(ledger, "BLUE HERON BISTRO", date(2026, 12, 11)).id, "1001"))


def app_client(broker):
    return TestClient(create_app(broker), base_url="http://localhost", headers={"origin": ORIGIN})


def csrf(page: str) -> str:
    return re.search(r'data-csrf="([^"]+)"', page).group(1)


def enrol(c, token, auth=None, code=None):
    auth = auth or SoftAuthenticator()
    opts = c.post("/passkeys/register-options", json={"csrf": token, "code": code or totp_now()})
    assert opts.status_code == 200, opts.text
    r = c.post("/passkeys/register", json={"csrf": token, "credential": auth.create(opts.json()), "label": "iPhone"})
    assert r.status_code == 200, r.text
    return auth


def test_rp_and_origin_rules():
    hosts = ["127.0.0.1", "localhost", "node-a.example.ts.net"]
    assert rp_and_origin("http://localhost:8710", hosts) == ("localhost", "http://localhost:8710")
    assert rp_and_origin("https://node-a.example.ts.net", hosts)[0] == "node-a.example.ts.net"
    for bad in (None, "http://127.0.0.1:8710", "http://node-a.example.ts.net", "https://evil.example"):
        with pytest.raises(PasskeyError):
            rp_and_origin(bad, hosts)


def test_enrol_needs_code_then_face_id_approves_split(broker, pending, fake_sw):
    c = app_client(broker)
    page = c.get("/passkeys")
    assert page.status_code == 200 and '<script src="/static/passkey.js"></script>' in page.text
    token = csrf(page.text)
    bad = c.post("/passkeys/register-options", json={"csrf": token, "code": "000000"})
    assert bad.status_code == 400 and "code" in bad.json()["error"]
    auth = enrol(c, token)
    assert 'data-has="1"' in c.get("/").text

    action = f"p:{pending.id}:approve"
    opts = c.post("/passkeys/challenge", json={"csrf": token, "action": action}).json()
    assert opts["userVerification"] == "required"
    r = c.post(f"/p/{pending.id}/approve", data={"csrf": token, "passkey": json.dumps(auth.get(opts))},
               follow_redirects=False)
    assert r.status_code == 303 and "Sent" in unquote(r.headers["location"])
    assert broker.store.get(pending.id).status == "pushed"


def test_assertion_is_bound_to_one_action_and_single_use(broker, pending, fake_sw, ledger):
    c = app_client(broker)
    token = csrf(c.get("/passkeys").text)
    auth = enrol(c, token)
    other = broker.propose(SplitRequest(find_txn(ledger, "BLUE HERON BISTRO", date(2026, 12, 11)).id, "1002"))
    opts = c.post("/passkeys/challenge", json={"csrf": token, "action": f"p:{other.id}:approve"}).json()
    assertion = json.dumps(auth.get(opts))
    # a Face ID check made for one split can't approve another
    r = c.post(f"/p/{pending.id}/approve", data={"csrf": token, "passkey": assertion}, follow_redirects=False)
    assert "Not sent" in unquote(r.headers["location"]) and broker.store.get(pending.id).status == "pending"
    # and the challenge was consumed by that failed attempt, so it can't be replayed either
    r = c.post(f"/p/{other.id}/approve", data={"csrf": token, "passkey": assertion}, follow_redirects=False)
    assert "Not sent" in unquote(r.headers["location"]) and broker.store.get(other.id).status == "pending"


def test_without_user_verification_is_refused(broker, pending, fake_sw):
    c = app_client(broker)
    token = csrf(c.get("/passkeys").text)
    auth = enrol(c, token)
    auth.uv = False  # e.g. a security key tapped without PIN / Face ID
    opts = c.post("/passkeys/challenge", json={"csrf": token, "action": f"p:{pending.id}:approve"}).json()
    r = c.post(f"/p/{pending.id}/approve", data={"csrf": token, "passkey": json.dumps(auth.get(opts))},
               follow_redirects=False)
    assert "Not sent" in unquote(r.headers["location"])


def test_wrong_origin_or_unknown_key_refused(broker, pending, fake_sw):
    c = app_client(broker)
    token = csrf(c.get("/passkeys").text)
    enrol(c, token)
    stranger = SoftAuthenticator()
    stranger.cred_id = b"someone-else-key"
    opts = c.post("/passkeys/challenge", json={"csrf": token, "action": f"p:{pending.id}:approve"}).json()
    r = c.post(f"/p/{pending.id}/approve", data={"csrf": token, "passkey": json.dumps(stranger.get(opts))},
               follow_redirects=False)
    assert "Not sent" in unquote(r.headers["location"])
    # cross-site JSON calls are refused before any WebAuthn work
    evil = TestClient(create_app(broker), base_url="http://localhost", headers={"origin": "https://evil.example"})
    assert evil.post("/passkeys/challenge", json={"csrf": token, "action": "p:x:approve"}).status_code == 403


def test_code_still_works_and_bad_action_rejected(broker, pending, fake_sw):
    c = app_client(broker)
    token = csrf(c.get("/").text)
    assert c.post("/passkeys/challenge", json={"csrf": token, "action": "p:x:delete"}).status_code == 400
    r = c.post(f"/p/{pending.id}/approve", data={"csrf": token, "code": totp_now()}, follow_redirects=False)
    assert "Sent" in unquote(r.headers["location"])


def test_script_served_same_origin_with_csp(broker):
    c = app_client(broker)
    r = c.get("/static/passkey.js")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/javascript")
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert "eval(" not in r.text and "innerHTML" not in r.text


def test_challenges_expire(tmp_path):
    t = [1000.0]
    pk = Passkeys(tmp_path / "p.db", now=lambda: t[0])
    opts = json.loads(pk.registration_options("localhost"))
    t[0] += 121
    cred = SoftAuthenticator().create(opts)
    with pytest.raises(PasskeyError, match="expired"):
        pk.finish_registration(json.dumps(cred), "localhost", ORIGIN, "x")
    assert base64url_to_bytes(opts["challenge"])  # well-formed
