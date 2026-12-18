"""Numbers behind the Money pages, worked out by code from the ledger: spending pace this month against last,
cash flow by month, quarter or year, breakdowns by category, group or merchant, accounts grouped by type with
their recent history, a summary of any list of transactions, the recurring bills and income expected in a month,
and which dashboard cards the owner wants, in which order.

Merchant names are untrusted bank text: they are cleaned here and shown as data.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from beancount.core import prices

from ..textsafe import clean_untrusted
from .analytics import CURRENCY, _norm_payee, _txn_amount, add_months, category, under
from .ledger import Ledger, Txn

ZERO = Decimal(0)
GRAINS = {"month": ("Monthly", 1), "quarter": ("Quarterly", 3), "year": ("Yearly", 12)}
BY = {"category": "Category", "group": "Group", "merchant": "Merchant"}


# ----------------------------------------------------------------------------- spending pace

def _signed_spend(t: Txn) -> Decimal:
    amount, kind = _txn_amount(t)
    return amount if kind == "expense" else -amount if kind == "refund" else ZERO


def spending_pace(ledger: Ledger, today: date) -> dict:
    """Running total of spending by day of month, this month (to today) and all of last month."""
    this = today.replace(day=1)
    last = add_months(this, -1)
    days_last = (this - last).days
    run_this, run_last = [ZERO] * today.day, [ZERO] * days_last
    for t in ledger.transactions:
        if last <= t.date < this:
            run_last[t.date.day - 1] += _signed_spend(t)
        elif this <= t.date <= today:
            run_this[t.date.day - 1] += _signed_spend(t)
    for run in (run_this, run_last):
        for i in range(1, len(run)):
            run[i] += run[i - 1]
    same_day = run_last[min(today.day, days_last) - 1] if run_last else ZERO
    return {"this_month": run_this, "last_month": run_last, "total": run_this[-1] if run_this else ZERO,
            "last_month_same_day": same_day, "last_month_total": run_last[-1] if run_last else ZERO}


# ----------------------------------------------------------------------------- cash flow

def period_start(d: date, grain: str) -> date:
    if grain == "year":
        return d.replace(month=1, day=1)
    if grain == "quarter":
        return d.replace(month=(d.month - 1) // 3 * 3 + 1, day=1)
    return d.replace(day=1)


def period_label(start: date, grain: str, short: bool = False) -> str:
    if grain == "year":
        return f"{start:%Y}"
    if grain == "quarter":
        return f"Q{(start.month - 1) // 3 + 1}" + ("" if short else f" {start:%Y}")
    return f"{start:%b}" if short else f"{start:%B %Y}"


@dataclass
class Period:
    start: date
    end: date  # exclusive
    income: Decimal = ZERO
    spending: Decimal = ZERO

    @property
    def saved(self) -> Decimal:
        return self.income - self.spending

    @property
    def rate(self) -> Decimal | None:
        return (self.saved / self.income * 100).quantize(Decimal("1")) if self.income > 0 else None


def cash_flow(ledger: Ledger, today: date, grain: str = "month", count: int = 12) -> list[Period]:
    """The last `count` periods up to and including the current one, oldest first."""
    grain = grain if grain in GRAINS else "month"
    step = GRAINS[grain][1]
    cur = period_start(today, grain)
    starts = [add_months(cur, -step * i) for i in range(count - 1, -1, -1)]
    out = [Period(s, add_months(s, step)) for s in starts]
    by_start = {p.start: p for p in out}
    lo, hi = out[0].start, out[-1].end
    for t in ledger.transactions:
        if not lo <= t.date < hi:
            continue
        p = by_start[period_start(t.date, grain)]
        amount, kind = _txn_amount(t)
        if kind == "income":
            p.income += amount
        elif kind == "expense":
            p.spending += amount
        elif kind == "refund":
            p.spending -= amount
    return out


def breakdown(ledger: Ledger, start: date, end: date, side: str = "expense", by: str = "category",
              limit: int = 12) -> list[tuple[str, Decimal]]:
    """Largest first. side: expense | income. by: category (two levels), group (top level) or merchant."""
    root = "Income" if side == "income" else "Expenses"
    sums: dict[str, Decimal] = defaultdict(Decimal)
    for t in ledger.transactions:
        if not start <= t.date < end:
            continue
        for p in t.postings:
            if p.units is None or p.units.currency != CURRENCY or not under(p.account, root):
                continue
            value = -p.units.number if root == "Income" else p.units.number
            if by == "merchant":
                key = clean_untrusted(t.payee, 60).strip() or "Unknown"
            else:
                key = category(p.account, 1 if by == "group" else 2)
            sums[key] += value
    rows = sorted(((k, v) for k, v in sums.items() if v > 0), key=lambda kv: -kv[1])
    if len(rows) > limit:
        rest = sum((v for _, v in rows[limit - 1:]), ZERO)
        rows = rows[:limit - 1] + [("Everything else", rest)]
    return rows


# ----------------------------------------------------------------------------- accounts

ACCOUNT_GROUPS = (
    ("Cash", ("Assets:Bank", "Assets:Cash", "Assets:Checking", "Assets:Savings")),
    ("Investments", ("Assets:Brokerage", "Assets:Investments", "Assets:Retirement", "Assets:Crypto")),
    ("Property and vehicles", ("Assets:Property", "Assets:Home", "Assets:Vehicle", "Assets:Valuables")),
    ("Owed to you", ("Assets:Receivables",)),
    ("Other assets", ("Assets",)),
    ("Credit cards", ("Liabilities:CreditCard", "Liabilities:Credit", "Liabilities:Card", "Liabilities:Cards")),
    ("Loans", ("Liabilities",)),
)
LIABILITY_GROUPS = ("Credit cards", "Loans")


def group_of(account: str) -> str:
    for name, roots in ACCOUNT_GROUPS:
        if any(under(account, r) for r in roots):
            return name
    return "Other assets"


def leaf_accounts(ledger: Ledger) -> list[str]:
    opened = ledger.open_accounts
    return sorted(a for a in opened if a.split(":")[0] in ("Assets", "Liabilities")
                  and not any(b.startswith(a + ":") for b in opened))


def balances_at(ledger: Ledger, accounts: list[str], dates: list[date]) -> dict[str, list[Decimal]]:
    """Value in USD of each account at the end of each date (sorted ascending), in one pass over the ledger.
    Holdings in other commodities are valued at the latest price on or before that date, else at cost."""
    wanted = set(accounts)
    units: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    cost: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    out: dict[str, list[Decimal]] = {a: [] for a in accounts}

    def snap(when: date) -> None:
        for a in accounts:
            total = ZERO
            for cur, n in units[a].items():
                if n == 0:
                    continue
                if cur == CURRENCY:
                    total += n
                    continue
                _, price = prices.get_price(ledger.price_map, (cur, CURRENCY), when)
                total += n * price if price is not None else cost[a].get(cur, ZERO)
            out[a].append(total)

    i = 0
    for t in ledger.transactions:
        while i < len(dates) and t.date > dates[i]:
            snap(dates[i])
            i += 1
        if i >= len(dates):
            break
        for p in t.postings:
            if p.units is None or p.account not in wanted:
                continue
            units[p.account][p.units.currency] += p.units.number
            if p.cost is not None and p.cost.currency == CURRENCY and p.cost.number is not None:
                cost[p.account][p.units.currency] += p.units.number * p.cost.number
    while i < len(dates):
        snap(dates[i])
        i += 1
    return out


@dataclass
class AccountRow:
    account: str
    group: str
    balance: Decimal  # as shown: assets positive, debts positive = owed
    change: Decimal  # over the window, same sign convention
    spark: list[Decimal]
    last_activity: date | None

    @property
    def liability(self) -> bool:
        return self.group in LIABILITY_GROUPS


@dataclass
class AccountGroup:
    name: str
    rows: list[AccountRow] = field(default_factory=list)

    @property
    def total(self) -> Decimal:
        return sum((r.balance for r in self.rows), ZERO)

    @property
    def change(self) -> Decimal:
        return sum((r.change for r in self.rows), ZERO)

    @property
    def liability(self) -> bool:
        return self.name in LIABILITY_GROUPS


def accounts(ledger: Ledger, today: date, days: int = 30, points: int = 16) -> list[AccountGroup]:
    """Every asset and debt account with a balance (or activity in the window), grouped by type."""
    leaves = leaf_accounts(ledger)
    start = today - timedelta(days=days)
    step = max(1, days // (points - 1))
    dates = sorted({start + timedelta(days=step * k) for k in range(points - 1)} | {today})
    hist = balances_at(ledger, leaves, dates)
    last_seen: dict[str, date] = {}
    for t in ledger.transactions:
        if t.date > today:
            break
        for p in t.postings:
            if p.account in hist:
                last_seen[p.account] = t.date
    groups: dict[str, AccountGroup] = {}
    for a in leaves:
        series = hist[a]
        if not any(series) and not (a in last_seen and last_seen[a] >= start):
            continue
        g = group_of(a)
        sign = Decimal(-1) if g in LIABILITY_GROUPS else Decimal(1)
        shown = [v * sign for v in series]
        groups.setdefault(g, AccountGroup(g)).rows.append(
            AccountRow(a, g, shown[-1], shown[-1] - shown[0], shown, last_seen.get(a)))
    order = [n for n, _ in ACCOUNT_GROUPS]
    return [groups[n] for n in order if n in groups]


# ----------------------------------------------------------------------------- transaction summary

@dataclass
class TxnSummary:
    count: int = 0
    income: Decimal = ZERO
    spending: Decimal = ZERO
    largest_expense: Decimal = ZERO
    largest_income: Decimal = ZERO
    first: date | None = None
    last: date | None = None

    def add(self, t: Txn) -> None:
        amount, kind = _txn_amount(t)
        self.count += 1
        if kind == "income":
            self.income += amount
            self.largest_income = max(self.largest_income, amount)
        elif kind == "expense":
            self.spending += amount
            self.largest_expense = max(self.largest_expense, amount)
        elif kind == "refund":
            self.spending -= amount
        self.first = t.date if self.first is None or t.date < self.first else self.first
        self.last = t.date if self.last is None or t.date > self.last else self.last

    @property
    def average(self) -> Decimal:
        n = self.count or 1
        return ((self.income - self.spending) / n).quantize(Decimal("0.01"))


# ----------------------------------------------------------------------------- recurring

INCOME_CADENCES = (("every 2 weeks", 12, 16, 3, Decimal(26)), ("monthly", 26, 35, 3, Decimal(12)),
                   ("twice a month", 13, 17, 4, Decimal(24)))
STEP = {"monthly": 30, "quarterly": 91, "yearly": 365, "every 2 weeks": 14, "twice a month": 15}


def _deposits(ledger: Ledger, since: date) -> dict[str, list[tuple[date, Decimal, str]]]:
    out: dict[str, list[tuple[date, Decimal, str]]] = defaultdict(list)
    for t in ledger.transactions:
        if t.date < since:
            continue
        amount, kind = _txn_amount(t)
        if kind == "income" and amount > 0:
            inc = next(p.account for p in t.postings if under(p.account, "Income"))
            out[_norm_payee(t.payee)].append((t.date, amount, inc))
    return out


@dataclass
class Recurring:
    merchant: str
    kind: str  # expense | income
    cadence: str
    amount: Decimal  # one charge or deposit, the latest
    expected: list[date]  # dates expected this month
    paid: list[tuple[date, Decimal]]  # what came in or went out this month
    history: list[Decimal]  # recent amounts, oldest first (up to 12)
    change: Decimal  # latest minus the one before
    account: str = ""

    @property
    def due(self) -> int:
        return max(len(self.expected), len(self.paid))

    @property
    def total(self) -> Decimal:
        return self.amount * self.due

    @property
    def status(self) -> str:
        if not self.paid:
            return "upcoming"
        return "paid" if len(self.paid) >= len(self.expected) else "partial"


def _expected_in(anchor: date, step: int, start: date, end: date) -> list[date]:
    d = anchor
    while d >= start:
        d -= timedelta(days=step)
    out = []
    while d < end:
        if d >= start:
            out.append(d)
        d += timedelta(days=step)
    return out


def recurring(ledger: Ledger, today: date, month: date | None = None) -> list[Recurring]:
    """Recurring bills and subscriptions (from the steady-charge rules) and steady income, for one month."""
    from .subscriptions import CADENCES, _charges, _fit

    start = (month or today).replace(day=1)
    end = add_months(start, 1)
    since = add_months(start, -14)
    out: list[Recurring] = []
    for kind, rows_by, cadences in (("expense", _charges(ledger, since), CADENCES),
                                    ("income", _deposits(ledger, since), INCOME_CADENCES)):
        for merchant, rows in rows_by.items():
            if not merchant:
                continue
            before = [r for r in rows if r[0] < end]
            fit = _fit(before, cadences) if before else None
            if fit is None:
                continue
            name, _, hi, _, run = fit
            if (start - run[-1][0]).days > hi + 7 and run[-1][0] < start:
                continue  # looks stopped before this month
            step = STEP.get(name, 30)
            if name in ("every 2 weeks", "monthly"):
                gaps = [(b[0] - a[0]).days for a, b in zip(run, run[1:], strict=False)]
                step = sorted(gaps)[len(gaps) // 2] if gaps else step
            paid = sorted((d, a) for d, a, _ in rows if start <= d < end)
            expected = _expected_in(run[-1][0], step, start, end)
            if not expected and not paid:
                continue
            hist = [a for _, a, _ in sorted(before)][-12:]
            change = hist[-1] - hist[-2] if len(hist) > 1 else ZERO
            out.append(Recurring(clean_untrusted(merchant, 60), kind, name, run[-1][1], expected, paid, hist, change,
                                 run[-1][2]))
    return sorted(out, key=lambda r: (r.kind != "expense", (r.expected or [p[0] for p in r.paid] or [end])[0]))


# ----------------------------------------------------------------------------- dashboard layout

WIDGETS = {
    "review": "Transactions to review",
    "spending": "Spending this month",
    "networth": "Net worth",
    "budget": "Budget",
    "transactions": "Recent transactions",
    "recurring": "Recurring",
    "cashflow": "Cash flow",
    "accounts": "Accounts",
    "investments": "Investments",
    "goals": "Goals",
    "debts": "Debts",
}
DASH_FILE = "dashboard.json"


def load_dashboard(finance_dir: Path) -> list[str]:
    """The cards to show on the Money dashboard, in order."""
    path = Path(finance_dir) / DASH_FILE
    try:
        raw = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (ValueError, OSError):
        raw = {}
    shown = [w for w in raw.get("widgets", []) if w in WIDGETS] if isinstance(raw, dict) else []
    return list(dict.fromkeys(shown)) if shown or raw.get("widgets") == [] else list(WIDGETS)


def save_dashboard(finance_dir: Path, widgets: list[str]) -> list[str]:
    keep = list(dict.fromkeys(w for w in widgets if w in WIDGETS))
    path = Path(finance_dir) / DASH_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"widgets": keep}, indent=1), encoding="utf-8")
    tmp.replace(path)
    return keep


# ----------------------------------------------------------------------------- investments

INVEST_PERIODS = {"1m": 1, "3m": 3, "6m": 6, "ytd": 0, "1y": 12}


def invest_start(period: str, today: date) -> date:
    if period == "ytd":
        return today.replace(month=1, day=1)
    return add_months(today, -INVEST_PERIODS.get(period, 3))


def _price(ledger: Ledger, commodity: str, on: date) -> Decimal | None:
    if commodity == CURRENCY:
        return Decimal(1)
    _, p = prices.get_price(ledger.price_map, (commodity, CURRENCY), on)
    return p


def priced_commodities(ledger: Ledger) -> list[str]:
    """Commodities that have USD prices in the ledger (holdings and any index you add prices for)."""
    return sorted({base for (base, quote) in ledger.price_map if quote == CURRENCY and base != CURRENCY})


def backtest(ledger: Ledger, holdings: list, start: date, today: date, compare: list[str],
             points: int = 60) -> dict:
    """Today's holdings valued at past prices ("backtested"), as % change from `start`, plus any priced
    commodity to compare with. Contributions don't move it, so it shows how the mix performed."""
    days = max((today - start).days, 1)
    step = max(1, days // (points - 1))
    dates = sorted({start + timedelta(days=step * k) for k in range(points - 1) if start + timedelta(days=step * k) <= today}
                   | {today})
    priced = [h for h in holdings if _price(ledger, h.commodity, start) is not None]

    def series(value_at) -> list[Decimal]:
        base = value_at(dates[0])
        if not base:
            return []
        return [((value_at(d) / base - 1) * 100).quantize(Decimal("0.01")) for d in dates]

    def portfolio(d: date) -> Decimal:
        return sum((h.units * (_price(ledger, h.commodity, d) or ZERO) for h in priced), ZERO)

    out = {"dates": dates, "portfolio": series(portfolio), "compare": {}}
    for c in compare:
        s = series(lambda d, c=c: _price(ledger, c, d) or ZERO)
        if s:
            out["compare"][c] = s
    return out


def price_change(ledger: Ledger, commodity: str, start: date, today: date) -> Decimal | None:
    a, b = _price(ledger, commodity, start), _price(ledger, commodity, today)
    if commodity == CURRENCY or not a or b is None:
        return None
    return ((b / a - 1) * 100).quantize(Decimal("0.01"))


# ----------------------------------------------------------------------------- life events (forecasting)

EVENT_KINDS = {
    "home": ("Buy a home", "One-time down payment, then a monthly cost"),
    "kid": ("Have a kid", "Extra monthly cost for 18 years"),
    "income": ("Income change", "Monthly income goes up or down from that year"),
    "expense": ("Big expense", "One-time cost (a car, a wedding)"),
    "windfall": ("Windfall", "One-time money in (a bonus, an inheritance)"),
}
EVENTS_FILE = "life_events.json"


@dataclass
class LifeEvent:
    kind: str
    year: int
    amount: Decimal = ZERO  # one-time (down payment, expense, windfall)
    monthly: Decimal = ZERO  # monthly change (home cost, kid cost, income change; + means more spending, except income)
    label: str = ""

    @property
    def name(self) -> str:
        return self.label or EVENT_KINDS[self.kind][0]


def load_events(finance_dir: Path) -> list[LifeEvent]:
    path = Path(finance_dir) / EVENTS_FILE
    try:
        raw = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    except (ValueError, OSError):
        return []
    out = []
    for e in raw if isinstance(raw, list) else []:
        try:
            if e.get("kind") in EVENT_KINDS and 1900 < int(e["year"]) < 2200:
                out.append(LifeEvent(e["kind"], int(e["year"]), Decimal(str(e.get("amount", 0))),
                                     Decimal(str(e.get("monthly", 0))), clean_untrusted(str(e.get("label", "")), 40)))
        except (KeyError, ValueError, TypeError, ArithmeticError):
            continue
    return sorted(out, key=lambda x: x.year)[:30]


def save_events(finance_dir: Path, events: list[LifeEvent]) -> None:
    path = Path(finance_dir) / EVENTS_FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps([{"kind": e.kind, "year": e.year, "amount": str(e.amount), "monthly": str(e.monthly),
                                "label": e.label} for e in events[:30]], indent=1), encoding="utf-8")
    tmp.replace(path)


def add_event(finance_dir: Path, kind: str, year: str, amount: str, monthly: str, label: str, today: date) -> LifeEvent:
    from ..money import parse_money

    if kind not in EVENT_KINDS:
        raise ValueError("pick a kind of event")
    try:
        y = int(year)
    except ValueError:
        raise ValueError("enter a year") from None
    if not today.year <= y <= today.year + 70:
        raise ValueError(f"pick a year from {today.year} to {today.year + 70}")
    a = parse_money(amount) if amount.strip() else ZERO
    m = parse_money(monthly.replace("−", "-")) if monthly.strip() else ZERO
    if a < 0 or abs(m) > 10**6 or a > 10**9:
        raise ValueError("check the amounts")
    ev = LifeEvent(kind, y, a, m, clean_untrusted(label, 40).strip())
    events = load_events(finance_dir) + [ev]
    if len(events) > 30:
        raise ValueError("up to 30 events")
    save_events(finance_dir, events)
    return ev


def remove_event(finance_dir: Path, index: int) -> None:
    events = load_events(finance_dir)
    if 0 <= index < len(events):
        del events[index]
        save_events(finance_dir, events)


@dataclass
class Projection:
    years: list[int]
    values: list[Decimal]  # projected net worth at the end of each year
    start_value: Decimal
    yearly_saving: Decimal
    rate: float
    retire_year: int | None
    events: list[LifeEvent]

    @property
    def peak(self) -> tuple[int, Decimal]:
        i = max(range(len(self.values)), key=lambda k: self.values[k])
        return self.years[i], self.values[i]


def project(start_value: Decimal, yearly_saving: Decimal, yearly_spend: Decimal, today: date, events: list[LifeEvent],
            rate: float = 0.05, retire_year: int | None = None, horizon: int = 30) -> Projection:
    """Net worth year by year: grows at `rate` (after inflation), adds what you save each year until retirement,
    then takes out yearly spending; life events add one-time amounts and monthly changes from their year."""
    years = list(range(today.year, today.year + horizon + 1))
    value = start_value
    vals = []
    r = Decimal(str(rate))
    for y in years:
        if y > today.year:
            value = value * (1 + r)
            retired = retire_year is not None and y >= retire_year
            value += -yearly_spend if retired else yearly_saving
        for e in events:
            if e.kind == "home" and e.year == y:
                value -= e.amount
            elif e.kind == "expense" and e.year == y:
                value -= e.amount
            elif e.kind == "windfall" and e.year == y:
                value += e.amount
            if y > e.year or (y == e.year and y > today.year):
                if e.kind == "kid" and y < e.year + 18:
                    value -= e.monthly * 12
                elif e.kind == "home":
                    value -= e.monthly * 12
                elif e.kind == "income" and not (retire_year is not None and y >= retire_year):
                    value += e.monthly * 12
        vals.append(value.quantize(Decimal("1")))
    return Projection(years, vals, start_value, yearly_saving, rate, retire_year, events)
