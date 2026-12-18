"""Net worth broken into groups (cash, investments, owed to you, debts), worked out by code from the ledger."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from .analytics import balance, net_worth
from .ledger import Ledger

GROUPS = (("Cash", ("Assets:Bank", "Assets:Cash", "Assets:Checking", "Assets:Savings")),
          ("Investments", ("Assets:Brokerage", "Assets:Investments", "Assets:Retirement", "Assets:Crypto")),
          ("Owed to you", ("Assets:Receivables",)),
          ("Property", ("Assets:Property", "Assets:Home", "Assets:Vehicle", "Assets:Valuables")))


@dataclass
class Group:
    name: str
    total: Decimal = Decimal(0)
    accounts: list[tuple[str, Decimal]] = field(default_factory=list)


@dataclass
class Overview:
    assets: Decimal
    debts: Decimal  # positive = owed
    net: Decimal
    groups: list[Group]
    series: list[tuple[str, Decimal]]  # (YYYY-MM-DD month end, net worth)
    change_month: Decimal
    change_year: Decimal
    since: str  # first month end in the series with any money in it
    unpriced: list[str]


def _group_for(account: str) -> str:
    for name, prefixes in GROUPS:
        if any(account == p or account.startswith(p + ":") for p in prefixes):
            return name
    return "Debts" if account.startswith("Liabilities:") else "Other assets"


def overview(ledger: Ledger, today: date, months: int = 12) -> Overview:
    leaves = [a for a in ledger.open_accounts if a.split(":")[0] in ("Assets", "Liabilities")
              and not any(b.startswith(a + ":") for b in ledger.open_accounts)]
    groups: dict[str, Group] = {}
    unpriced: set[str] = set()
    for acct in sorted(leaves):
        bal, u = balance(ledger, acct, today)
        unpriced |= u
        if bal == 0:
            continue
        g = groups.setdefault(_group_for(acct), Group(_group_for(acct)))
        g.total += bal
        g.accounts.append((acct, bal))
    order = [n for n, _ in GROUPS] + ["Other assets", "Debts"]
    ordered = [groups[n] for n in order if n in groups]
    assets = sum((g.total for g in ordered if g.name != "Debts"), Decimal(0))
    debts = -sum((g.total for g in ordered if g.name == "Debts"), Decimal(0))
    nw = net_worth(ledger, months, today)
    series = [(row["as_of"], Decimal(row["net_worth"])) for row in nw["series"]]
    series = [row for i, row in enumerate(series) if row[1] != 0 or any(r[1] != 0 for r in series[:i])]
    if not series:
        series = [(today.isoformat(), Decimal(0))]
    change_month = series[-1][1] - series[-2][1] if len(series) >= 2 else Decimal(0)
    change_year = series[-1][1] - series[0][1]
    return Overview(assets, debts, assets - debts, ordered, series, change_month, change_year, series[0][0],
                    sorted(unpriced | set(nw["unpriced_commodities"])))
