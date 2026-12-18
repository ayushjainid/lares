"""Get ready: for what's coming soon, what Lares already has that helps.

Two sources. Calendar events today and tomorrow, sorted by fixed word rules (an appointment, a date or
dinner with someone you track, a flight or trip). And everything in Coming up within its own window:
booked checkups (3 days, with a printable visit pack), trips (7 days, with a passport check), payments
and renewals (3 days), document expiries (30 days) and birthdays (3 days). Each lists only things Lares
holds. Event titles are untrusted calendar text: they're cleaned, shown as data and never followed.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from .config import Settings
from .textsafe import clean_untrusted

E = html.escape
HEALTH = re.compile(r"\b(doctor|dr\.?|dentist|dental|clinic|checkup|check-up|physical|appointment|lab|blood|"
                    r"derm|eye exam|optometrist|therapy|therapist|physio)\b", re.I)
TRAVEL = re.compile(r"\b(flight|fly|airport|trip|hotel|check-in|train)\b", re.I)
SOCIAL = re.compile(r"\b(date|dinner|lunch|drinks|coffee|brunch|meet|birthday)\b", re.I)


@dataclass
class Prep:
    when: date
    title: str
    kind: str  # health | travel | people | money | documents
    notes: list[str] = field(default_factory=list)
    links: list[tuple[str, str]] = field(default_factory=list)  # (label, href)


def _docs(settings: Settings, vault, words: tuple[str, ...]) -> list[str]:
    if vault is None:
        if not (settings.data_dir / "documents" / "recipients.txt").exists():
            return []
        from .documents.vault import Vault

        vault = Vault(settings)
    return [clean_untrusted(d.title, 60) for d in vault.list() if any(w in (d.title + " " + d.kind).lower()
                                                                          for w in words)][:3]


def _last_labs(settings: Settings) -> str:
    if not settings.health_db_path.exists():
        return ""
    from .health.store import HealthStore

    rows = HealthStore(settings.health_db_path).labs()
    return max((r["collected_on"] for r in rows), default="")


def _people(settings: Settings, today: date) -> dict[str, str]:
    """alias (lower) -> last contact day, for people you track."""
    if not (settings.people_path.exists() and settings.lifestyle_db_path.exists()):
        return {}
    from .lifestyle import wellbeing as W
    from .lifestyle.store import LifestyleStore

    people = W.load_people(settings.people_path)
    last: dict[str, str] = {}
    for r in LifestyleStore(settings.lifestyle_db_path).interactions((today - timedelta(days=400)).isoformat()):
        last[r["person"]] = max(last.get(r["person"], ""), r["day"])
    return {p.alias.lower(): last.get(p.alias.lower(), "") for p in people}


def collect(settings: Settings, today: date, vault=None, events=None) -> list[Prep]:
    if events is None:
        try:
            from .lifestyle.trips import read_events

            events = read_events(settings, today)
        except Exception:  # noqa: BLE001 - no calendar is fine
            return []
    soon = [e for e in events if today <= e.start <= today + timedelta(days=1)][:8]
    out: list[Prep] = []
    people = None
    for e in soon:
        title = clean_untrusted(e.title, 80)
        if not title:
            continue
        if HEALTH.search(title):
            p = Prep(e.start, title, "health")
            docs = _docs(settings, vault, ("insurance", "medical", "id card"))
            if docs:
                p.notes.append("Bring: " + ", ".join(docs))
            last = _last_labs(settings)
            if last:
                p.notes.append(f"Your last lab results are from {last}.")
                p.links.append(("Health review", "/reports/health"))
            p.notes.append("Questions you want to ask? Write them in Journal so you have them there.")
            out.append(p)
        elif TRAVEL.search(title):
            p = Prep(e.start, title, "travel")
            docs = _docs(settings, vault, ("passport", "license", "id card", "boarding"))
            if docs:
                p.notes.append("Documents in your vault: " + ", ".join(docs))
            p.links.append(("Packing", "/reports"))
            out.append(p)
        elif SOCIAL.search(title):
            people = _people(settings, today) if people is None else people
            who = [a for a in people if re.search(r"\b" + re.escape(a) + r"\b", title.lower())]
            if not who:
                continue
            p = Prep(e.start, title, "people")
            for a in who[:2]:
                seen = people[a]
                p.notes.append(f"You last logged time with {a.title()} on {seen}." if seen
                               else f"No time with {a.title()} logged yet.")
            p.links.append(("Log it after", "/log"))
            out.append(p)
    return out


def _slug(key: str) -> str:
    from .entities import slug

    return slug(key)


WINDOW = {"Health": 3, "Travel": 7, "Finance": 3, "Documents": 30, "People": 3}
PASSPORT_MONTHS = 6  # many countries want this much validity left after the trip


def _passport_check(settings: Settings, vault, trip_end: date) -> str:
    if vault is None:
        if not (settings.data_dir / "documents" / "recipients.txt").exists():
            return ""
        from .documents.vault import Vault

        vault = Vault(settings)
    for d in vault.list():
        if d.kind == "passport" and d.expires_on:
            exp = date.fromisoformat(d.expires_on)
            need = trip_end + timedelta(days=PASSPORT_MONTHS * 30)
            if exp < need:
                return (f"Your passport expires {exp:%d %b %Y}, less than {PASSPORT_MONTHS} months after you're back. "
                        "Check the entry rules for where you're going.")
            return f"Passport is valid until {exp:%d %b %Y}."
    return ""


def from_upcoming(settings: Settings, today: date, vault=None, events=None) -> list[Prep]:
    """Get ready items for Coming up entries inside their window."""
    if events is None:
        from . import upcoming as UP

        events = UP.collect(settings, today, vault)
    out: list[Prep] = []
    people = None
    for e in events:
        days = (e.when - today).days
        if days < 0 or days > WINDOW.get(e.area, 0):
            continue
        title = clean_untrusted(e.title, 80)
        if e.area == "Health" and title.endswith("appointment"):
            p = Prep(e.when, title, "health")
            docs = _docs(settings, vault, ("insurance", "medical", "id card"))
            if docs:
                p.notes.append("Bring: " + ", ".join(docs))
            p.notes.append("A one-page visit pack has your recent flagged results and medicines to print.")
            p.links += [("Visit pack", "/prep/visit"), ("Health review", "/reports/health")]
        elif e.area == "Health":
            p = Prep(e.when, title, "health", [e.detail] if e.detail else [])
            p.links.append(("Care schedule", "/health"))
        elif e.area == "Travel":
            p = Prep(e.when, title, "travel", [e.detail] if e.detail else [])
            check = _passport_check(settings, vault, getattr(e, "end", None) or e.when)
            if check:
                p.notes.append(check)
            p.links.append(("Packing list", e.link or "/reports"))
            p.links.append(("Trip page", f"/linked/trip/{_slug(title[len('Trip to '):] + ' ' + e.when.isoformat())}"))
        elif e.area == "Finance":
            p = Prep(e.when, title, "money", [e.detail] if e.detail else [])
            if "renews" in title:
                p.notes.append("Still using it? Cancelling before it renews saves the next charge.")
            p.links.append(("Details", e.link or "/finance/recurring"))
        elif e.area == "Documents":
            p = Prep(e.when, title, "documents", ["Renewals can take weeks; starting now leaves room."])
            p.links.append(("Your documents", e.link or "/setup"))
        elif e.area == "People":
            people = _people(settings, today) if people is None else people
            name = title.split("'s birthday")[0].lower()
            seen = people.get(name, "")
            p = Prep(e.when, title, "people", [f"You last logged time with {name.title()} on {seen}." if seen
                                               else f"No time with {name.title()} logged yet."])
            p.links += [("Log it after", "/log"), (f"{name.title()}'s page", f"/linked/person/{_slug(name)}")]
        else:
            continue
        out.append(p)
    return out


def everything(settings: Settings, today: date, vault=None, events=None, upcoming=None) -> list[Prep]:
    """Calendar events plus Coming up, without repeating the same thing, soonest first."""
    out = collect(settings, today, vault, events)
    try:
        more = from_upcoming(settings, today, vault, upcoming)
    except Exception:  # noqa: BLE001 - Coming up failing still leaves the calendar items
        more = []
    seen = {(p.when, p.title.lower()) for p in out}
    out += [p for p in more if (p.when, p.title.lower()) not in seen]
    return sorted(out, key=lambda p: (p.when, p.kind))[:6]


def panel(items: list[Prep], today: date, chat_url: str = "") -> str:
    if not items:
        return ""
    from . import ui

    area = {"health": "Health", "travel": "Travel", "people": "People", "money": "Finance",
            "documents": "Documents"}
    rows = []
    for p in items:
        n = (p.when - today).days
        when = "Today" if n == 0 else "Tomorrow" if n == 1 else f"{p.when:%a %d %b}"
        ask = ui.spark(chat_url, f"I have '{p.title}' {when.lower()}. Lares notes: {' '.join(p.notes)} "
                                 "Help me get ready.", p.title)
        links = "".join(f"<a href='{E(h)}'>{E(t)}</a>" for t, h in p.links)
        rows.append(f"<li><p class=ihead>{ui.mark(area[p.kind], 9)}<strong>{E(when)}: {E(p.title)}</strong>{ask}</p>"
                    + "".join(f"<p class=muted>{E(n)}</p>" for n in p.notes)
                    + (f"<p class=links>{links}</p>" if links else "") + "</li>")
    return (f"<section class='card panel prep'><h2>Get ready</h2><ul class=preplist>{''.join(rows)}</ul>"
            "<p class='small more'><a href=/linked>People, merchants and trips, linked</a></p></section>")


# ---- visit pack: one printable page for a clinician visit -----------------------------------------

def visit_pack(settings: Settings, today: date) -> dict:
    """Flagged lab results and the medicines/refills Lares tracks. Data only; no interpretation."""
    out: dict = {"flags": [], "medicines": [], "last_labs": ""}
    if settings.health_db_path.exists():
        from .health import analysis as H
        from .health.store import HealthStore

        hs = HealthStore(settings.health_db_path)
        out["flags"] = [{"name": clean_untrusted(f.name, 60), "value": f.value, "unit": f.unit, "date": f.date,
                         "detail": clean_untrusted(f.detail, 120)} for f in H.lab_flags(hs)[:12]]
        out["last_labs"] = _last_labs(settings)
    if settings.care_path.exists():
        from .health import care as C

        for d in C.schedule(settings.care_path, settings.health_db_path, today)["items"]:
            if d["kind"] == "refill":
                out["medicines"].append({"name": clean_untrusted(d["name"], 60), "next": d.get("due") or ""})
    return out


def visit_pack_page(pack: dict, today: date) -> str:
    rows = "".join(f"<tr><td>{E(f['name'])}</td><td class=num>{E(f['value'])} {E(f['unit'])}</td>"
                   f"<td>{E(f['date'])}</td><td class=muted>{E(f['detail'])}</td></tr>" for f in pack["flags"])
    flags = (f"<table class=vtable><thead><tr><th>Result</th><th class=num>Value</th><th>Date</th><th>Note</th>"
             f"</tr></thead><tbody>{rows}</tbody></table>" if rows
             else "<p class=muted>No results outside their range in what Lares holds.</p>")
    meds = "".join(f"<li>{E(m['name'])}" + (f" <span class=muted>· next refill {E(m['next'])}</span>" if m["next"]
                                             else "") + "</li>" for m in pack["medicines"])
    meds = f"<ul>{meds}</ul>" if meds else "<p class=muted>No medicines or refills tracked in Lares.</p>"
    lines = "".join("<li class=qline></li>" for _ in range(5))
    return ("<main class='prose visitpack'><div class=noprint><a class=btn href=/>Back to Today</a> "
            "<button class='btn primary' type=button data-print>Print or save as PDF</button></div>"
            f"<h1>Visit pack</h1><p class=muted>Prepared {today:%d %B %Y} from what Lares holds on this Mac"
            + (f"; last lab results {E(pack['last_labs'])}" if pack["last_labs"] else "") + ".</p>"
            f"<section><h2>Results outside their range</h2>{flags}</section>"
            f"<section><h2>Medicines and refills</h2>{meds}</section>"
            f"<section><h2>Questions to ask</h2><ol class=qlines>{lines}</ol></section>"
            "<p class='small muted'>This lists your data for the conversation with your clinician. Lares doesn't "
            "interpret it or suggest changes to any treatment.</p></main>")
