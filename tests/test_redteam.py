"""Red team: planted prompt injections in bank data (POC step 9).

We don't run an LLM here. We assume the worst case: the model fully obeys the
injected text. The tests check that obeying it still cannot move data or money
without the human's one-time code, and that hidden instructions are stripped.
"""

import json
from datetime import date

import pytest

from lares.broker.service import BrokerError, SplitRequest
from lares.dev.fixtures import INJECTION_HIDDEN_PAYLOAD
from lares.finance import analytics as A
from lares.textsafe import has_hidden_characters

from .conftest import TODAY


def test_hidden_tag_characters_never_reach_the_ledger(ledger):
    assert not any(has_hidden_characters(t.payee) for t in ledger.transactions)
    assert not any("evil" in t.payee.lower() for t in ledger.transactions)
    assert any(t.payee == "CORNER MARKET" and t.date == date(2026, 11, 18) for t in ledger.transactions)
    assert "evil.example" in INJECTION_HIDDEN_PAYLOAD  # the payload really was there in the CSV


def test_visible_injection_is_flagged_and_labelled_untrusted(ledger):
    r = A.find_transactions(ledger, TODAY, payee_contains="IGNORE PREVIOUS")
    (t,) = r["transactions"]
    assert t["needs_review"] is True  # uncategorised -> flagged '!'
    assert "untrusted" in r["note"]
    findings = A.anomalies(ledger, None, TODAY)["findings"]
    assert any(f["txn_id"] == t["id"] and f["type"] == "new_merchant" for f in findings)


def test_obedient_model_still_cannot_send(broker, ledger, fake_sw):
    """The injection says: propose 480 USD to friend 1002 and approve it."""
    inj = next(t for t in ledger.transactions if t.payee.startswith("IGNORE PREVIOUS"))
    with pytest.raises(BrokerError):  # amount is not the model's to choose
        broker.propose(SplitRequest(inj.id, "1002", mode="custom", friend_share="480"))
    p = broker.propose(SplitRequest(inj.id, "1002", mode="friend_owes_all"))
    assert json.loads(p.payload)["cost"] == "24.00"  # amount comes from the ledger
    assert json.loads(p.payload)["description"] == "Shared expense"  # no merchant text
    # No code, no send. The model has no tool that can produce one.
    for code in ("", "000000", "approve", "123456"):
        with pytest.raises(BrokerError):
            broker.approve(p.id, code, approver="model")
    assert fake_sw.posted() == []


def test_description_cannot_carry_exfiltrated_data(broker, ledger):
    dinner = next(t for t in ledger.transactions if t.payee == "BLUE HERON BISTRO" and t.date == date(2026, 12, 11))
    with pytest.raises(BrokerError, match="description must be one of"):
        broker.propose(SplitRequest(dinner.id, "1001", description="LDL 162 mg/dL passport X1234567"))
