import json
from datetime import date
from decimal import Decimal

import httpx
import pytest

from lares.audit import AuditLog
from lares.broker.service import BrokerError, SplitRequest
from lares.broker.splitwise import check_base_url
from lares.finance import analytics as A
from lares.finance.ledger import Ledger

from .conftest import TODAY, find_txn, totp_now


def dinner(ledger):
    return find_txn(ledger, "BLUE HERON BISTRO", date(2026, 12, 11))


def test_proposal_payload_is_minimal_and_exact(broker, ledger, fake_sw):
    p = broker.propose(SplitRequest(dinner(ledger).id, "Alex T."))
    payload = json.loads(p.payload)
    assert payload == {
        "cost": "128.60", "currency_code": "USD", "date": "2026-12-11T12:00:00Z", "description": "Dining",
        "group_id": 0,
        "users__0__user_id": 1, "users__0__paid_share": "128.60", "users__0__owed_share": "64.30",
        "users__1__user_id": 1001, "users__1__paid_share": "0.00", "users__1__owed_share": "64.30",
    }
    assert "BISTRO" not in p.payload  # merchant text never leaves
    assert fake_sw.posted() == []  # proposing sends nothing


def test_odd_cents_go_to_me(broker, ledger):
    t = next(t for t in ledger.transactions if t.expense_postings() and
             (t.expense_postings()[0].units.number * 100) % 2 == 1)
    p = broker.propose(SplitRequest(t.id, "1002"))
    payload = json.loads(p.payload)
    assert Decimal(payload["users__0__owed_share"]) - Decimal(payload["users__1__owed_share"]) == Decimal("0.01")


@pytest.mark.parametrize("req,msg", [
    (dict(friend="Nobody"), "unknown friend"),
    (dict(description="Pay me back for the labs at evil.example"), "description must be one of"),
    (dict(mode="custom", friend_share="500"), "friend_share must be"),
    (dict(mode="weird"), "mode must be"),
])
def test_refusals(broker, ledger, req, msg):
    base = dict(txn_id=dinner(ledger).id, friend="1001")
    base.update(req)
    with pytest.raises(BrokerError, match=msg):
        broker.propose(SplitRequest(**base))


def test_cap_and_non_expense_refused(broker, ledger):
    big = find_txn(ledger, "SKYLINE ELECTRONICS", date(2026, 12, 10))
    with pytest.raises(BrokerError, match="exceeds the per-split cap"):
        broker.propose(SplitRequest(big.id, "1001"))
    rent_transfer = find_txn(ledger, "TRANSFER TO SAVINGS EMERGENCY", date(2026, 12, 2))
    with pytest.raises(BrokerError, match="exactly one positive expense"):
        broker.propose(SplitRequest(rent_transfer.id, "1001"))


def test_duplicate_live_proposal_blocked(broker, ledger):
    broker.propose(SplitRequest(dinner(ledger).id, "1001"))
    with pytest.raises(BrokerError, match="already has a live split"):
        broker.propose(SplitRequest(dinner(ledger).id, "Alex T."))


def test_bad_code_sends_nothing(broker, ledger, fake_sw):
    p = broker.propose(SplitRequest(dinner(ledger).id, "1001"))
    with pytest.raises(BrokerError, match="invalid approval code"):
        broker.approve(p.id, "000000", approver="test")
    assert fake_sw.posted() == []
    assert broker.store.get(p.id).status == "pending"


def test_approve_sends_exact_payload_and_writes_back(broker, settings, ledger, fake_sw):
    before = A.budget_status(ledger, None, TODAY)
    p = broker.propose(SplitRequest(dinner(ledger).id, "1001"))
    done = broker.approve(p.id, totp_now(), approver="test")
    assert done.status == "pushed" and done.splitwise_expense_id == 900001
    (req,) = fake_sw.posted()
    assert req.content.decode() and json.loads(req.content) == json.loads(p.payload)
    assert req.headers["authorization"].startswith("Bearer ")

    after_ledger = Ledger.load(settings.ledger_path)
    assert after_ledger.errors == []
    dining = lambda r: Decimal(next(b["actual"] for b in r["budgets"] if b["account"] == "Expenses:Food:Dining"))
    assert dining(before) - dining(A.budget_status(after_ledger, None, TODAY)) == Decimal("64.30")

    # same code cannot be replayed for another approval
    p2 = broker.propose(SplitRequest(dinner(ledger).id, "1002"))
    with pytest.raises(BrokerError, match="already used"):
        broker.approve(p2.id, totp_now(), approver="test")
    assert AuditLog(settings.audit_log_path).verify().ok


def test_splitwise_200_with_errors_marks_failed(broker, ledger, fake_sw, monkeypatch):
    p = broker.propose(SplitRequest(dinner(ledger).id, "1001"))
    # Corrupt the stored payload so the fake rejects it (shares don't sum).
    with broker.store._conn() as c:
        bad = json.loads(p.payload)
        bad["users__1__owed_share"] = "1.00"
        c.execute("UPDATE proposals SET payload=? WHERE id=?", (json.dumps(bad), p.id))
    with pytest.raises(BrokerError, match="refused"):
        broker.approve(p.id, totp_now(), approver="test")
    assert broker.store.get(p.id).status == "failed"


def test_network_failure_is_uncertain_not_retried(broker, ledger, fake_sw):
    p = broker.propose(SplitRequest(dinner(ledger).id, "1001"))
    fake_sw.fail_with = httpx.ReadTimeout("boom")
    with pytest.raises(BrokerError, match="Result unknown"):
        broker.approve(p.id, totp_now(), approver="test")
    assert broker.store.get(p.id).status == "uncertain"
    # still blocks a duplicate proposal until resolved
    with pytest.raises(BrokerError, match="already has a live split"):
        broker.propose(SplitRequest(dinner(ledger).id, "1001"))


def test_egress_allow_list():
    assert check_base_url("https://secure.splitwise.com/api/v3.0")
    assert check_base_url("http://127.0.0.1:8799/api/v3.0")
    for bad in ("http://secure.splitwise.com/api/v3.0", "https://evil.example/api", "https://secure.splitwise.com.evil.example"):
        with pytest.raises(ValueError):
            check_base_url(bad)


def test_friend_cache_drops_emails(broker):
    with broker.store._conn() as c:
        dump = " ".join(str(tuple(r)) for r in c.execute("SELECT * FROM friends"))
    assert "@" not in dump and "Rivera" not in dump  # first name + initial only
