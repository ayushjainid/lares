"""Cash-flow reports for any date range, worked out by code: income by source, spending by category,
saved, a month-by-month trend, and the change against the same-length period before."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from .analytics import _txn_amount, add_months, category, under
from .ledger import Ledger

PRESETS = {"month": "This month", "last-month": "Last month", "3m": "Last 3 months", "ytd": "Year to date",
           "12m": "Last 12 months"}
MAX_DAYS = 3 * 366


def preset_range(name: str, today: date) -> tuple[date, date]:
    """(start, end exclusive)."""
    first = today.replace(day=1)
    if name == "last-month":
        return add_months(first, -1), first
    if name == "3m":
        return add_months(first, -2), today + timedelta(days=1)
    if name == "ytd":
        return today.replace(month=1, day=1), today + timedelta(days=1)
    if name == "12m":
        return add_months(first, -11), today + timedelta(days=1)
    return first, today + timedelta(days=1)


@dataclass
class Report:
    start: date
    end: date  # exclusive
    income: dict[str, Decimal]  # source -> amount
    spending: dict[str, Decimal]  # category -> amount (net of refunds)
    months: list[tuple[date, Decimal, Decimal]]  # (month, income, spending)
    previous: dict[str, Decimal]  # category -> amount in the period before
    tag: str = ""
    within: str = ""

    @property
    def total_income(self) -> Decimal:
        return sum(self.income.values(), Decimal(0))

    @property
    def total_spending(self) -> Decimal:
        return sum(self.spending.values(), Decimal(0))

    @property
    def saved(self) -> Decimal:
        return self.total_income - self.total_spending


def _collect(ledger: Ledger, start: date, end: date, depth: int, tag: str, within: str):
    income: dict[str, Decimal] = defaultdict(Decimal)
    spending: dict[str, Decimal] = defaultdict(Decimal)
    for t in ledger.transactions:
        if not start <= t.date < end:
            continue
        if tag and tag not in (t.entry.tags or ()):
            continue
        for p in t.postings:
            if p.units is None or p.units.currency != "USD":
                continue
            if under(p.account, "Income") and not within:
                income[category(p.account, 1)] -= p.units.number
            elif under(p.account, "Expenses") and (not within or under(p.account, within)):
                spending[category(p.account, depth)] += p.units.number
    return income, spending


def report(ledger: Ledger, start: date, end: date, tag: str = "", within: str = "") -> Report:
    if end <= start:
        raise ValueError("the end date must be after the start date")
    if (end - start).days > MAX_DAYS:
        raise ValueError("pick a range of three years or less")
    depth = within.count(":") + 2 if within else 2
    income, spending = _collect(ledger, start, end, depth, tag, within)
    if start.day == 1:  # month ranges compare with the same number of whole months before
        n = (end.year - start.year) * 12 + end.month - start.month + (1 if end.day > 1 else 0)
        prev_start = add_months(start, -n)
    else:
        prev_start = start - (end - start)
    _, previous = _collect(ledger, prev_start, start, depth, tag, within)
    months = []
    m = start.replace(day=1)
    while m < end:
        nxt = add_months(m, 1)
        lo, hi = max(m, start), min(nxt, end)
        inc = sp = Decimal(0)
        for t in ledger.transactions:
            if lo <= t.date < hi and (not tag or tag in (t.entry.tags or ())):
                amount, kind = _txn_amount(t)
                if kind == "income":
                    inc += amount
                elif kind == "expense":
                    sp += amount
                elif kind == "refund":
                    sp -= amount
        months.append((m, inc, sp))
        m = nxt
    clean = lambda d: {k: v for k, v in sorted(d.items(), key=lambda kv: -kv[1]) if v > 0}  # noqa: E731
    return Report(start, end, clean(income), clean(spending), months, dict(previous), tag, within)
