"""Weekly goals that check themselves: code reads a measurable goal and tracks it from your data.

Recognised by fixed word rules (anything else stays a plain tick-box goal):
    "3 workouts" / "work out 3 times"           -> workouts logged this week
    "guitar 90 min" / "practice guitar 2 hours" -> practice minutes for that hobby this week
    "journal 5 days" / "journal every day"      -> days with a journal entry this week
    "sleep 7h" / "sleep 7.5 hours"              -> average sleep this week
    "8000 steps"                                -> average daily steps this week
    "dining under $100" / "spend under $300"    -> spending this week (one category, or everyday spending)
    "see Sam" / "call Mom"                      -> time logged with that person this week
"At least" goals tick themselves when met. "Under" goals show progress and tick at the end of the week
if still under. A goal you tick by hand stays ticked.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from .config import Settings

NUM = r"(\d+(?:\.\d+)?)"
RULES: list[tuple[str, re.Pattern]] = [
    ("workouts", re.compile(rf"\b{NUM}\s*(?:workouts?|gym sessions?|training sessions?)\b|\bwork ?out\s+{NUM}\s*(?:times|x)\b",
                            re.I)),
    ("journal", re.compile(rf"\bjournal\w*\b.*?\b(?:{NUM}\s*days?|every ?day|daily)\b", re.I)),
    ("sleep", re.compile(rf"\bsleep\b.*?{NUM}\s*(?:h|hrs?|hours?)\b", re.I)),
    ("steps", re.compile(rf"\b{NUM}\s*k?\s*steps\b", re.I)),
    ("spend", re.compile(rf"\b(?:([a-z]+)\s+)?(?:spend(?:ing)?\s+)?under\s+\$\s?{NUM}\b", re.I)),
    ("practice", re.compile(rf"\b(?:practi[cs]e\s+)?([a-z]+)\s+{NUM}\s*(min(?:utes?)?|h(?:ours?)?|hrs?)\b", re.I)),
    ("person", re.compile(r"\b(?:see|call|meet|visit|text|catch up with|dinner with|coffee with)\s+([A-Za-z]+)\b", re.I)),
]


@dataclass
class Measure:
    kind: str
    target: float
    what: str = ""  # hobby, category word or person


@dataclass
class Check:
    progress: str
    met: bool | None  # None: not decided until the week ends


def parse(text: str, hobbies: set[str] | None = None) -> Measure | None:
    t = text or ""
    for kind, rx in RULES:
        m = rx.search(t)
        if not m:
            continue
        if kind == "workouts":
            return Measure(kind, float(m.group(1) or m.group(2)))
        if kind == "journal":
            return Measure(kind, float(m.group(1)) if m.group(1) else 7.0)
        if kind == "sleep":
            return Measure(kind, float(m.group(1)))
        if kind == "steps":
            n = float(m.group(1))
            return Measure(kind, n * 1000 if "k" in m.group(0).lower() and n < 100 else n)
        if kind == "spend":
            word = (m.group(1) or "").lower()
            return Measure(kind, float(m.group(2)), "" if word in ("spend", "spending", "keep", "stay", "") else word)
        if kind == "practice":
            hobby = m.group(1).lower()
            if hobbies is not None and hobby not in hobbies:
                continue
            mins = float(m.group(2)) * (60 if m.group(3).lower().startswith("h") else 1)
            return Measure(kind, mins, hobby)
        if kind == "person":
            return Measure(kind, 1.0, m.group(1).lower())
    return None


def _monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _avg(rows) -> float | None:
    vals = [float(r["value"]) for r in rows]
    return sum(vals) / len(vals) if vals else None


def check(settings: Settings, m: Measure, today: date, ledger=None) -> Check | None:
    start = _monday(today)
    since = start.isoformat()
    week_over = today.weekday() == 6
    if m.kind in ("workouts", "sleep", "steps"):
        if not settings.health_db_path.exists():
            return None
        from .health.store import HealthStore

        hs = HealthStore(settings.health_db_path)
        if m.kind == "workouts":
            n = len(hs.workouts(since))
            return Check(f"{n} of {m.target:g} workouts", n >= m.target)
        avg = _avg(hs.metrics("sleep_hours" if m.kind == "sleep" else "steps", since))
        if avg is None:
            return Check("no data yet this week", None)
        if m.kind == "sleep":
            return Check(f"{avg:.1f} h average, aiming for {m.target:g}", avg >= m.target if week_over else None)
        return Check(f"{avg:,.0f} steps a day, aiming for {m.target:,.0f}", avg >= m.target if week_over else None)
    if m.kind == "journal":
        from .lifestyle import journal as J

        if not settings.journal_dir.exists():
            return None
        days = {e.day for e in J.entries(settings.journal_dir, start) if e.day >= start}
        return Check(f"{len(days)} of {m.target:g} days", len(days) >= m.target)
    if m.kind == "practice":
        if not settings.lifestyle_db_path.exists():
            return None
        from .lifestyle.store import LifestyleStore

        rows = LifestyleStore(settings.lifestyle_db_path).practice(m.what, since)
        mins = sum(int(r["minutes"] or 0) for r in rows)
        return Check(f"{mins} of {m.target:g} min", mins >= m.target)
    if m.kind == "person":
        if not settings.lifestyle_db_path.exists():
            return None
        from .lifestyle.store import LifestyleStore

        seen = [r for r in LifestyleStore(settings.lifestyle_db_path).interactions(since)
                if str(r["person"]).lower() == m.what]
        return Check(f"logged {seen[-1]['day']}" if seen else "not logged yet this week", bool(seen) or
                     (False if week_over else None))
    if m.kind == "spend":
        if ledger is None:
            return None
        from .lifestyle.patterns import EVERYDAY_SKIP

        total = Decimal(0)
        for t in ledger.transactions:
            if start <= t.date <= today:
                for p in t.expense_postings():
                    if m.what and m.what not in p.account.lower():
                        continue
                    if not m.what and p.account.startswith(EVERYDAY_SKIP):
                        continue
                    total += p.units.number
        over = float(total) > m.target
        return Check(f"${total:,.0f} of ${m.target:,.0f}" + (" · over" if over else ""),
                     False if over else (True if week_over else None))
    return None


def annotate(settings: Settings, goals: list[dict], today: date, ledger=None) -> list[dict]:
    """Each goal gets `progress` and `auto` (met by the data). Never changes the stored goals."""
    hobbies = None
    try:
        from .lifestyle import journal as J

        if settings.hobby_goals_path.exists():
            hobbies = set(J.load_hobby_goals(settings.hobby_goals_path))
    except Exception:  # noqa: BLE001, S110
        pass
    out = []
    for g in goals:
        g = dict(g)
        m = parse(g.get("text", ""), hobbies)
        c = None
        if m is not None:
            try:
                c = check(settings, m, today, ledger)
            except Exception:  # noqa: BLE001 - a broken source leaves the goal as a plain tick box
                c = None
        g["progress"] = c.progress if c else ""
        g["auto"] = bool(c and c.met)
        g["missed"] = bool(c and c.met is False)
        out.append(g)
    return out
