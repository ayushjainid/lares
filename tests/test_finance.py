from datetime import date
from decimal import Decimal

from lares.finance import analytics as A
from lares.finance.importer import import_csv

from .conftest import TODAY


def test_fixture_ledger_loads_cleanly(ledger):
    assert ledger.errors == []
    assert len(ledger.transactions) > 200
    assert {g.name for g in ledger.goals} == {"Emergency fund", "Japan trip"}
    assert len(ledger.budgets) == 6


def test_monthly_summary_matches_raw_postings(ledger):
    s = A.monthly_summary(ledger, "2026-11", TODAY)
    start, end = date(2026, 11, 1), date(2026, 12, 1)
    spent = sum(p.units.number for t in ledger.transactions if start <= t.date < end
                for p in t.postings if p.account.startswith("Expenses:"))
    income = -sum(p.units.number for t in ledger.transactions if start <= t.date < end
                  for p in t.postings if p.account.startswith("Income:"))
    assert Decimal(s["spent"]) == spent
    assert Decimal(s["income"]) == income == Decimal("6300.00")  # two paychecks in Nov
    assert Decimal(s["net_saved"]) == income - spent


def test_budget_status_flags_over_and_projects(ledger):
    b = {r["account"]: r for r in A.budget_status(ledger, None, TODAY)["budgets"]}
    assert b["Expenses:Shopping"]["status"] == "over"  # planted 649.00 electronics
    for row in b.values():
        projected = Decimal(row["projected_month_end"])
        assert projected == (Decimal(row["actual"]) * 31 / 13).quantize(Decimal("0.01"))


def test_goal_math(ledger):
    g = {x["name"]: x for x in A.goal_progress(ledger, TODAY)["goals"]}
    ef = g["Emergency fund"]
    # 8200 opening + 600/month for Jun..Dec = 12400
    assert ef["current"] == "12400.00"
    assert ef["remaining"] == "2600.00"
    assert ef["avg_saved_per_month_last_3_months"] == "600.00"
    assert ef["status"] == "on_track"


def test_net_worth_values_investments_at_market(ledger):
    nw = A.net_worth(ledger, 3, TODAY)
    assert len(nw["series"]) == 3 and nw["unpriced_commodities"] == []
    last = nw["series"][-1]
    assert Decimal(last["net_worth"]) == Decimal(last["assets"]) - Decimal(last["liabilities_owed"])


def test_anomalies_find_every_planted_case(ledger):
    found = {(f["type"], f["payee"].split(" ")[0]) for f in A.anomalies(ledger, None, TODAY)["findings"]}
    assert ("possible_duplicate", "GREEN") in found
    assert ("recurring_price_change", "PIXELSTREAM") in found
    assert ("recurring_charge_missing", "IRONWORKS") in found
    assert ("unusual_amount", "SUNNY") in found
    assert ("new_merchant", "SKYLINE") in found
    assert not any(t == "possible_duplicate" and p == "CITY" for t, p in found)  # fixed fares ignored


def test_find_transactions_filters_and_marks_splittable(ledger):
    r = A.find_transactions(ledger, TODAY, start="2026-12-01", account="Dining", min_amount=Decimal("100"))
    assert [t["payee"] for t in r["transactions"]] == ["BLUE HERON BISTRO"]
    assert r["transactions"][0]["amount"] == "128.60" and r["transactions"][0]["splittable"]


def test_reimport_is_idempotent(settings, fixture_root):
    r = import_csv(fixture_root / "bank_exports" / "credit_card.csv", "credit_card", settings.import_rules_path,
                   settings.ledger_path, settings.imports_dir, today=TODAY)
    assert r.new_transactions == 0 and r.duplicates_skipped > 100 and r.output_path is None


def test_import_flags_unmatched_rows_and_skips_rule_rows(settings, tmp_path):
    csv = tmp_path / "card.csv"
    csv.write_text("Transaction Date,Description,Debit,Credit\n"
                   "2026-12-12,MYSTERY SHOP,12.00,\n"
                   "2026-12-12,PAYMENT THANK YOU,,500.00\n"
                   "2026-12-12,BLUE HERON BISTRO,30.00,\n")
    r = import_csv(csv, "credit_card", settings.import_rules_path, settings.ledger_path,
                   settings.imports_dir, today=TODAY)
    assert (r.new_transactions, r.rows_skipped_by_rule, r.needs_review) == (2, 1, 1)
    text = r.output_path.read_text()
    assert '! "MYSTERY SHOP"' in text and "Expenses:Uncategorized" in text
