"""Budgets two ways, worked out by code: by category (with optional rollover) or flex.

Category: each budget from the ledger (`custom "budget"`), plus, for categories you turn rollover on
for, what was left over (or overspent) in earlier months since the budget began, up to 12 months back.

Flex: spending split three ways. Fixed: monthly bills and subscriptions code found in the ledger.
Non-monthly: yearly and quarterly charges, shown as a monthly amount to set aside. Flexible: everything
else, against one number you choose.

Your choices (mode, flexible amount, rollover categories) live in finance/budget_plan.json. Budget
amounts you set on the page are written to imports/manual.beancount as checked `custom "budget"` lines.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from ..money import parse_money
from .analytics import _norm_payee, _sum_under, _txn_amount, add_months, parse_month
from .ledger import Ledger

PLAN_FILE = "budget_plan.json"
MODES = ("category", "flex")
ROLLOVER_MONTHS = 12
ACCOUNT_RE = re.compile(r"(?:Expenses|Income)(:[A-Z][A-Za-z0-9-]{0,30}){1,3}")


class BudgetError(RuntimeError):
    pass


@dataclass
class Plan:
    mode: str = "category"
    flex_amount: Decimal | None = None
    rollover: list[str] = field(default_factory=list)


def load_plan(finance_dir: Path) -> Plan:
    path = Path(finance_dir) / PLAN_FILE
    try:
        raw = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (ValueError, OSError):
        raw = {}
    mode = raw.get("mode") if raw.get("mode") in MODES else "category"
    try:
        flex = Decimal(str(raw["flex_amount"])) if raw.get("flex_amount") not in (None, "") else None
    except ArithmeticError:
        flex = None
    roll = [str(a) for a in raw.get("rollover", []) if ACCOUNT_RE.fullmatch(str(a))][:100]
    return Plan(mode, flex, roll)


def save_plan(finance_dir: Path, plan: Plan) -> None:
    path = Path(finance_dir) / PLAN_FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"mode": plan.mode, "flex_amount": str(plan.flex_amount) if plan.flex_amount else "",
                               "rollover": sorted(set(plan.rollover))}, indent=1), encoding="utf-8")
    tmp.replace(path)


def set_budget(ledger_path: Path, imports_dir: Path, account: str, amount: str, today: date) -> None:
    """Set a monthly budget for a category from the first of this month (0 removes it from this month on)."""
    from .debts import DebtError, _append_checked

    if not ACCOUNT_RE.fullmatch(account):
        raise BudgetError("pick an expense or income category")
    ledger = Ledger.load(ledger_path)
    if account not in ledger.open_accounts and not any(a.startswith(account + ":") for a in ledger.open_accounts):
        raise BudgetError(f"{account} isn't a category in your ledger")
    try:
        value = parse_money(amount)
    except ValueError:
        raise BudgetError("enter a monthly amount") from None
    if value < 0:
        raise BudgetError("a budget can't be negative")
    start = today.replace(day=1)
    try:
        _append_checked(ledger_path, imports_dir, f'{start.isoformat()} custom "budget" {account} "monthly" {value:.2f} USD')
    except DebtError as exc:
        raise BudgetError(str(exc)) from None


@dataclass
class BudgetRow:
    account: str
    budget: Decimal
    carry: Decimal  # rolled over from earlier months (negative = overspent)
    actual: Decimal
    rollover: bool
    projected: Decimal | None
    status: str  # over | at_risk | on_track | under

    @property
    def available(self) -> Decimal:
        return self.budget + self.carry

    @property
    def remaining(self) -> Decimal:
        return self.available - self.actual


def _status(actual: Decimal, available: Decimal, projected: Decimal | None) -> str:
    if actual > available:
        return "over"
    if projected is not None and projected > available:
        return "at_risk"
    return "on_track" if projected is not None else "under"


def category_budgets(ledger: Ledger, today: date, plan: Plan, month: str | None = None) -> list[BudgetRow]:
    start, end = parse_month(month, today)
    in_progress = start <= today < end
    days = (end - start).days
    elapsed = (today - start).days + 1 if in_progress else days
    rows = []
    for b in ledger.budgets_for_month(start):
        if b.monthly_amount <= 0 or not b.account.startswith("Expenses:"):
            continue
        actual = _sum_under(ledger, start, end, b.account)
        carry = Decimal(0)
        roll = b.account in plan.rollover
        if roll:
            for i in range(1, ROLLOVER_MONTHS + 1):
                m = add_months(start, -i)
                past = [x for x in ledger.budgets_for_month(m) if x.account == b.account]
                if not past or past[0].monthly_amount <= 0:
                    break  # rollover counts back only while the category had a budget
                carry += past[0].monthly_amount - _sum_under(ledger, m, add_months(m, 1), b.account)
        projected = actual * days / elapsed if in_progress else None
        rows.append(BudgetRow(b.account, b.monthly_amount, carry, actual, roll, projected,
                              _status(actual, b.monthly_amount + carry, projected)))
    return sorted(rows, key=lambda r: (r.actual / r.available) if r.available > 0 else Decimal(99), reverse=True)


def income_budgets(ledger: Ledger, today: date, month: str | None = None) -> list[tuple[str, Decimal, Decimal]]:
    """(income account, planned, received) for the month. Planned is the budget you set for that income account,
    or, if you set none, what steady deposits (paychecks) code expects to land that month."""
    start, end = parse_month(month, today)
    planned: dict[str, Decimal] = {b.account: b.monthly_amount for b in ledger.budgets_for_month(start)
                                   if b.account.startswith("Income:") and b.monthly_amount > 0}
    if not planned:
        from .views import recurring

        for r in recurring(ledger, today, start):
            if r.kind == "income" and r.account:
                planned[r.account] = planned.get(r.account, Decimal(0)) + r.total
    received: dict[str, Decimal] = {}
    for t in ledger.transactions:
        if start <= t.date < end:
            for p in t.postings:
                if p.units is not None and p.account.startswith("Income:"):
                    key = next((a for a in planned if p.account == a or p.account.startswith(a + ":")), p.account)
                    received[key] = received.get(key, Decimal(0)) - p.units.number
    accounts = sorted(set(planned) | {a for a, v in received.items() if v > 0},
                      key=lambda a: -(planned.get(a) or received.get(a, Decimal(0))))
    return [(a, planned.get(a, Decimal(0)), received.get(a, Decimal(0))) for a in accounts]


@dataclass
class Flex:
    fixed_expected: Decimal
    fixed_paid: Decimal
    fixed_items: list[tuple[str, Decimal]]
    nonmonthly_set_aside: Decimal
    nonmonthly_items: list[tuple[str, Decimal]]  # merchant, per year
    nonmonthly_paid: Decimal
    flexible_budget: Decimal | None
    flexible_spent: Decimal
    projected: Decimal | None
    status: str
    days_left: int


def flex(ledger: Ledger, today: date, plan: Plan, subs: dict) -> Flex:
    start, end = parse_month(None, today)
    active = [s for s in subs.get("subscriptions", []) if s.get("status") == "active"]
    monthly = {_norm_payee(s["merchant"]): s for s in active if s.get("cadence") == "monthly"}
    other = {_norm_payee(s["merchant"]): s for s in active if s.get("cadence") in ("quarterly", "yearly")}
    fixed_paid = nonmonthly_paid = flexible = Decimal(0)
    for t in ledger.transactions:
        if not start <= t.date < end:
            continue
        amount, kind = _txn_amount(t)
        if kind not in ("expense", "refund"):
            continue
        signed = amount if kind == "expense" else -amount
        key = _norm_payee(t.payee)
        if key in monthly:
            fixed_paid += signed
        elif key in other:
            nonmonthly_paid += signed
        else:
            flexible += signed
    fixed_items = sorted(((s["merchant"], Decimal(s["amount"])) for s in monthly.values()), key=lambda x: -x[1])
    non_items = sorted(((s["merchant"], Decimal(s["per_year"])) for s in other.values() if s.get("per_year")),
                       key=lambda x: -x[1])
    days = (end - start).days
    elapsed = (today - start).days + 1
    projected = flexible * days / elapsed
    budget = plan.flex_amount
    status = _status(flexible, budget, projected) if budget is not None else "unset"
    return Flex(sum((a for _, a in fixed_items), Decimal(0)), fixed_paid, fixed_items,
                (sum((a for _, a in non_items), Decimal(0)) / 12).quantize(Decimal("0.01")), non_items, nonmonthly_paid,
                budget, flexible, projected, status, max(0, (end - today).days - 1))


def suggest_flex(ledger: Ledger, today: date, subs: dict) -> Decimal:
    """Average flexible spending over the last three full months, rounded to $10 (a starting point)."""
    total = Decimal(0)
    first = today.replace(day=1)
    for i in (1, 2, 3):
        last_day = add_months(first, -i + 1) - timedelta(days=1)
        total += flex(ledger, last_day, Plan(), subs).flexible_spent
    return (total / 3 / 10).quantize(Decimal("1")) * 10
