"""Cash-flow forecast and retirement scenarios, worked out by code. Projections from your own numbers, not advice.

Cash flow: starts from today's bank and cash balance, adds your average monthly income and spending over
the last three full months, and places yearly or quarterly subscriptions in the month they're next due
(their monthly share is taken out of the average so they aren't counted twice).

Retirement: grows what you have invested plus a monthly contribution at a low, middle and high real
(after-inflation) return, compares the result with a target of 25x yearly spending (the common 4% rule
of thumb), and runs 2,000 seeded market paths to estimate how often the money lasts to age 95.
"""

from __future__ import annotations

import json
import random
from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from .analytics import add_months, balance
from .assets import holdings
from .ledger import Ledger
from .reports import report

CASH_ROOTS = ("Assets:Bank", "Assets:Cash")
RETIRE_FILE = "retirement.json"
RATES = (("Low", 0.03), ("Middle", 0.05), ("High", 0.07))
PATHS, MEAN, SD, LAST_AGE = 2000, 0.05, 0.15, 95


@dataclass
class Month:
    month: date
    income: Decimal
    spending: Decimal
    lumps: list[tuple[str, Decimal]]
    balance: Decimal


@dataclass
class CashForecast:
    start_balance: Decimal
    avg_income: Decimal
    avg_spending: Decimal
    months: list[Month]

    @property
    def lowest(self) -> Month:
        return min(self.months, key=lambda m: m.balance)


def cash_forecast(ledger: Ledger, today: date, subs: list[dict] | None = None, months: int = 12) -> CashForecast:
    first = today.replace(day=1)
    hist = report(ledger, add_months(first, -3), first)
    n = Decimal(max(len(hist.months), 1))
    avg_in = (hist.total_income / n).quantize(Decimal("0.01"))
    avg_out = (hist.total_spending / n).quantize(Decimal("0.01"))
    lumpy = [s for s in subs or [] if s.get("status") == "active" and s.get("cadence") in ("quarterly", "yearly")
             and s.get("amount")]
    avg_flex = avg_out - sum((Decimal(str(s["per_year"])) / 12 for s in lumpy), Decimal(0))
    cash = sum((balance(ledger, r, today)[0] for r in CASH_ROOTS), Decimal(0))
    out, running = [], cash
    for k in range(1, months + 1):
        m = add_months(first, k)
        due = []
        for s in lumpy:
            nxt = date.fromisoformat(s["next_expected"])
            step = 3 if s["cadence"] == "quarterly" else 12
            while nxt < m:
                nxt = add_months(nxt.replace(day=1), step)
            if nxt.replace(day=1) == m:
                due.append((str(s["merchant"]), Decimal(str(s["amount"]))))
        spend = avg_flex + sum((v for _, v in due), Decimal(0))
        running += avg_in - spend
        out.append(Month(m, avg_in, spend.quantize(Decimal("0.01")), due, running.quantize(Decimal("0.01"))))
    return CashForecast(cash, avg_in, avg_out, out)


# ---- retirement ----

@dataclass
class Plan:
    age: int = 0
    retire_age: int = 65
    invested: float = 0.0  # 0 means "use what the ledger shows"
    monthly: float = -1.0  # -1 means "use what you put in over the last 12 months"
    yearly_spend: float = 0.0  # 0 means "use the last 12 months"


def load_plan(finance_dir: Path) -> Plan:
    path = Path(finance_dir) / RETIRE_FILE
    try:
        raw = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        return Plan(**{k: type(getattr(Plan, k))(v) for k, v in raw.items() if k in Plan.__dataclass_fields__})
    except (ValueError, TypeError, OSError):
        return Plan()


def save_plan(finance_dir: Path, plan: Plan) -> None:
    if not (18 <= plan.age < plan.retire_age <= 80):
        raise ValueError("ages must be between 18 and 80, with retirement after today")
    if plan.invested < 0 or plan.yearly_spend < 0 or plan.monthly < -1 or max(plan.invested, plan.yearly_spend) > 1e9:
        raise ValueError("check the amounts")
    path = Path(finance_dir) / RETIRE_FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(plan), indent=1), encoding="utf-8")
    tmp.replace(path)


@dataclass
class Scenario:
    name: str
    rate: float
    at_retirement: float
    lasts_to: int | None  # age the money runs out, None if it lasts past LAST_AGE


@dataclass
class Retirement:
    plan: Plan
    invested: float
    monthly: float
    yearly_spend: float
    target: float
    scenarios: list[Scenario]
    success: float  # share of market paths where the money lasts to LAST_AGE
    years: int


def _defaults(ledger: Ledger, today: date, plan: Plan, finance_dir: Path | None) -> tuple[float, float, float]:
    from .assets import contributions

    invested = plan.invested or float(sum((h.value for h in holdings(ledger, today, finance_dir)), Decimal(0)))
    monthly = plan.monthly if plan.monthly >= 0 else float(
        contributions(ledger, add_months(today.replace(day=1), -12), today) / 12)
    spend = plan.yearly_spend or float(report(ledger, add_months(today.replace(day=1), -12), today.replace(day=1)).total_spending)
    return invested, max(monthly, 0.0), spend


def _run(start: float, monthly: float, spend: float, years_in: int, years_out: int, returns) -> tuple[float, int | None]:
    bal = start
    for y in range(years_in):
        bal = bal * (1 + returns(y)) + monthly * 12
    at_ret = bal
    for y in range(years_out):
        bal = bal * (1 + returns(years_in + y)) - spend
        if bal < 0:
            return at_ret, y
    return at_ret, None


def retirement(ledger: Ledger, today: date, plan: Plan, finance_dir: Path | None = None) -> Retirement | None:
    if not plan.age:
        return None
    invested, monthly, spend = _defaults(ledger, today, plan, finance_dir)
    years_in, years_out = plan.retire_age - plan.age, LAST_AGE - plan.retire_age
    scenarios = []
    for name, r in RATES:
        at_ret, ran_out = _run(invested, monthly, spend, years_in, years_out, lambda _y, r=r: r)
        scenarios.append(Scenario(name, r, round(at_ret, 2), None if ran_out is None else plan.retire_age + ran_out))
    rng = random.Random(1234)  # noqa: S311 (a seeded simulation, not security)
    ok = 0
    for _ in range(PATHS):
        path = [rng.gauss(MEAN, SD) for _ in range(years_in + years_out)]
        _, ran_out = _run(invested, monthly, spend, years_in, years_out, lambda y, p=path: p[y])
        ok += ran_out is None
    return Retirement(plan, invested, monthly, spend, spend * 25, scenarios, ok / PATHS, years_in)
