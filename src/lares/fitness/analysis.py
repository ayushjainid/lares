"""Workout and recovery analysis over the local health store. All arithmetic in code."""

from __future__ import annotations

import statistics
import tomllib
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from ..health.analysis import theil_sen_per_year
from ..health.store import HealthStore

WORKING_SETS = {None, "normal", "failure", "dropset"}


def _day(ts: str) -> date:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).date()


def epley(weight_kg: float, reps: int) -> float:
    return weight_kg * (1 + reps / 30) if reps > 1 else weight_kg


def _week(d: date) -> date:
    return d - timedelta(days=d.weekday())


def workout_summary(store: HealthStore, today: date, weeks: int = 8) -> dict:
    start = _week(today) - timedelta(weeks=weeks - 1)
    ws = store.workouts(start.isoformat())
    sets = [s for s in store.sets(start.isoformat()) if s["set_type"] in WORKING_SETS]
    per_week: dict[date, dict] = {start + timedelta(weeks=i): {"workouts": 0, "sets": 0, "volume_kg": 0.0}
                                  for i in range(weeks)}
    for w in ws:
        wk = _week(_day(w["start_time"]))
        if wk in per_week:
            per_week[wk]["workouts"] += 1
    by_ex: dict[str, int] = defaultdict(int)
    for s in sets:
        wk = _week(_day(s["start_time"]))
        if wk in per_week:
            per_week[wk]["sets"] += 1
            per_week[wk]["volume_kg"] += (s["weight_kg"] or 0) * (s["reps"] or 0)
            by_ex[s["exercise"]] += 1
    complete = [v["workouts"] for k, v in per_week.items() if k < _week(today)]
    return {
        "as_of": today.isoformat(),
        "weeks": [{"week_of": k.isoformat(), **{**v, "volume_kg": round(v["volume_kg"])}} for k, v in per_week.items()],
        "avg_workouts_per_week": round(statistics.mean(complete), 1) if complete else None,
        "top_exercises_by_sets": [{"exercise": e, "sets": n} for e, n in sorted(by_ex.items(), key=lambda x: -x[1])[:8]],
        "last_workout": ws[-1]["start_time"][:10] if ws else None,
    }


def exercise_progress(store: HealthStore, exercise: str, today: date, days: int = 180) -> dict:
    since = (today - timedelta(days=days)).isoformat()
    best: dict[date, float] = {}
    name = None
    for s in store.sets(since):
        if s["exercise"].lower() != exercise.lower() or s["set_type"] not in WORKING_SETS:
            continue
        if not s["weight_kg"] or not s["reps"] or s["reps"] > 12:
            continue
        name = s["exercise"]
        d = _day(s["start_time"])
        best[d] = max(best.get(d, 0), epley(s["weight_kg"], s["reps"]))
    sessions = sorted(best.items())
    slope = theil_sen_per_year([(d, v) for d, v in sessions]) if len(sessions) >= 3 else None
    pr = max(sessions, key=lambda x: x[1]) if sessions else None
    return {
        "exercise": name or exercise,
        "method": "estimated 1-rep max (Epley) from the best set of 1–12 reps per session",
        "sessions": [{"date": d.isoformat(), "e1rm_kg": round(v, 1)} for d, v in sessions],
        "best": {"date": pr[0].isoformat(), "e1rm_kg": round(pr[1], 1)} if pr else None,
        "trend_kg_per_month": round(slope / 12, 2) if slope is not None else None,
    }


def recovery(store: HealthStore, today: date) -> dict:
    out = {"as_of": today.isoformat(), "signals": [], "metrics": {}}
    recent_from = today - timedelta(days=7)
    base_from, base_to = today - timedelta(days=60), today - timedelta(days=8)
    for metric, label, unit, _bad in (("resting_heart_rate", "Resting heart rate", "bpm", "up"),
                                     ("heart_rate_variability", "HRV", "ms", "down"),
                                     ("sleep_hours", "Sleep", "h", "down")):
        rows = store.metrics(metric, base_from.isoformat())
        base = [r["value"] for r in rows if base_from.isoformat() <= r["day"] <= base_to.isoformat()]
        rec = [r["value"] for r in rows if r["day"] > recent_from.isoformat()]
        if len(base) < 14 or len(rec) < 3:
            continue
        b, r = statistics.median(base), statistics.mean(rec)
        out["metrics"][metric] = {"label": label, "baseline_median": round(b, 1), "last_7_days_avg": round(r, 1),
                                  "unit": unit}
        if metric == "resting_heart_rate" and r >= b + 5:
            out["signals"].append(f"{label} is {r - b:.1f} {unit} above your baseline this week")
        if metric == "heart_rate_variability" and r <= b * 0.85:
            out["signals"].append(f"{label} is {100 * (1 - r / b):.0f}% below your baseline this week")
        if metric == "sleep_hours" and r < 6.5:
            out["signals"].append(f"Sleep averaged {r:.1f} h this week")
    out["summary"] = ("Recovery looks normal" if not out["signals"] and out["metrics"]
                      else "Not enough Apple Health data yet" if not out["metrics"] else "Signs of strain this week")
    return out


@dataclass
class FitnessGoal:
    kind: str
    target: float
    exercise: str | None = None
    deadline: date | None = None


def load_goals(path: Path) -> list[FitnessGoal]:
    if not path.exists():
        return []
    with open(path, "rb") as fh:
        raw = tomllib.load(fh)
    goals = []
    for g in raw.get("goal", []):
        kind = g["kind"]
        if kind not in ("workouts_per_week", "e1rm", "body_weight"):
            raise ValueError(f"unknown fitness goal kind {kind!r}")
        target = g.get("target", g.get("target_kg"))
        goals.append(FitnessGoal(kind, float(target), g.get("exercise"), g.get("deadline")))
    return goals


def goal_progress(store: HealthStore, goals: list[FitnessGoal], today: date) -> list[dict]:
    out = []
    for g in goals:
        item: dict = {"kind": g.kind, "target": g.target, "deadline": g.deadline.isoformat() if g.deadline else None}
        if g.kind == "workouts_per_week":
            s = workout_summary(store, today, 5)
            item["current"] = s["avg_workouts_per_week"]
            item["status"] = "on_track" if (item["current"] or 0) >= g.target else "behind"
            item["detail"] = f"averaging {item['current']} workouts/week over the last 4 full weeks"
        elif g.kind == "e1rm":
            p = exercise_progress(store, g.exercise or "", today)
            recent = [s["e1rm_kg"] for s in p["sessions"] if s["date"] >= (today - timedelta(days=28)).isoformat()]
            cur = max(recent) if recent else None
            item.update(exercise=p["exercise"], current=cur, trend_kg_per_month=p["trend_kg_per_month"])
            item["status"] = _project(cur, g.target, p["trend_kg_per_month"], g.deadline, today, item, rising=True)
        else:
            rows = store.metrics("body_mass_kg", (today - timedelta(days=60)).isoformat())
            last7 = [r["value"] for r in rows if r["day"] > (today - timedelta(days=7)).isoformat()]
            cur = round(statistics.mean(last7), 1) if last7 else None
            pts = [(date.fromisoformat(r["day"]), r["value"]) for r in rows if
                   r["day"] > (today - timedelta(days=28)).isoformat()]
            slope = theil_sen_per_year(pts) if len(pts) >= 5 else None
            per_month = round(slope / 12, 2) if slope is not None else None
            item.update(current=cur, trend_kg_per_month=per_month)
            rising = g.target > (cur or g.target)
            item["status"] = _project(cur, g.target, per_month, g.deadline, today, item, rising=rising)
        out.append(item)
    return out


def _project(cur, target, per_month, deadline, today, item, rising: bool) -> str:
    if cur is None:
        return "no_recent_data"
    if (rising and cur >= target) or (not rising and cur <= target):
        return "achieved"
    if not per_month or (rising and per_month <= 0) or (not rising and per_month >= 0):
        return "not_progressing"
    months = (target - cur) / per_month
    eta = today + timedelta(days=round(months * 30.44))
    item["projected_date"] = eta.isoformat()
    if deadline:
        return "on_track" if eta <= deadline else "behind"
    return "progressing"
