"""Preventive care and refills: your own schedule, due dates by code, bookings from email, no advice."""

from datetime import date

import pytest

from lares.health import care as C

TODAY = date(2026, 12, 13)


def test_schedule_from_fixture(settings):
    r = C.schedule(settings.care_path, settings.health_db_path, TODAY)
    by = {i["name"]: i for i in r["items"]}
    assert by["Eye exam"]["status"] == "overdue" and by["Eye exam"]["due"] == "2026-11-02"
    assert by["Atorvastatin"]["status"] == "due_soon" and by["Atorvastatin"]["days_left"] == 4
    assert by["Dental cleaning"]["due"] == "2026-12-20" and by["Annual physical"]["status"] == "ok"
    assert r["items"][0]["name"] == "Eye exam"  # overdue first
    assert "clinician" in r["note"]


def test_recorded_visits_and_bookings(settings):
    from lares.dev.fake_imap import sample_mailbox
    from lares.mail.store import parse

    C.record(settings.health_db_path, "checkup", "Eye exam", date(2026, 12, 10))
    C.record(settings.health_db_path, "refill", "Atorvastatin", date(2026, 12, 12))
    mails = [parse(raw) for raw in sample_mailbox().messages.values()]  # Harbor Dental, appointment Jan 6, 2027
    by = {i["name"]: i for i in C.schedule(settings.care_path, settings.health_db_path, TODAY, mails)["items"]}
    assert by["Eye exam"]["status"] == "ok" and by["Eye exam"]["due"] == "2028-12-10"
    assert by["Atorvastatin"]["due"] == "2027-01-11"
    assert by["Dental cleaning"]["status"] == "booked" and by["Dental cleaning"]["booked_for"] == "2027-01-06"


def test_bad_or_missing_file(tmp_path):
    assert C.schedule(tmp_path / "none.toml", tmp_path / "h.db", TODAY)["items"] == []
    bad = tmp_path / "care.toml"
    bad.write_text('[[checkup]]\nname = "X"\nevery_months = 0\n')
    with pytest.raises(C.CareError):
        C.load(bad)
    bad.write_text('[[refill]]\nname = "Y"\n')
    with pytest.raises(C.CareError):
        C.load(bad)
    never = tmp_path / "c2.toml"
    never.write_text('[[checkup]]\nname = "Skin check"\nevery_months = 12\n')
    assert C.schedule(never, tmp_path / "h.db", TODAY)["items"][0]["status"] == "never_recorded"
    assert C.add_months(date(2026, 8, 31), 6) == date(2027, 2, 28)


def test_today_tool_and_cli(settings, monkeypatch, capsys):
    from types import SimpleNamespace

    from lares import cli
    from lares import today as T
    from lares.mcp_health import build_health_server
    from tests.test_mcp import call

    items = {i.title: i for i in T.build(settings, TODAY).items if i.area == "Health"}
    assert items["Refill Atorvastatin"].section == T.WEEK and items["Refill Atorvastatin"].detail == "due Thu 17 Dec"
    assert "Book: Eye exam" in items and "Book: Dental cleaning" in items
    assert T.build(settings, date(2026, 12, 16)).section(T.NOW)  # refill a day away moves to Needs you
    r = call(build_health_server(settings, today=lambda: TODAY), "get_care_schedule").structured_content
    assert len(r["items"]) == 4
    monkeypatch.setattr(cli, "_settings", lambda a: settings)
    monkeypatch.setenv("LARES_TODAY", TODAY.isoformat())
    cli.cmd_care(SimpleNamespace(sub="done", name="eye exam", refill=False, date="2026-12-11"))
    assert "Recorded Eye exam on 2026-12-11" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.cmd_care(SimpleNamespace(sub="done", name="Flu shot", refill=False, date=None))
