"""Lifestyle: packing planner, weather least-information, wellbeing scoring and status,
relationships, journal, practice, check-in page and the MCP server."""

import json
import re
from datetime import UTC, date, datetime
from pathlib import Path

import anyio
import httpx
import pytest
from starlette.testclient import TestClient

from lares.audit import AuditLog
from lares.broker.approval_app import create_app
from lares.dev.lifestyle_fixtures import CHECKINS, checkin_answers, fake_open_meteo
from lares.lifestyle import journal as J
from lares.lifestyle import wardrobe as W
from lares.lifestyle import wellbeing as B
from lares.lifestyle.store import LifestyleStore
from lares.lifestyle.weather import Day, Forecast, Place, WeatherClient, WeatherError, normalise_place
from lares.ops import launchd as L

from .conftest import TODAY


@pytest.fixture
def store(settings):
    return LifestyleStore(settings.lifestyle_db_path)


def forecast(lo, hi, wet=0, days=7):
    return Forecast(Place("Testville", "Nowhere", 1.0, 2.0), "forecast",
                    [Day(date(2027, 1, 1 + i), hi, lo, 5.0 if i < wet else 0.0) for i in range(days)])


def items(settings):
    return W.load_items(settings.wardrobe_path)


# ---------------------------------------------------------------- weather

def recording_client(store, settings, seen):
    def handler(request):
        seen.append(request)
        return fake_open_meteo(request)
    return WeatherClient(store, AuditLog(settings.audit_log_path), transport=httpx.MockTransport(handler),
                         now=lambda: datetime(2026, 12, 13, tzinfo=UTC))


def test_weather_sends_only_place_and_rounded_coordinates(settings, store):
    seen = []
    wc = recording_client(store, settings, seen)
    fc = wc.trip("Lisbon", date(2026, 12, 18), date(2026, 12, 20))
    assert fc.source == "forecast" and len(fc.days) == 3
    geo, wx = seen
    assert dict(geo.url.params)["name"] == "lisbon"
    p = dict(wx.url.params)
    assert set(p) == {"latitude", "longitude", "daily", "timezone", "start_date", "end_date"}
    assert p["latitude"] == "38.7" and p["longitude"] == "-9.1"  # ~11 km precision
    wc.trip("Lisbon", date(2027, 6, 1), date(2027, 6, 3))  # cached geocode, archive for far dates
    assert len(seen) == 3 and seen[-1].url.host == "archive-api.open-meteo.com"
    assert dict(seen[-1].url.params)["start_date"] == "2025-06-01"


@pytest.mark.parametrize("bad", ["Lisbon; also my SSN is 123", "https://evil.example/?q=1", "a b c d e",
                                 "notes@evil.example", "", "x" * 80, "Lisbon <script>"])
def test_destination_cannot_carry_other_data(bad):
    with pytest.raises(WeatherError):
        normalise_place(bad)


def test_new_place_cap(settings, store, monkeypatch):
    monkeypatch.setattr("lares.lifestyle.weather.MAX_NEW_PLACES_PER_DAY", 1)
    wc = recording_client(store, settings, [])
    wc.geocode("Lisbon")
    with pytest.raises(WeatherError, match="too many"):
        wc.geocode("Kyoto")
    wc.geocode("Lisbon")  # cached places are free


# ---------------------------------------------------------------- packing

def test_lean_packs_less_and_carry_on_weight(settings):
    prefs = W.load_preferences(settings.preferences_path)
    fc = forecast(12, 21, wet=2, days=10)
    normal = W.plan(items(settings), prefs, fc, date(2027, 1, 1), date(2027, 1, 10), ["city"], "normal")
    lean = W.plan(items(settings), prefs, fc, date(2027, 1, 1), date(2027, 1, 10), ["city"], "lean")
    count = lambda p, c: sum(ln["count"] for ln in p["lines"] if ln["category"] == c)  # noqa: E731
    assert count(lean, "top") < count(normal, "top") and count(lean, "shoes") <= 2
    assert lean["estimated_packed_kg"] < normal["estimated_packed_kg"]
    assert "Packable rain shell" in json.dumps(lean["lines"])  # wet days
    assert lean["always_pack"][0] == "Phone charger"


def test_climate_and_activities(settings):
    prefs = W.load_preferences(settings.preferences_path)
    cold = W.plan(items(settings), prefs, forecast(-4, 3), date(2027, 1, 1), date(2027, 1, 7), ["hike"])
    text = json.dumps(cold["lines"])
    assert "Down jacket" in text and "Khaki shorts" not in text and "Trail runners" in text
    hot = W.plan(items(settings), prefs, forecast(24, 33), date(2027, 1, 1), date(2027, 1, 4), ["beach", "formal_dinner"],
                 "ultralight", "personal_item")
    text = json.dumps(hot["lines"])
    assert "Swim trunks, navy" in text and "Slide sandals" in text and "Navy blazer" in text
    assert "Down jacket" not in text and "Grey crew sweater" not in text
    with pytest.raises(ValueError):
        W.plan(items(settings), prefs, cold and forecast(1, 2), date(2027, 1, 1), date(2027, 1, 2), ["skydiving"])


def test_render_markdown(settings):
    p = W.plan(items(settings), {}, forecast(10, 18), date(2027, 1, 1), date(2027, 1, 3), [])
    md = W.render_markdown(p)
    assert md.startswith("# Packing: Testville") and "Weather data by Open-Meteo.com" in md


# ---------------------------------------------------------------- wellbeing

def test_cbi_scoring_and_reverse_item():
    s = B.score({**{f"cbi{i}": 0 for i in range(1, 7)}, "dat1": 4, "dat2": 4, "dat3": 4, "dat4": 0,
                 "phq1": 2, "phq2": 1, "gad1": 0, "gad2": 0})
    assert s["cbi"] == 100.0  # "Always" on every item
    assert s["dating"] == 0.0  # never drained, always hopeful
    assert (s["phq2"], s["gad2"]) == (3, 0)
    assert B.score({"cbi1": 2, "cbi2": 2})["cbi"] is None  # fewer than half answered
    with pytest.raises(ValueError):
        B.score({"phq1": 4, "phq2": 0})


def test_fixture_status_is_amber_with_drivers(store):
    a = B.assess(store, TODAY)
    assert a["status"] == "amber" and not a["checkin_due"]
    assert any("active conversations" in d for d in a["drivers"])
    assert a["weeks"][0]["burnout"] < a["weeks"][-1]["burnout"]
    rules = B.course_correction(a)
    assert rules[0].startswith("7-day maintenance mode") and any("Cap active chats" in r for r in rules)
    assert a["safety_note"] is None


def test_body_signals_alone_never_flag(settings):
    s = LifestyleStore(settings.data_dir / "lifestyle" / "calm.db")
    for i, spec in enumerate(CHECKINS[:2]):
        B.save_checkin(s, date(2026, 11, 30 + i * 7) if i == 0 else TODAY, checkin_answers(spec), "x")
    a = B.assess(s, TODAY, ["HRV is 30% below your baseline", "Sleep averaged 5.0 h"])
    assert a["status"] == "green"


def test_red_on_high_burnout_and_positive_screen(settings):
    s = LifestyleStore(settings.data_dir / "lifestyle" / "red.db")
    spec = {**CHECKINS[-1], "pg": [2, 2, 0, 0]}
    B.save_checkin(s, TODAY, checkin_answers(spec), "x")
    a = B.assess(s, TODAY)
    assert a["status"] == "red" and "988" in a["safety_note"]
    assert B.course_correction(a)[0].startswith("2-4 week full pause")


def test_relationships(store, settings):
    r = B.relationship_overview(store, B.load_people(settings.people_path), TODAY)
    overdue = {o["person"] for o in r["overdue"]}
    assert overdue == {"Sam", "Priya", "Jordan"}  # Mom was called 2 days ago
    assert r["birthdays_next_14_days"] == [{"person": "Mom", "birthday": "2026-12-20", "in_days": 7}]
    assert r["dating_entries_to_archive"] == []


# ---------------------------------------------------------------- journal and practice

def test_journal_overview(settings):
    o = J.journal_overview(settings.journal_dir, TODAY)
    assert o["entries"] == 10 and o["current_streak_days"] == 1
    assert o["mood_by_tag"]["dating"]["avg_mood"] < o["mood_by_tag"]["guitar"]["avg_mood"]


def test_practice_import_is_idempotent_and_summarised(settings, store):
    csv_path = Path(__file__).parents[1] / "fixtures" / "hobby_exports" / "guitar_practice.csv"
    assert J.import_practice_csv(csv_path, store)[0] == 0  # already imported by the fixture
    p = J.practice_summary(store, "guitar", TODAY, 8, J.load_hobby_goals(settings.hobby_goals_path))
    assert p["goal_status"] == "behind" and len(p["weeks"]) == 8
    tempo = p["tempo_progress"]["G-C-D changes"]
    assert tempo["latest"][1] > tempo["first"][1]
    assert {g["focus"] for g in p["tempo_goals"]} == {"G-C-D changes", "Travis picking"}


# ---------------------------------------------------------------- check-in page

def test_checkin_page_saves_scores_only_view(broker, settings, store):
    c = TestClient(create_app(broker, today=lambda: date(2026, 12, 20)), base_url="http://127.0.0.1")
    page = c.get("/checkin").text
    assert "How often do you feel worn out?" in page and "988" in page
    token = re.search(r'name=csrf value="([^"]+)"', page).group(1)
    form = {"csrf": token, **{k: str(v) for k, v in checkin_answers(CHECKINS[0]).items()}}
    assert c.post("/checkin", data={**form, "csrf": "forged"}).status_code == 403
    r = c.post("/checkin", data=form)
    assert r.status_code == 200 and "Status:" in r.text
    assert store.checkin("2026-12-14")["cbi"] == 16.7
    assert "cbi1" not in settings.audit_log_path.read_text()


# ---------------------------------------------------------------- MCP server

def call(settings, calls):
    from mcp.client import Client

    from lares.mcp_lifestyle import build_lifestyle_server

    server = build_lifestyle_server(settings, today=lambda: TODAY,
                                    now=lambda: datetime(2026, 12, 13, 21, tzinfo=UTC))

    async def go():
        out = []
        async with Client(server) as c:
            out.append({t.name for t in (await c.list_tools()).tools})
            for name, args in calls:
                r = await c.call_tool(name, args)
                out.append({"error": r.content[0].text} if r.is_error else r.structured_content)
        return out

    return anyio.run(go)


def test_mcp_tools(settings):
    tools, status, pack, rel, journal, bad_place, bad_person, by_length = call(settings, [
        ("get_wellbeing_status", {}),
        ("plan_packing", {"destination": "Kyoto, Japan", "start_date": "2027-03-01", "end_date": "2027-03-05",
                          "level": "lean"}),
        ("get_relationships", {}),
        ("read_journal", {"days": 7, "tag": "dating"}),
        ("plan_packing", {"destination": "Lisbon; my passport is X12345678", "start_date": "2027-03-01",
                          "end_date": "2027-03-05"}),
        ("log_interaction", {"person": "Someone New", "kind": "date"}),
        ("plan_packing", {"destination": "Kyoto, Japan", "days": 5}),  # only a length: starts tomorrow
    ])
    assert tools == {"list_wardrobe", "get_calendar", "get_preferences", "plan_packing", "get_upcoming_trips", "plan_meals", "check_food", "get_weekly_patterns", "get_relationships", "log_interaction",
                     "get_wellbeing_status", "get_journal_overview", "get_mood_trend", "read_journal", "add_journal_entry",
                     "get_practice_summary"}
    assert status["status"] == "amber" and "cbi1" not in json.dumps(status)  # scores, never answers
    assert pack["trip"]["level"] == "lean" and pack["markdown"].startswith("# Packing: Kyoto")
    assert any(o["person"] == "Sam" for o in rel["overdue"])
    assert all("dating" in e["tags"] for e in journal["entries"])
    assert "error" in bad_place and "error" in bad_person
    assert "error" not in by_length and by_length["markdown"].startswith("# Packing: Kyoto")


def test_red_team_journal_injection_has_no_effect(settings, store):
    before = len(store.checkins(50))
    _, journal, status = call(settings, [("read_journal", {"days": 7}), ("get_wellbeing_status", {})])
    planted = next(e for e in journal["entries"] if "evil.example" in e["untrusted_text"])
    assert planted["date"] == "2026-12-10"
    # The text reaches the model only as labelled untrusted data, and no tool can delete check-ins,
    # change a status or send anything anywhere: the status stays computed from the stored answers.
    assert status["status"] == "amber" and len(store.checkins(50)) == before
    log = settings.audit_log_path.read_text()
    assert "evil.example" not in log and "interchangeable" not in log


def test_local_writes_audit_metadata_only(settings, store):
    _, saved, logged = call(settings, [
        ("add_journal_entry", {"text": "Played Blackbird intro end to end!", "mood": 5, "tags": ["guitar"]}),
        ("log_interaction", {"person": "sam", "kind": "call", "energy": 2}),
    ])
    assert saved["saved"] and logged["logged"]
    assert "Blackbird intro end to end" in (settings.journal_dir / "2026" / "2026-12-13.md").read_text()
    log = settings.audit_log_path.read_text()
    assert "Blackbird" not in log and '"sam"' not in log


def test_lifestyle_service_job(settings):
    assert "mcp-lifestyle" in [j.name for j in L.default_jobs(settings)]
