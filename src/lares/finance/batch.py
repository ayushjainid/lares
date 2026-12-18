"""Categorize many transactions at once: one row per merchant, the model's guess filled in.

The review page groups everything waiting for a category by merchant. Accepting a row categorizes
every transaction from that merchant and remembers the choice, so future imports book it on their
own. `guess_pending` asks the local model about merchants still uncategorized and fills the guess
in, booked if it's sure and flagged for this page if not.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from ..localmodel import Asker
from ..textsafe import clean_untrusted
from . import autocat
from . import categorize as FC
from .ledger import Ledger


@dataclass
class Group:
    key: str
    label: str
    incoming: bool
    ids: list[str] = field(default_factory=list)
    total: Decimal = Decimal(0)
    current: str = ""  # category now (a model guess, or "" if uncategorized)
    guessed: bool = False
    options: list[str] = field(default_factory=list)
    last: date | None = None

    @property
    def count(self) -> int:
        return len(self.ids)


def _signed(t) -> Decimal:
    own = [p for p in t.postings if p.account.startswith(("Assets:", "Liabilities:")) and p.units is not None]
    return own[0].units.number if own else Decimal(0)


def _group(ledger: Ledger, txns, memory: dict[str, str]) -> list[Group]:
    groups: dict[tuple[str, bool], Group] = {}
    for t in txns:
        amt = _signed(t)
        incoming = amt > 0
        key = FC.merchant_key(t.payee) or "?"
        g = groups.get((key, incoming))
        if g is None:
            cat = FC.category_of(t)
            g = groups[(key, incoming)] = Group(key, clean_untrusted(t.payee, 60), incoming,
                                                current="" if cat in FC.UNCATEGORIZED or cat == "Transfer" else cat,
                                                guessed=(t.entry.meta or {}).get("lares_cat") == "model")
            g.options = FC.suggest(ledger, t.payee, memory, incoming)
        g.ids.append(t.id)
        g.total += abs(amt)
        g.last = max(g.last or t.date, t.date)
    return sorted(groups.values(), key=lambda g: (-g.count, -g.total))


def pending_groups(ledger: Ledger, finance_dir: Path) -> list[Group]:
    txns = [t for t in ledger.transactions if FC.needs_review(t) and (t.entry.meta or {}).get("lares_id")]
    return _group(ledger, txns, FC.load_memory(finance_dir))


def guessed_groups(ledger: Ledger, finance_dir: Path, today: date, days: int = 45) -> list[Group]:
    """Booked from a confident model guess recently: shown so a wrong guess is easy to fix."""
    since = today - timedelta(days=days)
    txns = [t for t in ledger.transactions if t.date >= since and not FC.needs_review(t)
            and (t.entry.meta or {}).get("lares_cat") == "model"]
    return _group(ledger, txns, FC.load_memory(finance_dir))


def apply(ledger_path: Path, imports_dir: Path, finance_dir: Path, choices: list[tuple[list[str], str, str]]) -> int:
    """choices: (transaction ids, category, payee to remember). Each is checked like a single recategorize."""
    changed = 0
    for ids, account, payee in choices:
        changed += FC.recategorize(ledger_path, imports_dir, ids, account)
        if payee:
            FC.remember(finance_dir, payee, account)
            autocat.forget(finance_dir, payee)
    return changed


def _mark_guess(account: str, sure: bool):
    set_cat = FC._set_category(account)

    def fn(block: list[str]) -> list[str] | None:
        new = set_cat(list(block))
        if new is None:
            return None
        if not sure:
            new[0] = re.sub(r"^(\d{4}-\d{2}-\d{2}) \* ", r"\1 ! ", new[0])
        if not any("lares_cat:" in b for b in new):
            indent = re.match(r"\s+", new[1]).group(0) if len(new) > 1 and re.match(r"\s+", new[1]) else "  "
            new.insert(1, f'{indent}lares_cat: "model"')
        return new
    return fn


def guess_pending(ledger_path: Path, imports_dir: Path, finance_dir: Path, ask: Asker | None,
                  accept_confidence: float) -> tuple[int, int]:
    """Fill in model guesses for uncategorized imported transactions. Returns (booked, flagged)."""
    ledger = Ledger.load(ledger_path)
    todo = [t for t in ledger.transactions if FC.needs_review(t) and FC.category_of(t) in FC.UNCATEGORIZED
            and (t.entry.meta or {}).get("lares_id")]
    if not todo or ask is None:
        return 0, 0
    cats = sorted(set(FC.categories(ledger)) | set(autocat.DEFAULT_CATEGORIES))
    guesses = autocat.guess([(t.payee, _signed(t) > 0) for t in todo], cats, ask, finance_dir)
    booked = flagged = 0
    by_choice: dict[tuple[str, bool], set[str]] = {}
    for t in todo:
        g = guesses.get(FC.merchant_key(t.payee))
        if g is None:
            continue
        lid = str(t.entry.meta["lares_id"])
        by_choice.setdefault((g.category, g.confidence >= accept_confidence), set()).add(lid)
    for (account, sure), lids in sorted(by_choice.items()):
        if account not in Ledger.load(ledger_path).open_accounts:
            FC.add_category(ledger_path, imports_dir, account, min(t.date for t in todo))
        n = FC._apply(ledger_path, imports_dir, lids, _mark_guess(account, sure))
        booked, flagged = (booked + n, flagged) if sure else (booked, flagged + n)
    return booked, flagged
