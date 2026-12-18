"""Weekly health and fitness report (Markdown, stays on the Mac)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from ..fitness import analysis as F
from . import analysis as H
from .store import HealthStore

TIER_LABEL = {"critical": "CRITICAL", "out_of_range": "Out of range", "notable_change": "Notable change",
              "drift": "Drift"}


def build_weekly(store: HealthStore, meds_path: Path, goals_path: Path, today: date) -> tuple[str, int]:
    flags = H.lab_flags(store)
    meds = H.medication_efficacy(store, H.load_medications(meds_path), today)
    work = F.workout_summary(store, today, 4)
    goals = F.goal_progress(store, F.load_goals(goals_path), today)
    rec = F.recovery(store, today)

    lines = [f"# Weekly health report, {today.isoformat()}", "", f"_{H.DISCLAIMER}_", "", "## Lab results to discuss"]
    lines += [f"- **{TIER_LABEL[f.tier]}**: {f.name} {f.value} {f.unit} ({f.date}). {f.detail}"
              + (f" Note: {'; '.join(f.notes)}." if f.notes else "") for f in flags] or ["- Nothing flagged"]

    lines += ["", "## Medicines"]
    attention_meds = 0
    for m in meds:
        for p in m["periods"]:
            if p["status"] in ("recheck_due", "smaller_response_than_expected", "no_clear_change", "out_of_target_range",
                               "no_baseline"):
                attention_meds += 1
            lines.append(f"- {m['medication']} {p['dose']} ({p['change']} {p['date']}): "
                         f"**{p['status'].replace('_', ' ')}**. {p.get('detail', '')}")
    if not meds:
        lines.append("- No medicines listed in health/medications.toml")

    lines += ["", "## Training (last 4 weeks)"]
    lines += [f"- Week of {w['week_of']}: {w['workouts']} workout(s), {w['sets']} working sets" for w in work["weeks"]]
    lines += [f"- Goal {g['kind'].replace('_', ' ')}"
              + (f" ({g['exercise']})" if g.get("exercise") else "")
              + f": {g.get('current')} vs target {g['target']}: **{g['status'].replace('_', ' ')}**"
              + (f", projected {g['projected_date']}" if g.get("projected_date") else "") for g in goals]

    lines += ["", "## Recovery", f"- {rec['summary']}"]
    lines += [f"- {s}" for s in rec["signals"]]
    serious = sum(1 for f in flags if f.tier in ("critical", "out_of_range", "notable_change"))
    return "\n".join(lines) + "\n", serious + attention_meds + len(rec["signals"])


def write_weekly(store: HealthStore, meds_path: Path, goals_path: Path, today: date, reports_dir: Path) -> tuple[Path, int]:
    text, attention = build_weekly(store, meds_path, goals_path, today)
    reports_dir.mkdir(parents=True, exist_ok=True)
    path = reports_dir / f"health-weekly-{today.isoformat()}.md"
    path.write_text(text)
    path.chmod(0o600)
    return path, attention
