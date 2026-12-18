"""Weekly reflection report (Markdown, stays on the Mac): wellbeing status and course correction,
people to reach out to, journal and practice trends."""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path

from ..config import Settings
from . import journal as J
from . import wardrobe as W
from . import wellbeing as B
from .store import LifestyleStore


def build_weekly(settings: Settings, store: LifestyleStore, today: date, body: list[str]) -> tuple[str, int]:
    a = B.assess(store, today, body)
    rules = B.course_correction(a, W.load_preferences(settings.preferences_path).get("dating_rules"))
    rel = B.relationship_overview(store, B.load_people(settings.people_path), today)
    jo = J.journal_overview(settings.journal_dir, today, 30)
    pr = J.practice_summary(store, "guitar", today, 6, J.load_hobby_goals(settings.hobby_goals_path))

    attention = (a["status"] in ("amber", "red")) + len(rel["overdue"]) + bool(a["checkin_due"])
    lines = [f"# Weekly reflection, {today.isoformat()}", "", "## Wellbeing"]
    if a["status"] == "no_data":
        lines.append("- No check-ins yet. Open **Weekly check-in** on the approvals page.")
    else:
        lines.append(f"- Status: **{a['status'].upper()}** (week of {a['week']})"
                     + (" · this week's check-in is still due" if a["checkin_due"] else ""))
        lines += [f"- {d}" for d in a["drivers"]]
        if a.get("what_changed"):
            lines.append(f"- What changed: {'; '.join(a['what_changed'])}")
        trend = " → ".join("-" if w["burnout"] is None else f"{w['burnout']:.0f}" for w in a["weeks"][-6:])
        lines.append(f"- Burnout score, last weeks: {trend}")
        if rules:
            lines += ["", "### Course correction (your rules)"] + [f"- [ ] {r}" for r in rules]
        if a.get("safety_note"):
            lines += ["", f"_{a['safety_note']}_"]
    lines += ["", "## People"]
    lines += [f"- Reach out to **{o['person']}** ({o['relation']}): "
              + (f"{o['days_since']} days since last contact" if o["days_since"] is not None else "no contact logged")
              + f", you aim for every {o['aim_every_days']}" for o in rel["overdue"][:6]] or ["- Nobody overdue"]
    lines += [f"- Birthday: {b['person']} on {b['birthday']} (in {b['in_days']} days)" for b in rel["birthdays_next_14_days"]]
    if rel["dating_entries_to_archive"]:
        lines.append(f"- {len(rel['dating_entries_to_archive'])} dating entr(ies) quiet for 90+ days could be archived")
    lines += ["", "## Journal (30 days)",
              f"- {jo['entries']} entries, current streak {jo['current_streak_days']} day(s), average mood "
              f"{jo['avg_mood'] if jo['avg_mood'] is not None else '-'}"]
    lines += [f"- {t}: {v['entries']} entr(ies), mood {v['avg_mood']}" for t, v in list(jo["mood_by_tag"].items())[:5]]
    lines += ["", "## Guitar (6 weeks)"]
    lines += [f"- Week of {w['week_of']}: {w['minutes']} min ({w['deliberate_minutes']} deliberate), {w['sessions']} session(s)"
              for w in pr["weeks"]]
    if pr.get("goal_minutes_per_week"):
        lines.append(f"- Goal {pr['goal_minutes_per_week']} min/week: **{pr['goal_status'].replace('_', ' ')}** "
                     f"(average {pr['avg_minutes_per_week']})")
    for g in pr.get("tempo_goals", []):
        lines.append(f"- {g['focus']}: best {g['best_bpm'] or '-'} bpm of {g['target_bpm']} ({g['status']})")
    lines += ["", "_Scores come from screening questionnaires and your own thresholds, not a diagnosis._"]
    return "\n".join(lines) + "\n", attention


def write_weekly(settings: Settings, store: LifestyleStore, today: date, body: list[str]) -> tuple[Path, int]:
    text, n = build_weekly(settings, store, today, body)
    settings.reports_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = settings.reports_dir / f"lifestyle-weekly-{today.isoformat()}.md"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path, n
