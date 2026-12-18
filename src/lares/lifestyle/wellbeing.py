"""Relationships, the weekly check-in, and dating-burnout status.

Instruments (screening tools, never diagnoses):
- Copenhagen Burnout Inventory, personal burnout scale (6 items, public domain), 0-100.
- Four dating items mirroring exhaustion / inefficacy / depersonalisation (+ one reversed hope
  item). These are ad-hoc adaptations, NOT a validated scale.
- PHQ-2 and GAD-2 (each 0-6; 3 or more is "positive for screening purposes").

Status rule (thresholds are starting defaults to personalise, not validated cut-offs):
- amber: 2+ independent signal families adverse in each of the last 2 weekly check-ins
  (families: dating load, self-reported burnout, mood, body/recovery). Body signals alone
  never raise a flag.
- red: burnout score high (>= 50) and PHQ-2 or GAD-2 >= 3 in the latest check-in, or 3
  consecutive amber weeks.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from .store import LifestyleStore

FREQ = ("Always", "Often", "Sometimes", "Seldom", "Never/almost never")
FREQ_SCORE = {0: 100, 1: 75, 2: 50, 3: 25, 4: 0}
PHQ_SCALE = ("Not at all", "Several days", "More than half the days", "Nearly every day")

CBI_ITEMS = (
    ("cbi1", "How often do you feel tired?"),
    ("cbi2", "How often are you physically exhausted?"),
    ("cbi3", "How often are you emotionally exhausted?"),
    ("cbi4", "How often do you think: “I can’t take it anymore”?"),
    ("cbi5", "How often do you feel worn out?"),
    ("cbi6", "How often do you feel weak and susceptible to illness?"),
)
DATING_ITEMS = (
    ("dat1", "Dating feels emotionally draining.", False),
    ("dat2", "Nothing I do in dating seems to work.", False),
    ("dat3", "I've started treating matches as interchangeable.", False),
    ("dat4", "I'm still curious and hopeful about meeting someone.", True),
)
PHQ_ITEMS = (
    ("phq1", "Little interest or pleasure in doing things"),
    ("phq2", "Feeling down, depressed, or hopeless"),
    ("gad1", "Feeling nervous, anxious, or on edge"),
    ("gad2", "Not being able to stop or control worrying"),
)
COUNT_FIELDS = (("active_chats", "Active dating conversations this week"), ("first_dates", "First dates this week"),
                ("repeat_dates", "Second-or-later dates this week"),
                ("app_minutes", "Dating-app minutes per day (Screen Time average)"))
SAFETY = ("These are screening questions, not a diagnosis. If the low mood or worry continues, talking to a "
          "doctor or counsellor helps. If you ever have thoughts of harming yourself, call or text 988 "
          "(US Suicide & Crisis Lifeline) any time.")


def week_of(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _freq_mean(answers: dict, keys, reverse: set[str] = frozenset()) -> float | None:
    vals = []
    for k in keys:
        v = answers.get(k)
        if v is None or v == "":
            continue
        v = int(v)
        if not 0 <= v <= 4:
            raise ValueError(f"{k}: answer out of range")
        vals.append(FREQ_SCORE[4 - v] if k in reverse else FREQ_SCORE[v])
    if len(vals) * 2 < len(keys):  # CBI rule: score only if at least half the items were answered
        return None
    return round(sum(vals) / len(vals), 1)


def _sum(answers: dict, keys) -> int | None:
    vals = [answers.get(k) for k in keys]
    if any(v in (None, "") for v in vals):
        return None
    vals = [int(v) for v in vals]
    if any(not 0 <= v <= 3 for v in vals):
        raise ValueError("PHQ/GAD answers must be 0-3")
    return sum(vals)


def _int(v, lo: int, hi: int) -> int | None:
    if v in (None, ""):
        return None
    v = int(v)
    if not lo <= v <= hi:
        raise ValueError(f"value {v} out of range {lo}-{hi}")
    return v


def score(answers: dict) -> dict:
    energy = answers.get("energy_after")
    return {
        "cbi": _freq_mean(answers, [k for k, _ in CBI_ITEMS]),
        "dating": _freq_mean(answers, [k for k, *_ in DATING_ITEMS], reverse={"dat4"}),
        "phq2": _sum(answers, ("phq1", "phq2")),
        "gad2": _sum(answers, ("gad1", "gad2")),
        "active_chats": _int(answers.get("active_chats"), 0, 200),
        "first_dates": _int(answers.get("first_dates"), 0, 30),
        "repeat_dates": _int(answers.get("repeat_dates"), 0, 30),
        "app_minutes": _int(answers.get("app_minutes"), 0, 1440),
        "energy_after": None if energy in (None, "") else max(-2.0, min(2.0, float(energy))),
        "best": (answers.get("best") or "")[:200] or None,
        "worst": (answers.get("worst") or "")[:200] or None,
    }


def save_checkin(store: LifestyleStore, today: date, answers: dict, saved_at: str) -> dict:
    keep = {k: v for k, v in answers.items() if k in _ALL_KEYS}
    s = score(keep)
    store.save_checkin(week_of(today).isoformat(), keep, s, saved_at)
    return s


_ALL_KEYS = {k for k, _ in CBI_ITEMS} | {k for k, *_ in DATING_ITEMS} | {k for k, _ in PHQ_ITEMS} | \
    {k for k, _ in COUNT_FIELDS} | {"energy_after", "best", "worst"}


@dataclass
class WeekSignals:
    week: str
    families: dict[str, list[str]]

    @property
    def adverse(self) -> int:
        return sum(1 for k, v in self.families.items() if v and k != "body") + (
            1 if self.families.get("body") else 0)

    @property
    def non_body(self) -> int:
        return sum(1 for k, v in self.families.items() if v and k != "body")


def week_signals(rows: list, idx: int, body: list[str]) -> WeekSignals:
    r = rows[idx]
    load, burn, mood = [], [], []
    dates = (r["first_dates"] or 0) + (r["repeat_dates"] or 0)
    if (r["active_chats"] or 0) > 5:
        load.append(f"{r['active_chats']} active conversations (cap 5)")
    if dates >= 4:
        load.append(f"{dates} dates in one week")
    elif dates > 2 and idx >= 2 and all(((rows[j]["first_dates"] or 0) + (rows[j]["repeat_dates"] or 0)) > 2
                                       for j in (idx - 1, idx - 2)):
        load.append("more than 2 dates a week for 3 weeks")
    if (r["app_minutes"] or 0) > 45:
        load.append(f"{r['app_minutes']} app minutes a day")
    elif idx >= 3 and all((rows[j]["app_minutes"] or 0) > (rows[j - 1]["app_minutes"] or 0) for j in range(idx - 2, idx + 1)):
        load.append("app time up 3 weeks in a row")
    if r["cbi"] is not None and r["cbi"] >= 50:
        burn.append(f"burnout score {r['cbi']:.0f}/100")
    if r["dating"] is not None and r["dating"] >= 50:
        burn.append(f"dating strain {r['dating']:.0f}/100")
    if r["phq2"] is not None and r["phq2"] >= 3:
        mood.append(f"PHQ-2 {r['phq2']}/6")
    if r["gad2"] is not None and r["gad2"] >= 3:
        mood.append(f"GAD-2 {r['gad2']}/6")
    if r["energy_after"] is not None and r["energy_after"] <= -0.5 and dates >= 1:
        mood.append(f"energy after dates {r['energy_after']:+.1f}")
    return WeekSignals(r["week"], {"dating load": load, "burnout": burn, "mood": mood, "body": body})


def assess(store: LifestyleStore, today: date, body_signals: list[str] | None = None) -> dict:
    rows = store.checkins(12)
    current_week = week_of(today).isoformat()
    due = not rows or rows[-1]["week"] != current_week
    if not rows:
        return {"status": "no_data", "checkin_due": True, "drivers": [], "weeks": []}
    sigs = [week_signals(rows, i, (body_signals or []) if i == len(rows) - 1 else []) for i in range(len(rows))]

    def amber(s: WeekSignals) -> bool:
        return s.adverse >= 2 and s.non_body >= 1

    latest = rows[-1]
    status = "green"
    if len(sigs) >= 2 and amber(sigs[-1]) and amber(sigs[-2]):
        status = "amber"
    if len(sigs) >= 4 and all(amber(sigs[i]) for i in (-1, -2, -3, -4)):  # amber for 3 weeks running
        status = "red"
    high_burn = any(latest[k] is not None and latest[k] >= 50 for k in ("cbi", "dating"))
    pos_screen = any(latest[k] is not None and latest[k] >= 3 for k in ("phq2", "gad2"))
    if high_burn and pos_screen:
        status = "red"
    drivers = [f"{fam}: {', '.join(v)}" for fam, v in sigs[-1].families.items() if v]
    changes = []
    if len(rows) >= 2:
        prev = rows[-2]
        for key, label in (("cbi", "burnout score"), ("dating", "dating strain"), ("energy_after", "energy after dates")):
            if latest[key] is not None and prev[key] is not None and latest[key] != prev[key]:
                changes.append(f"{label} {prev[key]:g} → {latest[key]:g}")
        pd = (prev["first_dates"] or 0) + (prev["repeat_dates"] or 0)
        ld = (latest["first_dates"] or 0) + (latest["repeat_dates"] or 0)
        if pd != ld:
            changes.append(f"dates per week {pd} → {ld}")
    return {
        "status": status, "week": latest["week"], "checkin_due": due, "drivers": drivers, "what_changed": changes,
        "weeks": [{"week": r["week"], "burnout": r["cbi"], "dating_strain": r["dating"], "phq2": r["phq2"],
                   "gad2": r["gad2"], "dates": (r["first_dates"] or 0) + (r["repeat_dates"] or 0),
                   "active_chats": r["active_chats"], "adverse_families": s.adverse} for r, s in zip(rows, sigs, strict=True)],
        "safety_note": SAFETY if pos_screen or status == "red" else None,
    }


DEFAULT_RULES = {
    "max_active_chats": 5, "max_first_dates_per_week": 2,
    "amber": "7-day maintenance mode: reply to existing chats only, no new swiping.",
    "red": "2-4 week full pause with app notifications off; spend the time on friends and hobbies.",
}


def course_correction(a: dict, rules: dict | None = None) -> list[str]:
    r = {**DEFAULT_RULES, **(rules or {})}
    out = []
    if a["status"] == "amber":
        out.append(r["amber"])
    if a["status"] == "red":
        out.append(r["red"])
    if any("active conversations" in d for d in a.get("drivers", [])):
        out.append(f"Cap active chats at {r['max_active_chats']}: archive the oldest unresponsive ones first.")
    if any("dates" in d and "load" in d for d in a.get("drivers", [])):
        out.append(f"At most {r['max_first_dates_per_week']} first dates a week, no back-to-back nights.")
    if any("app" in d for d in a.get("drivers", [])):
        out.append("One 15-20 minute app session a day, not after 10 pm.")
    if a["status"] in ("amber", "red"):
        out.append("Try one change this week, then compare next week's check-in.")
    return out


# ------------------------------------------------------------------ relationships

@dataclass(frozen=True)
class Person:
    id: str
    alias: str
    relation: str
    cadence_days: int | None
    birthday: str | None  # MM-DD


def load_people(path: Path) -> list[Person]:
    if not path.exists():
        return []
    with open(path, "rb") as fh:
        raw = tomllib.load(fh)
    return [Person(str(p.get("id") or f"p_{i:03d}"), str(p["alias"]), str(p.get("relation", "friend")),
                   p.get("cadence_days"), p.get("birthday")) for i, p in enumerate(raw.get("person", []), 1)]


def relationship_overview(store: LifestyleStore, people: list[Person], today: date) -> dict:
    last: dict[str, str] = {}
    for r in store.interactions((today - timedelta(days=400)).isoformat()):
        last[r["person"]] = max(last.get(r["person"], ""), r["day"])
    overdue, upcoming = [], []
    for p in people:
        key = p.alias.lower()
        seen = last.get(key) or last.get(p.id)
        if p.cadence_days and p.relation != "date":
            days = (today - date.fromisoformat(seen)).days if seen else None
            if days is None or days > p.cadence_days:
                overdue.append({"person": p.alias, "relation": p.relation, "last_contact": seen,
                                "days_since": days, "aim_every_days": p.cadence_days})
        if p.birthday:
            m, d = (int(x) for x in p.birthday.split("-"))
            nxt = date(today.year, m, d)
            if nxt < today:
                nxt = date(today.year + 1, m, d)
            if (nxt - today).days <= 14:
                upcoming.append({"person": p.alias, "birthday": nxt.isoformat(), "in_days": (nxt - today).days})
    stale_dates = [p.alias for p in people if p.relation == "date" and
                   (not last.get(p.alias.lower()) or (today - date.fromisoformat(last[p.alias.lower()])).days > 90)]
    return {"as_of": today.isoformat(), "overdue": sorted(overdue, key=lambda x: -(x["days_since"] or 9999)),
            "birthdays_next_14_days": sorted(upcoming, key=lambda x: x["in_days"]),
            "dating_entries_to_archive": stale_dates}
