"""Experiments you declare: try one change for 2 to 4 weeks and compare a number before and during.

You name the change ("no phone after 10pm"), pick one number Lares already tracks by week (sleep,
mood, steps, workouts, everyday spending, practice minutes, burnout score) and a length. Code compares
the weekly averages during the experiment with the same number of weeks just before it, from the same
weekly rows the patterns use. It says how many weeks had data and what it can't tell you: other things
changed too, so this is a comparison of your own weeks, not proof. Health numbers are described, never
diagnosed.
"""

from __future__ import annotations

import json
import secrets
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from pathlib import Path

from .config import Settings
from .textsafe import clean_untrusted

FILE = "experiments.json"
WEEKS = (2, 3, 4)
METRICS = {  # weekly row field -> (label, unit, higher is better, format)
    "sleep_h": ("sleep", "h a night", True, "{:.1f}"),
    "mood": ("mood", "of 5", True, "{:.1f}"),
    "steps": ("steps", "a day", True, "{:,.0f}"),
    "workouts": ("workouts", "a week", True, "{:.1f}"),
    "spend": ("everyday spending", "a week", False, "${:,.0f}"),
    "practice_min": ("practice", "min a week", True, "{:.0f}"),
    "burnout": ("burnout score", "of 100", False, "{:.0f}"),
}


@dataclass
class Experiment:
    id: str
    title: str
    metric: str
    start: str  # a Monday
    weeks: int
    stopped: str = ""

    @property
    def end(self) -> date:
        return date.fromisoformat(self.start) + timedelta(weeks=self.weeks) - timedelta(days=1)


def _path(settings: Settings) -> Path:
    return settings.data_dir / FILE


def load(settings: Settings) -> list[Experiment]:
    try:
        raw = json.loads(_path(settings).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out = []
    for r in raw:
        try:
            out.append(Experiment(**r))
        except TypeError:
            continue
    return out


def _save(settings: Settings, items: list[Experiment]) -> None:
    p = _path(settings)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps([asdict(x) for x in items[-40:]], indent=1), encoding="utf-8")
    tmp.replace(p)


def start(settings: Settings, title: str, metric: str, weeks: int, today: date) -> Experiment:
    title = clean_untrusted(title, 80).strip()
    if not title:
        raise ValueError("say what you'll try")
    if metric not in METRICS:
        raise ValueError("pick a number to watch")
    if int(weeks) not in WEEKS:
        raise ValueError("pick 2, 3 or 4 weeks")
    items = load(settings)
    if sum(1 for x in items if not x.stopped and x.end >= today) >= 2:
        raise ValueError("two experiments are already running; one change at a time is easier to read")
    monday = today - timedelta(days=today.weekday())
    first = monday if today.weekday() < 3 else monday + timedelta(weeks=1)  # late in the week: start next Monday
    x = Experiment(secrets.token_hex(4), title, metric, first.isoformat(), int(weeks))
    items.append(x)
    _save(settings, items)
    return x


def stop(settings: Settings, eid: str, today: date) -> bool:
    items = load(settings)
    for x in items:
        if x.id == eid and not x.stopped:
            x.stopped = today.isoformat()
            _save(settings, items)
            return True
    return False


def result(settings: Settings, x: Experiment, today: date) -> dict:
    """Weekly averages before vs during, from completed weeks only."""
    from .lifestyle.patterns import weekly_rows

    first = date.fromisoformat(x.start)
    last_day = min(x.end, date.fromisoformat(x.stopped) if x.stopped else x.end, today)
    rows = weekly_rows(settings, today, 52)
    vals = {date.fromisoformat(r.start): getattr(r, x.metric) for r in rows}
    before = [v for d, v in vals.items() if first - timedelta(weeks=x.weeks) <= d < first and v is not None]
    during = [v for d, v in vals.items() if first <= d and d + timedelta(days=6) <= last_day and v is not None]
    label, unit, higher, fmt = METRICS[x.metric]
    out = {"label": label, "unit": unit, "before_weeks": len(before), "during_weeks": len(during),
           "status": "planned" if today < first else "done" if (x.stopped or today > x.end) else "running",
           "day": max(0, (today - first).days + 1), "days": x.weeks * 7, "text": ""}
    if not before or not during:
        out["text"] = ("Not enough weeks with this number yet to compare." if out["status"] == "done"
                       else "Results show once a full week of it is done.")
        return out
    b, d = sum(before) / len(before), sum(during) / len(during)
    out.update(before=round(b, 2), during=round(d, 2))
    same = abs(d - b) < (0.05 * abs(b) if b else 0.01)
    if same:
        word = "about the same"
    else:
        word = "better" if (d > b) == higher else "worse"
    out["text"] = (f"Your {label} was {word}: {fmt.format(d)} during vs {fmt.format(b)} before ({unit}), "
                   f"over {len(during)} week{'s' if len(during) != 1 else ''} during and {len(before)} before. "
                   "Other things changed too, so read this as a comparison of your own weeks, not proof.")
    return out


def active(settings: Settings, today: date) -> list[Experiment]:
    return [x for x in load(settings) if not x.stopped and x.end >= today]
