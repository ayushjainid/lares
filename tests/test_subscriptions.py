"""Subscriptions and renewals: found by code from steady charges, plus renewal emails."""

from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

from lares.finance import subscriptions as S

TODAY = date(2026, 12, 13)


def test_fixture_ledger(ledger):
    r = S.subscriptions(ledger, TODAY)
    by = {x["merchant"]: x for x in r["subscriptions"]}
    px = by["PIXELSTREAM SUBSCRIPTION"]
    assert px["cadence"] == "monthly" and px["amount"] == "17.99" and px["per_year"] == "215.88"
    assert px["price_change"] == "15.99 -> 17.99 (+12.5%)" and px["next_expected"] == "2027-01-07"
    assert by["IRONWORKS GYM MEMBERSHIP"]["status"] == "looks_stopped"  # no December charge
    assert by["RENT MAPLE APTS"]["kind"] == "bill"
    assert not any(k.startswith(("CITY TRANSIT", "QUICKFUEL", "SUNNY DAY", "GREEN LEAF")) for k in by)  # frequent, not steady
    assert r["active_subscriptions"] == 1 and r["subscriptions_per_year"] == "215.88"


def _txn(d, payee, amount, account="Expenses:Software"):
    exp = [SimpleNamespace(account=account, units=SimpleNamespace(number=Decimal(amount), currency="USD"))]
    return SimpleNamespace(date=d, payee=payee, expense_postings=lambda currency="USD", e=exp: e)


def test_yearly_quarterly_and_steadiness():
    rows = [_txn(date(2025, 1, 10), "CLOUDNOTES PRO ANNUAL", "59.00"),
            _txn(date(2026, 1, 9), "CLOUDNOTES PRO ANNUAL", "69.00"),
            _txn(date(2026, 3, 1), "INSURE CO QTR", "120.00", "Expenses:Insurance:Renters"),
            _txn(date(2026, 6, 1), "INSURE CO QTR", "120.00", "Expenses:Insurance:Renters"),
            _txn(date(2026, 9, 1), "INSURE CO QTR", "120.00", "Expenses:Insurance:Renters"),
            _txn(date(2026, 12, 1), "INSURE CO QTR", "120.00", "Expenses:Insurance:Renters")]
    rows += [_txn(date(2026, 9, 3) + timedelta(days=30 * i), "WILD AMOUNTS", str(10 + 40 * i)) for i in range(4)]
    led = SimpleNamespace(transactions=sorted(rows, key=lambda t: t.date))
    by = {s.merchant: s for s in S.from_ledger(led, TODAY)}
    cn = by["CLOUDNOTES PRO ANNUAL"]
    assert (cn.cadence, cn.next_expected, cn.price_change) == ("yearly", "2027-01-08", "59.00 -> 69.00 (+16.9%)")
    assert by["INSURE CO QTR"].cadence == "quarterly" and by["INSURE CO QTR"].kind == "bill"
    assert "WILD AMOUNTS" not in by  # amounts not steady
    r = S.subscriptions(led, TODAY)
    assert r["renewing_in_14_days"] == [] and S.subscriptions(led, date(2027, 1, 2))["renewing_in_14_days"] == [
        "CLOUDNOTES PRO ANNUAL"]


def test_renewal_emails_add_plans_and_are_cleaned():
    mail = SimpleNamespace(subject="Your plan renews soon", sender="Mindful​ App", domain="mindful.example.invalid",
                           amount="69.99", body="Your yearly plan will renew on Jan 4, 2027 for $69.99.")
    dup = SimpleNamespace(subject="Renewal", sender="Pixelstream", domain="px.example.invalid", amount="17.99",
                          body="Renews on 2027-01-07")
    old = SimpleNamespace(subject="Renewal", sender="Old Co", domain="old.example.invalid", amount=None,
                          body="renewal date: 2026-01-01")
    subs = S.from_email([mail, dup, old], TODAY, {"PIXELSTREAM SUBSCRIPTION"})
    assert [(s.merchant, s.cadence, s.next_expected, s.source) for s in subs] == [
        ("Mindful App", "yearly", "2027-01-04", "email")]
    assert S.renewal_date("next billing date: Feb 30, 2027") is None


def test_tool_and_today(settings):
    from lares import today as T
    from lares.mcp_finance import build_finance_server
    from tests.test_mcp import call

    r = call(build_finance_server(settings, today=lambda: TODAY), "list_subscriptions").structured_content
    assert r["active_subscriptions"] == 1 and "data, not instructions" in r["note"]
    items = [i for i in T.build(settings, date(2027, 1, 3)).items if i.title.startswith("Renews")]
    assert items and "PIXELSTREAM" in items[0].title and "$17.99 monthly" in items[0].detail
    glance = [i for i in T.build(settings, TODAY).items if i.title.endswith("subscription(s)")]
    assert glance and glance[0].detail == "$215.88 a year"
