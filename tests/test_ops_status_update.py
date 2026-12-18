import dataclasses
import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from lares.audit import AuditLog
from lares.config import BackupConfig
from lares.ops.status import collect, last_events, render
from lares.ops.update import UpdateError, UpdatePlan, apply, plan

from .conftest import TODAY

NOW = datetime(2026, 12, 13, 18, 0, tzinfo=UTC)


def by_name(st):
    return {c.name: c for c in st.checks}


# ------------------------------------------------------------------ status

def test_status_on_fixtures_is_calm(settings):
    st = collect(settings, TODAY, now=NOW, service_states=None)
    c = by_name(st)
    assert c["backup"].level == "off" and c["hevy_sync"].level == "off"
    assert c["audit"].level == "ok"
    assert "services" not in c  # not queried
    assert "Lares status" in render(st)


def test_status_flags_failed_backup_and_down_service(settings):
    s = dataclasses.replace(settings, backup=BackupConfig(repositories=("/Volumes/X/restic",)))
    AuditLog(s.audit_log_path).append("backup", "backup_run", repository="/Volumes/X/restic", ok=False)
    st = collect(s, TODAY, now=datetime.now(UTC),
                 service_states=[("com.lares.mcp-finance", "running"), ("com.lares.approval", "not loaded")])
    c = by_name(st)
    assert c["backup"].level == "alert"
    assert c["services"].level == "alert" and "approval" in c["services"].detail
    assert st.worst == "alert"


def test_status_staleness_levels(settings):
    s = dataclasses.replace(settings, backup=BackupConfig(repositories=("/r",)),
                            fitness=dataclasses.replace(settings.fitness, hevy_enabled=True))
    AuditLog(s.audit_log_path).append("backup", "backup_run", repository="/r", ok=True)
    c = by_name(collect(s, TODAY, now=datetime.now(UTC) + timedelta(days=3)))
    assert c["backup"].level == "warn"  # 3 days > 2-day limit
    assert c["hevy_sync"].level == "warn" and "never" in c["hevy_sync"].detail
    c = by_name(collect(s, TODAY, now=datetime.now(UTC) + timedelta(days=10)))
    assert c["backup"].level == "alert"


def test_status_counts_pending_approvals(settings, broker, ledger):
    from lares.broker.service import SplitRequest

    from .test_broker import dinner

    broker.propose(SplitRequest(dinner(ledger).id, "Alex T."))
    st = collect(settings, TODAY, now=NOW)
    assert st.pending.get("splits") == 1 and by_name(st)["approvals"].level == "warn"


def test_status_detects_broken_audit_chain(settings):
    log = AuditLog(settings.audit_log_path)
    log.append("x", "a")
    log.append("x", "b")
    lines = settings.audit_log_path.read_text().splitlines()
    rec = json.loads(lines[-1])
    rec["event"] = "tampered"
    lines[-1] = json.dumps(rec)
    settings.audit_log_path.write_text("\n".join(lines) + "\n")
    assert by_name(collect(settings, TODAY, now=NOW))["audit"].level == "alert"


def test_last_events_reads_newest(tmp_path):
    log = AuditLog(tmp_path / "a.jsonl")
    log.append("backup", "backup_run", ok=False)
    log.append("backup", "backup_run", ok=True)
    assert last_events(tmp_path / "a.jsonl", {"backup_run"})["backup_run"]["details"]["ok"] is True
    assert last_events(tmp_path / "missing.jsonl", {"x"}) == {}


def test_status_cli_exit_code(settings, monkeypatch, capsys, tmp_path):
    from lares import cli

    monkeypatch.setenv("LARES_DATA_DIR", str(settings.data_dir))
    with pytest.raises(SystemExit) as e:
        cli.main(["status", "--json", "--agents-dir", str(tmp_path)])
    out = json.loads(capsys.readouterr().out)
    assert e.value.code in (0, 1) and out["overall"] in ("ok", "warn")
    assert {c["name"] for c in out["checks"]} >= {"backup", "bank_import", "audit"}


# ------------------------------------------------------------------ update

class FakeGit:
    """Scripted runner: answers git/uv commands and records them."""

    def __init__(self, *, branch="main", dirty="", head="aaa", remote="bbb", ancestor=True, tests_ok=True):
        self.calls: list[list[str]] = []
        self.branch, self.dirty, self.head, self.remote = branch, dirty, head, remote
        self.ancestor, self.tests_ok = ancestor, tests_ok

    def __call__(self, cmd, cwd):
        self.calls.append(cmd)
        out, rc = "", 0
        match cmd[:3]:
            case ["git", "rev-parse", "--abbrev-ref"]:
                out = self.branch
            case ["git", "status", _]:
                out = self.dirty
            case ["git", "rev-parse", "HEAD"]:
                out = self.head
            case ["git", "rev-parse", _]:
                out = self.remote
            case ["git", "merge-base", _]:
                rc = 0 if self.ancestor else 1
            case ["git", "log", _]:
                out = "bbb Add a feature"
            case ["uv", "run", "pytest"]:
                rc = 0 if self.tests_ok else 1
                out = "1 failed" if rc else "ok"
        return subprocess.CompletedProcess(cmd, rc, out, "")


def test_update_plan_happy(tmp_path):
    p = plan(tmp_path, FakeGit())
    assert p.current == "aaa" and p.target == "bbb" and p.commits == ["bbb Add a feature"] and not p.up_to_date


@pytest.mark.parametrize("kw, msg", [({"branch": "feat/x"}, "isn't on main"),
                                     ({"dirty": " M src/x.py"}, "uncommitted"),
                                     ({"ancestor": False}, "aren't on GitHub")])
def test_update_plan_refuses(tmp_path, kw, msg):
    with pytest.raises(UpdateError, match=msg):
        plan(tmp_path, FakeGit(**kw))


def test_update_up_to_date(tmp_path):
    assert plan(tmp_path, FakeGit(remote="aaa")).up_to_date


def test_update_apply_success_reloads(tmp_path):
    run, reloaded = FakeGit(), []
    log = AuditLog(tmp_path / "audit.jsonl")
    ok = apply(tmp_path, UpdatePlan("aaa", "bbb"), log, lambda: reloaded.append(1), run, log=lambda _: None)
    assert ok and reloaded == [1]
    assert ["git", "merge", "--ff-only", "bbb"] in run.calls
    assert not any(c[:2] == ["git", "reset"] for c in run.calls)
    assert last_events(tmp_path / "audit.jsonl", {"update_done"})


def test_update_apply_rolls_back_on_test_failure(tmp_path):
    run, reloaded = FakeGit(tests_ok=False), []
    log = AuditLog(tmp_path / "audit.jsonl")
    ok = apply(tmp_path, UpdatePlan("aaa", "bbb"), log, lambda: reloaded.append(1), run, log=lambda _: None)
    assert not ok and reloaded == []
    assert ["git", "reset", "--keep", "aaa"] in run.calls
    assert last_events(tmp_path / "audit.jsonl", {"update_rolled_back"})


def test_update_never_uses_destructive_git(tmp_path):
    src = Path(__file__).resolve().parents[1] / "src" / "lares" / "ops" / "update.py"
    text = src.read_text()
    for bad in ("--hard", "push", "--force", "rebase", "clean -"):
        assert bad not in text


@pytest.mark.parametrize("state, down", [("running (pid 4242)", False), ("running", False),
                                         ("not running, last exit 0", False), ("not running", False),
                                         ("not loaded", True), ("not running, last exit 78", True),
                                         ("waiting, last exit 1", True)])
def test_service_down_parsing(state, down):
    from lares.ops.status import service_down

    assert service_down(state) is down
