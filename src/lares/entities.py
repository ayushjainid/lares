"""The same person, merchant or trip across sources, linked by code with the rule that made each link.

Deterministic keys first: a person is the alias in people.toml (matched as a whole word in calendar
titles, the Splitwise friend's first name and the log of time together); a merchant is the ledger's
merchant key ("SUNNY DAY CAFE #1042" -> "SUNNY DAY CAFE"), matched in subscriptions, receipts in email
and documents; a trip is a prepared trip's dates, so spending and calendar events inside them belong to it.

Unclear matches are never merged silently. Merchant keys that look alike (one key starting with the
other) are listed as "maybe the same" on the merchant page; the owner merges them or says they differ,
and a merge can be undone (entities_links.json). Journal text is never read here: a person page counts
journal days that mention them and links to Journal.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from .config import Settings
from .textsafe import clean_untrusted

LINKS = "entities_links.json"
YEAR = 365


@dataclass
class Link:
    source: str  # Money, Calendar, Splits, Email, Documents, Journal, People, Trips
    text: str
    when: str = ""
    href: str = ""
    rule: str = ""  # how code matched it


@dataclass
class Entity:
    kind: str  # person | merchant | trip
    key: str
    name: str
    facts: list[str] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)
    related: list[tuple[str, str]] = field(default_factory=list)  # (label, href)
    maybe: list[str] = field(default_factory=list)  # merchant keys that might be the same

    @property
    def href(self) -> str:
        return href(self.kind, self.key)


def slug(key: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", key.lower()).strip("-")[:60]


def href(kind: str, key: str) -> str:
    return f"/linked/{kind}/{slug(key)}"


def _money(v) -> str:
    return f"${abs(Decimal(v)):,.2f}"


# ---- merges the owner decided --------------------------------------------------------------------

def _links_path(settings: Settings) -> Path:
    return settings.data_dir / LINKS


def decisions(settings: Settings) -> dict:
    try:
        raw = json.loads(_links_path(settings).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    return {"merged": dict(raw.get("merged", {})), "not_same": [list(p) for p in raw.get("not_same", [])]}


def _save(settings: Settings, d: dict) -> None:
    p = _links_path(settings)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=1), encoding="utf-8")
    tmp.replace(p)


def merge(settings: Settings, other: str, into: str) -> None:
    if not other or not into or other == into:
        raise ValueError("pick two different merchants")
    d = decisions(settings)
    d["merged"][other] = into
    _save(settings, d)


def unmerge(settings: Settings, other: str) -> None:
    d = decisions(settings)
    d["merged"].pop(other, None)
    _save(settings, d)


def not_same(settings: Settings, a: str, b: str) -> None:
    d = decisions(settings)
    pair = sorted([a, b])
    if pair not in d["not_same"]:
        d["not_same"].append(pair)
    _save(settings, d)


# ---- merchants -----------------------------------------------------------------------------------

def _canonical(key: str, merged: dict) -> str:
    seen = set()
    while key in merged and key not in seen:
        seen.add(key)
        key = merged[key]
    return key


def merchant_groups(settings: Settings, ledger, today: date) -> dict[str, list]:
    """canonical merchant key -> spending transactions in the last year."""
    from .finance.categorize import merchant_key

    merged = decisions(settings)["merged"]
    out: dict[str, list] = defaultdict(list)
    since = today - timedelta(days=YEAR)
    for t in ledger.transactions:
        if t.date < since or not t.expense_postings():
            continue
        k = merchant_key(t.payee or t.narration)
        if k:
            out[_canonical(k, merged)].append(t)
    return out


def maybe_same(keys: list[str], not_same_pairs: list[list[str]]) -> dict[str, list[str]]:
    """Keys where one starts with the other word-wise ("BLUE HERON" / "BLUE HERON BISTRO")."""
    no = {tuple(p) for p in not_same_pairs}
    out: dict[str, list[str]] = defaultdict(list)
    for a in keys:
        for b in keys:
            if a < b and tuple(sorted([a, b])) not in no:
                wa, wb = a.split(), b.split()
                n = min(len(wa), len(wb))
                if n and wa[:n] == wb[:n] and len(" ".join(wa[:n])) >= 5:
                    out[a].append(b)
                    out[b].append(a)
    return out


def merchant(settings: Settings, ledger, today: date, key_slug: str, mail=None, vault=None) -> Entity | None:
    from .finance.categorize import category_of
    from .finance_page import pretty

    groups = merchant_groups(settings, ledger, today)
    key = next((k for k in groups if slug(k) == key_slug), None)
    if key is None:
        return None
    txns = sorted(groups[key], key=lambda t: t.date)
    total = sum((-sum((p.units.number for p in t.postings if p.account.startswith(("Assets:", "Liabilities:"))
                       and p.units is not None), Decimal(0)) for t in txns), Decimal(0))
    cats = defaultdict(int)
    cards = defaultdict(int)
    for t in txns:
        cats[pretty(category_of(t))] += 1
        for p in t.postings:
            if p.account.startswith(("Assets:", "Liabilities:")):
                cards[pretty(p.account)] += 1
    e = Entity("merchant", key, key.title())
    e.facts = [f"{len(txns)} purchase{'s' if len(txns) != 1 else ''} in the last year, {_money(total)} in all",
               f"Last on {txns[-1].date:%d %b %Y}",
               "Usually " + max(cats, key=cats.get)]
    if cards:
        e.facts.append("Paid with " + ", ".join(sorted(cards, key=lambda c: -cards[c])[:2]))
    for t in reversed(txns[-8:]):
        amt = -sum((p.units.number for p in t.postings if p.account.startswith(("Assets:", "Liabilities:"))
                    and p.units is not None), Decimal(0))
        e.links.append(Link("Money", f"{_money(amt)} · {pretty(category_of(t))}", t.date.isoformat(),
                            f"/finance/transactions?q={slug(key).replace('-', '+')}", "same merchant key"))
    words = [w for w in key.lower().split() if len(w) >= 4]
    try:
        from .finance.subscriptions import subscriptions

        for x in subscriptions(ledger, today, [])["subscriptions"]:
            if slug(key) in slug(str(x.get("merchant", ""))) or slug(str(x.get("merchant", ""))) in slug(key):
                e.links.append(Link("Recurring", f"{x['cadence']} charge" + (f", {x['amount']}" if x.get('amount') else ""),
                                    x.get("next_expected", ""), "/finance/recurring", "same merchant"))
    except Exception:  # noqa: BLE001, S110 - recurring detection is optional here
        pass
    if mail is not None and words:
        for m in mail.search(" ".join(words[:3]), 5):
            subj = clean_untrusted(getattr(m, "subject", "") or "", 80)
            if subj:
                e.links.append(Link("Email", subj, str(getattr(m, "sent", ""))[:10], "/search", "merchant words"))
    if vault is not None and words:
        for d in vault.list():
            if all(w in d.title.lower() for w in words[:2]):
                e.links.append(Link("Documents", clean_untrusted(d.title, 60), d.expires_on or "", "/setup",
                                    "merchant words in title"))
    d = decisions(settings)
    e.maybe = maybe_same(list(groups), d["not_same"]).get(key, [])[:5]
    merged_in = [k for k, v in d["merged"].items() if _canonical(v, d["merged"]) == key]
    if merged_in:
        e.facts.append("Includes " + ", ".join(k.title() for k in merged_in))
    trips = _trips(settings)
    for tr in trips:
        if any(tr["start"] <= t.date <= tr["end"] for t in txns):
            e.related.append((f"Trip to {tr['destination']}", href("trip", tr["key"])))
    return e


# ---- trips ---------------------------------------------------------------------------------------

def _trips(settings: Settings) -> list[dict]:
    from .lifestyle.trips import prepared

    out = []
    for t in prepared(settings.data_dir).values():
        try:
            s, e = date.fromisoformat(t["start"]), date.fromisoformat(t["end"])
        except (KeyError, ValueError):
            continue
        dest = clean_untrusted(str(t.get("destination", "")), 60)
        out.append({"key": f"{dest} {s.isoformat()}", "destination": dest, "start": s, "end": e})
    return sorted(out, key=lambda t: t["start"])


def trip(settings: Settings, ledger, today: date, key_slug: str, events=None, vault=None) -> Entity | None:
    from .finance.categorize import category_of, merchant_key
    from .finance_page import pretty

    tr = next((t for t in _trips(settings) if slug(t["key"]) == key_slug), None)
    if tr is None:
        return None
    e = Entity("trip", tr["key"], f"Trip to {tr['destination']}")
    days = (tr["end"] - tr["start"]).days + 1
    e.facts = [f"{tr['start']:%a %d %b} to {tr['end']:%a %d %b %Y} · {days} day{'s' if days != 1 else ''}"]
    if ledger is not None:
        spent, by_cat, merchants = Decimal(0), defaultdict(Decimal), defaultdict(Decimal)
        for t in ledger.transactions:
            if tr["start"] <= t.date <= tr["end"]:
                for p in t.expense_postings():
                    spent += p.units.number
                    by_cat[pretty(category_of(t))] += p.units.number
                    merchants[merchant_key(t.payee or t.narration)] += p.units.number
        if spent:
            e.facts.append(f"Spent {_money(spent)} during the trip")
            for c, v in sorted(by_cat.items(), key=lambda kv: -kv[1])[:4]:
                e.links.append(Link("Money", f"{c}: {_money(v)}", "", "/finance/transactions", "dated inside the trip"))
            for m, _v in sorted(merchants.items(), key=lambda kv: -kv[1])[:4]:
                if m:
                    e.related.append((m.title(), href("merchant", m)))
    for ev in events or []:
        if tr["start"] <= ev.start <= tr["end"]:
            e.links.append(Link("Calendar", clean_untrusted(ev.title, 70), ev.start.isoformat(), "",
                                "dated inside the trip"))
    if tr["end"] >= today:
        from .eventprep import _passport_check

        check = _passport_check(settings, vault, tr["end"])
        if check:
            e.facts.append(check)
    from .lifestyle.trips import Trip, prepared_path

    e.related.insert(0, ("Packing list", "/reports/" + prepared_path(settings.reports_dir,
                                                                     Trip(tr["destination"], tr["start"], tr["end"], "")).name))
    return e


# ---- people --------------------------------------------------------------------------------------

def _word(alias: str) -> re.Pattern:
    return re.compile(r"\b" + re.escape(alias.lower()) + r"\b")


def person(settings: Settings, today: date, pid: str, events=None, splits=None, ledger=None) -> Entity | None:
    from .lifestyle import wellbeing as W

    people = W.load_people(settings.people_path) if settings.people_path.exists() else []
    p = next((x for x in people if slug(x.id) == pid or slug(x.alias) == pid), None)
    if p is None:
        return None
    alias = p.alias.lower()
    word = _word(alias)
    e = Entity("person", p.alias, p.alias.title())
    e.facts.append(p.relation.capitalize() + (f" · see them about every {p.cadence_days} days" if p.cadence_days else ""))
    if p.birthday:
        e.facts.append(f"Birthday {p.birthday}")
    if settings.lifestyle_db_path.exists():
        from .lifestyle.store import LifestyleStore

        rows = [r for r in LifestyleStore(settings.lifestyle_db_path).interactions((today - timedelta(days=YEAR)).isoformat())
                if r["person"].lower() == alias]
        if rows:
            e.facts.append(f"{len(rows)} time{'s' if len(rows) != 1 else ''} together logged this year, last {rows[-1]['day']}")
            for r in reversed(rows[-5:]):
                e.links.append(Link("People", f"{str(r['kind']).capitalize()}" + (f", energy {r['energy']}" if r["energy"]
                                                                                   else ""),
                                    r["day"], "/log", "logged with this name"))
    for ev in events or []:
        if ev.start >= today - timedelta(days=30) and word.search(ev.title.lower()):
            e.links.append(Link("Calendar", clean_untrusted(ev.title, 70), ev.start.isoformat(), "",
                                "name in the event title"))
    for row in splits or []:
        if str(row.get("friend", "")).split(" ")[0].lower() == alias:
            e.links.append(Link("Splits", f"{row['count']} unsettled split{'s' if row['count'] != 1 else ''}, "
                                f"they owe {_money(row['total'])}", row.get("last_date", ""), "/finance/splits",
                                "Splitwise friend's first name"))
    if settings.journal_dir.exists():
        from .lifestyle import journal as J

        days = sorted({en.day for en in J.entries(settings.journal_dir, today - timedelta(days=90))
                       if word.search((en.text or "").lower())})
        if days:  # counted here, never quoted: journal text stays on the Journal page
            e.links.append(Link("Journal", f"Mentioned on {len(days)} day{'s' if len(days) != 1 else ''} in the "
                                "last 90", days[-1].isoformat(), "/journal", "name in the entry"))
    if ledger is not None:
        from .finance.categorize import merchant_key

        places = defaultdict(int)
        for t in ledger.transactions:
            if t.date >= today - timedelta(days=YEAR) and word.search(f"{t.narration} {t.payee}".lower()):
                places[merchant_key(t.payee or t.narration)] += 1
        for m, _n in sorted(places.items(), key=lambda kv: -kv[1])[:4]:
            if m:
                e.related.append((m.title(), href("merchant", m)))
    e.links.sort(key=lambda lk: lk.when, reverse=True)
    return e


def people_index(settings: Settings) -> list[tuple[str, str]]:
    from .lifestyle import wellbeing as W

    if not settings.people_path.exists():
        return []
    return [(p.alias.title(), href("person", p.id)) for p in W.load_people(settings.people_path)]


def merchant_index(settings: Settings, ledger, today: date, n: int = 24) -> list[tuple[str, str, Decimal]]:
    out = []
    for k, txns in merchant_groups(settings, ledger, today).items():
        total = sum((p.units.number for t in txns for p in t.expense_postings()), Decimal(0))
        out.append((k.title(), href("merchant", k), total))
    return sorted(out, key=lambda x: -x[2])[:n]


def trip_index(settings: Settings) -> list[tuple[str, str]]:
    return [(f"Trip to {t['destination']} · {t['start']:%b %Y}", href("trip", t["key"])) for t in _trips(settings)]
