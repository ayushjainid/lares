import base64
import json
from datetime import timedelta

import pytest

from lares.dev.fake_simplefin import ACCESS_URL, FakeSimpleFin, setup_token
from lares.finance import simplefin as SF
from lares.finance.importer import ImportErrorLares
from lares.finance.ledger import Ledger

from .conftest import TODAY

MAPPING = '\n[simplefin.accounts]\n"ACT-CHK-1" = "checking"\n'


@pytest.fixture
def fake():
    return FakeSimpleFin()


@pytest.fixture
def mapped(settings):
    with open(settings.import_rules_path, "a") as fh:
        fh.write(MAPPING)
    return settings


def client(fake):
    return SF.SimpleFinClient(ACCESS_URL, transport=fake.transport())


def test_claim_once_and_url_checks(fake):
    assert SF.claim(setup_token(), transport=fake.transport()) == ACCESS_URL
    with pytest.raises(SF.SimpleFinError, match="already used"):
        SF.claim(setup_token(), transport=fake.transport())
    for bad in ("not base64!!", setup_token("https://evil.example/claim"), setup_token("http://bridge.simplefin.org/x")):
        with pytest.raises(SF.SimpleFinError):
            SF.claim(bad, transport=fake.transport())
    with pytest.raises(SF.SimpleFinError):
        SF.SimpleFinClient("https://u:p@evil.example/simplefin")
    with pytest.raises(SF.SimpleFinError, match="credentials"):
        SF.SimpleFinClient("https://bridge.simplefin.org/simplefin")


def test_sync_imports_posted_transactions_once(mapped, fake):
    r = SF.sync(mapped, client(fake), TODAY)
    assert (r.new_transactions, r.pending_skipped, r.needs_review) == (3, 1, 1)
    assert r.unmapped_accounts == ["Brokerage"]
    text = r.files[0].read_text()
    # two identical same-day charges are both kept (the bank's ids differ)
    assert text.count("CORNER MARKET 0042") == 2
    # hidden characters are stripped from untrusted bank text
    assert "​" not in text
    assert Ledger.load(mapped.ledger_path).errors == []
    again = SF.sync(mapped, client(fake), TODAY + timedelta(days=1))
    assert again.new_transactions == 0 and again.duplicates == 3
    # least information: only GET /accounts with a date range, nothing about the user
    req = fake.requests[-1]
    assert req.method == "GET" and req.url.host == "bridge.simplefin.org" and req.content == b""
    assert set(req.url.params) == {"start-date", "end-date"}


def test_balances_only_sends_no_dates_and_flags_drift(mapped, fake):
    from lares.ops.status import collect

    r = SF.sync(mapped, client(fake), TODAY, balances_only=True)
    assert r.new_transactions == 0 and not r.files
    assert dict(fake.requests[-1].url.params) == {"balances-only": "1"}
    drift = SF.drift(mapped, Ledger.load(mapped.ledger_path))
    assert drift and drift[0]["account"] == "Assets:Bank:Checking"
    checks = {c.name: c for c in collect(mapped, TODAY).checks}
    assert checks["bank_drift"].level == "warn"
    state = json.loads(SF.state_path(mapped).read_text())
    assert oct(SF.state_path(mapped).stat().st_mode & 0o777) == "0o600"
    assert "demo-pass" not in json.dumps(state)


def test_unmapped_setup_and_errors(settings, fake):
    with pytest.raises(ImportErrorLares, match="map your SimpleFIN accounts"):
        SF.sync(settings, client(fake), TODAY)
    fake.status = 403
    with pytest.raises(SF.SimpleFinError, match="refused"):
        client(fake).accounts(balances_only=True)


def test_audit_has_counts_not_content(mapped, fake):
    SF.sync(mapped, client(fake), TODAY)
    audit = mapped.audit_log_path.read_text()
    assert "simplefin_sync" in audit
    for secret in ("CORNER MARKET", "61.00", "demo-pass", base64.b64encode(b"demo-user:demo-pass").decode()):
        assert secret not in audit


def test_redteam_bank_text_is_data(mapped, fake):
    """An injected instruction in a bank description is just a payee in the ledger: flagged for
    review, cleaned of hidden characters, and it can't trigger any action."""
    SF.sync(mapped, client(fake), TODAY)
    led = Ledger.load(mapped.ledger_path)
    t = next(t for t in led.transactions if "HARBOR KIOSK" in (t.entry.narration or t.entry.payee or ""))
    assert t.entry.flag == "!"


def test_daily_job_only_when_enabled(settings, data_dir, monkeypatch):
    from lares.config import load_settings
    from lares.ops import launchd as L

    assert "bank-sync" not in [j.name for j in L.default_jobs(settings)]
    cfg = data_dir / "config.toml"
    cfg.write_text(cfg.read_text() + '\n[finance]\nsimplefin_sync = "balances"\n')
    job = next(j for j in L.default_jobs(load_settings(data_dir)) if j.name == "bank-sync")
    assert job.args[-1] == "--balances-only"
