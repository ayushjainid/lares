"""'I noticed' cards: links across your life that code found, each with why you're seeing it.

Sources (all computed by tested code, nothing guessed):
- patterns across weeks (sleep, workouts, dates, practice vs mood and burnout), from lifestyle.patterns;
- a spending category running well above its usual month;
- a subscription whose price went up.

The local model may reword a card's title into one friendlier sentence, checked by `narrate.checked`.
"Not useful" hides a card and shows that kind less; that feedback stays in insights_feedback.json.
Cards expire: each shows for SHOW_DAYS from the day it first appeared, then steps aside. If its finding
goes away and comes back later, it counts as new. First and last seen dates stay in insights_seen.json.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from . import narrate
from .config import Settings
from .localmodel import Asker
from .textsafe import clean_untrusted

FEEDBACK = "insights_feedback.json"
SEEN = "insights_seen.json"
SHOW_DAYS = 7
BASE = {"pattern": 1.0, "spending": 0.9, "price": 0.8}


@dataclass
class Insight:
    id: str
    kind: str  # pattern | spending | price
    title: str
    detail: str
    why: str
    link: str
    weight: float = 1.0
    days_left: int = SHOW_DAYS


def _id(kind: str, key: str) -> str:
    return kind + "_" + hashlib.sha256(key.encode()).hexdigest()[:10]


def _patterns(settings: Settings, today: date) -> list[Insight]:
    from .lifestyle.patterns import NOTE, patterns

    out = []
    for p in patterns(settings, today).get("patterns", []):
        key = f"{p['driver']}|{p['outcome']}|{p['lag_weeks']}|{'better' if p['high_is_better'] else 'worse'}"
        out.append(Insight(_id("pattern", key), "pattern", p["text"], NOTE,
                           f"Compared {p['weeks']} of your own weeks; shown when the gap is big enough to matter.",
                           "/reports", abs(p["difference"])))
    return out


EARLIEST_DAY = 10
MIN_PURCHASES = 2
ONE_OFF_SHARE = Decimal("0.75")


def _spending(settings: Settings, today: date) -> list[Insight]:
    from .finance.ledger import Ledger
    from .finance.subscriptions import BILL_ACCOUNTS

    if not settings.ledger_path.exists():
        return []
    led = Ledger.load(settings.ledger_path)
    start = today.replace(day=1)
    if (today - start).days + 1 < EARLIEST_DAY:  # the first week or so is mostly noise
        return []
    months = []
    m = start
    for _ in range(3):
        m = (m - timedelta(days=1)).replace(day=1)
        months.append(m)
    by: dict[str, list[Decimal]] = {}
    buys: dict[str, list[Decimal]] = {}  # this month's purchases per category
    for t in led.transactions:
        for p in t.postings:
            if (not p.account.startswith("Expenses:") or p.account.startswith(BILL_ACCOUNTS) or p.units is None
                    or p.units.number <= 0):
                continue  # bills land once a month, so a pace comparison would mislead
            key = p.account.rsplit(":", 1)[0] if p.account.count(":") > 1 else p.account
            slot = by.setdefault(key, [Decimal(0)] * 4)
            if t.date >= start and t.date <= today:
                slot[0] += p.units.number
                buys.setdefault(key, []).append(p.units.number)
            for i, ms in enumerate(months, 1):
                me = (ms + timedelta(days=32)).replace(day=1)
                if ms <= t.date < me:
                    slot[i] += p.units.number
    frac = Decimal((today - start).days + 1) / Decimal(30)
    out = []
    for acct, (now, *prev) in by.items():
        usual = sum(prev) / 3
        if usual < 50 or now < 40:
            continue
        mine = buys.get(acct, [])
        if len(mine) < MIN_PURCHASES or max(mine) > now * ONE_OFF_SHARE:
            continue  # one big purchase is a one-off, not a pace
        pace = usual * frac
        if now > pace * Decimal("1.4") and now - pace >= 40:
            name = acct.split(":", 1)[1].replace(":", " · ")
            out.append(Insight(_id("spending", f"{acct}|{start}"), "spending",
                               f"{name} is running ahead this month: ${now:,.0f} so far vs about ${pace:,.0f} by "
                               f"this point in a usual month",
                               f"Your usual month is about ${usual:,.0f}, from the last 3 months.",
                               "Shown when a category is 40% and at least $40 ahead of its usual pace.",
                               "/finance/reports", float((now - pace) / max(pace, Decimal(1)))))
    return out


def _prices(settings: Settings, today: date) -> list[Insight]:
    from .finance.ledger import Ledger
    from .finance.subscriptions import from_ledger

    if not settings.ledger_path.exists():
        return []
    out = []
    for s in from_ledger(Ledger.load(settings.ledger_path), today):
        if s.price_change and s.status == "active" and "+" in s.price_change:
            out.append(Insight(_id("price", f"{s.merchant}|{s.price_change}"), "price",
                               f"{clean_untrusted(s.merchant, 40)} went up: {s.price_change}",
                               f"Charged {s.cadence}; about ${s.per_year} a year now.",
                               "Shown when a regular charge's latest amount is higher than the one before.",
                               "/finance/recurring", 0.5))
    return out


def _feedback(settings: Settings) -> dict:
    try:
        return json.loads((settings.data_dir / FEEDBACK).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def not_useful(settings: Settings, iid: str) -> None:
    fb = _feedback(settings)
    fb.setdefault("hidden", [])
    if iid not in fb["hidden"]:
        fb["hidden"] = (fb["hidden"] + [iid])[-500:]
        kind = iid.split("_", 1)[0]
        fb.setdefault("not_useful", {})[kind] = fb.get("not_useful", {}).get(kind, 0) + 1
    p = settings.data_dir / FEEDBACK
    p.write_text(json.dumps(fb, indent=1), encoding="utf-8")


def all_insights(settings: Settings, today: date) -> list[Insight]:
    out: list[Insight] = []
    for fn in (_patterns, _spending, _prices):
        try:
            out += fn(settings, today)
        except Exception:  # noqa: BLE001, S112 - one broken source must not hide the rest
            continue
    return out


def _fresh(settings: Settings, items: list[Insight], today: date) -> list[Insight]:
    """Keep cards first seen within SHOW_DAYS; a finding that went away for SHOW_DAYS counts as new."""
    path = settings.data_dir / SEEN
    try:
        seen = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        seen = {}
    out = []
    for i in items:
        rec = seen.get(i.id) or {}
        try:
            first, last = date.fromisoformat(rec["first"]), date.fromisoformat(rec["last"])
        except (KeyError, ValueError):
            first = last = None
        if first is None or (today - last).days > SHOW_DAYS:
            first = today
        seen[i.id] = {"first": first.isoformat(), "last": max(today, last or today).isoformat()}
        age = (today - first).days
        if age < SHOW_DAYS:
            i.days_left = SHOW_DAYS - age
            out.append(i)
    cutoff = today - timedelta(days=90)
    seen = {k: v for k, v in seen.items() if v.get("last", "") >= cutoff.isoformat()}
    try:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(seen, indent=1), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass
    return out


def ranked(settings: Settings, today: date) -> list[Insight]:
    fb = _feedback(settings)
    hidden = set(fb.get("hidden", []))
    penalty = fb.get("not_useful", {})
    keep = _fresh(settings, [i for i in all_insights(settings, today) if i.id not in hidden], today)
    for i in keep:
        i.weight = BASE.get(i.kind, 0.5) * (1 + min(i.weight, 3)) / (1 + penalty.get(i.kind, 0))
    return sorted(keep, key=lambda i: -i.weight)


def reworded(settings: Settings, items: list[Insight], ask: Asker | None) -> list[Insight]:
    """One friendlier sentence per card from the local model, cached by card id; code-checked."""
    path = settings.data_dir / "insights_words.json"
    try:
        cache = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}
    changed = False
    for i in items:
        if i.id not in cache and ask is not None:
            out = narrate.narrate(ask, "Rewrite this finding as one friendly sentence. Keep every number exactly.",
                                  [i.title, i.detail], 1)
            cache[i.id] = out["sentences"][0] if out else ""
            changed = True
        if cache.get(i.id):
            i.title = cache[i.id]
    if changed:
        path.write_text(json.dumps(dict(list(cache.items())[-300:]), indent=1), encoding="utf-8")
    return items
