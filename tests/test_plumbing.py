"""Plumbing: notifications, weekly report, reports page, data-folder bootstrap, launchd, backups."""

import json
import plistlib
import shutil
import sqlite3
import stat
import subprocess
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from lares import notify as N
from lares.audit import AuditLog
from lares.broker.approval_app import create_app
from lares.config import BackupConfig, NotifyConfig, load_settings
from lares.finance.importer import load_rules
from lares.finance.ledger import Ledger
from lares.finance.report import write_weekly
from lares.ops import backup as B
from lares.ops import launchd as L
from lares.ops.bootstrap import init_data_dir

from .conftest import TODAY

TOPIC = "https://ntfy.sh/q7Zr2kLmVx9pWb4nTs8yHc"


def audit_events(settings):
    path = settings.audit_log_path
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


# ---------------------------------------------------------------- notifications

def test_notice_text_is_fixed_and_count_only():
    n = N.render("split_pending", 2)
    assert n.body == "2 split proposal(s) waiting for your approval."
    with pytest.raises(N.NotifyError):
        N.render("split_pending", "$64.30 to Alex")  # free text can never reach a notice
    with pytest.raises(N.NotifyError):
        N.render("anything the model likes")


def test_ntfy_sends_only_fixed_text(settings):
    seen = []

    def handler(req: httpx.Request):
        seen.append(req)
        return httpx.Response(200)

    s = replace(settings, notify=NotifyConfig("ntfy", TOPIC, "https://node-a.example.ts.net:8443/"))
    assert N.send(s, "weekly_finance", 3, transport=httpx.MockTransport(handler))
    req = seen[0]
    assert str(req.url) == TOPIC
    assert req.content == b"Your weekly finance report is ready (3 item(s) to look at)."
    assert req.headers["Title"] == "Weekly finance report"
    assert req.headers["Click"] == "https://node-a.example.ts.net:8443/"
    assert audit_events(s)[-1]["event"] == "notify_sent"


@pytest.mark.parametrize("url", ["https://ntfy.sh/short", "http://ntfy.example.com/q7Zr2kLmVx9pWb4nTs8yHc"])
def test_ntfy_refuses_guessable_or_plaintext_urls(settings, url):
    def handler(req):  # must never be reached
        raise AssertionError("request sent")

    s = replace(settings, notify=NotifyConfig("ntfy", url))
    assert N.send(s, "test", transport=httpx.MockTransport(handler)) is False
    assert audit_events(s)[-1]["event"] == "notify_failed"


def test_delivery_failure_never_raises(settings):
    def handler(req):
        raise httpx.ConnectError("offline")

    s = replace(settings, notify=NotifyConfig("ntfy", TOPIC))
    assert N.send(s, "test", transport=httpx.MockTransport(handler)) is False


def test_backend_none_sends_nothing(settings):
    assert N.send(settings, "test") is False


def test_propose_split_sends_count_only_notice(broker, ledger, monkeypatch):
    import anyio
    from mcp.client import Client

    from lares import mcp_splitwise

    calls = []
    monkeypatch.setattr(mcp_splitwise, "notify", lambda s, kind, count, audit=None: calls.append((kind, count)))
    txn = next(t for t in ledger.transactions if t.payee.startswith("BLUE HERON"))
    server = mcp_splitwise.build_splitwise_server(broker)

    async def go():
        async with Client(server) as c:
            await c.call_tool("propose_split", {"transaction_id": txn.id, "friend": "Alex T."})

    anyio.run(go)
    assert calls == [("split_pending", 1)]


# ---------------------------------------------------------------- weekly report

def test_weekly_report(ledger, tmp_path):
    r = write_weekly(ledger, TODAY, tmp_path)
    text = r.path.read_text()
    assert r.path.name == "finance-weekly-2026-12-13.md"
    assert stat.S_IMODE(r.path.stat().st_mode) == 0o600
    assert "Expenses:Shopping: $649.00 of $150.00" in text
    assert "possible duplicate" in text and "IRONWORKS GYM" in text
    assert not any(0xE0000 <= ord(ch) <= 0xE007F for ch in text)  # hidden tag characters stripped
    assert r.attention_items >= 5


def test_reports_page(broker, ledger):
    write_weekly(ledger, TODAY, broker.settings.reports_dir)
    c = TestClient(create_app(broker), base_url="http://127.0.0.1")
    assert "finance-weekly-2026-12-13" in c.get("/reports").text
    page = c.get("/reports/finance-weekly-2026-12-13.md")
    assert page.status_code == 200 and "<b>over</b>" in page.text
    assert "<script" not in page.text.replace('<script src="/static/passkey.js"></script>', "").replace('<script src="/static/shell.js" defer></script>', "").replace("<script src=/static/session.js defer></script>", "")
    for bad in ("/reports/..%2Fconfig.toml", "/reports/config.toml", "/reports/x.md"):
        assert c.get(bad).status_code == 404


def test_reports_page_needs_owner(broker):
    b = broker
    b.settings = replace(b.settings, approval=replace(b.settings.approval, owner_login="me@example.com"))
    c = TestClient(create_app(b), base_url="http://127.0.0.1")
    assert c.get("/reports").status_code == 403
    assert c.get("/reports", headers={"tailscale-user-login": "me@example.com"}).status_code == 200


# ---------------------------------------------------------------- bootstrap

def test_init_creates_loadable_skeleton_and_never_overwrites(tmp_path):
    root = tmp_path / "LifeData"
    r = init_data_dir(root)
    assert "finance/main.beancount" in r.created and "config.toml" in r.created
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    assert stat.S_IMODE((root / "config.toml").stat().st_mode) == 0o600
    s = load_settings(root)
    assert s.secret_backend in ("keychain", "env")  # env may be forced by the test environment
    ledger = Ledger.load(s.ledger_path)
    assert ledger.errors == [] and ledger.transactions == []
    assert "checking" in load_rules(s.import_rules_path).profiles

    (root / "finance/main.beancount").write_text("; mine\n")
    r2 = init_data_dir(root)
    assert r2.created == [] and "finance/main.beancount" in r2.kept
    assert (root / "finance/main.beancount").read_text() == "; mine\n"


# ---------------------------------------------------------------- launchd

def real_settings(tmp_path, monkeypatch):
    monkeypatch.delenv("LARES_SECRET_BACKEND", raising=False)
    root = tmp_path / "LifeData"
    init_data_dir(root)
    return load_settings(root)


def test_launchd_plists(tmp_path, monkeypatch):
    s = real_settings(tmp_path, monkeypatch)
    agents = tmp_path / "LaunchAgents"
    paths = L.install(s, agents, load=False, jobs=L.default_jobs(s, Path("/opt/lares/.venv/bin")))
    names = sorted(p.name for p in paths)
    assert names == ["com.lares.approval.plist", "com.lares.brief-evening.plist", "com.lares.brief.plist", "com.lares.chat-learn.plist", "com.lares.chat.plist", "com.lares.fava.plist", "com.lares.inbox.plist", "com.lares.mcp-finance.plist",
                     "com.lares.mcp-health.plist", "com.lares.mcp-lifestyle.plist", "com.lares.mcp-memory.plist", "com.lares.mcp-splitwise.plist", "com.lares.selfcheck.plist",
                     "com.lares.weekly-report.plist"]
    fin = plistlib.loads((agents / "com.lares.mcp-finance.plist").read_bytes())
    assert fin["ProgramArguments"] == ["/opt/lares/.venv/bin/lares", "mcp", "finance", "--http", "127.0.0.1:8701"]
    assert set(fin["EnvironmentVariables"]) == {"LARES_DATA_DIR", "HOME", "PATH"}
    assert fin["Umask"] == 0o077 and fin["KeepAlive"] is True
    weekly = plistlib.loads((agents / "com.lares.weekly-report.plist").read_bytes())
    assert weekly["StartCalendarInterval"] == {"Weekday": 0, "Hour": 18, "Minute": 0}
    assert "KeepAlive" not in weekly
    for p in paths:
        assert stat.S_IMODE(p.stat().st_mode) == 0o600
        assert "SECRET" not in p.read_text()


def test_launchd_backup_job_only_when_configured(tmp_path, monkeypatch):
    s = real_settings(tmp_path, monkeypatch)
    assert "backup" not in [j.name for j in L.default_jobs(s)]
    s2 = replace(s, backup=BackupConfig(repositories=("/Volumes/X/restic",)))
    assert "backup" in [j.name for j in L.default_jobs(s2)]


def test_launchd_refuses_fixtures_and_env_secrets(settings, tmp_path, monkeypatch):
    with pytest.raises(SystemExit):
        L.check_installable(settings)  # env secret backend
    s = replace(settings, secret_backend="keychain", data_dir=L.REPO_ROOT / "fixtures" / "data")
    with pytest.raises(SystemExit):
        L.check_installable(s)


def test_launchd_load_and_status_use_launchctl(tmp_path, monkeypatch):
    s = real_settings(tmp_path, monkeypatch)
    cmds = []

    def runner(cmd):
        cmds.append(cmd)
        out = "\tstate = running\n\tpid = 4242\n\t\tnested = x\n" if cmd[1] == "print" else ""
        return subprocess.CompletedProcess(cmd, 0, out, "")

    agents = tmp_path / "LaunchAgents"
    L.install(s, agents, runner=runner)
    assert [c[1] for c in cmds].count("bootstrap") == 14
    assert ("com.lares.approval", "running (pid 4242)") in L.status(agents, runner=runner)
    assert len(L.uninstall(agents, runner=runner)) == 14 and not list(agents.glob("*.plist"))


# ---------------------------------------------------------------- backups

@pytest.fixture
def backup_settings(settings, monkeypatch):
    monkeypatch.setenv("LARES_SECRET_RESTIC_PASSWORD", "test-only-password")
    monkeypatch.setattr(B, "restic_bin", lambda: "/usr/local/bin/restic")
    return replace(settings, backup=BackupConfig(repositories=("/Volumes/LifeBackup/restic",)))


def test_stage_databases_is_consistent_copy(tmp_path):
    db = tmp_path / "broker" / "broker.db"
    db.parent.mkdir()
    con = sqlite3.connect(db)
    con.execute("pragma journal_mode=wal")
    con.execute("create table t(x)")
    con.executemany("insert into t values (?)", [(i,) for i in range(100)])
    con.commit()
    staged = B.stage_databases(tmp_path)
    con.close()
    assert staged == [tmp_path / ".backup-staging" / "broker" / "broker.db.bak"]
    assert sqlite3.connect(staged[0]).execute("select count(*) from t").fetchone() == (100,)


def test_backup_run_commands(backup_settings):
    calls = []

    def runner(cmd, env):
        calls.append((cmd, env))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    res = B.run_backup(backup_settings, runner)
    assert [r.ok for r in res] == [True]
    (backup_cmd, env), (forget_cmd, _) = calls
    assert backup_cmd[1:3] == ["backup", str(backup_settings.data_dir)]
    assert "*.db" in backup_cmd and str(backup_settings.logs_dir) in backup_cmd
    assert forget_cmd[1:3] == ["forget", "--prune"]
    assert env["RESTIC_REPOSITORY"] == "/Volumes/LifeBackup/restic"
    assert "test-only-password" not in " ".join(backup_cmd + forget_cmd)  # never on the command line
    assert set(env) <= {"PATH", "HOME", "RESTIC_REPOSITORY", "RESTIC_PROGRESS_FPS", "RESTIC_PASSWORD"}
    assert audit_events(backup_settings)[-1]["event"] == "backup_run"


def test_keychain_mode_uses_password_command(backup_settings, monkeypatch):
    import lares.broker.secrets as S

    monkeypatch.setattr(S, "get_secret", lambda s, name: "x" if name == B.RESTIC_PASSWORD else None)
    env = B.restic_env(replace(backup_settings, secret_backend="keychain"), "/Volumes/X")
    assert "RESTIC_PASSWORD" not in env
    assert env["RESTIC_PASSWORD_COMMAND"].startswith("/usr/bin/security find-generic-password -s lares")


def test_b2_needs_keys(backup_settings):
    with pytest.raises(B.BackupError, match="b2_account_id"):
        B.restic_env(backup_settings, "b2:bucket:lares")


def _fake_restore(source: Path, corrupt: bool = False):
    def runner(cmd, env):
        if cmd[1] == "restore":
            target = Path(cmd[cmd.index("--target") + 1]) / str(source).lstrip("/")
            shutil.copytree(source, target)
            if corrupt:
                (target / "finance" / "main.beancount").write_text("2026-01-01 open Broken\n  nonsense\n")
        return subprocess.CompletedProcess(cmd, 0, "", "")
    return runner


def test_restore_drill_passes_and_cleans_up(backup_settings):
    AuditLog(backup_settings.audit_log_path).append("test", "seed")
    res = B.restore_drill(backup_settings, _fake_restore(backup_settings.data_dir))
    assert res[0].ok, res[0].checks
    assert any("audit chain: OK" in c for c in res[0].checks)


def test_restore_drill_catches_a_broken_ledger(backup_settings):
    res = B.restore_drill(backup_settings, _fake_restore(backup_settings.data_dir, corrupt=True))
    assert not res[0].ok


def test_no_repositories_configured(settings):
    with pytest.raises(B.BackupError, match="no backup repositories"):
        B.run_backup(settings, lambda c, e: None)


def _ok_runner(calls):
    def runner(cmd, env):
        calls.append((cmd, env))
        return subprocess.CompletedProcess(cmd, 0, "", "")
    return runner


def test_append_only_repo_is_never_pruned_nightly(backup_settings):
    repo = backup_settings.backup.repositories[0]
    s = replace(backup_settings, backup=replace(backup_settings.backup, append_only=(repo,)))
    calls = []
    assert [r.ok for r in B.run_backup(s, _ok_runner(calls))] == [True]
    assert [c[1] for c, _ in calls] == ["backup"]  # no forget/prune with the Mac's key


def test_prune_uses_admin_credentials_for_that_run_only(backup_settings):
    calls = []
    r = B.prune(backup_settings, backup_settings.backup.repositories[0], {"B2_ACCOUNT_KEY": "admin-only"},
                _ok_runner(calls))
    assert r.ok and [c[1] for c, _ in calls] == ["unlock", "forget"]
    assert all(env["B2_ACCOUNT_KEY"] == "admin-only" for _, env in calls)
    assert "admin-only" not in " ".join(" ".join(c) for c, _ in calls)
    assert "admin-only" not in backup_settings.audit_log_path.read_text()
    with pytest.raises(B.BackupError):
        B.prune(backup_settings, "/Volumes/Other", {}, _ok_runner([]))


def test_weekly_check_rotates_through_twelfths(backup_settings):
    from datetime import date as _d

    calls = []
    B.check(backup_settings, _ok_runner(calls), today=_d(2026, 12, 15))
    first = calls[-1][0][-1]
    B.check(backup_settings, _ok_runner(calls), today=_d(2026, 12, 22))
    assert first.startswith("--read-data-subset=") and first.endswith("/12") and calls[-1][0][-1] != first
    subsets = {B.week_subset(_d(2026, 1, 5) + __import__("datetime").timedelta(weeks=w)) for w in range(12)}
    assert len(subsets) == 12
    assert audit_events(backup_settings)[-1]["event"] == "backup_check"


def test_append_only_must_be_a_configured_repository(tmp_path):
    from lares.config import ConfigError, load_settings

    d = tmp_path / "data"
    d.mkdir()
    (d / "config.toml").write_text('[backup]\nrepositories = ["/Volumes/A"]\nappend_only = ["b2:x:y"]\n')
    with pytest.raises(ConfigError, match="append_only"):
        load_settings(d)


def test_restore_drill_on_another_mac_finds_the_original_path(backup_settings, tmp_path):
    other = replace(backup_settings, data_dir=tmp_path / "restore-test")
    other.data_dir.mkdir()
    res = B.restore_drill(other, _fake_restore(backup_settings.data_dir))
    assert res[0].ok, res[0].checks
