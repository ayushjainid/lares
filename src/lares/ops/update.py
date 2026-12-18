"""`lares update`: bring the Mac's checkout up to date with main, safely.

1. Refuse if the checkout has uncommitted changes or isn't on main.
2. Fetch and show the incoming commits; stop unless the owner confirms.
3. Fast-forward only (never merges or rewrites), `uv sync --frozen`, run the test suite.
4. If tests fail, go back to the previous commit and re-sync, so the services keep running
   known-good code. Otherwise reload the services.
Every step is audited (commit ids only).
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from ..audit import AuditLog

Runner = Callable[[list[str], Path], subprocess.CompletedProcess]


def _run(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=900)


class UpdateError(RuntimeError):
    pass


@dataclass
class UpdatePlan:
    current: str
    target: str
    commits: list[str] = field(default_factory=list)

    @property
    def up_to_date(self) -> bool:
        return self.current == self.target


def repo_root(start: Path) -> Path:
    for p in [start, *start.parents]:
        if (p / ".git").exists() and (p / "pyproject.toml").exists():
            return p
    raise UpdateError("not inside the Lares git checkout")


def plan(root: Path, run: Runner = _run, branch: str = "main") -> UpdatePlan:
    def git(*args):
        r = run(["git", *args], root)
        if r.returncode != 0:
            raise UpdateError(f"git {' '.join(args)} failed: {r.stderr.strip()[-300:]}")
        return r.stdout.strip()

    if git("rev-parse", "--abbrev-ref", "HEAD") != branch:
        raise UpdateError(f"the checkout isn't on {branch}; switch with `git switch {branch}` first")
    dirty = [ln for ln in git("status", "--porcelain", "--untracked-files=no").splitlines() if ln.strip()]
    if dirty:
        raise UpdateError("the checkout has uncommitted changes; commit or stash them first")
    git("fetch", "--quiet", "origin", branch)
    current, target = git("rev-parse", "HEAD"), git("rev-parse", f"origin/{branch}")
    r = run(["git", "merge-base", "--is-ancestor", "HEAD", f"origin/{branch}"], root)
    if r.returncode != 0:
        raise UpdateError(f"local {branch} has commits that aren't on GitHub; resolve that by hand")
    commits = git("log", "--format=%h %s", f"HEAD..origin/{branch}").splitlines() if current != target else []
    return UpdatePlan(current, target, commits)


def apply(root: Path, p: UpdatePlan, audit: AuditLog, reload_services: Callable[[], None] | None,
          run: Runner = _run, log: Callable[[str], None] = print) -> bool:
    def step(cmd: list[str]) -> subprocess.CompletedProcess:
        log("$ " + " ".join(cmd))
        return run(cmd, root)

    audit.append("update", "update_started", current=p.current[:12], target=p.target[:12])
    if step(["git", "merge", "--ff-only", p.target]).returncode != 0:
        audit.append("update", "update_failed", stage="merge")
        raise UpdateError("fast-forward failed; nothing changed")
    ok = step(["uv", "sync", "--frozen"]).returncode == 0
    tests = step(["uv", "run", "pytest", "-q", "-x", "-m", "not e2e"]) if ok else None
    if not ok or tests.returncode != 0:
        log("tests failed after updating; going back to the previous version")
        step(["git", "reset", "--keep", p.current])
        step(["uv", "sync", "--frozen"])
        audit.append("update", "update_rolled_back", target=p.target[:12], stage="sync" if not ok else "tests")
        if tests is not None:
            log(tests.stdout[-1500:])
        return False
    if reload_services:
        reload_services()
    audit.append("update", "update_done", now=p.target[:12])
    return True
