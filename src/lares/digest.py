"""The weekly digest: one page that pulls the week together, and one notification that points to it.

Built by code from the same collectors as the Today page, so the numbers always match it. The page
(reports/digest-YYYY-MM-DD.md) stays on the Mac and is read over Tailscale; the notification only
says how many items there are, never what they are.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

from . import today as T
from .config import Settings


@dataclass
class Digest:
    path: Path
    attention: int  # items in "needs you" and "this week"


def render(settings: Settings, today: date, vault=None) -> tuple[str, int]:
    t = T.build(settings, today, vault=vault)
    now, week = t.section(T.NOW), t.section(T.WEEK)
    out = [f"# Your week: {today:%A %d %B %Y}", ""]
    out.append(f"{len(now)} thing(s) need you and {len(week)} to look at this week."
               if now or week else "Nothing needs you this week. Enjoy it.")

    def block(title: str, items: list[T.Item]) -> None:
        if not items:
            return
        out.extend(["", f"## {title}"])
        for i in items:
            out.append(f"- **{i.area}**: {i.title}" + (f" ({i.detail})" if i.detail else ""))

    block("Needs you", now)
    block("This week", week)
    progress = T.momentum(settings, today)
    if progress:
        out.extend(["", "## Momentum"])
        out += [f"- **{p.area}**: {p.label}: {p.value}" + (f" ({p.note})" if p.note else "") for p in progress]
    try:
        from .lifestyle.patterns import patterns

        found = patterns(settings, today)["patterns"][:3]
    except Exception:  # noqa: BLE001 - patterns are optional; never block the digest
        found = []
    if found:
        out.extend(["", "## Patterns", *[f"- {p['text']}" for p in found],
                    "", "_Weeks compared with each other: what tends to go together, not causes._"])
    if t.errors:
        out.extend(["", "Couldn't check: " + "; ".join(t.errors)])
    out.extend(["", "_Computed on your Mac from the same data as the Today page._"])
    return "\n".join(out) + "\n", len(now) + len(week)


def write(settings: Settings, today: date, vault=None) -> Digest:
    text, n = render(settings, today, vault)
    settings.reports_dir.mkdir(parents=True, exist_ok=True)
    path = settings.reports_dir / f"digest-{today.isoformat()}.md"
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)
    from .audit import AuditLog

    AuditLog(settings.audit_log_path).append("digest", "digest_written", items=n)
    return Digest(path, n)
