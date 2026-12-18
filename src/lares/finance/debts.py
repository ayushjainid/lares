"""Debts: what you owe (credit cards, loans, mortgage, money borrowed from people), with payoff estimates.

Every Liabilities account in the ledger is a debt. Details you add on the Finance page (kind, APR,
monthly payment, due day) are stored as metadata on the account's `open` line. Recording a debt or
updating its balance writes a small, checked entry to imports/manual.beancount (rolled back if the
ledger would break); balance updates are booked against Equity:Adjustments so your history stays.
Code computes the payoff month and total interest; the model only reads the result.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from ..money import parse_money
from .analytics import CURRENCY, add_months, balance
from .ledger import Ledger

KINDS = {"credit_card": ("Credit card", "CreditCard"), "loan": ("Loan", "Loans"), "mortgage": ("Mortgage", "Mortgage"),
         "student_loan": ("Student loan", "StudentLoans"), "auto_loan": ("Car loan", "AutoLoans"),
         "personal": ("Owed to a person", "Personal"), "other": ("Other", "Other")}
MANUAL_FILE = "manual.beancount"
DETAILS_FILE = "debt_details.json"  # APR / payment / due day you set on the page for any debt
MAX_MONTHS = 600
CENT = Decimal("0.01")


class DebtError(RuntimeError):
    pass


@dataclass
class Debt:
    account: str
    name: str
    kind: str
    owed: Decimal  # positive = you owe this much
    apr: Decimal | None = None
    payment: Decimal | None = None
    due_day: int | None = None
    payoff: date | None = None
    months_left: int | None = None
    interest_left: Decimal | None = None
    note: str = ""


def _meta_decimal(meta: dict, key: str) -> Decimal | None:
    v = meta.get(key)
    if v in (None, ""):
        return None
    try:
        return Decimal(str(v))
    except ArithmeticError:
        return None


def payoff(owed: Decimal, apr: Decimal | None, payment: Decimal | None, today: date) -> tuple[date | None, int | None,
                                                                                             Decimal | None, str]:
    """Month-by-month: interest = balance x APR/12, then the payment. Returns (payoff month, months, interest, note)."""
    if owed <= 0:
        return None, 0, Decimal(0), "paid off"
    if not payment or payment <= 0:
        return None, None, None, "add a monthly payment to see a payoff date"
    rate = (apr or Decimal(0)) / Decimal(1200)
    bal, interest, months = owed, Decimal(0), 0
    while bal > 0 and months < MAX_MONTHS:
        i = (bal * rate).quantize(CENT, ROUND_HALF_UP)
        if payment <= i:
            return None, None, None, "this payment doesn't cover the interest, so the balance never goes down"
        interest += i
        bal = bal + i - payment
        months += 1
    if bal > 0:
        return None, None, None, "more than 50 years at this payment"
    return add_months(today.replace(day=1), months), months, interest, ""


def _nice(segment: str) -> str:
    """CreditCard -> Credit card."""
    words = re.findall(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])", segment) or [segment]
    return " ".join([words[0]] + [w.lower() for w in words[1:]])


def load_details(finance_dir: Path | None) -> dict[str, dict]:
    if finance_dir is None:
        return {}
    path = Path(finance_dir) / DETAILS_FILE
    try:
        raw = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (ValueError, OSError):
        return {}
    return {str(k): v for k, v in raw.items() if str(k).startswith("Liabilities:") and isinstance(v, dict)}


def save_details(ledger_path: Path, account: str, apr: str = "", payment: str = "", due_day: str = "",
                 name: str = "") -> None:
    """Set APR, monthly payment, due day (and a display name) for a debt. Blank fields clear them."""
    if not account.startswith("Liabilities:") or account not in Ledger.load(ledger_path).open_accounts:
        raise DebtError("unknown debt")
    try:
        a, p, d = _parse_details(apr, payment, due_day)
    except (ArithmeticError, ValueError) as exc:
        raise DebtError(f"check the numbers ({exc})") from None
    finance_dir = Path(ledger_path).parent
    details = load_details(finance_dir)
    entry = {"lares_apr": str(a) if a is not None else "", "lares_payment": str(p) if p is not None else "",
             "lares_due_day": str(d) if d is not None else ""}
    name = re.sub(r"\s+", " ", name or "").strip()[:40]
    if name:
        entry["lares_debt_name"] = name
    details[account] = entry
    path = finance_dir / DETAILS_FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(details, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def debts(ledger: Ledger, today: date, finance_dir: Path | None = None) -> list[Debt]:
    leaves = [a for a in ledger.open_accounts if a.startswith("Liabilities:")
              and not any(b.startswith(a + ":") for b in ledger.open_accounts)]
    overrides = load_details(finance_dir)
    out = []
    for acct in sorted(leaves):
        bal, _ = balance(ledger, acct, today)
        meta = {**ledger.account_meta.get(acct, {}), **overrides.get(acct, {})}
        kind = str(meta.get("lares_debt_kind", "credit_card" if "Credit" in acct else "other"))
        name = str(meta.get("lares_debt_name") or _nice(acct.split(":")[-1]))
        apr, pay = _meta_decimal(meta, "lares_apr"), _meta_decimal(meta, "lares_payment")
        due = meta.get("lares_due_day")
        d = Debt(acct, name, kind if kind in KINDS else "other", -bal, apr, pay,
                 int(due) if str(due or "").isdigit() else None)
        d.payoff, d.months_left, d.interest_left, d.note = payoff(d.owed, apr, pay, today)
        if d.owed == 0 and kind != "credit_card" and not meta:
            continue  # an empty account nobody described
        out.append(d)
    return sorted(out, key=lambda d: -d.owed)


def _segment(name: str) -> str:
    words = re.findall(r"[A-Za-z0-9]+", name)
    seg = "".join(w[:1].upper() + w[1:] for w in words)[:30]
    if not seg or not seg[0].isalpha():
        seg = "Debt" + seg
    return seg[:30]


def _q(text: str) -> str:
    return '"' + text.replace("\\", "").replace('"', "'") + '"'


def _append_checked(ledger_path: Path, imports_dir: Path, block: str) -> None:
    f = Path(imports_dir) / MANUAL_FILE
    old = f.read_text(encoding="utf-8") if f.exists() else "; Entries added on the Finance page (debts, balance updates)\n"
    f.write_text(old.rstrip("\n") + "\n\n" + block.strip("\n") + "\n", encoding="utf-8")
    check = Ledger.load(ledger_path)
    if check.errors:
        f.write_text(old, encoding="utf-8")
        raise DebtError("that would break the ledger, so nothing was written")


def _opens_needed(ledger: Ledger, accounts: list[str], today: date) -> str:
    return "".join(f"{today.isoformat()} open {a} {CURRENCY}\n" for a in accounts if a not in ledger.open_accounts)


def _parse_details(apr: str, payment: str, due_day: str) -> tuple[Decimal | None, Decimal | None, int | None]:
    a = Decimal(apr.strip().rstrip("%")) if apr and apr.strip() else None
    if a is not None and not Decimal(0) <= a <= Decimal(100):
        raise DebtError("APR should be between 0 and 100")
    p = parse_money(payment) if payment and payment.strip() else None
    if p is not None and p < 0:
        raise DebtError("monthly payment can't be negative")
    d = int(due_day) if due_day and due_day.strip() else None
    if d is not None and not 1 <= d <= 31:
        raise DebtError("due day should be 1 to 31")
    return a, p, d


def record(ledger_path: Path, imports_dir: Path, name: str, kind: str, owed: str, today: date,
           apr: str = "", payment: str = "", due_day: str = "") -> str:
    """Add a debt you owe: a new Liabilities account with its details and current balance. Returns the account."""
    name = re.sub(r"\s+", " ", name or "").strip()[:40]
    if not name:
        raise DebtError("give the debt a name, like Car loan")
    if kind not in KINDS:
        raise DebtError("pick a kind of debt")
    try:
        amount = parse_money(owed)
        a, p, d = _parse_details(apr, payment, due_day)
    except (ArithmeticError, ValueError) as exc:
        raise DebtError(f"check the numbers ({exc})") from None
    if amount is None or amount <= 0:
        raise DebtError("enter how much you owe now")
    ledger = Ledger.load(ledger_path)
    base = f"Liabilities:{KINDS[kind][1]}:{_segment(name)}"
    acct, n = base, 2
    while acct in ledger.open_accounts:
        acct, n = f"{base}{n}", n + 1
    meta = [f"  lares_debt_name: {_q(name)}", f'  lares_debt_kind: "{kind}"']
    if a is not None:
        meta.append(f'  lares_apr: "{a}"')
    if p is not None:
        meta.append(f'  lares_payment: "{p}"')
    if d is not None:
        meta.append(f'  lares_due_day: "{d}"')
    block = (_opens_needed(ledger, ["Equity:Opening-Balances"], today)
             + f"{today.isoformat()} open {acct} {CURRENCY}\n" + "\n".join(meta) + "\n\n"
             + f'{today.isoformat()} * "Debt recorded" {_q(name)}\n'
             + f"  {acct}  {-amount:.2f} {CURRENCY}\n  Equity:Opening-Balances  {amount:.2f} {CURRENCY}\n")
    _append_checked(ledger_path, imports_dir, block)
    return acct


def update_balance(ledger_path: Path, imports_dir: Path, account: str, owed_now: str, today: date) -> Decimal:
    """Set what you owe on a debt today; books the difference against Equity:Adjustments. Returns the change."""
    ledger = Ledger.load(ledger_path)
    if not account.startswith("Liabilities:") or account not in ledger.open_accounts:
        raise DebtError("unknown debt")
    try:
        new = parse_money(owed_now)
    except (ArithmeticError, ValueError):
        raise DebtError("enter the amount you owe now") from None
    if new is None or new < 0:
        raise DebtError("enter the amount you owe now (0 or more)")
    current = -balance(ledger, account, today)[0]
    diff = new - current
    if diff == 0:
        return diff
    block = (_opens_needed(ledger, ["Equity:Adjustments"], today)
             + f'{today.isoformat()} * "Balance update" ""\n'
             + f"  {account}  {-diff:.2f} {CURRENCY}\n  Equity:Adjustments  {diff:.2f} {CURRENCY}\n")
    _append_checked(ledger_path, imports_dir, block)
    return diff


def totals(items: list[Debt]) -> dict:
    owed = sum((d.owed for d in items if d.owed > 0), Decimal(0))
    monthly = sum((d.payment for d in items if d.payment and d.owed > 0), Decimal(0))
    interest = sum((d.interest_left for d in items if d.interest_left), Decimal(0))
    return {"owed": owed, "monthly_payments": monthly, "interest_left": interest}


# ---- payoff strategies ----

@dataclass
class Strategy:
    name: str  # avalanche | snowball | minimums
    months: int | None  # None: not paid off within 50 years
    interest: Decimal
    order: list[tuple[str, int]]  # (debt name, month it's paid off)
    debt_free: date | None


def strategy(items: list[Debt], extra: Decimal, today: date, how: str) -> Strategy:
    """Simulate paying every debt's minimum, plus `extra` (and each paid-off debt's freed payment) on one target.

    avalanche: highest APR first. snowball: smallest balance first. minimums: no extra, nothing rolled over.
    Only debts with a monthly payment are included.
    """
    live = [d for d in items if d.owed > 0 and d.payment]
    bal = {d.account: d.owed for d in live}
    rate = {d.account: (d.apr or Decimal(0)) / Decimal(1200) for d in live}
    if how == "avalanche":
        order = sorted(live, key=lambda d: (-(d.apr or Decimal(0)), d.owed))
    else:
        order = sorted(live, key=lambda d: (d.owed, -(d.apr or Decimal(0))))
    budget = sum((d.payment for d in live), Decimal(0)) + (extra if how != "minimums" else Decimal(0))
    interest = Decimal(0)
    done: list[tuple[str, int]] = []
    month = 0
    while any(b > 0 for b in bal.values()) and month < MAX_MONTHS:
        month += 1
        for d in live:
            if bal[d.account] > 0:
                i = (bal[d.account] * rate[d.account]).quantize(CENT, ROUND_HALF_UP)
                interest += i
                bal[d.account] += i
        left = budget if how != "minimums" else None
        for d in live:  # minimums first
            if bal[d.account] > 0:
                pay = min(d.payment, bal[d.account])
                bal[d.account] -= pay
                if left is not None:
                    left -= pay
        if left is not None:
            for d in order:  # whatever is left goes to the target, then the next
                if left <= 0:
                    break
                if bal[d.account] > 0:
                    pay = min(left, bal[d.account])
                    bal[d.account] -= pay
                    left -= pay
        for d in live:
            if bal[d.account] <= 0 and all(n != d.name for n, _ in done):
                done.append((d.name, month))
    finished = not any(b > 0 for b in bal.values())
    return Strategy(how, month if finished else None, interest, done,
                    add_months(today.replace(day=1), month) if finished else None)


def compare(items: list[Debt], extra: Decimal, today: date) -> dict[str, Strategy]:
    return {how: strategy(items, extra, today, how) for how in ("avalanche", "snowball", "minimums")}
