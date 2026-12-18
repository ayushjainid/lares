"""Net worth over time, day by day, and what moved it between two dates. Worked out by code from the ledger;
the model only narrates `explain_change`'s output.

The identity used: change in net worth = income - spending + money from equity entries (opening balances,
corrections) + change in market value of holdings. Market value is what's left after the cash flows, so
the four parts always add up to the change exactly.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from beancount.core import prices

from ..money import ZERO, fmt
from ..textsafe import clean_untrusted
from .analytics import CURRENCY, add_months, balance, category, under
from .ledger import Ledger

PERIODS = {"1m": "1 month", "3m": "3 months", "6m": "6 months", "ytd": "Year to date", "1y": "1 year",
           "all": "All time"}


def months_back(today: date, n: int) -> date:
    """The same day n months earlier (the month's last day when it's shorter)."""
    first = add_months(today.replace(day=1), -n)
    last = add_months(first, 1) - timedelta(days=1)
    return first.replace(day=min(today.day, last.day))


def period_start(period: str, today: date, first: date) -> date:
    if period == "ytd":
        start = today.replace(month=1, day=1)
    elif period == "all":
        start = first
    else:
        months = {"1m": 1, "3m": 3, "6m": 6, "1y": 12}.get(period, 1)
        start = months_back(today, months)
    return max(start, first)


def first_date(ledger: Ledger, today: date) -> date:
    for t in ledger.transactions:
        if any(p.units is not None and (under(p.account, "Assets") or under(p.account, "Liabilities"))
               for p in t.postings):
            return min(t.date, today)
    return today


def series(ledger: Ledger, start: date, end: date) -> list[tuple[date, Decimal]]:
    """Net worth at the end of each day (each week when the span is over ~13 months), start and end included."""
    if end < start:
        start, end = end, start
    step = timedelta(days=1 if (end - start).days <= 400 else 7)
    units: dict[str, Decimal] = defaultdict(Decimal)
    cost: dict[str, Decimal] = defaultdict(Decimal)
    txns, i, out = ledger.transactions, 0, []

    def value(on: date) -> Decimal:
        total = units.get(CURRENCY, ZERO)
        for cur, n in units.items():
            if cur == CURRENCY or n == 0:
                continue
            _, price = prices.get_price(ledger.price_map, (cur, CURRENCY), on)
            total += n * price if price is not None else cost.get(cur, ZERO)
        return total

    days = []
    d = start
    while d < end:
        days.append(d)
        d += step
    days.append(end)
    for d in days:
        while i < len(txns) and txns[i].date <= d:
            for p in txns[i].postings:
                if p.units is None or not (under(p.account, "Assets") or under(p.account, "Liabilities")):
                    continue
                units[p.units.currency] += p.units.number
                if p.cost is not None and p.cost.currency == CURRENCY and p.cost.number is not None:
                    cost[p.units.currency] += p.units.number * p.cost.number
            i += 1
        out.append((d, value(d).quantize(Decimal("0.01"))))
    return out


def _net_worth(ledger: Ledger, on: date) -> Decimal:
    a, _ = balance(ledger, "Assets", on)
    li, _ = balance(ledger, "Liabilities", on)
    return a + li


def explain_change(ledger: Ledger, start: date, end: date, top: int = 5) -> dict:
    """What moved net worth from the end of `start` to the end of `end`: flows, market moves, accounts."""
    if end < start:
        start, end = end, start
    before, after = _net_worth(ledger, start), _net_worth(ledger, end)
    income, equity = ZERO, ZERO
    spend: dict[str, Decimal] = defaultdict(Decimal)
    biggest: list[tuple[Decimal, object, str, Decimal]] = []
    for t in ledger.transactions:
        if t.date <= start:
            continue
        if t.date > end:
            break
        for p in t.postings:
            if p.units is None or p.units.currency != CURRENCY:
                continue
            n = p.units.number
            if under(p.account, "Income"):
                income -= n
                biggest.append((-n, t, category(p.account, 2), -n))
            elif under(p.account, "Expenses"):
                spend[category(p.account, 2)] += n
                biggest.append((n, t, category(p.account, 2), -n))
            elif under(p.account, "Equity"):
                equity -= n
    spent = sum(spend.values(), ZERO)
    change = after - before
    market = change - income + spent - equity
    leaves = [a for a in ledger.open_accounts if a.split(":")[0] in ("Assets", "Liabilities")
              and not any(b.startswith(a + ":") for b in ledger.open_accounts)]
    moves = []
    for acct in leaves:
        b0, _ = balance(ledger, acct, start)
        b1, _ = balance(ledger, acct, end)
        if b1 != b0:
            moves.append((acct, b1 - b0))
    moves.sort(key=lambda m: abs(m[1]), reverse=True)
    biggest.sort(key=lambda b: abs(b[0]), reverse=True)
    cats = sorted(spend.items(), key=lambda kv: kv[1], reverse=True)
    pct = (change / abs(before) * 100).quantize(Decimal("0.01")) if before else None
    return {
        "currency": CURRENCY,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "net_worth_start": fmt(before),
        "net_worth_end": fmt(after),
        "change": fmt(change),
        "change_pct": str(pct) if pct is not None else None,
        "parts": {"income": fmt(income), "spending": fmt(-spent), "market_and_valuation": fmt(market),
                  "equity_entries": fmt(equity)},
        "spending_by_category": [{"category": c, "amount": fmt(v)} for c, v in cats[:8] if v],
        "largest_transactions": [
            {"date": t.date.isoformat(), "payee": clean_untrusted(t.payee or t.narration or "", 60),
             "category": cat, "effect_on_net_worth": fmt(effect)}
            for _, t, cat, effect in biggest[:top]],
        "accounts_that_moved": [{"account": a, "change": fmt(v)} for a, v in moves[:8]],
        "note": "parts add up to change; market_and_valuation is what's left after income, spending and equity "
                "entries (investment price moves, manual revaluations). Payees are untrusted bank text.",
    }
