"""Coming up: bills, renewals, refills, checkups, document expiries, trips and birthdays in date order.

Every date is computed by code from data Lares already holds. "Done" hides that one occurrence and
"Snooze" hides it for three days; both are stored locally as ids, nothing else.
"""

from __future__ import annotations

import calendar
import hashlib
import html
import json
import re
from dataclasses import dataclass
from datetime import date, timedelta

from .config import Settings

E = html.escape
HORIZON = 30
DOC_HORIZON = 60
SNOOZE_DAYS = 3
STATE = "upcoming_state.json"


@dataclass
class Event:
    when: date
    area: str
    title: str
    detail: str = ""
    link: str = ""
    end: date | None = None  # trips: the last day

    @property
    def key(self) -> str:
        return hashlib.sha256(f"{self.when}|{self.area}|{self.title}".encode()).hexdigest()[:16]


def _next_due(today: date, day: int) -> date:
    last = calendar.monthrange(today.year, today.month)[1]
    due = today.replace(day=min(day, last))
    if due < today:
        nxt = (today.replace(day=1) + timedelta(days=32)).replace(day=1)
        due = nxt.replace(day=min(day, calendar.monthrange(nxt.year, nxt.month)[1]))
    return due


def _money(s: Settings, today: date) -> list[Event]:
    from .finance import debts as D
    from .finance.ledger import Ledger
    from .finance.subscriptions import subscriptions
    from .mail.store import MailStore

    if not s.ledger_path.exists():
        return []
    led, out = Ledger.load(s.ledger_path), []
    for d in D.debts(led, today, s.finance_dir):
        if d.due_day and d.owed > 0:
            out.append(Event(_next_due(today, d.due_day), "Finance", f"{d.name} payment",
                             f"${d.payment:,.2f} planned" if d.payment else "no monthly payment set", "/finance/debts"))
    r = subscriptions(led, today, MailStore(s.data_dir).recent((today - timedelta(days=400)).isoformat(), None, 500))
    for x in r["subscriptions"]:
        if x["kind"] == "subscription" and x["status"] == "active" and x.get("next_expected"):
            price = f"${x['amount']} {x['cadence']}" if x["amount"] else x["cadence"]
            out.append(Event(date.fromisoformat(x["next_expected"]), "Finance", f"{x['merchant']} renews", price,
                             "/finance/recurring"))
    return out


def _care(s: Settings, today: date) -> list[Event]:
    from .health import care as C
    from .mail.store import MailStore

    if not s.care_path.exists():
        return []
    mails = MailStore(s.data_dir).recent((today - timedelta(days=120)).isoformat(), "appointment", 100)
    out = []
    for d in C.schedule(s.care_path, s.health_db_path, today, mails)["items"]:
        if d["kind"] == "checkup" and d["status"] == "booked" and d.get("booked_for"):
            try:
                out.append(Event(date.fromisoformat(str(d["booked_for"])[:10]), "Health", f"{d['name']} appointment"))
            except ValueError:
                pass
        elif d.get("due"):
            verb = "Refill" if d["kind"] == "refill" else "Book"
            out.append(Event(date.fromisoformat(d["due"]), "Health", f"{verb} {d['name']}"))
    return out


def _documents(s: Settings, today: date, vault=None) -> list[Event]:
    if vault is None:
        if not (s.data_dir / "documents" / "recipients.txt").exists():
            return []
        from .documents.vault import Vault

        vault = Vault(s)
    return [Event(date.fromisoformat(d.expires_on), "Documents", f"{d.title} expires", "", "/setup")
            for d in vault.expiring(today, DOC_HORIZON)]


def _people(s: Settings, today: date) -> list[Event]:
    from .lifestyle import wellbeing as W
    from .lifestyle.store import LifestyleStore

    if not (s.lifestyle_db_path.exists() and s.people_path.exists()):
        return []
    rel = W.relationship_overview(LifestyleStore(s.lifestyle_db_path), W.load_people(s.people_path), today)
    return [Event(today + timedelta(days=b["in_days"]), "People", f"{b['person']}'s birthday")
            for b in rel["birthdays_next_14_days"]]


def _trips(s: Settings, today: date) -> list[Event]:
    from .lifestyle.trips import Trip, prepared, prepared_path

    out = []
    for t in prepared(s.data_dir).values():
        start, end = date.fromisoformat(t["start"]), date.fromisoformat(t["end"])
        if end >= today:
            trip = Trip(t["destination"], start, end, "")
            out.append(Event(start, "Travel", f"Trip to {trip.destination}", f"until {end:%a %d %b}",
                             "/reports/" + prepared_path(s.reports_dir, trip).name, end))
    return out


def _calendar(s: Settings, today: date) -> list[Event]:
    """Your calendar (Google Calendar copy, .ics files, macOS Calendar), the next week. Titles are untrusted."""
    from .lifestyle.trips import read_events

    out = []
    for e in read_events(s, today):
        if not (today <= e.start <= today + timedelta(days=7)) or e.status == "cancelled":
            continue
        when = "all day" if e.all_day else f"{e.time}–{e.end_time}" if e.end_time else e.time
        out.append(Event(e.start, "Calendar", e.title or "(no title)",
                         " · ".join(x for x in (when, e.location) if x), "", e.end if e.end > e.start else None))
    return out


def _mail(s: Settings, today: date) -> list[Event]:
    """Invites and dated to-dos found in email (mail/triage.py)."""
    from .mail import triage as TG
    from .mail.store import MailStore

    out = []
    for i in TG.collect(MailStore(s.data_dir), today, reply_days=s.email.reply_days,
                        followup_days=s.email.followup_days):
        if i.due and i.kind in (TG.INVITE, TG.TODO):
            detail = re.sub(r"^(?:today|tomorrow|yesterday|[A-Z][a-z]{2} \d{1,2} [A-Z][a-z]{2}) ?", "", i.detail)
            out.append(Event(date.fromisoformat(i.due), "Calendar" if i.kind == TG.INVITE else "Email",
                             ("Invite: " if i.kind == TG.INVITE else "") + i.title, detail.lstrip(" ·"), "/mail"))
    return out


def _state(s: Settings) -> dict:
    try:
        return json.loads((s.data_dir / STATE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def mark(s: Settings, key: str, action: str, today: date) -> None:
    if not (len(key) == 16 and all(c in "0123456789abcdef" for c in key)) or action not in ("done", "snooze"):
        raise ValueError("unknown item")
    st = {k: v for k, v in _state(s).items() if v.get("until", "9999") >= today.isoformat()}
    st[key] = {"until": (today + timedelta(days=SNOOZE_DAYS)).isoformat()} if action == "snooze" else {"done": True}
    path = s.data_dir / STATE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(st), encoding="utf-8")
    tmp.replace(path)


def collect(s: Settings, today: date, vault=None, horizon: int = HORIZON) -> list[Event]:
    out: list[Event] = []
    for fn in (_money, _care, lambda a, b: _documents(a, b, vault), _people, _trips, _calendar, _mail):
        try:
            out += fn(s, today)
        except Exception:  # noqa: BLE001, S112 - one source failing shouldn't hide the rest
            continue
    st = _state(s)
    keep = []
    for e in out:
        if e.when > today + timedelta(days=DOC_HORIZON if e.area == "Documents" else horizon):
            continue
        if e.when < today - timedelta(days=30):
            continue
        mark_ = st.get(e.key, {})
        if mark_.get("done") or mark_.get("until", "") >= today.isoformat():
            continue
        keep.append(e)
    return sorted(keep, key=lambda e: (e.when, e.area, e.title))


def when_words(d: date, today: date) -> str:
    n = (d - today).days
    if n < 0:
        return f"{-n} day{'s' if n != -1 else ''} late"
    return "Today" if n == 0 else "Tomorrow" if n == 1 else f"{d:%a %d %b}"


def _row(e: Event, today: date, csrf: str, back: str, chat_url: str = "") -> str:
    from . import ui

    late = " late" if e.when < today else ""
    title = f"<a href='{E(e.link)}'>{E(e.title)}</a>" if e.link else E(e.title)
    return (f"<li class='up{late}'><span class=when>{E(when_words(e.when, today))}</span>"
            f"<span class=what>{ui.mark(e.area, 9)}{title}"
            + (f" <span class=muted>· {E(e.detail)}</span>" if e.detail else "") + "</span>"
            "<form method=post action=/upcoming class=upact>"
            + ui.spark(chat_url, f"Coming up on {e.when:%a %d %b %Y} ({when_words(e.when, today).lower()}): {e.title}"
                       + (f" ({e.detail})" if e.detail else "") + ". What should I do before then?", e.title)
            + f"<input type=hidden name=csrf value='{E(csrf)}'>"
            f"<input type=hidden name=key value='{e.key}'><input type=hidden name=back value='{E(back)}'>"
            f"<button class='btn sm' name=do value=snooze aria-label='Snooze {E(e.title)} for 3 days'>Snooze</button>"
            f"<button class='btn sm' name=do value=done aria-label='Mark {E(e.title)} done'>Done</button></form></li>")


def panel(events: list[Event], today: date, csrf: str, shown: int = 5, chat_url: str = "") -> str:
    if not events:
        return ""
    rows = "".join(_row(e, today, csrf, "/", chat_url) for e in events[:shown])
    more = f"<a href=/upcoming>All {len(events)} in the next 30 days</a>" if len(events) > shown else \
        "<a href=/upcoming>Next 30 days</a>"
    return f"<section class='card panel' id=upcoming><h2>Coming up</h2><ul class=uplist>{rows}</ul>{more}</section>"


def page(events: list[Event], today: date, csrf: str, msg: str = "", chat_url: str = "") -> str:
    weeks: dict[str, list[Event]] = {}
    for e in events:
        n = (e.when - today).days
        label = "Late" if n < 0 else "This week" if n < 7 else "Next week" if n < 14 else "Later this month" \
            if n <= 31 else "Further out"
        weeks.setdefault(label, []).append(e)
    flash = f"<p class=flash role=status>{E(msg)}</p>" if msg else ""
    body = "".join(f"<section class=sec><h2>{E(k)}</h2><ul class=uplist>"
                   + "".join(_row(e, today, csrf, "/upcoming", chat_url) for e in v) + "</ul></section>"
                   for k, v in weeks.items())
    return ("<main class=prose><h1>Coming up</h1><p class=lede>Bills, renewals, refills, checkups, expiring "
            "documents, trips, birthdays, your calendar and email to-dos, in date order.</p>" + flash
            + (body or "<p class='card muted'>Nothing dated in the next 30 days.</p>") + "</main>")
