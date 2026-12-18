"""Monarch-style Money pages: every section renders from synthetic data, numbers come from code (synthetic only)."""

from datetime import date
from decimal import Decimal

import pytest
from starlette.testclient import TestClient

from lares.broker.approval_app import create_app
from lares.broker.service import Broker
from lares.finance import budgets as BG
from lares.finance import categorize as C
from lares.finance import views as V
from lares.finance.ledger import Ledger
from lares.money_page import _squarify, csv_cell, frame, sidebar

from .conftest import NOW

TODAY = date(2026, 12, 14)
PAGES = ["/finance", "/finance/accounts", "/finance/transactions", "/finance/cashflow", "/finance/cashflow?g=quarter",
         "/finance/cashflow?g=year&bo=merchant", "/finance/reports", "/finance/reports?view=spending&chart=pie",
         "/finance/reports?view=spending&chart=treemap", "/finance/reports?view=spending&chart=trend&preset=year",
         "/finance/reports?view=income&chart=breakdown", "/finance/budgets", "/finance/budgets?month=2026-11",
         "/finance/recurring", "/finance/recurring?view=all", "/finance/recurring?view=calendar",
         "/finance/goals", "/finance/assets", "/finance/debts", "/finance/cards", "/finance/splits",
         "/finance/forecast", "/finance/transactions?review=1", "/finance/transactions?all=1"]


@pytest.fixture
def client(settings):
    b = Broker(settings, client_factory=lambda: None, now=lambda: NOW)
    return TestClient(create_app(b, today=lambda: TODAY), base_url="http://127.0.0.1")


def led(settings) -> Ledger:
    return Ledger.load(settings.ledger_path)


@pytest.mark.parametrize("path", PAGES)
def test_every_money_page_renders_with_sidebar(client, path):
    r = client.get(path)
    assert r.status_code == 200, r.text[:500]
    assert "<div class=mlayout><nav class=moneynav" in r.text
    assert "<!--/mnav-->" not in r.text and "<!--ask-->" not in r.text
    assert "<script>" not in r.text  # CSP: no inline scripts


def test_cash_flow_adds_up(settings):
    l_ = led(settings)
    periods = V.cash_flow(l_, TODAY, "month", 6)
    assert len(periods) == 6 and periods[-1].start == date(2026, 12, 1)
    for p in periods:
        assert p.saved == p.income - p.spending
    q = V.cash_flow(l_, TODAY, "quarter", 4)
    assert sum((p.income for p in q[-2:]), Decimal(0)) == sum(
        (p.income for p in V.cash_flow(l_, TODAY, "month", 6)), Decimal(0))


def test_breakdown_groups_and_caps(settings):
    l_ = led(settings)
    cats = V.breakdown(l_, date(2026, 1, 1), date(2027, 1, 1), "expense", "category", limit=3)
    assert len(cats) <= 3 and cats[-1][0] == "Everything else"
    total = sum((v for _, v in V.breakdown(l_, date(2026, 1, 1), date(2027, 1, 1), "expense", "category", 999)),
                Decimal(0))
    assert sum((v for _, v in cats), Decimal(0)) == total


def test_accounts_grouped_with_history(settings):
    groups = V.accounts(led(settings), TODAY)
    names = [g.name for g in groups]
    assert "Cash" in names
    for g in groups:
        for r in g.rows:
            assert r.spark[-1] == r.balance and r.change == r.spark[-1] - r.spark[0]


def test_spending_pace_is_cumulative(settings):
    p = V.spending_pace(led(settings), TODAY)
    assert len(p["this_month"]) == TODAY.day
    assert p["total"] == p["this_month"][-1]


def test_recurring_includes_income_and_bills(settings):
    items = V.recurring(led(settings), TODAY)
    assert any(r.kind == "expense" for r in items)
    for r in items:
        assert r.status in ("paid", "partial", "upcoming")


def test_dashboard_layout_saved_and_validated(settings, client):
    assert V.load_dashboard(settings.finance_dir) == list(V.WIDGETS)
    page = client.get("/finance").text
    csrf = page.split('name=csrf value="', 1)[1].split('"', 1)[0]
    r = client.post("/finance/dashboard", data={"csrf": csrf, "w": ["networth", "spending", "evil"],
                                                "o_networth": "2", "o_spending": "1"},
                    headers={"origin": "http://127.0.0.1"}, follow_redirects=False)
    assert r.status_code == 303
    assert V.load_dashboard(settings.finance_dir) == ["spending", "networth"]
    html = client.get("/finance").text
    assert html.index("Spending") < html.index("Net worth")
    assert "Recurring <span" not in html


def test_csv_exports_and_guards_formulas(client):
    r = client.get("/finance/accounts.csv")
    assert r.status_code == 200 and r.text.startswith("Group,Account,Balance")
    r = client.get("/finance/transactions.csv?all=1")
    assert r.status_code == 200 and r.text.startswith("Date,Merchant")
    assert client.get("/finance/secrets.csv").status_code == 404
    assert csv_cell("=HYPERLINK(1)") == "'=HYPERLINK(1)"
    assert csv_cell('a,"b"') == '"a,""b"""'


def test_income_budget_and_left_to_budget(settings, client):
    rows = BG.income_budgets(led(settings), TODAY)
    assert rows and all(a.startswith("Income:") for a, _, _ in rows)
    assert "Left to budget" in client.get("/finance/budgets").text
    # income budgets never count as spending budgets
    assert all(r.account.startswith("Expenses:") for r in BG.category_budgets(led(settings), TODAY, BG.Plan()))


def test_frame_moves_sidebar_into_layout():
    body = "<main class='prose finance'><h1>x</h1>" + sidebar("/finance") + "<p>hi</p></main>"
    out = frame(body)
    assert out.count("moneynav") == 1 and "<div class=mbody><h1>x</h1><p>hi</p></div>" in out


def test_treemap_fills_the_box():
    rects = _squarify([50, 25, 15, 10], 0, 0, 100, 100)
    assert abs(sum(w * h for _, _, w, h in rects) - 10000) < 1e-6


def test_merchant_names_escaped(settings, client):
    assert "<script" not in client.get("/finance/recurring?view=calendar").text.lower().replace(
        '<script src="/static/', "").replace("<script src=/static/session.js defer></script>", "")


def test_investments_backtest_and_holdings(settings, client):
    from lares.finance import assets as AS

    l_ = led(settings)
    hold = AS.holdings(l_, TODAY, settings.finance_dir)
    bt = V.backtest(l_, hold, V.invest_start("3m", TODAY), TODAY, [])
    if bt["portfolio"]:
        assert bt["portfolio"][0] == 0 and bt["dates"][-1] == TODAY
    html = client.get("/finance/assets?period=1y").text
    assert "Backtested performance" in html and "Holdings" in html
    assert client.get("/finance/assets?vs=NOT_A_THING").status_code == 200


def test_life_events_projection_and_form(settings, client):
    p0 = V.project(Decimal(10000), Decimal(12000), Decimal(40000), TODAY, [], horizon=5)
    assert p0.values[0] == 10000 and p0.values[1] == Decimal(10000) * Decimal("1.05") + 12000
    ev = V.LifeEvent("home", TODAY.year + 1, Decimal(50000), Decimal(1000))
    p1 = V.project(Decimal(10000), Decimal(12000), Decimal(40000), TODAY, [ev], horizon=5)
    assert p1.values[1] == p0.values[1] - 50000 - 12000  # down payment plus a year of the monthly cost
    assert p1.values[2] < p1.values[1] + 12000 * 2
    page = client.get("/finance/forecast").text
    assert "Forecasting" in page
    csrf = page.split('name=csrf value="', 1)[1].split('"', 1)[0]
    hdr = {"origin": "http://127.0.0.1"}
    r = client.post("/finance/event-add", data={"csrf": csrf, "kind": "kid", "year": str(TODAY.year + 2),
                                                "monthly": "1500", "label": "<b>Baby</b>"}, headers=hdr,
                    follow_redirects=False)
    assert r.status_code == 303
    evs = V.load_events(settings.finance_dir)
    assert len(evs) == 1 and evs[0].kind == "kid"
    html = client.get("/finance/forecast").text
    assert "<b>Baby</b>" not in html and "Baby" in html
    client.post("/finance/event-add", data={"csrf": csrf, "kind": "nope", "year": "2030"}, headers=hdr)
    client.post("/finance/event-add", data={"csrf": csrf, "kind": "home", "year": "1990"}, headers=hdr)
    assert len(V.load_events(settings.finance_dir)) == 1
    client.post("/finance/event-remove", data={"csrf": csrf, "i": "0"}, headers=hdr)
    assert V.load_events(settings.finance_dir) == []


def test_logos_are_local_files_only(settings, client):
    from lares.finance import logos as L

    d = settings.finance_dir / "logos"
    d.mkdir(exist_ok=True)
    (d / "card.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"><rect width="4" height="4"/></svg>')
    (d / "../evil.svg").resolve().write_text("<svg/>")
    (d / "Bad Name.png").write_bytes(b"x")
    (d / "huge.png").write_bytes(b"0" * (L.MAX_BYTES + 1))
    L.configure(settings.finance_dir)
    acct = next(a for a in C.money_accounts(led(settings)) if a.startswith("Liabilities:"))
    if "card" in acct.lower():
        assert L.logo_url(acct) == "/finance/icon/card.svg"
        assert '<img class="av logo" src="/finance/icon/card.svg"' in client.get("/finance/accounts").text
    r = client.get("/finance/icon/card.svg")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
    assert "sandbox" in r.headers["content-security-policy"] and r.headers["x-content-type-options"] == "nosniff"
    for bad in ("..%2Fevil.svg", "evil.svg", "Bad%20Name.png", "huge.png", "card.html"):
        assert client.get(f"/finance/icon/{bad}").status_code == 404
    assert L.logo_url("Assets:Bank:Nowhere") is None


def test_wide_layouts_journal_and_chat(client):
    j = client.get("/journal").text
    assert "class=jgrid" in j and "Other prompts" in j and "never sent to a cloud model" in j


def test_page_policy_allows_only_own_images(client):
    csp = client.get("/finance").headers["content-security-policy"]
    assert "img-src 'self'" in csp and "default-src 'none'" in csp and "https:" not in csp and "data:" not in csp


def test_dashboard_lone_card_spans_full_width():
    from lares.money_page import masonry
    html = masonry([("<s>A</s>", True), ("<s>B</s>", False), ("<s>C</s>", True), ("<s>D</s>", False), ("<s>E</s>", False)])
    assert html == "<s>A</s><s>B</s><s>C</s><div class=dflow><s>D</s><s>E</s></div>"
