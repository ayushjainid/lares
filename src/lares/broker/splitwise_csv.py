"""Read a Splitwise "Export as spreadsheet" CSV on this Mac (free accounts can export).

On the Splitwise website, open a friend (or group), click the gear icon, choose "Export as
spreadsheet". The file has one row per expense: Date, Description, Category, Cost, Currency, then
one column per person with that person's net for the row (positive: they're owed). The last row is
"Total balance".

What Lares keeps: for each export, the number of expenses, your net balance and its date. It also
looks for the lump expenses Lares asked you to add ("Lares: 3 shared expenses, Dec 2-14") and marks
those settlements as confirmed. Descriptions are untrusted text: they are only compared, never stored
or shown to the model.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from ..textsafe import clean_untrusted

MAX_BYTES = 5_000_000
FIXED = ("date", "description", "category", "cost", "currency")


class ExportError(ValueError):
    pass


@dataclass
class Export:
    people: list[str]
    me: str
    others: list[str]
    expenses: int
    my_net: Decimal
    currency: str
    as_of: str | None
    lares_lumps: list[tuple[str, Decimal]] = field(default_factory=list)  # (date, cost) of our own lumps


def _money(v: str) -> Decimal:
    try:
        return Decimal((v or "0").strip().replace(",", "") or "0")
    except InvalidOperation as exc:
        raise ExportError(f"not an amount: {v[:20]!r}") from exc


def _pick_me(people: list[str], me: str) -> str:
    want = " ".join(me.lower().split())
    if not want:
        raise ExportError("tell Lares your name as Splitwise shows it (--me, or [splitwise] my_name)")
    exact = [p for p in people if " ".join(p.lower().split()) == want]
    if len(exact) == 1:
        return exact[0]
    first = [p for p in people if p.lower().split()[:1] == want.split()[:1]]
    if len(first) == 1:
        return first[0]
    raise ExportError(f"couldn't find {me!r} among the {len(people)} people in this export")


def parse(text: str, me: str) -> Export:
    rows = [r for r in csv.reader(io.StringIO(text)) if any(c.strip() for c in r)]
    if not rows:
        raise ExportError("the file is empty")
    head = [c.strip() for c in rows[0]]
    if [c.lower() for c in head[:5]] != list(FIXED) or len(head) < 7:
        raise ExportError("this doesn't look like a Splitwise export (expected Date, Description, Category, Cost, "
                          "Currency and two or more people)")
    people = head[5:]
    mine = _pick_me(people, me)
    col = 5 + people.index(mine)
    net, total_row, count, currency, last = Decimal(0), None, 0, "", None
    lumps = []
    for r in rows[1:]:
        r = r + [""] * (len(head) - len(r))
        desc = clean_untrusted(r[1], 80).strip().lower()
        if desc == "total balance":
            total_row = _money(r[col])
            last = r[0].strip() or last
            currency = currency or r[4].strip()
            continue
        try:
            d = date.fromisoformat(r[0].strip()[:10]).isoformat()
        except ValueError:
            continue
        count += 1
        net += _money(r[col])
        currency = currency or r[4].strip()
        last = max(last or d, d)
        if desc.startswith("lares:"):
            lumps.append((d, _money(r[3])))
    return Export(people, mine, [p for p in people if p != mine], count,
                  total_row if total_row is not None else net, (currency or "USD")[:3].upper(), last, lumps)


def read(path: Path, me: str) -> Export:
    path = Path(path)
    if path.stat().st_size > MAX_BYTES:
        raise ExportError("file is larger than 5 MB")
    return parse(path.read_text(encoding="utf-8-sig", errors="replace"), me)


def import_export(broker, path: Path, me: str, name: str | None = None) -> dict:
    """Save the balance and confirm matching Lares lumps. Returns a summary (no descriptions)."""
    ex = read(path, me)
    friends = broker.store.friends()
    friend = None
    if len(ex.others) == 1:
        other = " ".join(ex.others[0].lower().split())
        hits = [f for f in friends if f.display_name.lower() == other
                or (f.alias and f.alias.lower() == other)
                or f.display_name.lower().split()[:1] == other.split()[:1]]
        friend = hits[0] if len(hits) == 1 else None
    label = (name or (friend.display_name if friend else (ex.others[0] if len(ex.others) == 1 else path.stem)))[:60]
    broker.store.save_snapshot(label, friend.id if friend else None, broker.now().isoformat(), ex.as_of, ex.expenses,
                               str(ex.my_net), ex.currency)
    confirmed = 0
    if friend is not None:
        open_ones = [s for s in broker.store.settlements(friend.id) if s.status == "added"]
        for d, cost in ex.lares_lumps:
            for s in open_ones:
                if Decimal(s.total) == cost and d >= s.last_date:
                    broker.store.confirm_settlement(s.id, broker.now().isoformat())
                    open_ones.remove(s)
                    confirmed += 1
                    break
    broker.audit.append("broker", "splitwise_export_imported", expenses=ex.expenses, people=len(ex.people),
                        matched_friend=friend is not None, confirmed=confirmed)
    return {"name": label, "friend_matched": friend is not None, "expenses": ex.expenses,
            "balance": str(ex.my_net), "currency": ex.currency, "as_of": ex.as_of, "lumps_confirmed": confirmed}
