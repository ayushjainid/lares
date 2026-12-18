"""Patterns across areas: one row of numbers per week, and plain comparisons between them, all by code.

Each week (Monday to Sunday) gets: sleep, HRV, resting heart rate, workouts, mood (your ratings, else
the journal reading), burnout score and dating load from the weekly check-in, and practice minutes.
A pattern is reported only when there are at least 8 weeks with both numbers, each side of the split
has 3 or more weeks, and the difference is bigger than a set amount. It compares weeks; it doesn't
say one thing causes another, and it never labels you. Mood comes from the journal, so this result
is private (local models only).
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from datetime import date, timedelta

from ..config import Settings

MIN_WEEKS = 8
MIN_SIDE = 3
MAX_P = 0.05  # at most a 1-in-20 chance that shuffled weeks show a gap this big
SHUFFLES = 2000
# driver -> (label, unit, how to describe "high" and "low" weeks)
DRIVERS = {
    "sleep_h": ("sleep", "h a night", "more sleep", "less sleep"),
    "steps": ("steps", "a day", "more steps", "fewer steps"),
    "workouts": ("workouts", "a week", "more workouts", "fewer workouts"),
    "dates": ("dates", "a week", "more dates", "fewer dates"),
    "active_chats": ("active dating chats", "", "more dating chats", "fewer dating chats"),
    "practice_min": ("practice", "min", "more practice", "less practice"),
    "hrv": ("HRV", "ms", "higher HRV", "lower HRV"),
}
# outcome -> (label, scale, smallest difference worth reporting, higher is better?)
OUTCOMES = {
    "mood": ("mood", "of 5", 0.4, True),
    "burnout": ("burnout score", "of 100", 8.0, False),
    "spend": ("everyday spending", "a week", 60.0, False),
}
EVERYDAY_SKIP = ("Expenses:Home", "Expenses:Housing", "Expenses:Utilities", "Expenses:Insurance", "Expenses:Loans",
                 "Expenses:Taxes", "Expenses:Rent", "Expenses:Health:Insurance")
NOTE = ("These compare your own weeks with each other: they show what tends to go together, not what causes "
        "what. They describe data and aren't a diagnosis; if something worries you, a clinician can help.")


@dataclass
class Week:
    start: str
    sleep_h: float | None = None
    steps: float | None = None
    spend: float | None = None
    hrv: float | None = None
    rhr: float | None = None
    workouts: int | None = None
    mood: float | None = None
    burnout: float | None = None
    dates: int | None = None
    active_chats: int | None = None
    practice_min: int | None = None


def _monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _mean(vals) -> float | None:
    vals = [v for v in vals if v is not None]
    return round(statistics.mean(vals), 2) if vals else None


def weekly_rows(settings: Settings, today: date, weeks: int = 16) -> list[Week]:
    """Complete weeks only (the current, unfinished week is left out)."""
    this = _monday(today)
    starts = [this - timedelta(weeks=i) for i in range(weeks, 0, -1)]
    rows = {s: Week(s.isoformat()) for s in starts}
    since = starts[0].isoformat()

    def week_of(day: str) -> date | None:
        m = _monday(date.fromisoformat(day[:10]))
        return m if m in rows else None

    if settings.health_db_path.exists():
        from ..health.store import HealthStore

        hs = HealthStore(settings.health_db_path)
        for metric, attr in (("sleep_hours", "sleep_h"), ("heart_rate_variability", "hrv"), ("resting_heart_rate", "rhr"),
                             ("steps", "steps")):
            per: dict[date, list[float]] = {}
            for r in hs.metrics(metric, since):
                if (w := week_of(r["day"])) is not None:
                    per.setdefault(w, []).append(r["value"])
            for w, vals in per.items():
                setattr(rows[w], attr, _mean(vals))
        counts: dict[date, int] = {}
        for r in hs.workouts(since):
            if (w := week_of(r["start_time"])) is not None:
                counts[w] = counts.get(w, 0) + 1
        if counts:  # weeks with no workouts count as 0 once there's any workout data
            for w in rows:
                rows[w].workouts = counts.get(w, 0)

    if settings.ledger_path.exists():
        from ..finance.ledger import Ledger

        spent: dict[date, float] = {}
        for t in Ledger.load(settings.ledger_path).transactions:
            if t.date.isoformat() < since or (w := week_of(t.date.isoformat())) is None:
                continue
            for p in t.postings:
                if p.units is not None and p.account.startswith("Expenses:") and not p.account.startswith(EVERYDAY_SKIP):
                    spent[w] = spent.get(w, 0.0) + float(p.units.number)
        if spent:
            for w in rows:
                rows[w].spend = round(spent.get(w, 0.0), 2)

    from . import mood as M
    from .store import LifestyleStore

    store = LifestyleStore(settings.lifestyle_db_path)
    days, _ = M.daily(store, settings.journal_dir, today, days=weeks * 7 + 7)
    per_mood: dict[date, list[float]] = {}
    for d in days:
        if (w := week_of(d.day)) is not None:
            per_mood.setdefault(w, []).append(d.mood)
    for w, vals in per_mood.items():
        rows[w].mood = _mean(vals)
    for c in store.checkins(limit=weeks + 2):
        w = date.fromisoformat(c["week"])
        if w in rows:
            rows[w].burnout = c["cbi"]
            rows[w].dates = (c["first_dates"] or 0) + (c["repeat_dates"] or 0)
            rows[w].active_chats = c["active_chats"]
    practice = store.practice("guitar", since)
    if practice:
        mins: dict[date, int] = {}
        for p in practice:
            if (w := week_of(p["day"])) is not None:
                mins[w] = mins.get(w, 0) + p["minutes"]
        for w in rows:
            rows[w].practice_min = mins.get(w, 0)
    return [rows[s] for s in starts]


def _shuffle_p(high: list[float], low: list[float], seed: str) -> float:
    """Share of label shuffles with a gap at least as big as the real one (fixed seed: same answer each run)."""
    import random

    rng = random.Random(seed)  # noqa: S311 - a statistics shuffle, not security
    pool, n = list(high) + list(low), len(high)
    real = abs(statistics.mean(high) - statistics.mean(low))
    hits = 0
    for _ in range(SHUFFLES):
        rng.shuffle(pool)
        if abs(statistics.mean(pool[:n]) - statistics.mean(pool[n:])) >= real - 1e-9:
            hits += 1
    return (hits + 1) / (SHUFFLES + 1)


def compare(weeks: list[Week], driver: str, outcome: str, lag: int = 0) -> dict | None:
    """Outcome in weeks where the driver was above its median vs at or below it (lag 1: the week after)."""
    pairs = []
    for i, w in enumerate(weeks):
        if i + lag >= len(weeks):
            break
        x, y = getattr(w, driver), getattr(weeks[i + lag], outcome)
        if x is not None and y is not None:
            pairs.append((x, y))
    if len(pairs) < MIN_WEEKS:
        return None
    mid = statistics.median(x for x, _ in pairs)
    high = [y for x, y in pairs if x > mid]
    low = [y for x, y in pairs if x <= mid]
    if len(high) < MIN_SIDE or len(low) < MIN_SIDE:
        return None
    label, scale, minimum, higher_better = OUTCOMES[outcome]
    hi_avg, lo_avg = statistics.mean(high), statistics.mean(low)
    diff = hi_avg - lo_avg
    if abs(diff) < minimum:
        return None
    # Stricter gate: 42 comparisons over a few months will throw up chance gaps. Keep a gap only if
    # (1) shuffling which weeks count as "high" rarely gives one as big (permutation test), and
    # (2) it points the same way in the earlier and the later half of the weeks.
    p = _shuffle_p(high, low, f"{driver}|{outcome}|{lag}")
    if p > MAX_P:
        return None
    half = len(pairs) // 2
    for part in (pairs[:half], pairs[half:]):
        hi = [y for x, y in part if x > mid]
        lo = [y for x, y in part if x <= mid]
        if not hi or not lo or (statistics.mean(hi) - statistics.mean(lo)) * diff <= 0:
            return None
    d_label, d_unit, more, less = DRIVERS[driver]
    better = (diff > 0) == higher_better
    when = "the week after weeks" if lag else "weeks"
    fmt = (lambda v: f"{v:.1f}") if outcome == "mood" else (lambda v: f"${v:,.0f}") if outcome == "spend" \
        else (lambda v: f"{v:.0f}")
    text = (f"In {when} with {more} (above {mid:g} {d_unit}".rstrip() + f"), your {label} was "
            f"{'better' if better else 'worse'}: {fmt(hi_avg)} vs {fmt(lo_avg)} {scale}, across {len(pairs)} weeks.")
    return {"driver": driver, "outcome": outcome, "lag_weeks": lag, "weeks": len(pairs), "split_at": mid,
            "high_avg": round(hi_avg, 2), "low_avg": round(lo_avg, 2), "difference": round(diff, 2),
            "high_is_better": better, "text": text, "less_label": less, "chance": round(p, 3)}


def patterns(settings: Settings, today: date, weeks: int = 16) -> dict:
    rows = weekly_rows(settings, today, max(MIN_WEEKS, min(int(weeks), 52)))
    found = []
    for driver in DRIVERS:
        for outcome in OUTCOMES:
            best = None
            for lag in (0, 1):
                c = compare(rows, driver, outcome, lag)
                if c and (best is None or abs(c["difference"]) > abs(best["difference"])):
                    best = c
            if best:
                found.append(best)
    found.sort(key=lambda c: -abs(c["difference"]) / OUTCOMES[c["outcome"]][2])
    filled = {k: sum(1 for w in rows if getattr(w, k) is not None) for k in (*DRIVERS, *OUTCOMES)}
    return {"as_of": today.isoformat(), "weeks": [w.__dict__ for w in rows], "patterns": found[:6],
            "weeks_with_data": filled,
            "rules": f"needs {MIN_WEEKS}+ weeks with both numbers, {MIN_SIDE}+ weeks on each side of the median, "
                     "and a difference of at least 0.4 mood points, 8 burnout points or $60 of everyday spending "
                     "a week; same week or the week after. A gap must also survive a shuffle test (under a 1-in-20 "
                     "chance of appearing by luck) and point the same way in the earlier and later half of the weeks",
            "note": NOTE}
