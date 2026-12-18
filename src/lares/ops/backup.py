"""`lares backup`: encrypted, versioned backups of the data folder with restic.

- The restic repository password lives in the Keychain ("restic_password") and is read
  by restic itself through RESTIC_PASSWORD_COMMAND, so it never appears in a process list.
- SQLite databases are copied with SQLite's online-backup API before each run, so a
  snapshot never captures a half-written database.
- `restore-drill` restores the latest snapshot to a private temporary folder, checks the
  ledger loads and the audit log's hash chain verifies, then deletes the copy.
- Append-only repositories ([backup] append_only): the key on this Mac can add snapshots but not
  delete, so malware running as you can't wipe the offsite copy. Nightly runs skip pruning there;
  `lares backup prune` prunes with an admin key typed in for that run only, never stored.
- `check` reads a different twelfth of the data each week, so every pack is read once a quarter.
"""

from __future__ import annotations

import os
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from .. import db as dbmod
from ..audit import AuditLog
from ..config import Settings

STAGING = ".backup-staging"
RESTIC_PASSWORD = "restic_password"  # noqa: S105 (Keychain item name, not a secret)
B2_ID, B2_KEY = "b2_account_id", "b2_account_key"
LIVE_DB_EXCLUDES = ("*.db", "*.db-wal", "*.db-shm", "*.sqlite", "*.sqlite-wal", "*.sqlite-shm")

Runner = Callable[[list[str], dict[str, str]], subprocess.CompletedProcess]


class BackupError(RuntimeError):
    pass


def _run(cmd: list[str], env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, env=env, capture_output=True, text=True)


def restic_bin() -> str:
    found = shutil.which("restic") or ("/opt/homebrew/bin/restic" if Path("/opt/homebrew/bin/restic").exists() else None)
    if not found:
        raise BackupError("restic is not installed: brew install restic")
    return found


def restic_env(settings: Settings, repo: str) -> dict[str, str]:
    from ..broker.secrets import get_secret

    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(Path.home()),
           "RESTIC_REPOSITORY": repo, "RESTIC_PROGRESS_FPS": "0"}
    if settings.secret_backend == "keychain":  # noqa: S105 (backend name)
        if not get_secret(settings, RESTIC_PASSWORD):
            raise BackupError("no restic password in the Keychain: run `lares backup set-password` first")
        env["RESTIC_PASSWORD_COMMAND"] = f"/usr/bin/security find-generic-password -s lares -a {RESTIC_PASSWORD} -w"
    else:
        pw = get_secret(settings, RESTIC_PASSWORD)
        if not pw:
            raise BackupError("set LARES_SECRET_RESTIC_PASSWORD for the env secret backend")
        env["RESTIC_PASSWORD"] = pw
    if repo.startswith("b2:"):
        acct, key = get_secret(settings, B2_ID), get_secret(settings, B2_KEY)
        if not (acct and key):
            raise BackupError("B2 repository needs b2_account_id and b2_account_key in the Keychain")
        env["B2_ACCOUNT_ID"], env["B2_ACCOUNT_KEY"] = acct, key
    return env


def set_password(settings: Settings) -> str:
    from ..broker.secrets import get_secret, set_secret

    if get_secret(settings, RESTIC_PASSWORD):
        raise BackupError("a restic password already exists; replacing it would lock you out of old backups")
    pw = secrets.token_urlsafe(32)
    set_secret(settings, RESTIC_PASSWORD, pw)
    return pw


def stage_databases(data_dir: Path) -> list[Path]:
    """Consistent copies of every SQLite database into data_dir/.backup-staging/<path>.bak.

    The live files are excluded from the snapshot (they may be mid-write); the .bak copies
    are taken with SQLite's online-backup API and are always consistent."""
    staging = data_dir / STAGING
    if staging.exists():
        shutil.rmtree(staging)
    out = []
    for db in sorted(data_dir.rglob("*")):
        if db.suffix not in (".db", ".sqlite") or STAGING in db.parts or not db.is_file():
            continue
        dst = staging / (str(db.relative_to(data_dir)) + ".bak")
        dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        src = dbmod.connect(db, row=False)  # same key as the live file: the snapshot stays encrypted
        try:
            dest = dbmod.connect(dst, row=False) if not dbmod.is_plaintext(db) else sqlite3.connect(dst)
            with dest:
                src.backup(dest)
            dest.close()
        finally:
            src.close()
        os.chmod(dst, 0o600)
        out.append(dst)
    return out


@dataclass
class RunResult:
    repo: str
    ok: bool
    detail: str = ""


@dataclass
class DrillResult:
    repo: str
    ok: bool
    checks: list[str] = field(default_factory=list)


def _restic(settings: Settings, repo: str, args: list[str], runner: Runner) -> subprocess.CompletedProcess:
    return runner([restic_bin(), *args], restic_env(settings, repo))


def init_repos(settings: Settings, runner: Runner = _run) -> list[RunResult]:
    results = []
    for repo in _repos(settings):
        r = _restic(settings, repo, ["init"], runner)
        exists = "already" in (r.stderr or "") and "exist" in (r.stderr or "")
        results.append(RunResult(repo, r.returncode == 0 or exists, (r.stderr or r.stdout).strip()[-300:]))
    return results


def run_backup(settings: Settings, runner: Runner = _run) -> list[RunResult]:
    audit = AuditLog(settings.audit_log_path)
    stage_databases(settings.data_dir)
    excludes = [x for pat in LIVE_DB_EXCLUDES for x in ("--exclude", pat)]
    results = []
    for repo in _repos(settings):
        b = _restic(settings, repo, ["backup", str(settings.data_dir), "--tag", "lares", "--one-file-system",
                                      *excludes, "--exclude", str(settings.logs_dir)], runner)
        ok = b.returncode == 0
        if ok and repo not in settings.backup.append_only:
            k = settings.backup
            f = _restic(settings, repo, ["forget", "--prune", "--keep-daily", str(k.keep_daily),
                                         "--keep-weekly", str(k.keep_weekly), "--keep-monthly", str(k.keep_monthly)],
                        runner)
            ok = f.returncode == 0
            b = f if not ok else b
        results.append(RunResult(repo, ok, (b.stderr if not ok else "").strip()[-300:]))
        audit.append("backup", "backup_run", repository=_redact(repo), ok=ok)
    return results


def week_subset(today: date) -> str:
    """This week's twelfth of the pack files: all of them are read over 12 weeks."""
    return f"{today.isocalendar().week % 12 + 1}/12"


def check(settings: Settings, runner: Runner = _run, subset: str | None = None,
          today: date | None = None) -> list[RunResult]:
    subset = subset or week_subset(today or date.today())
    audit = AuditLog(settings.audit_log_path)
    results = []
    for repo in _repos(settings):
        r = _restic(settings, repo, ["check", f"--read-data-subset={subset}"], runner)
        results.append(RunResult(repo, r.returncode == 0, (r.stderr or "").strip()[-300:]))
        audit.append("backup", "backup_check", repository=_redact(repo), subset=subset, ok=r.returncode == 0)
    return results


def prune(settings: Settings, repo: str, admin_env: dict[str, str], runner: Runner = _run) -> RunResult:
    """Forget old snapshots and prune, with credentials given for this run only (append-only repos)."""
    if repo not in _repos(settings):
        raise BackupError("not one of the configured repositories")
    env = {**restic_env(settings, repo), **admin_env}
    k = settings.backup
    u = runner([restic_bin(), "unlock"], env)  # stale locks the append-only key couldn't remove
    f = runner([restic_bin(), "forget", "--prune", "--keep-daily", str(k.keep_daily), "--keep-weekly",
                str(k.keep_weekly), "--keep-monthly", str(k.keep_monthly)], env)
    ok = u.returncode == 0 and f.returncode == 0
    AuditLog(settings.audit_log_path).append("backup", "backup_prune", repository=_redact(repo), ok=ok)
    return RunResult(repo, ok, ((f.stderr or u.stderr) if not ok else "").strip()[-300:])


def snapshots(settings: Settings, runner: Runner = _run) -> list[RunResult]:
    return [RunResult(repo, (r := _restic(settings, repo, ["snapshots", "--compact"], runner)).returncode == 0,
                      r.stdout.strip() or r.stderr.strip()) for repo in _repos(settings)]


def restore_drill(settings: Settings, runner: Runner = _run) -> list[DrillResult]:
    from ..audit import AuditLog as _Audit
    from ..finance.ledger import Ledger

    out = []
    for repo in _repos(settings):
        tmp = Path(tempfile.mkdtemp(prefix="lares-drill-"))
        os.chmod(tmp, 0o700)
        res = DrillResult(repo, False)
        try:
            r = _restic(settings, repo, ["restore", "latest", "--tag", "lares", "--target", str(tmp)], runner)
            if r.returncode != 0:
                res.checks.append(f"restore failed: {r.stderr.strip()[-200:]}")
                out.append(res)
                continue
            root = _restored_root(tmp, settings.data_dir)
            ledger_path = root / "finance" / "main.beancount"
            if not ledger_path.exists():
                res.checks.append("ledger missing from snapshot")
                out.append(res)
                continue
            ledger = Ledger.load(ledger_path)
            res.checks.append(f"ledger loads: {len(ledger.transactions)} transactions, {len(ledger.errors)} errors")
            audit_path = root / "audit" / "audit.jsonl"
            audit_ok = True
            if audit_path.exists():
                v = _Audit(audit_path).verify()
                audit_ok = v.ok
                res.checks.append(f"audit chain: {'OK' if v.ok else 'BROKEN'} ({v.records} records)")
            res.ok = not ledger.errors and audit_ok
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        out.append(res)
    return out


def _restored_root(tmp: Path, data_dir: Path) -> Path:
    """The data folder inside a restore. On another Mac (the quarterly drill) the snapshot holds the
    original folder's path, not this one's, so fall back to the one folder with a ledger in it."""
    same = tmp / str(data_dir).lstrip("/")
    if (same / "finance" / "main.beancount").exists():
        return same
    found = sorted(tmp.glob("**/finance/main.beancount"))
    return found[0].parent.parent if len(found) == 1 else same


def _repos(settings: Settings) -> tuple[str, ...]:
    if not settings.backup.repositories:
        raise BackupError("no backup repositories configured: add [backup] repositories to config.toml")
    return settings.backup.repositories


def _redact(repo: str) -> str:
    return repo.split(":")[0] + ":…" if ":" in repo and not repo.startswith("/") else repo
