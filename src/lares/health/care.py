"""Preventive care and refills: a schedule you write, due dates worked out by code.

health/care.toml (only you edit it; Lares reads it):

    [[checkup]]
    name = "Dental cleaning"
    every_months = 6
    last = 2026-06-20          # optional; `lares care done "Dental cleaning"` records later visits
    match = ["dental"]         # optional: words that identify a booking email from this provider

    [[refill]]
    name = "Atorvastatin"
    every_days = 30
    last = 2026-11-20

Visits and refills you record are kept in the health database. Booking emails in your mail folder
(appointments with a date) mark a checkup as booked. This only tracks dates you chose: it doesn't
say which checkups you need or give medical advice; ask your clinician what's right for you.
"""

from __future__ import annotations

import calendar
import re
import tomllib
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from pathlib import Path

NOTE = ("Dates come from the schedule you wrote in care.toml. Which checkups you need, and how often, is "
        "a question for your clinician; Lares only tracks the dates.")
LOG_SCHEMA = "create table if not exists care_log(name text not null, kind text not null, day text not null, " \
             "primary key(name, kind, day));"


class CareError(ValueError):
    pass


@dataclass
class Due:
    kind: str  # checkup | refill
    name: str
    last: str | None
    due: str | None
    status: str  # overdue | due_soon | booked | ok | never_recorded
    days_left: int | None
    booked_for: str | None = None


def add_months(d: date, n: int) -> date:
    m = d.month - 1 + n
    y, m = d.year + m // 12, m % 12 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def load(path: Path) -> dict:
    if not path.exists():
        return {"checkup": [], "refill": []}
    with open(path, "rb") as fh:
        raw = tomllib.load(fh)
    out = {"checkup": [], "refill": []}
    for c in raw.get("checkup", [])[:50]:
        try:
            months = int(c["every_months"])
            if not 1 <= months <= 120:
                raise ValueError
            out["checkup"].append({"name": str(c["name"])[:60], "every_months": months, "last": c.get("last"),
                                   "match": [str(w).lower()[:30] for w in c.get("match", [])][:5]})
        except (KeyError, TypeError, ValueError) as exc:
            raise CareError(f"care.toml: each [[checkup]] needs a name and every_months 1-120 ({c!r:.60})") from exc
    for r in raw.get("refill", [])[:50]:
        try:
            days = int(r["every_days"])
            if not 1 <= days <= 365:
                raise ValueError
            out["refill"].append({"name": str(r["name"])[:60], "every_days": days, "last": r.get("last")})
        except (KeyError, TypeError, ValueError) as exc:
            raise CareError(f"care.toml: each [[refill]] needs a name and every_days 1-365 ({r!r:.60})") from exc
    return out


def record(db_path: Path, kind: str, name: str, day: date) -> None:
    from .store import HealthStore

    with HealthStore(db_path).conn() as c:
        c.executescript(LOG_SCHEMA)
        c.execute("insert or ignore into care_log values(?,?,?)", (name, kind, day.isoformat()))


def _logged(db_path: Path) -> dict[tuple[str, str], date]:
    from .store import HealthStore

    if not db_path.exists():
        return {}
    with HealthStore(db_path).conn() as c:
        c.executescript(LOG_SCHEMA)
        rows = c.execute("select name, kind, max(day) as day from care_log group by name, kind").fetchall()
    return {(r["kind"], r["name"].lower()): date.fromisoformat(r["day"]) for r in rows}


def _latest(cfg_last, logged: date | None) -> date | None:
    vals = [d for d in (cfg_last if isinstance(cfg_last, date) else None, logged) if d]
    return max(vals) if vals else None


def _booking(mails, words: list[str], today: date) -> str | None:
    for m in mails:
        if m.kind != "appointment" or not m.due or m.due < today.isoformat():
            continue
        hay = f"{m.sender} {m.domain} {m.subject}".lower()
        if any(re.search(rf"\b{re.escape(w)}s?\b", hay) for w in words):
            return m.due
    return None


def schedule(care_path: Path, db_path: Path, today: date, mails=()) -> dict:
    cfg = load(care_path)
    logged = _logged(db_path)
    items: list[Due] = []
    for c in cfg["checkup"]:
        last = _latest(c["last"], logged.get(("checkup", c["name"].lower())))
        words = c["match"] or [w for w in re.findall(r"[a-z]{4,}", c["name"].lower()) if w not in ("annual", "check")]
        booked = _booking(mails, words, today)
        if last is None:
            items.append(Due("checkup", c["name"], None, None, "booked" if booked else "never_recorded", None, booked))
            continue
        due = add_months(last, c["every_months"])
        left = (due - today).days
        status = "booked" if booked else "overdue" if left < 0 else "due_soon" if left <= 30 else "ok"
        items.append(Due("checkup", c["name"], last.isoformat(), due.isoformat(), status, left, booked))
    for r in cfg["refill"]:
        last = _latest(r["last"], logged.get(("refill", r["name"].lower())))
        if last is None:
            items.append(Due("refill", r["name"], None, None, "never_recorded", None))
            continue
        due = last + timedelta(days=r["every_days"])
        left = (due - today).days
        status = "overdue" if left < 0 else "due_soon" if left <= 7 else "ok"
        items.append(Due("refill", r["name"], last.isoformat(), due.isoformat(), status, left))
    order = {"overdue": 0, "due_soon": 1, "never_recorded": 2, "booked": 3, "ok": 4}
    items.sort(key=lambda d: (order[d.status], d.days_left if d.days_left is not None else 9999))
    return {"as_of": today.isoformat(), "items": [asdict(i) for i in items], "note": NOTE}
