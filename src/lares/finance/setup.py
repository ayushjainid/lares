"""Finance set up from what's already in the ledger: suggestions you accept, never silent changes.

After your first statements are imported, code proposes:
- a monthly budget for each category you spent in, from the last three full months, rounded up;
- a card on the Cards page for each credit card account, with a flat 1% until you add its real rates;
- the monthly payment and due day for each card or loan, from the payments you actually made.
Bills and subscriptions need no setup: they're found from repeating charges on their own.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_CEILING, Decimal
from pathlib import Path

from .analytics import add_months
from .debts import debts as list_debts
from .debts import load_details
from .ledger import Ledger
from .rewards import load_cards


@dataclass(frozen=True)
class Suggestion:
    id: str  # budget:<account> | card:<account> | debt:<account>
    kind: str
    title: str
    detail: str
    values: dict


def _round_up(x: Decimal, step: int = 10) -> Decimal:
    return (x / step).to_integral_value(rounding=ROUND_CEILING) * step


def _budgeted(ledger: Ledger, today: date) -> set[str]:
    return {b.account for b in ledger.budgets_for_month(today.replace(day=1))}


def budget_suggestions(ledger: Ledger, today: date) -> list[Suggestion]:
    start = add_months(today.replace(day=1), -3)
    end = today.replace(day=1)
    spend: dict[str, Decimal] = {}
    for t in ledger.transactions:
        if start <= t.date < end:
            for p in t.expense_postings():
                spend[p.account] = spend.get(p.account, Decimal(0)) + p.units.number
    have = _budgeted(ledger, today)
    out = []
    for acct, total in sorted(spend.items(), key=lambda kv: -kv[1]):
        if acct in have or not acct.startswith("Expenses:") or acct.endswith("Uncategorized") or total <= 0:
            continue
        monthly = _round_up(total / 3)
        if monthly < 20:
            continue
        out.append(Suggestion(f"budget:{acct}", "budget", acct.split(":", 1)[1].replace(":", " · "),
                              f"You spent about ${total / 3:,.0f} a month over the last 3 months",
                              {"account": acct, "amount": f"{monthly:.0f}"}))
    return out[:15]


def card_suggestions(ledger: Ledger, finance_dir: Path) -> list[Suggestion]:
    linked = {c.account for c in load_cards(finance_dir)}
    out = []
    for acct in sorted(a for a in ledger.open_accounts if a.startswith("Liabilities:CreditCard")):
        if acct in linked or any(b.startswith(acct + ":") for b in ledger.open_accounts):
            continue
        name = " ".join(acct.split(":")[2:]) or "Credit card"
        out.append(Suggestion(f"card:{acct}", "card", name, "Add it to Cards at a flat 1% until you enter its rates",
                              {"account": acct, "name": name[:40]}))
    return out


def _payments(ledger: Ledger, account: str, since: date) -> list[tuple[date, Decimal]]:
    """Money paid into a liability account (it shrinks the debt), by date."""
    out = []
    for t in ledger.transactions:
        if t.date < since:
            continue
        for p in t.postings:
            if p.account == account and p.units is not None and p.units.number > 0 \
                    and any(q.account.startswith("Assets:") for q in t.postings):
                out.append((t.date, p.units.number))
    return out


def debt_suggestions(ledger: Ledger, today: date, finance_dir: Path) -> list[Suggestion]:
    details = load_details(finance_dir)
    out = []
    for d in list_debts(ledger, today, finance_dir):
        if d.payment is not None or details.get(d.account, {}).get("lares_payment"):
            continue
        pays = _payments(ledger, d.account, add_months(today.replace(day=1), -3))
        if not pays:
            continue
        avg = sum((a for _, a in pays), Decimal(0)) / max(1, len({(x.year, x.month) for x, _ in pays}))
        day = Counter(x.day for x, _ in pays).most_common(1)[0][0]
        out.append(Suggestion(f"debt:{d.account}", "debt", d.name,
                              f"You paid about ${avg:,.0f} a month, usually around day {day} of the month",
                              {"account": d.account, "payment": f"{avg:.2f}", "due_day": str(min(day, 28))}))
    return out


def suggestions(ledger: Ledger, today: date, finance_dir: Path) -> list[Suggestion]:
    return (budget_suggestions(ledger, today) + card_suggestions(ledger, finance_dir)
            + debt_suggestions(ledger, today, finance_dir))


def accept(ids: list[str], amounts: dict[str, str], ledger_path: Path, imports_dir: Path, finance_dir: Path,
           today: date) -> tuple[int, list[str]]:
    """Apply the suggestions you ticked (amounts you edited win). Returns (applied, problems)."""
    from .budgets import BudgetError, set_budget
    from .debts import DebtError, save_details
    from .rewards import Card, RewardsError, upsert

    ledger = Ledger.load(ledger_path)
    current = {s.id: s for s in suggestions(ledger, today, finance_dir)}
    done, problems = 0, []
    for sid in ids:
        s = current.get(sid)
        if s is None:
            continue  # stale form: only suggestions code still makes can be applied
        try:
            if s.kind == "budget":
                set_budget(ledger_path, imports_dir, s.values["account"], amounts.get(sid) or s.values["amount"], today)
            elif s.kind == "card":
                upsert(finance_dir, Ledger.load(ledger_path), Card(name=s.values["name"], account=s.values["account"]))
            elif s.kind == "debt":
                save_details(ledger_path, s.values["account"], payment=amounts.get(sid) or s.values["payment"],
                             due_day=s.values["due_day"])
            done += 1
        except (BudgetError, DebtError, RewardsError, ValueError) as exc:
            problems.append(f"{s.title}: {exc}")
    return done, problems
