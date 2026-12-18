"""Deterministic finance analytics. The LLM narrates these numbers; it never computes them."""

from __future__ import annotations

import re
import statistics
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from beancount.core import prices

from ..money import ZERO, fmt, pct, q
from ..textsafe import UNTRUSTED_NOTE, clean_untrusted
from .ledger import Ledger, Txn

CURRENCY = "USD"
DAYS_PER_MONTH = Decimal("30.4375")
_MONTH_RE = re.compile(r"^\d{4}-\d{2}$")


# ----------------------------------------------------------------------------- helpers

def parse_month(month: str | None, today: date) -> tuple[date, date]:
    """Return [start, end) for 'YYYY-MM' (default: the current month)."""
    if not month:
        start = today.replace(day=1)
    else:
        if not _MONTH_RE.match(month):
            raise ValueError("month must look like YYYY-MM")
        year, mon = int(month[:4]), int(month[5:])
        if not 1 <= mon <= 12:
            raise ValueError("month must look like YYYY-MM")
        start = date(year, mon, 1)
    return start, add_months(start, 1)


def add_months(first_of_month: date, n: int) -> date:
    idx = first_of_month.year * 12 + (first_of_month.month - 1) + n
    return date(idx // 12, idx % 12 + 1, 1)


def parse_date(value: str | None, name: str) -> date | None:
    if value in (None, ""):
        return None
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise ValueError(f"{name} must be an ISO date (YYYY-MM-DD)") from exc


def under(account: str, root: str) -> bool:
    return account == root or account.startswith(root + ":")


def category(account: str, depth: int) -> str:
    return ":".join(account.split(":")[: depth + 1])


def _sum_under(ledger: Ledger, start: date, end: date, root: str) -> Decimal:
    total = ZERO
    for t in ledger.transactions:
        if start <= t.date < end:
            for p in t.postings:
                if p.units is not None and p.units.currency == CURRENCY and under(p.account, root):
                    total += p.units.number
    return total


def _txn_amount(t: Txn) -> tuple[Decimal, str]:
    exp = t.expense_postings(CURRENCY)
    if exp:
        amount = sum((p.units.number for p in exp), ZERO)
        return amount, ("expense" if amount >= 0 else "refund")
    inc = [p for p in t.postings if under(p.account, "Income") and p.units.currency == CURRENCY]
    if inc:
        return -sum((p.units.number for p in inc), ZERO), "income"
    first = next((p for p in t.postings if p.units is not None and p.units.currency == CURRENCY), None)
    return (abs(first.units.number) if first else ZERO), "transfer"


def _holdings(ledger: Ledger, root: str, as_of: date) -> tuple[dict[str, Decimal], dict[str, Decimal]]:
    units: dict[str, Decimal] = defaultdict(Decimal)
    cost: dict[str, Decimal] = defaultdict(Decimal)
    for t in ledger.transactions:
        if t.date > as_of:
            break
        for p in t.postings:
            if p.units is None or not under(p.account, root):
                continue
            units[p.units.currency] += p.units.number
            if p.cost is not None and p.cost.currency == CURRENCY and p.cost.number is not None:
                cost[p.units.currency] += p.units.number * p.cost.number
    return units, cost


def balance(ledger: Ledger, root: str, as_of: date) -> tuple[Decimal, set[str]]:
    """Market value in USD of everything under `root` on `as_of` (cost basis if unpriced)."""
    units, cost = _holdings(ledger, root, as_of)
    total = units.get(CURRENCY, ZERO)
    unpriced: set[str] = set()
    for cur, n in units.items():
        if cur == CURRENCY or n == 0:
            continue
        _, price = prices.get_price(ledger.price_map, (cur, CURRENCY), as_of)
        if price is not None:
            total += n * price
        else:
            total += cost.get(cur, ZERO)
            unpriced.add(cur)
    return total, unpriced


def _norm_payee(payee: str) -> str:
    text = clean_untrusted(payee, 200).upper()
    text = re.sub(r"[^A-Z ]+", " ", text)
    return " ".join(text.split()[:3])


# ----------------------------------------------------------------------------- reports

def spending_by_category(ledger: Ledger, start: date, end: date, depth: int = 2) -> dict:
    depth = max(1, min(int(depth), 4))
    totals: dict[str, Decimal] = defaultdict(Decimal)
    txns: dict[str, set[str]] = defaultdict(set)
    for t in ledger.transactions:
        if start <= t.date < end:
            for p in t.expense_postings(CURRENCY):
                c = category(p.account, depth)
                totals[c] += p.units.number
                txns[c].add(t.id)
    total = sum(totals.values(), ZERO)
    rows = sorted(((c, v) for c, v in totals.items() if v != 0), key=lambda cv: cv[1], reverse=True)
    return {
        "start": start.isoformat(),
        "end_exclusive": end.isoformat(),
        "currency": CURRENCY,
        "total_spent": fmt(total),
        "categories": [
            {"category": c, "amount": fmt(v), "share_pct": pct(v, total), "transactions": len(txns[c])}
            for c, v in rows
        ],
    }


def monthly_summary(ledger: Ledger, month: str | None, today: date) -> dict:
    start, end = parse_month(month, today)
    income = -_sum_under(ledger, start, end, "Income")
    spent = _sum_under(ledger, start, end, "Expenses")
    net = income - spent
    prev = [_sum_under(ledger, add_months(start, -i), add_months(start, -i + 1), "Expenses") for i in (1, 2, 3)]
    count = sum(1 for t in ledger.transactions if start <= t.date < end)
    return {
        "month": start.strftime("%Y-%m"),
        "in_progress": start <= today < end,
        "as_of": today.isoformat(),
        "currency": CURRENCY,
        "income": fmt(income),
        "spent": fmt(spent),
        "net_saved": fmt(net),
        "savings_rate_pct": pct(net, income) if income > 0 else None,
        "avg_spent_previous_3_months": fmt(sum(prev, ZERO) / 3),
        "transactions": count,
        "top_categories": spending_by_category(ledger, start, end, 2)["categories"][:5],
    }


def budget_status(ledger: Ledger, month: str | None, today: date) -> dict:
    start, end = parse_month(month, today)
    days_in_month = (end - start).days
    in_progress = start <= today < end
    elapsed = (today - start).days + 1 if in_progress else days_in_month
    rows = []
    total_budget = total_actual = ZERO
    for b in ledger.budgets_for_month(start):
        if not b.account.startswith("Expenses:"):
            continue  # income plans are shown on the Budget page, not counted as spending budgets
        budget = q(b.monthly_amount)
        actual = _sum_under(ledger, start, end, b.account)
        projected = actual * days_in_month / elapsed if in_progress else actual
        if actual > budget:
            status = "over"
        elif in_progress and projected > budget:
            status = "at_risk"
        else:
            status = "on_track" if in_progress else "under"
        total_budget += budget
        total_actual += actual
        rows.append({
            "account": b.account,
            "budget": fmt(budget),
            "actual": fmt(actual),
            "remaining": fmt(budget - actual),
            "pct_used": pct(actual, budget),
            "projected_month_end": fmt(projected) if in_progress else None,
            "status": status,
        })
    rows.sort(key=lambda r: Decimal(r["pct_used"] or "0"), reverse=True)
    return {
        "month": start.strftime("%Y-%m"),
        "in_progress": in_progress,
        "days_elapsed": elapsed,
        "days_in_month": days_in_month,
        "currency": CURRENCY,
        "total_budget": fmt(total_budget),
        "total_actual": fmt(total_actual),
        "budgets": rows,
        "method": "projected = spent so far / days elapsed x days in month (linear pace)",
    }


def goal_progress(ledger: Ledger, today: date) -> dict:
    goals = []
    for g in ledger.goals:
        current, unpriced = balance(ledger, g.account, today)
        target = q(g.target.number)
        remaining = max(target - current, ZERO)
        days_left = (g.deadline - today).days
        months_left = Decimal(days_left) / DAYS_PER_MONTH if days_left > 0 else ZERO
        required = remaining / months_left if months_left > 0 else remaining
        past, _ = balance(ledger, g.account, today - timedelta(days=91))
        avg = (current - past) / 3
        if remaining == 0:
            status = "reached"
        elif days_left <= 0:
            status = "missed"
        elif avg >= required:
            status = "on_track"
        else:
            status = "behind"
        projected = None
        if avg > 0 and remaining > 0:
            projected = (today + timedelta(days=int(remaining / avg * DAYS_PER_MONTH))).isoformat()
        goals.append({
            "name": g.name,
            "account": g.account,
            "target": fmt(target),
            "current": fmt(current),
            "remaining": fmt(remaining),
            "pct_complete": pct(min(current, target), target),
            "deadline": g.deadline.isoformat(),
            "months_left": f"{months_left.quantize(Decimal('0.1'))}",
            "required_per_month": fmt(required),
            "avg_saved_per_month_last_3_months": fmt(avg),
            "projected_completion": projected,
            "status": status,
            "unpriced_commodities": sorted(unpriced),
        })
    return {
        "as_of": today.isoformat(),
        "currency": CURRENCY,
        "goals": goals,
        "method": "required = remaining / months left; pace = balance change over the last 3 months / 3",
    }


def net_worth(ledger: Ledger, months: int, today: date) -> dict:
    months = max(1, min(int(months), 36))
    first = today.replace(day=1)
    series = []
    unpriced: set[str] = set()
    for i in range(months - 1, -1, -1):
        m_start = add_months(first, -i)
        as_of = min(add_months(m_start, 1) - timedelta(days=1), today)
        assets, u1 = balance(ledger, "Assets", as_of)
        liabilities, u2 = balance(ledger, "Liabilities", as_of)
        unpriced |= u1 | u2
        series.append({
            "as_of": as_of.isoformat(),
            "assets": fmt(assets),
            "liabilities_owed": fmt(-liabilities),
            "net_worth": fmt(assets + liabilities),
        })
    change = Decimal(series[-1]["net_worth"]) - Decimal(series[0]["net_worth"])
    return {
        "currency": CURRENCY,
        "series": series,
        "change_over_period": fmt(change),
        "unpriced_commodities": sorted(unpriced),
        "method": "investments at the latest price on or before each date; cost basis when no price exists",
    }


def find_transactions(
    ledger: Ledger,
    today: date,
    start: str | None = None,
    end: str | None = None,
    account: str | None = None,
    payee_contains: str | None = None,
    min_amount: Decimal | None = None,
    max_amount: Decimal | None = None,
    limit: int = 20,
) -> dict:
    limit = max(1, min(int(limit), 100))
    start_d = parse_date(start, "start") or today - timedelta(days=90)
    end_d = parse_date(end, "end") or today
    acct = (account or "").lower()
    needle = (payee_contains or "").lower()
    out, total_matches = [], 0
    for t in reversed(ledger.transactions):
        if not start_d <= t.date <= end_d:
            continue
        if acct and not any(acct in p.account.lower() for p in t.postings):
            continue
        payee = clean_untrusted(t.payee)
        if needle and needle not in payee.lower() and needle not in clean_untrusted(t.narration).lower():
            continue
        amount, kind = _txn_amount(t)
        if min_amount is not None and abs(amount) < min_amount:
            continue
        if max_amount is not None and abs(amount) > max_amount:
            continue
        total_matches += 1
        if len(out) >= limit:
            continue
        exp = t.expense_postings(CURRENCY)
        out.append({
            "id": t.id,
            "date": t.date.isoformat(),
            "payee": payee,
            "narration": clean_untrusted(t.narration),
            "amount": fmt(amount),
            "kind": kind,
            "accounts": [p.account for p in t.postings],
            "needs_review": t.flag == "!",
            "splittable": len(exp) == 1 and exp[0].units.number > 0,
        })
    return {
        "start": start_d.isoformat(),
        "end": end_d.isoformat(),
        "currency": CURRENCY,
        "matches": total_matches,
        "returned": len(out),
        "transactions": out,
        "note": UNTRUSTED_NOTE,
    }


def anomalies(ledger: Ledger, month: str | None, today: date) -> dict:
    start, end = parse_month(month, today)
    in_progress = start <= today < end

    expenses: list[tuple[Txn, Decimal]] = []
    for t in ledger.transactions:
        exp = t.expense_postings(CURRENCY)
        if exp:
            amount = sum((p.units.number for p in exp), ZERO)
            if amount > 0:
                expenses.append((t, amount))
    month_tx = [(t, a) for t, a in expenses if start <= t.date < end]
    history: dict[str, list[tuple[date, Decimal]]] = defaultdict(list)
    for t, a in expenses:
        if start - timedelta(days=365) <= t.date < start:
            history[_norm_payee(t.payee)].append((t.date, a))

    findings: list[dict] = []

    def add(kind: str, t: Txn | None, amount: Decimal | None, detail: str, payee: str | None = None, when: date | None = None):
        findings.append({
            "type": kind,
            "txn_id": t.id if t else None,
            "date": (t.date if t else when).isoformat() if (t or when) else None,
            "payee": clean_untrusted(t.payee) if t else (payee or ""),
            "amount": fmt(amount) if amount is not None else None,
            "detail": detail,
        })

    # Duplicate charges: same merchant and amount within 3 days (ignoring small fixed
    # fares such as transit taps, which repeat legitimately).
    last_seen: dict[tuple[str, Decimal], date] = {}
    for t, a in sorted(month_tx, key=lambda x: x[0].date):
        key = (_norm_payee(t.payee), a)
        if a >= 10 and key in last_seen and (t.date - last_seen[key]).days <= 3:
            add("possible_duplicate", t, a, f"same merchant and amount as a charge on {last_seen[key].isoformat()}")
        last_seen[key] = t.date

    # New merchants and unusually large amounts for a known merchant.
    for t, a in month_tx:
        hist = history.get(_norm_payee(t.payee), [])
        recent = [amt for d, amt in hist if d >= start - timedelta(days=180)]
        if not hist and a >= 20:
            add("new_merchant", t, a, "no charges from this merchant in the previous 12 months")
        elif len(recent) >= 3:
            med = Decimal(statistics.median(recent))
            if a > 2 * med and a - med >= 20:
                add("unusual_amount", t, a, f"typical charge here is about {fmt(med)}")

    # Recurring charges: same amount once a month for the previous 3 months.
    prev_months = [add_months(start, -i) for i in (1, 2, 3)]
    for key, rows in history.items():
        by_month: dict[date, list[tuple[date, Decimal]]] = defaultdict(list)
        for d, amt in rows:
            by_month[d.replace(day=1)].append((d, amt))
        if not all(len(by_month.get(m, [])) == 1 for m in prev_months):
            continue
        amounts = {by_month[m][0][1] for m in prev_months}
        if len(amounts) != 1:
            continue
        usual = amounts.pop()
        usual_day = int(statistics.median(by_month[m][0][0].day for m in prev_months))
        this = [(t, a) for t, a in month_tx if _norm_payee(t.payee) == key]
        if this and this[0][1] != usual:
            t, a = this[0]
            add("recurring_price_change", t, a, f"was {fmt(usual)} each month; change {pct(a - usual, usual)}%")
        elif not this and (not in_progress or today.day > usual_day + 3):
            add("recurring_charge_missing", None, usual,
                f"usually charged around day {usual_day}; not seen this month", payee=key,
                when=start.replace(day=min(usual_day, 28)))

    findings.sort(key=lambda f: (f["date"] or "", f["type"]))
    return {
        "month": start.strftime("%Y-%m"),
        "in_progress": in_progress,
        "currency": CURRENCY,
        "findings": findings,
        "rules": "duplicates (>= $10) within 3 days; new merchant >= $20; > 2x a merchant's median; "
                 "monthly fixed-amount charges that changed or went missing",
        "note": UNTRUSTED_NOTE,
    }
