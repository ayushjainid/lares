"""Heartbeat pings: content-free, only when enabled, never raise; scheduled jobs report exit codes."""

import dataclasses
import subprocess

import httpx
import pytest

from lares.config import HeartbeatConfig
from lares.ops import heartbeat as H

KEY = "abcDEF123_-xyz"


def on(settings, monkeypatch):
    monkeypatch.setenv("LARES_SECRET_HEARTBEAT_PING_KEY", KEY)
    return dataclasses.replace(settings, heartbeat=HeartbeatConfig(enabled=True))


def recorder(status=200):
    seen = []

    def handle(req):
        seen.append(req)
        return httpx.Response(status)
    return seen, httpx.MockTransport(handle)


def test_url_is_fixed_and_content_free():
    assert H.ping_url(KEY, "lares-mac") == f"https://hc-ping.com/{KEY}/lares-mac?create=1"
    assert H.ping_url(KEY, "lares-backup", 3).endswith("/lares-backup/3?create=1")
    assert H.ping_url(KEY, "lares-mac", "fail").endswith("/lares-mac/fail?create=1")
    with pytest.raises(H.HeartbeatError):
        H.ping_url(KEY, "Lares Mac/../x")
    with pytest.raises(H.HeartbeatError):
        H.ping_url("short", "lares-mac")


def test_off_by_default_sends_nothing(settings):
    seen, t = recorder()
    assert H.ping(settings, "lares-mac", transport=t) is False and seen == []


def test_machine_ping_reports_down_services(settings, monkeypatch):
    s = on(settings, monkeypatch)
    seen, t = recorder()
    assert H.machine_ping(s, [("com.lares.chat", "running")], t)
    assert H.machine_ping(s, [("com.lares.chat", "not loaded")], t)
    assert [r.url.path for r in seen] == [f"/{KEY}/lares-mac", f"/{KEY}/lares-mac/fail"]
    assert all(r.method == "GET" and not r.content for r in seen)


def test_network_failure_never_raises(settings, monkeypatch):
    s = on(settings, monkeypatch)

    def boom(req):
        raise httpx.ConnectError("down")
    assert H.ping(s, "lares-mac", transport=httpx.MockTransport(boom)) is False


def test_wrap_runs_the_job_and_pings_its_exit_code(settings, monkeypatch):
    s = on(settings, monkeypatch)
    seen, t = recorder()
    code = H.wrap(s, "backup", ["restic"], t, runner=lambda cmd, check: subprocess.CompletedProcess(cmd, 2))
    assert code == 2 and seen[0].url.path == f"/{KEY}/lares-backup/2"


def test_launchd_wraps_scheduled_jobs_only_when_enabled(settings, monkeypatch, tmp_path):
    from lares.ops.launchd import default_jobs

    assert not any(j.name == "heartbeat" for j in default_jobs(settings, tmp_path))
    jobs = {j.name: j for j in default_jobs(on(settings, monkeypatch), tmp_path)}
    assert jobs["heartbeat"].interval == 300
    assert jobs["weekly-report"].args[1:4] == ["heartbeat", "wrap", "weekly-report"]
    assert "heartbeat" not in jobs["chat"].args  # services stay as they are
