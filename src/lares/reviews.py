"""Facts for the Sunday review, the monthly recap and the trip helper. Code computes; the model narrates.

Each section is a list of short facts with a link to where they came from. The local model only writes
sentences from those facts (checked by `narrate`), suggests up to three weekly goals, and tells the month
as a short story. Journal text itself is never read here: only counts and mood numbers.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from . import goals as G
from . import narrate
from .config import Settings
from .localmodel import Asker
from .textsafe import clean_untrusted


@dataclass
class Section:
    area: str
    facts: list[str] = field(default_factory=list)
    link: str = ""


def _ledger(settings: Settings):
    from .finance.ledger import Ledger

    return Ledger.load(settings.ledger_path) if settings.ledger_path.exists() else None


def _spent(led, start: date, end: date) -> Decimal:
    total = Decimal(0)
    for t in led.transactions:
        if start <= t.date < end:
            for p in t.postings:
                if p.account.startswith("Expenses:") and p.units is not None:
                    total += p.units.number
    return total


def _workouts(settings: Settings, start: date, end: date) -> int:
    from .health.store import HealthStore

    if not settings.health_db_path.exists():
        return 0
    return sum(1 for w in HealthStore(settings.health_db_path).workouts(start.isoformat())
               if w["start_time"][:10] < end.isoformat())


def _practice(settings: Settings, start: date, end: date) -> int:
    from .lifestyle.store import LifestyleStore

    if not settings.lifestyle_db_path.exists():
        return 0
    return sum(r["minutes"] for r in LifestyleStore(settings.lifestyle_db_path).practice("guitar", start.isoformat())
               if r["day"] < end.isoformat())


def _journal(settings: Settings, start: date, end: date) -> tuple[int, float | None]:
    from .lifestyle.journal import entries

    es = [e for e in entries(settings.journal_dir, start) if e.day < end] if settings.journal_dir.exists() else []
    moods = [e.mood for e in es if e.mood is not None]
    return len(es), (round(sum(moods) / len(moods), 1) if moods else None)


def _people(settings: Settings, start: date, end: date) -> tuple[int, list[str]]:
    from .lifestyle.store import LifestyleStore
    from .lifestyle.wellbeing import load_people, relationship_overview

    if not settings.lifestyle_db_path.exists():
        return 0, []
    store = LifestyleStore(settings.lifestyle_db_path)
    n = sum(1 for r in store.interactions(start.isoformat()) if r["day"] < end.isoformat())
    people = load_people(settings.people_path) if settings.people_path.exists() else []
    overdue = [o["person"] for o in relationship_overview(store, people, end - timedelta(days=1))["overdue"][:3]]
    return n, overdue


# ---- Sunday review ------------------------------------------------------------------------------

def week_sections(settings: Settings, today: date) -> list[Section]:
    end = G.monday(today) + timedelta(days=7) if today.weekday() == 6 else today + timedelta(days=1)
    start = end - timedelta(days=7)
    out = []
    led = _ledger(settings)
    if led is not None:
        spent = _spent(led, start, end)
        usual = sum(_spent(led, start - timedelta(days=7 * i), end - timedelta(days=7 * i)) for i in (1, 2, 3, 4)) / 4
        out.append(Section("Money", [f"Spent ${spent:,.0f} this week vs about ${usual:,.0f} in a usual week"],
                           "/finance/cashflow"))
    wk = _workouts(settings, start, end)
    pr = _practice(settings, start, end)
    out.append(Section("Health", [f"{wk} workout(s) this week", f"{pr} min of guitar practice"], "/"))
    n, overdue = _people(settings, start, end)
    facts = [f"{n} time(s) with people logged"]
    if overdue:
        facts.append("Not in touch for a while: " + ", ".join(clean_untrusted(o, 30) for o in overdue))
    out.append(Section("People", facts, "/"))
    count, mood = _journal(settings, start, end)
    out.append(Section("Journal", [f"{count} journal entr{'y' if count == 1 else 'ies'}"
                                   + (f", average mood {mood} of 5" if mood is not None else "")], "/journal"))
    last = G.week(settings, start)
    if last:
        out.append(Section("Last week's goals", [f"{sum(g['done'] for g in last)} of {len(last)} done: "
                                                 + "; ".join(("✓ " if g["done"] else "") + g["text"] for g in last)],
                           "/review/week"))
    return out


def suggest_goals(sections: list[Section], ask: Asker | None) -> list[str]:
    facts = [f"{s.area}: {f}" for s in sections for f in s.facts]
    out = narrate.narrate(ask, "Suggest up to 3 small, concrete goals for next week, each under 12 words, as the "
                          "sentences. Base them only on the facts.", facts, 3)
    return out["sentences"] if out else []


def week_story(sections: list[Section], ask: Asker | None) -> list[str]:
    facts = [f"{s.area}: {f}" for s in sections for f in s.facts]
    out = narrate.narrate(ask, "Sum up the owner's week in 2-3 sentences.", facts, 3)
    return out["sentences"] if out else []


# ---- monthly recap ------------------------------------------------------------------------------

def month_bounds(month: str | None, today: date) -> tuple[date, date]:
    if month:
        y, m = (int(x) for x in month.split("-"))
        start = date(y, m, 1)
    else:
        start = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
    end = (start + timedelta(days=32)).replace(day=1)
    return start, end


def month_sections(settings: Settings, month: str | None, today: date) -> tuple[str, list[Section]]:
    start, end = month_bounds(month, today)
    prev = (start - timedelta(days=1)).replace(day=1)
    out = []
    led = _ledger(settings)
    if led is not None:
        from .finance import analytics as A

        s = A.monthly_summary(led, start.strftime("%Y-%m"), today)
        facts = [f"Earned ${Decimal(s['income']):,.0f}, spent ${Decimal(s['spent']):,.0f}"]
        if s["savings_rate_pct"] is not None:
            facts.append(f"Saved {s['savings_rate_pct']}% of income")
        top = s["top_categories"][:3]
        if top:
            facts.append("Most went to " + ", ".join(c["category"].split(":")[-1] for c in top))
        nw = A.net_worth(led, 2, min(end - timedelta(days=1), today))
        facts.append(f"Net worth changed by ${Decimal(nw['change_over_period']):,.0f}")
        out.append(Section("Money", facts, "/finance/reports"))
    wk, wk_prev = _workouts(settings, start, end), _workouts(settings, prev, start)
    pr, pr_prev = _practice(settings, start, end), _practice(settings, prev, start)
    out.append(Section("Body and practice", [f"{wk} workouts (previous month {wk_prev})",
                                             f"{pr} min of guitar (previous month {pr_prev})"], "/"))
    count, mood = _journal(settings, start, end)
    n, _ = _people(settings, start, end)
    out.append(Section("Mind and people", [f"{count} journal entries" + (f", average mood {mood} of 5" if mood else ""),
                                           f"{n} time(s) with people logged"], "/journal"))
    done = [g for wk_key, gs in G.history(settings, 8) if start.isoformat() <= wk_key < end.isoformat() for g in gs]
    if done:
        out.append(Section("Weekly goals", [f"{sum(g['done'] for g in done)} of {len(done)} weekly goals done"],
                           "/review/week"))
    return start.strftime("%Y-%m"), out


def month_story(settings: Settings, key: str, sections: list[Section], ask: Asker | None) -> list[str]:
    path = settings.data_dir / "recaps" / f"{key}.json"
    facts = [f"{s.area}: {f}" for s in sections for f in s.facts]
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
        if cached.get("facts") == facts:
            return cached["sentences"]
    except (OSError, ValueError):
        pass
    out = narrate.narrate(ask, "Tell the owner's month as a short, encouraging story in 3-5 sentences. Celebrate "
                          "wins; mention a dip kindly.", facts, 5)
    sentences = out["sentences"] if out else []
    if sentences:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.write_text(json.dumps({"facts": facts, "sentences": sentences}, indent=1), encoding="utf-8")
    return sentences


# ---- trip helper --------------------------------------------------------------------------------

@dataclass
class TripCard:
    key: str
    destination: str
    start: str
    end: str
    days: int
    packing: str = ""  # link to the packing list when it exists
    budget: str = ""
    documents: list[str] = field(default_factory=list)
    reminders: list[str] = field(default_factory=list)


DAILY_AREAS = ("Expenses:Food:Dining", "Expenses:Food:Coffee", "Expenses:Transport", "Expenses:Entertainment",
               "Expenses:Travel")


def trip_cards(settings: Settings, today: date, vault=None, within: int = 30) -> list[TripCard]:
    from .lifestyle import trips as TR

    try:
        events = TR.read_events(settings, today)
    except Exception:  # noqa: BLE001 - no calendar means no trip cards
        return []
    upcoming = TR.upcoming(TR.detect(events, settings.trips.home), today, within)
    if not upcoming:
        return []
    led = _ledger(settings)
    per_day = None
    if led is not None:
        start = today - timedelta(days=90)
        spend = Decimal(0)
        for t in led.transactions:
            if start <= t.date < today:
                for p in t.postings:
                    if p.units is not None and p.account.startswith(DAILY_AREAS):
                        spend += p.units.number
        per_day = spend / 90
    docs = []
    if vault is not None:
        try:
            docs = vault.list("passport")
        except Exception:  # noqa: BLE001
            docs = []
    prepared = TR.prepared(settings.data_dir)
    out = []
    for t in upcoming:
        days = (t.end - t.start).days + 1
        card = TripCard(t.key(), clean_untrusted(t.destination, 60), t.start.isoformat(), t.end.isoformat(), days)
        if t.key() in prepared:
            card.packing = f"/reports/{TR.prepared_path(settings.reports_dir, t).name}"
        else:
            card.reminders.append(f"Packing list is made {settings.trips.lead_days} days before you leave")
        if per_day is not None and per_day > 0:
            est = (per_day * Decimal("1.5") * days).quantize(Decimal("1"))
            card.budget = (f"About ${est:,.0f} for {days} day(s): 1.5× your usual ${per_day:,.0f} a day on food, "
                           "transport and fun, before flights and hotels")
        if docs:
            limit = t.end + timedelta(days=183)
            for d in docs:
                if d.expires_on and date.fromisoformat(d.expires_on) < limit:
                    card.documents.append(f"Passport expires {d.expires_on}: many countries need 6 months left "
                                          "after you return. Check before you go.")
                elif d.expires_on:
                    card.documents.append(f"Passport valid until {d.expires_on}")
        elif vault is not None:
            card.documents.append("No passport in the vault; if this trip crosses a border, add a scan on /setup")
        if (t.start - today).days <= 2:
            card.reminders.append("Leaving soon: charge devices, download offline maps")
        out.append(card)
    return out


def as_dict(x) -> dict:
    return asdict(x)
