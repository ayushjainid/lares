"""Weekly digest: one page built from the Today collectors, one count-only notification."""

import stat
from datetime import date
from types import SimpleNamespace

from lares import digest as D
from lares import notify as N

TODAY = date(2026, 12, 13)


def test_digest_page_matches_today(settings):
    from lares import today as T

    d = D.write(settings, TODAY)
    text = d.path.read_text()
    t = T.build(settings, TODAY)
    assert d.path.name == "digest-2026-12-13.md" and stat.S_IMODE(d.path.stat().st_mode) == 0o600
    assert d.attention == len(t.section(T.NOW)) + len(t.section(T.WEEK)) > 0
    assert text.startswith("# Your week: Sunday 13 December 2026") and "## Needs you" in text
    for i in t.section(T.NOW)[:3]:
        assert i.title in text
    assert '"digest_written"' in settings.audit_log_path.read_text()


def test_digest_notification_has_count_only(settings):
    n = N.render("weekly_digest", 7)
    assert n.body == "7 item(s) to look at this week. Open Today for the digest." and n.title == "Your week in Lares"


def test_weekly_command_sends_one_digest_notification(settings, monkeypatch):
    from lares import cli

    sent = []
    monkeypatch.setattr(N, "send", lambda s, kind, n=None, **k: sent.append(kind) or True)
    monkeypatch.setattr(cli, "_settings", lambda args: settings)
    monkeypatch.setattr("lares.mcp_finance.default_today", lambda: TODAY)
    cli.cmd_report_weekly(SimpleNamespace(notify=True))
    assert "weekly_digest" in sent and not {"weekly_finance", "weekly_lifestyle", "health_flag"} & set(sent)
    assert (settings.reports_dir / "digest-2026-12-13.md").exists()
    sent.clear()
    object.__setattr__(settings.notify, "digest", False)
    cli.cmd_report_weekly(SimpleNamespace(notify=True))
    assert "weekly_finance" in sent and "weekly_digest" not in sent


def test_latest_digest_on_reports_page(broker):
    from starlette.testclient import TestClient

    from lares.broker.approval_app import create_app

    D.write(broker.settings, TODAY)
    c = TestClient(create_app(broker), base_url="http://127.0.0.1")
    page = c.get("/reports/digest")
    assert page.status_code == 200 and "Your week" in page.text
