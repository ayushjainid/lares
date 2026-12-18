"""Research follow-ups: background-job outcomes, change-first briefs, wider Get ready, linked entities,
self-checking goals and experiments, and the stricter pattern gate."""

from __future__ import annotations

import re
from datetime import date, datetime

import pytest

from lares import joblog as J

TODAY = date(2026, 12, 13)
NOW = datetime(2026, 12, 13, 9, 0)


def _client(settings):
    from starlette.testclient import TestClient

    from lares.broker.approval_app import create_app
    from lares.broker.service import Broker

    broker = Broker(settings, client_factory=lambda: None)
    return TestClient(create_app(broker, today=lambda: TODAY, clock=lambda: datetime(2026, 12, 13, 8, 5)),
                      base_url="http://127.0.0.1:8710")


def _csrf(page: str) -> str:
    return re.search(r"name=csrf value='([^']+)'", page).group(1)


# ---------------------------------------------------------------- background jobs
def test_output_check_catches_missing_keys_types_and_refusals():
    schema = {"type": "object", "required": ["category", "confidence"],
              "properties": {"category": {"type": "string"}, "confidence": {"type": "number"},
                             "kind": {"type": "string", "enum": ["a", "b"]},
                             "rows": {"type": "array", "items": {"type": "object", "required": ["amount"]}}}}
    J.check_output({"category": "Food", "confidence": 0.9}, schema)
    for bad in ({}, {"category": "Food"}, {"category": 3, "confidence": 0.9},
                {"category": "I'm sorry, I can't help with that.", "confidence": 0.9},
                {"category": "x", "confidence": True}, {"category": "x", "confidence": 1, "kind": "z"},
                {"category": "x", "confidence": 1, "rows": [{"date": "2026-12-01"}]}):
        with pytest.raises(J.OutputError):
            J.check_output(bad, schema)


def test_asker_retries_once_then_fails(settings, monkeypatch):
    from lares import localmodel as LM
    from lares.chat import models as M

    replies = iter([{}, {"category": "Food"}, {}, {}])
    monkeypatch.setattr(M.Ollama, "complete_json", lambda self, *a, **k: next(replies))
    ask = LM.asker(settings, "lares-qwen")
    schema = {"type": "object", "required": ["category"], "properties": {"category": {"type": "string"}}}
    assert ask("s", "u", schema) == {"category": "Food"}
    with pytest.raises(LM.LocalModelError, match="didn't fit"):
        ask("s", "u", schema)


def test_failed_file_retries_then_parks_and_retry_puts_it_back(settings):
    inbox = settings.data_dir / "finance" / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "weird.csv").write_text("a,b\n1,2\n")
    for n in range(1, J.MAX_ATTEMPTS + 1):
        it = J.record(settings, "statements", "weird.csv", J.FAILED, "couldn't find a date column", NOW)
        assert it.attempts == n
    assert it.parked and not (inbox / "weird.csv").exists() and (inbox / ".failed" / "weird.csv").exists()
    assert [i.key for i in J.open_items(settings)] == ["weird.csv"]
    assert J.retry(settings, it.id) and (inbox / "weird.csv").exists()
    assert J.load(settings)[it.id].attempts == 0
    J.record(settings, "statements", "weird.csv", J.DONE, "3 new", NOW)
    assert not J.open_items(settings) and J.counts(settings)[J.DONE] == 1


def test_state_keeps_names_and_reasons_only(settings):
    J.record(settings, "documents", "../../etc/passwd", J.FAILED, "x" * 500, NOW)
    raw = (settings.data_dir / J.STATE).read_text()
    assert "../" not in raw and len(J.open_items(settings)[0].reason) <= 160


def test_inbox_run_records_outcomes_and_setup_issues_are_not_failures(settings):
    from lares import onboard as OB

    run = OB.InboxRun(at="x", statements=[{"file": "a.csv", "error": "", "review": 2, "new": 5},
                                          {"file": "b.csv", "error": "only CSV and PDF statements"},
                                          {"file": "c.pdf", "error": "reading PDF statements needs the local model"}],
                      documents=[{"file": "p.pdf", "error": "already in the vault; removed from the inbox"},
                                 {"file": "q.pdf", "error": "", "kind": "passport"}])
    OB._record(settings, run, NOW)
    st = {i.key: i.status for i in J.load(settings).values()}
    assert st == {"a.csv": J.REVIEW, "b.csv": J.FAILED, "c.pdf": J.REVIEW, "p.pdf": J.DONE, "q.pdf": J.DONE}


def test_today_inbox_shows_failed_files_with_retry_and_dismiss(settings):
    from lares import waiting as WT

    J.record(settings, "statements", "weird.csv", J.FAILED, "couldn't find a date column", NOW)
    items = [w for w in WT.collect(settings, TODAY, None) if w.kind == "job"]
    assert items and "didn't finish" in items[0].title
    html = WT.section(items, "tok")
    assert "value=retry" in html and "value=dismiss" in html
    c = _client(settings)
    page = c.get("/").text
    assert "weird.csv" in page
    r = c.post("/jobs", data={"csrf": _csrf(page), "id": items[0].form["id"], "do": "dismiss", "back": "/"},
               follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/?msg=Dismissed")
    assert not J.open_items(settings)


# ---------------------------------------------------------------- what changed, expiring cards, pattern gate
def test_changes_compare_with_the_last_snapshot(settings):
    from datetime import timedelta

    from lares import changes as CH

    day = TODAY
    assert CH.since_last(settings, day - timedelta(days=1)) == []  # nothing to compare with yet
    prev = CH.previous(settings, day)
    assert prev and prev["day"] == (day - timedelta(days=1)).isoformat()
    cur = dict(prev, day=day.isoformat(), net_worth=prev["net_worth"] + 1200, lab_flags=prev["lab_flags"] + 1,
               failed_jobs=2, needs_you=3)
    prev = dict(prev, needs_you=1)
    texts = [c.text for c in CH.diff(prev, cur)]
    assert "2 new things need you since yesterday" in texts
    assert "Net worth up $1,200 since yesterday" in texts
    assert "Health: a new lab result to look at" in texts and "2 files didn't finish importing" in texts
    assert not any(str(cur["lab_flags"]) in t for t in texts if t.startswith("Health"))  # no values for health
    raw = (settings.data_dir / "changes" / f"{(day - timedelta(days=1)).isoformat()}.json").read_text()
    assert "journal" not in raw.lower()


def test_small_moves_are_not_changes():
    from lares import changes as CH

    a = {"day": "2026-12-12", "net_worth": 45000.0, "spent_month": 100.0, "month": "2026-12"}
    b = {"day": "2026-12-13", "net_worth": 45050.0, "spent_month": 110.0, "month": "2026-12"}
    assert CH.diff(a, b) == []
    b2 = dict(b, month="2027-01", spent_month=500.0)
    assert CH.diff(dict(a, month="2026-12"), b2) == []  # a new month isn't "spent since yesterday"


def test_brief_leads_with_what_changed(settings):
    from datetime import timedelta

    from lares import brief as B
    from lares import changes as CH

    snap = CH.snapshot(settings, TODAY - timedelta(days=1))
    snap["net_worth"] = snap.get("net_worth", 0) - 5000
    CH.save(settings, snap)
    b = B.write(settings, TODAY, B.MORNING, None)
    assert b.changes and b.changes[0].text.startswith("Net worth up")
    assert b.sentences[0].startswith("Net worth up")
    from lares.intel_page import brief_block

    assert "What changed" in brief_block(b) and "Net worth up" in brief_block(B.cached(settings, TODAY, B.MORNING))


def test_noticed_cards_expire_after_a_week_and_come_back_if_new(settings, monkeypatch):
    from datetime import timedelta

    from lares import insights as IN

    card = IN.Insight("spending_abc", "spending", "Dining is running ahead", "d", "w", "/finance")
    monkeypatch.setattr(IN, "all_insights", lambda s, d: [IN.Insight(**card.__dict__)])
    assert IN.ranked(settings, TODAY)[0].days_left == 7
    assert IN.ranked(settings, TODAY + timedelta(days=6))[0].days_left == 1
    assert IN.ranked(settings, TODAY + timedelta(days=7)) == []
    monkeypatch.setattr(IN, "all_insights", lambda s, d: [])
    IN.ranked(settings, TODAY + timedelta(days=8))  # the finding went away
    monkeypatch.setattr(IN, "all_insights", lambda s, d: [IN.Insight(**card.__dict__)])
    assert IN.ranked(settings, TODAY + timedelta(days=20))[0].days_left == 7  # back after a gap: new again


def test_pattern_gate_drops_chance_gaps_and_keeps_real_ones():
    from lares.lifestyle import patterns as P

    def weeks(pairs):
        return [P.Week(f"2026-{i // 4 + 1:02d}-{i % 4 * 7 + 1:02d}", sleep_h=x, mood=y) for i, (x, y) in enumerate(pairs)]

    real = [(6.0 + (i % 2) * 2, 2.8 + (i % 2) * 1.2 + (i % 3) * 0.05) for i in range(16)]
    c = P.compare(weeks(real), "sleep_h", "mood")
    assert c and c["chance"] <= P.MAX_P and c["high_is_better"]
    # same averages overall, but the gap points opposite ways in the two halves: not kept
    flip = [(6.0 + (i % 2) * 2, (3.0 + (i % 2) * 1.6) if i < 8 else (3.0 + ((i + 1) % 2) * 0.6)) for i in range(16)]
    assert P.compare(weeks(flip), "sleep_h", "mood") is None
    noise = [(6.0 + (i * 7 % 5) / 2, 3.0 + (i * 3 % 4) / 6) for i in range(16)]
    assert P.compare(weeks(noise), "sleep_h", "mood") is None


# ---------------------------------------------------------------- Get ready for everything in Coming up
def test_get_ready_covers_coming_up_within_windows(settings):
    from datetime import timedelta

    from lares import eventprep as EP
    from lares.upcoming import Event

    evs = [Event(TODAY + timedelta(days=2), "Health", "Annual physical appointment"),
           Event(TODAY + timedelta(days=5), "Travel", "Trip to Lisbon", "until Sat 26 Dec", "/reports/x.html",
                 TODAY + timedelta(days=13)),
           Event(TODAY + timedelta(days=1), "Finance", "StreamBox renews", "$15.99 monthly", "/finance/recurring"),
           Event(TODAY + timedelta(days=20), "Documents", "Driver license expires"),
           Event(TODAY + timedelta(days=9), "Travel", "Trip to Kyoto"),  # outside its 7-day window
           Event(TODAY + timedelta(days=2), "People", "Sam's birthday")]
    items = EP.from_upcoming(settings, TODAY, vault=_NoVault(), events=evs)
    kinds = {p.title: p for p in items}
    assert set(kinds) == {"Annual physical appointment", "Trip to Lisbon", "StreamBox renews",
                          "Driver license expires", "Sam's birthday"}
    assert ("Visit pack", "/prep/visit") in kinds["Annual physical appointment"].links
    assert any("expires" in n and "months" in n for n in kinds["Trip to Lisbon"].notes)
    assert any("Cancelling" in n for n in kinds["StreamBox renews"].notes)
    html = EP.panel(items, TODAY)
    assert "Get ready" in html and "Tomorrow" in html


class _Doc:
    def __init__(self, kind, title, expires_on):
        self.kind, self.title, self.expires_on = kind, title, expires_on


class _NoVault:
    def list(self):
        return [_Doc("passport", "Passport", (TODAY.replace(year=TODAY.year + 1, month=3)).isoformat())]


def test_visit_pack_lists_flags_and_medicines_without_advice(settings):
    from lares import eventprep as EP

    pack = EP.visit_pack(settings, TODAY)
    assert pack["flags"] and all({"name", "value", "unit", "date"} <= set(f) for f in pack["flags"])
    html = EP.visit_pack_page(pack, TODAY)
    assert "Visit pack" in html and "doesn't interpret" in html and "data-print" in html
    for word in ("diagnos", "increase your", "stop taking", "dose"):
        assert word not in html.lower().replace("doesn't interpret", "")
    c = _client(settings)
    r = c.get("/prep/visit")
    assert r.status_code == 200 and "Results outside their range" in r.text


# ---------------------------------------------------------------- linked people, merchants, trips
def test_merchant_page_links_money_and_suggests_but_never_auto_merges(settings):
    from lares import entities as EN
    from lares.finance.ledger import Ledger

    led = Ledger.load(settings.ledger_path)
    idx = EN.merchant_index(settings, led, TODAY)
    assert idx and all(h.startswith("/linked/merchant/") for _, h, _ in idx)
    key = idx[0][1].rsplit("/", 1)[1]
    e = EN.merchant(settings, led, TODAY, key)
    assert e and e.links and all(lk.rule for lk in e.links) and "purchase" in e.facts[0]
    assert EN.maybe_same(["BLUE HERON", "BLUE HERON BISTRO", "SUNNY DAY CAFE"], []) == {
        "BLUE HERON": ["BLUE HERON BISTRO"], "BLUE HERON BISTRO": ["BLUE HERON"]}
    assert EN.maybe_same(["BLUE HERON", "BLUE HERON BISTRO"], [["BLUE HERON", "BLUE HERON BISTRO"]]) == {}


def test_merge_and_split_back_out(settings):
    from lares import entities as EN
    from lares.finance.ledger import Ledger

    led = Ledger.load(settings.ledger_path)
    keys = list(EN.merchant_groups(settings, led, TODAY))
    a, b = keys[0], keys[1]
    n_b = len(EN.merchant_groups(settings, led, TODAY)[b])
    EN.merge(settings, a, b)
    groups = EN.merchant_groups(settings, led, TODAY)
    assert a not in groups and len(groups[b]) > n_b
    assert any(f.startswith("Includes ") for f in EN.merchant(settings, led, TODAY, EN.slug(b)).facts)
    EN.unmerge(settings, a)
    assert a in EN.merchant_groups(settings, led, TODAY)
    with pytest.raises(ValueError):
        EN.merge(settings, a, a)


def test_person_page_counts_journal_days_without_quoting(settings):
    from lares import entities as EN

    people = EN.people_index(settings)
    assert people
    sam = EN.person(settings, TODAY, "sam")
    assert sam is not None and sam.facts
    for lk in sam.links:
        if lk.source == "Journal":
            assert lk.text.startswith("Mentioned on") and lk.href == "/journal"
    assert EN.person(settings, TODAY, "nobody-here") is None


def test_linked_pages_and_actions(settings):
    c = _client(settings)
    idx = c.get("/linked")
    assert idx.status_code == 200 and "Merchants" in idx.text and "/linked/merchant/" in idx.text
    href = re.search(r"href='(/linked/merchant/[^']+)'", idx.text).group(1)
    page = c.get(href)
    assert page.status_code == 200 and "Across your life" in page.text and "Related" in page.text
    assert c.get("/linked/merchant/not-a-merchant").status_code == 404
    tok = _csrf(c.get("/").text)
    r = c.post("/linked/not-same", data={"csrf": tok, "a": "X ONE", "b": "X TWO"}, follow_redirects=False)
    assert r.status_code == 303 and "Kept" in r.headers["location"]
    r = c.post("/linked/merge", data={"csrf": "wrong", "other": "A", "into": "B"}, follow_redirects=False)
    assert r.status_code in (400, 403)


# ---------------------------------------------------------------- self-checking goals and experiments
def test_goal_words_become_measures():
    from lares import goalcheck as GC

    cases = {"3 workouts": ("workouts", 3, ""), "work out 4 times": ("workouts", 4, ""),
             "journal 5 days": ("journal", 5, ""), "journal every day": ("journal", 7, ""),
             "sleep 7.5 hours a night": ("sleep", 7.5, ""), "8k steps": ("steps", 8000, ""),
             "dining under $100": ("spend", 100, "dining"), "spend under $300": ("spend", 300, ""),
             "guitar 90 min": ("practice", 90, "guitar"), "practice guitar 2 hours": ("practice", 120, "guitar"),
             "call Mom": ("person", 1, "mom"), "see Sam this weekend": ("person", 1, "sam")}
    for text, (kind, target, what) in cases.items():
        m = GC.parse(text, {"guitar"})
        assert m is not None and (m.kind, m.target, m.what) == (kind, target, what), text
    assert GC.parse("finish the tax forms", {"guitar"}) is None
    assert GC.parse("reading 30 min", {"guitar"}) is None  # not a tracked hobby


def test_goals_tick_themselves_and_stay_plain_otherwise(settings):
    from lares import goalcheck as GC
    from lares.finance.ledger import Ledger

    led = Ledger.load(settings.ledger_path)
    goals = [{"id": "a", "text": "0 workouts", "done": False}, {"id": "b", "text": "finish taxes", "done": False},
             {"id": "c", "text": "spend under $1", "done": False}, {"id": "d", "text": "guitar 1 min", "done": True}]
    out = {g["id"]: g for g in GC.annotate(settings, goals, TODAY, led)}
    assert out["a"]["auto"] and "workouts" in out["a"]["progress"]
    assert out["b"]["progress"] == "" and not out["b"]["auto"]
    assert out["d"]["done"]  # a hand tick is kept
    from lares.intel_page import goals_panel

    html = goals_panel(list(out.values()), "tok")
    assert "met by your data" in html and "Try an experiment" in html


def test_experiment_compares_before_and_during(settings, monkeypatch):
    from datetime import timedelta

    from lares import experiments as EX
    from lares.lifestyle import patterns as P

    monday = TODAY - timedelta(days=TODAY.weekday())
    x = EX.start(settings, "No phone after 10pm", "sleep_h", 2, monday - timedelta(weeks=2))
    assert x.start == (monday - timedelta(weeks=2)).isoformat()
    rows = [P.Week((monday - timedelta(weeks=i)).isoformat(), sleep_h=(7.4 if i <= 2 else 6.5)) for i in range(6, 0, -1)]
    monkeypatch.setattr(P, "weekly_rows", lambda s, t, w=16: rows)
    r = EX.result(settings, x, TODAY)
    assert r["status"] == "done" and r["during_weeks"] == 2 and r["before_weeks"] == 2
    assert "better" in r["text"] and "not proof" in r["text"]
    with pytest.raises(ValueError):
        EX.start(settings, "", "sleep_h", 2, TODAY)
    with pytest.raises(ValueError):
        EX.start(settings, "x", "weight", 2, TODAY)
    with pytest.raises(ValueError):
        EX.start(settings, "x", "mood", 6, TODAY)


def test_experiments_page_start_and_stop(settings):
    from lares import experiments as EX

    c = _client(settings)
    page = c.get("/experiments")
    assert page.status_code == 200 and "Number to watch" in page.text
    r = c.post("/experiments", data={"csrf": _csrf(page.text), "title": "Walk after lunch", "metric": "steps",
                                     "weeks": "3"}, follow_redirects=False)
    assert r.status_code == 303 and "Started" in r.headers["location"]
    x = EX.load(settings)[0]
    assert x.title == "Walk after lunch" and x.weeks == 3
    assert "Walk after lunch" in c.get("/").text
    r = c.post("/experiments", data={"csrf": _csrf(page.text), "do": "stop", "id": x.id}, follow_redirects=False)
    assert EX.load(settings)[0].stopped
