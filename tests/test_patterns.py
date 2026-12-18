"""Patterns across areas: weekly numbers compared by code; private because mood comes from the journal."""

from datetime import UTC, date, datetime, timedelta

from lares.lifestyle import patterns as P

TODAY = date(2026, 12, 16)  # a Wednesday: the current week is left out


def plant(settings, weeks=12):
    """Alternating weeks: rested (more sleep, fewer dates, better mood) and stretched."""
    import shutil

    from lares.health.store import HealthStore
    from lares.lifestyle import journal as J
    from lares.lifestyle.store import LifestyleStore

    for p in (settings.health_db_path, settings.lifestyle_db_path):
        p.unlink(missing_ok=True)
    shutil.rmtree(settings.journal_dir, ignore_errors=True)
    hs, ls = HealthStore(settings.health_db_path), LifestyleStore(settings.lifestyle_db_path)
    monday = TODAY - timedelta(days=TODAY.weekday())
    for i in range(1, weeks + 1):
        start = monday - timedelta(weeks=i)
        rested = i % 2 == 0
        for d in range(7):
            day = start + timedelta(days=d)
            hs.upsert_metric(day.isoformat(), "sleep_hours", 7.6 if rested else 6.1, "h", "test")
        for n in range(3 if rested else 1):
            hs.upsert_workout({"id": f"w{i}-{n}", "start_time": f"{start + timedelta(days=n)}T07:00:00Z"}, "test")
        J.append_entry(settings.journal_dir, start + timedelta(days=2), "A week.", 4 if rested else 2, None, [],
                       datetime(2026, 12, 1, tzinfo=UTC))
        ls.save_checkin(start.isoformat(), {}, {"cbi": 30 if rested else 62, "first_dates": 0 if rested else 2,
                                                 "repeat_dates": 1 if rested else 2, "active_chats": 2 if rested else 7},
                        "2026-12-01T00:00:00+00:00")


def test_weekly_rows_and_patterns(settings):
    plant(settings)
    r = P.patterns(settings, TODAY, 12)
    weeks = r["weeks"]
    assert len(weeks) == 12 and weeks[-1]["start"] == "2026-12-07"  # last complete week
    assert weeks[-1]["sleep_h"] == 6.1 and weeks[-1]["workouts"] == 1 and weeks[-1]["mood"] == 2.0
    assert weeks[-2]["burnout"] == 30 and weeks[-2]["dates"] == 1
    texts = {(p["driver"], p["outcome"]): p for p in r["patterns"]}
    sleep = texts[("sleep_h", "mood")]
    assert sleep["high_is_better"] and sleep["weeks"] == 12 and sleep["lag_weeks"] == 0
    assert sleep["text"].startswith("In weeks with more sleep (above 6.85 h a night), your mood was better: 4.0 vs 2.0")
    dates = P.compare([P.Week(**w) for w in weeks], "dates", "burnout")
    assert not dates["high_is_better"] and "worse" in dates["text"] and "62 vs 30" in dates["text"]
    assert len(r["patterns"]) <= 6 and "not what causes" in r["note"] and "diagnos" in r["note"]


def test_too_few_weeks_or_small_differences_give_nothing(settings):
    plant(settings, weeks=6)
    found = P.patterns(settings, TODAY, 12)["patterns"]
    assert [x for x in found if x["outcome"] != "spend"] == []  # spending comes from the full fixture ledger
    flat = [P.Week(f"w{i}", sleep_h=7 + (i % 2), mood=3.0 + 0.1 * (i % 2)) for i in range(10)]
    assert P.compare(flat, "sleep_h", "mood") is None  # 0.1 apart: below the 0.4 threshold
    lopsided = [P.Week(f"w{i}", sleep_h=7.0 if i else 9.0, mood=3.0) for i in range(10)]
    assert P.compare(lopsided, "sleep_h", "mood") is None  # only one week above the median


def test_tool_is_private_and_in_digest(settings):
    from lares import digest, privacy
    from lares.mcp_lifestyle import build_lifestyle_server
    from tests.test_mcp import call

    plant(settings)
    r = call(build_lifestyle_server(settings, today=lambda: TODAY), "get_weekly_patterns", {"weeks": 12})
    assert r.structured_content["patterns"]
    assert privacy.lockout_until(settings, datetime.now(UTC)) is not None  # cloud requests paused
    text, _ = digest.render(settings, TODAY)
    assert "## Patterns" in text and "more sleep" in text
