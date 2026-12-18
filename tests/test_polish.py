"""Undo after a quick log, the Mac-problems strip, first run, chart data, quieter spending cards, ledger cache."""

import json
import re
from datetime import date, datetime, timedelta
from decimal import Decimal

from starlette.testclient import TestClient

from lares import insights as IN
from lares import quicklog as QL
from lares import today as T
from lares import today_page as TP
from lares import welcome_page as WP
from lares.broker.approval_app import create_app
from lares.finance.ledger import Ledger
from lares.money_page import lines_chart, spark, trace

from .conftest import TODAY

NOW = datetime(2026, 12, 13, 12, 0).astimezone()


def app(broker, at=datetime(2026, 12, 13, 8, 5)):
    return TestClient(create_app(broker, today=lambda: TODAY, clock=lambda: at), base_url="http://127.0.0.1")


def csrf(page: str) -> str:
    return re.search(r"name=csrf value='([^']+)'", page).group(1)


# ---- undo -------------------------------------------------------------------------------------------

def test_undo_removes_a_quick_expense(settings, broker):
    said = QL.save(settings, QL.draft(settings, "$12 noodles", None, NOW, broker),
                   {"category": "Expenses:Food:Dining", "what": "Noodles"}, TODAY, NOW, broker)
    assert said.undo and said.link.startswith("/finance/t/")
    assert any(t.payee == "Noodles" for t in Ledger.load(settings.ledger_path).transactions)
    assert QL.undo(settings, said.undo, NOW + timedelta(minutes=2), broker) == "Undone: " + str(said)
    led = Ledger.load(settings.ledger_path)
    assert not led.errors and not any(t.payee == "Noodles" for t in led.transactions)


def test_undo_expires_and_only_works_once(settings, broker):
    said = QL.save(settings, QL.draft(settings, "$5 coffee", None, NOW, broker),
                   {"category": "Expenses:Food:Dining"}, TODAY, NOW, broker)
    import pytest

    with pytest.raises(QL.QuickLogError):
        QL.undo(settings, said.undo, NOW + timedelta(minutes=20), broker)
    with pytest.raises(QL.QuickLogError):
        QL.undo(settings, said.undo, NOW, broker)  # already used up


def test_undo_withdraws_a_pending_split_and_workout(settings, broker, fake_sw):
    from lares.health.store import HealthStore

    said = QL.save(settings, QL.draft(settings, "pizza $30 split with Alex", None, NOW, broker),
                   {"category": "Expenses:Food:Dining"}, TODAY, NOW, broker)
    QL.undo(settings, said.undo, NOW, broker)
    assert [p.status for p in broker.store.list()] == ["rejected"] and not fake_sw.posted()
    w = QL.save(settings, QL.draft(settings, "ran 5k in 28 min", None, NOW, broker), {}, TODAY, NOW, broker)
    QL.undo(settings, w.undo, NOW, broker)
    assert not [x for x in HealthStore(settings.health_db_path).workouts(NOW.date().isoformat())
                if x.get("source") == "quicklog" or x["title"] == "Run" and x["start_time"] >= NOW.isoformat()[:13]]


def test_today_offers_undo_and_edit_after_saving(broker, settings):
    c = app(broker)
    page = c.get("/log").text
    r = c.post("/log", data={"csrf": csrf(page), "text": "$7 bagel"}, follow_redirects=False)
    card = c.get(r.headers["location"]).text
    did = re.search(r"name=id value='([^']+)'", card).group(1)
    done = c.post("/log/save", data={"csrf": csrf(card), "id": did, "amount": "7", "what": "Bagel",
                                     "category": "Expenses:Food:Dining", "account": "Assets:Cash"},
                  follow_redirects=False)
    today = c.get(done.headers["location"]).text
    assert "action=/log/undo" in today and "href='/finance/t/" in today
    token = re.search(r"name=token value='([^']+)'", today).group(1)
    back = c.post("/log/undo", data={"csrf": csrf(today), "token": token}, follow_redirects=False)
    assert "Undone" in back.headers["location"].replace("%20", " ")
    assert not any(t.payee == "Bagel" for t in Ledger.load(settings.ledger_path).transactions)


def test_undo_needs_the_form_token(broker):
    r = app(broker).post("/log/undo", data={"token": "x"}, follow_redirects=False)
    assert r.status_code in (400, 403)


# ---- Today: Mac problems strip ---------------------------------------------------------------------

def test_mac_problems_leave_the_life_sections():
    sysi = T.Item(T.NOW, "System", "Readwise Keychain item missing", "lares secrets set readwise", "/setup", 4)
    life = T.Item(T.NOW, "Money", "Rent due Friday", "", None, 10)
    t = T.Today(as_of=TODAY, items=[sysi, life], errors=[])
    now, week, _, system = TP._split_system(t)
    assert now == [life] and system == [sysi]
    strip = TP.system_strip(system)
    assert "1 thing to fix on the Mac" in strip and "Readwise Keychain item missing" in strip and " open" in strip


def test_long_week_lists_fold(settings):
    items = [T.Item(T.WEEK, a, f"{a} {i}", "", None, i) for a in ("Money", "Health", "People", "Journal")
             for i in range(2)]
    html = TP._week_list(items, shown=5)
    assert "3 more this week" in html


# ---- first run ---------------------------------------------------------------------------------------

def test_tour_and_welcome_cards(broker, settings, tmp_path):
    c = app(broker)
    tour = c.get("/welcome").text
    assert tour.count("class='slide") == 5 and "/static/tour.js" in tour and "Skip the tour" in tour
    assert c.get("/static/tour.js").headers["content-type"].startswith("text/javascript")
    first = c.get("/").text
    assert "Take the one-minute tour" in first
    done = c.get("/welcome/done", follow_redirects=False)
    assert done.status_code == 303 and "lares_welcomed=1" in done.headers["set-cookie"]
    assert "Take the one-minute tour" not in c.get("/").text
    from dataclasses import replace

    empty = replace(settings, data_dir=tmp_path)
    areas = [e.area for e in WP.empty_areas(empty)]
    assert "Money" in areas and "Journal" in areas
    assert "Get started" in WP.welcome_cards(WP.empty_areas(empty), False)


# ---- charts ------------------------------------------------------------------------------------------

def test_line_charts_carry_their_numbers():
    html = lines_chart([("now", [Decimal(1), Decimal("2.5")])], 2, [(0, "Day 1")], "x", names={"now": "This month"},
                       xs=["Day 1", "Day 2"])
    raw = re.search(r'data-trace="([^"]+)"', html).group(1).replace("&quot;", '"')
    d = json.loads(raw)
    assert d["x"] == ["Day 1", "Day 2"] and d["s"][0] == {"n": "This month", "c": "now", "v": [1.0, 2.5]}
    assert 'data-vals="1.00,4.00"' in spark([Decimal(1), Decimal(4)], label="Checking")
    assert "&lt;b&gt;" in trace(["<b>"], [])


def test_chart_script_is_served_and_loaded(broker):
    c = app(broker)
    js = c.get("/static/charts.js")
    assert js.status_code == 200 and "data-trace" in js.text
    assert "/static/charts.js" in c.get("/finance").text


# ---- quieter spending cards ----------------------------------------------------------------------------

def _ledger_with(settings, lines: str):
    (settings.imports_dir / "zz_test.beancount").write_text(lines)
    main = settings.ledger_path.read_text()
    if "zz_test" not in main:
        settings.ledger_path.write_text(main + '\ninclude "imports/zz_test.beancount"\n')


def _shopping(insights):
    return [i for i in insights if i.kind == "spending" and "Shopping" in i.title]


def test_one_big_purchase_is_not_a_pace(settings):
    # the fixture already has one $649 purchase this month; add a small second one
    _ledger_with(settings, '2026-12-05 * "Socks" ""\n  Expenses:Shopping  9.00 USD\n  Assets:Cash\n')
    assert not _shopping(IN.all_insights(settings, date(2026, 12, 14)))


def test_steady_overspending_still_shows(settings):
    lines = "".join(f'2026-12-{d:02d} * "Shop" ""\n  Expenses:Shopping  150.00 USD\n  Assets:Cash\n\n'
                    for d in (2, 5, 8, 11))
    _ledger_with(settings, lines)
    assert _shopping(IN.all_insights(settings, date(2026, 12, 14)))
    assert not _shopping(IN.all_insights(settings, date(2026, 12, 6)))  # too early in the month


# ---- ledger cache --------------------------------------------------------------------------------------

def test_ledger_is_parsed_once_until_a_file_changes(settings):
    a = Ledger.load(settings.ledger_path)
    assert Ledger.load(settings.ledger_path) is a
    import os
    import time

    f = settings.ledger_path
    os.utime(f, (time.time() + 5, time.time() + 5))
    b = Ledger.load(settings.ledger_path)
    assert b is not a
    c = Ledger.load(settings.ledger_path, fresh=True)
    assert c is not b and Ledger.load(settings.ledger_path) is c


def test_split_friend_by_unique_first_name(broker):
    assert broker.store.resolve_friend("alex").display_name == "Alex T."
    assert broker.store.resolve_friend("Al") is None
