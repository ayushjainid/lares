"""`lares services`: run the Lares processes as macOS launchd agents.

Each job runs as the user who installs it (run it from your runtime user, never from
the build user), binds to 127.0.0.1 only, logs to data_dir/logs, and gets a minimal
environment: just LARES_DATA_DIR, HOME and a fixed PATH. Secrets stay in the Keychain.
"""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ..config import Settings

PREFIX = "com.lares."
REPO_ROOT = Path(__file__).resolve().parents[3]
PATH = "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"

Runner = Callable[[list[str]], subprocess.CompletedProcess]


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True)


@dataclass(frozen=True)
class Job:
    name: str
    args: list[str]
    keep_alive: bool = True
    calendar: dict[str, int] | None = None  # launchd StartCalendarInterval
    interval: int | None = None  # launchd StartInterval, seconds

    @property
    def label(self) -> str:
        return PREFIX + self.name


def default_jobs(settings: Settings, bin_dir: Path | None = None) -> list[Job]:
    bin_dir = bin_dir or Path(sys.prefix) / "bin"
    lares, fava = str(bin_dir / "lares"), str(bin_dir / "fava")
    jobs = [
        Job("mcp-finance", [lares, "mcp", "finance", "--http", "127.0.0.1:8701"]),
        Job("mcp-splitwise", [lares, "mcp", "splitwise", "--http", "127.0.0.1:8702"]),
        Job("mcp-health", [lares, "mcp", "health", "--http", "127.0.0.1:8703"]),
        Job("mcp-lifestyle", [lares, "mcp", "lifestyle", "--http", "127.0.0.1:8705"]),
        Job("mcp-memory", [lares, "mcp", "memory", "--http", "127.0.0.1:8707"]),
        Job("approval", [lares, "broker", "serve"]),
        Job("chat", [lares, "chat", "serve"]),
        Job("fava", [fava, "-H", "127.0.0.1", "-p", "5001", str(settings.ledger_path)]),
        Job("weekly-report", [lares, "report", "weekly", "--notify"], keep_alive=False,
            calendar={"Weekday": 0, "Hour": 18, "Minute": 0}),
        Job("inbox", [lares, "inbox", "run"], keep_alive=False, interval=900),
        Job("selfcheck", [lares, "selfcheck"], keep_alive=False, interval=1800),
        Job("brief", [lares, "brief", "--notify"], keep_alive=False, calendar={"Hour": 6, "Minute": 30}),
        # written ahead so the evening view opens at once (no notice; it's there when you look)
        Job("brief-evening", [lares, "brief", "--evening"], keep_alive=False,
            calendar={"Hour": int(settings.today.evening_starts.split(":")[0]),
                      "Minute": int(settings.today.evening_starts.split(":")[1])}),
    ]
    if (settings.data_dir / "documents" / "recipients.txt").exists():
        jobs.append(Job("mcp-documents", [lares, "mcp", "documents", "--http", "127.0.0.1:8704"]))
    if settings.gateway.enabled:
        jobs.append(Job("mcp-gateway", [lares, "mcp", "gateway", "--http", "127.0.0.1:8706"]))
    if settings.health.receiver_enabled:
        jobs.append(Job("health-receiver", [lares, "health", "receiver"]))
    if settings.fitness.hevy_enabled:
        jobs.append(Job("fitness-sync", [lares, "fitness", "sync"], keep_alive=False, interval=3600))
    if settings.finance.simplefin_sync != "off":
        cmd = [lares, "finance", "sync"] + (["--balances-only"] if settings.finance.simplefin_sync == "balances" else [])
        jobs.append(Job("bank-sync", cmd, keep_alive=False, calendar={"Hour": 6, "Minute": 15}))
    if settings.trips.enabled:
        jobs.append(Job("trips", [lares, "life", "trips", "--prepare", "--notify"], keep_alive=False,
                        calendar={"Hour": 7, "Minute": 30}))
    if settings.standardnotes.enabled:
        jobs.append(Job("journal-sync", [lares, "journal", "sn-sync"], keep_alive=False, interval=1800))
    if settings.mood.model:
        jobs.append(Job("mood-read", [lares, "journal", "read-moods"], keep_alive=False,
                        calendar={"Hour": 22, "Minute": 30}))
    if settings.chat.learn:
        jobs.append(Job("chat-learn", [lares, "chat", "learn"], keep_alive=False, interval=1800))
    if settings.email.enabled:
        jobs.append(Job("email-sync", [lares, "email", "sync"], keep_alive=False, interval=1800))
    if settings.calendar.google:
        jobs.append(Job("calendar-sync", [lares, "calendar", "sync"], keep_alive=False, interval=1800))
    if settings.readwise.enabled:
        jobs.append(Job("readwise-sync", [lares, "readwise", "sync"], keep_alive=False, interval=6 * 3600))
    if settings.obsidian.vault and settings.obsidian.wiki_folder:
        jobs.append(Job("wiki-compile", [lares, "wiki", "compile"], keep_alive=False,
                        calendar={"Hour": 2, "Minute": 45}))
    if settings.semantic.model:
        jobs.append(Job("semantic-index", [lares, "index", "rebuild"], keep_alive=False,
                        calendar={"Hour": 3, "Minute": 15}))
    if settings.backup.repositories:
        jobs.append(Job("backup", [lares, "backup", "run"], keep_alive=False,
                        calendar={"Hour": 2, "Minute": 30}))
        jobs.append(Job("backup-check", [lares, "backup", "check"], keep_alive=False,
                        calendar={"Weekday": 0, "Hour": 4, "Minute": 0}))
    if settings.heartbeat.enabled:
        # scheduled jobs report how they ended; services are covered by the machine ping
        jobs = [Job(j.name, [lares, "heartbeat", "wrap", j.name, "--", *j.args], j.keep_alive, j.calendar, j.interval)
                if not j.keep_alive else j for j in jobs]
        jobs.append(Job("heartbeat", [lares, "heartbeat", "ping"], keep_alive=False,
                        interval=settings.heartbeat.interval_minutes * 60))
    return jobs


def plist_for(job: Job, settings: Settings) -> dict:
    logs = settings.logs_dir
    p: dict = {
        "Label": job.label,
        "ProgramArguments": job.args,
        "EnvironmentVariables": {
            "LARES_DATA_DIR": str(settings.data_dir),
            "HOME": str(Path.home()),
            "PATH": PATH,
        },
        "WorkingDirectory": str(settings.data_dir),
        "StandardOutPath": str(logs / f"{job.name}.log"),
        "StandardErrorPath": str(logs / f"{job.name}.log"),
        "Umask": 0o077,
        "ProcessType": "Background",
    }
    if job.calendar:
        p["StartCalendarInterval"] = job.calendar
    elif job.interval:
        p["StartInterval"] = job.interval
        p["RunAtLoad"] = True
    else:
        p["RunAtLoad"] = True
        p["KeepAlive"] = job.keep_alive
        p["ThrottleInterval"] = 10
    return p


def check_installable(settings: Settings) -> None:
    if settings.secret_backend != "keychain":  # noqa: S105 (backend name)
        raise SystemExit("services need secret_backend = \"keychain\"; dev env-var secrets don't reach launchd jobs.")
    try:
        settings.data_dir.relative_to(REPO_ROOT)
    except ValueError:
        return
    raise SystemExit("LARES_DATA_DIR points inside the repo (fixtures). Services are for your real data folder.")


def install(settings: Settings, agents_dir: Path, *, load: bool = True, runner: Runner = _run,
            jobs: list[Job] | None = None) -> list[Path]:
    jobs = jobs if jobs is not None else default_jobs(settings)
    agents_dir.mkdir(parents=True, exist_ok=True)
    settings.logs_dir.mkdir(parents=True, exist_ok=True)
    written = []
    domain = f"gui/{os.getuid()}"
    for job in jobs:
        path = agents_dir / f"{job.label}.plist"
        if load and path.exists():
            runner(["launchctl", "bootout", f"{domain}/{job.label}"])
        with open(path, "wb") as fh:
            plistlib.dump(plist_for(job, settings), fh)
        os.chmod(path, 0o600)
        written.append(path)
        if load:
            r = runner(["launchctl", "bootstrap", domain, str(path)])
            if r.returncode != 0:
                raise SystemExit(f"launchctl bootstrap failed for {job.label}: {r.stderr.strip()}")
    return written


def uninstall(agents_dir: Path, *, runner: Runner = _run) -> list[str]:
    removed = []
    domain = f"gui/{os.getuid()}"
    for path in sorted(agents_dir.glob(f"{PREFIX}*.plist")):
        label = path.stem
        runner(["launchctl", "bootout", f"{domain}/{label}"])
        path.unlink()
        removed.append(label)
    return removed


def status(agents_dir: Path, *, runner: Runner = _run) -> list[tuple[str, str]]:
    out = []
    domain = f"gui/{os.getuid()}"
    for path in sorted(agents_dir.glob(f"{PREFIX}*.plist")):
        label = path.stem
        r = runner(["launchctl", "print", f"{domain}/{label}"])
        if r.returncode != 0:
            out.append((label, "not loaded"))
            continue
        fields = dict(line.strip().split(" = ", 1) for line in r.stdout.splitlines()
                      if " = " in line and line.startswith("\t") and not line.startswith("\t\t"))
        state = fields.get("state", "?")
        pid = fields.get("pid")
        last = fields.get("last exit code")
        out.append((label, state + (f" (pid {pid})" if pid else "") + (f", last exit {last}" if last else "")))
    return out
