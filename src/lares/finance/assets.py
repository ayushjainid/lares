"""Assets you value by hand (home, car, crypto, valuables) and investment holdings, worked out by code.

Manual assets are ledger accounts like Assets:Property:Home. Recording one opens the account with its
value; updating the value books the difference to Equity:Adjustments, so net worth history stays true.
Nothing is looked up online (no home-value or price services): you type the value, and the page shows
how old it is.

Investments: every holding under Assets:Brokerage, Assets:Investments, Assets:Retirement and
Assets:Crypto, with units, latest price in the ledger, value, cost basis and unrealised gain, plus
allocation by asset class (from the commodity's `asset_class`, or what you pick on the page, kept in
finance/asset_classes.json).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from beancount.core import prices

from ..money import parse_money
from .analytics import CURRENCY, balance, under
from .debts import DebtError, _append_checked, _opens_needed, _q, _segment
from .ledger import Ledger

KINDS = {"property": ("Home or property", "Property"), "vehicle": ("Vehicle", "Vehicle"),
         "crypto": ("Crypto", "Crypto"), "valuables": ("Valuables", "Valuables"), "other": ("Other", "Other")}
INVEST_ROOTS = ("Assets:Brokerage", "Assets:Investments", "Assets:Retirement", "Assets:Crypto")
MANUAL_ROOTS = ("Assets:Property", "Assets:Vehicle", "Assets:Crypto", "Assets:Valuables", "Assets:Other")
CLASSES = ("US stocks", "International stocks", "Bonds", "Cash", "Real estate", "Crypto", "Other")
CLASS_FILE = "asset_classes.json"


class AssetError(RuntimeError):
    pass


@dataclass
class ManualAsset:
    account: str
    name: str
    kind: str
    value: Decimal
    valued_on: date | None


def manual_assets(ledger: Ledger, today: date) -> list[ManualAsset]:
    out = []
    for acct in sorted(a for a in ledger.open_accounts if any(under(a, r) for r in MANUAL_ROOTS)):
        if any(b.startswith(acct + ":") for b in ledger.open_accounts):
            continue
        value, _ = balance(ledger, acct, today)
        last = max((t.date for t in ledger.transactions if t.date <= today
                    and any(p.account == acct for p in t.postings)), default=None)
        meta = ledger.account_meta.get(acct, {})
        kind = str(meta.get("lares_asset_kind") or next((k for k, v in KINDS.items() if acct.split(":")[1] == v[1]), "other"))
        out.append(ManualAsset(acct, str(meta.get("lares_asset_name") or acct.split(":")[-1]), kind, value, last))
    return out


def record(ledger_path: Path, imports_dir: Path, name: str, kind: str, value: str, today: date) -> str:
    name = re.sub(r"\s+", " ", name or "").strip()[:40]
    if not name:
        raise AssetError("give it a name, like Home or Car")
    if kind not in KINDS:
        raise AssetError("pick what kind of asset it is")
    try:
        amount = parse_money(value)
    except ValueError:
        raise AssetError("enter what it's worth today") from None
    if amount <= 0:
        raise AssetError("enter what it's worth today")
    ledger = Ledger.load(ledger_path)
    base = f"Assets:{KINDS[kind][1]}:{_segment(name)}"
    acct, n = base, 2
    while acct in ledger.open_accounts:
        acct, n = f"{base}{n}", n + 1
    block = (_opens_needed(ledger, ["Equity:Opening-Balances"], today)
             + f"{today.isoformat()} open {acct} {CURRENCY}\n  lares_asset_name: {_q(name)}\n"
             + f'  lares_asset_kind: "{kind}"\n\n'
             + f'{today.isoformat()} * "Asset recorded" {_q(name)}\n'
             + f"  {acct}  {amount:.2f} {CURRENCY}\n  Equity:Opening-Balances  {-amount:.2f} {CURRENCY}\n")
    try:
        _append_checked(ledger_path, imports_dir, block)
    except DebtError as exc:
        raise AssetError(str(exc)) from None
    return acct


def revalue(ledger_path: Path, imports_dir: Path, account: str, value: str, today: date) -> Decimal:
    ledger = Ledger.load(ledger_path)
    if account not in ledger.open_accounts or not any(under(account, r) for r in MANUAL_ROOTS):
        raise AssetError("unknown asset")
    try:
        new = parse_money(value)
    except ValueError:
        raise AssetError("enter what it's worth today") from None
    if new < 0:
        raise AssetError("a value can't be negative")
    diff = new - balance(ledger, account, today)[0]
    if diff:
        block = (_opens_needed(ledger, ["Equity:Adjustments"], today)
                 + f'{today.isoformat()} * "Value update" ""\n'
                 + f"  {account}  {diff:.2f} {CURRENCY}\n  Equity:Adjustments  {-diff:.2f} {CURRENCY}\n")
        try:
            _append_checked(ledger_path, imports_dir, block)
        except DebtError as exc:
            raise AssetError(str(exc)) from None
    return diff


# ---- investments ----

@dataclass
class Holding:
    account: str
    commodity: str
    name: str
    units: Decimal
    price: Decimal | None
    price_date: date | None
    value: Decimal
    cost: Decimal | None
    asset_class: str

    @property
    def gain(self) -> Decimal | None:
        return None if self.cost is None or self.price is None else self.value - self.cost


def load_classes(finance_dir: Path) -> dict[str, str]:
    path = Path(finance_dir) / CLASS_FILE
    try:
        raw = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (ValueError, OSError):
        return {}
    return {str(k)[:24]: str(v) for k, v in raw.items() if str(v) in CLASSES}


def set_class(finance_dir: Path, commodity: str, asset_class: str) -> None:
    if asset_class not in CLASSES or not re.fullmatch(r"[A-Z][A-Z0-9._'-]{0,23}", commodity):
        raise AssetError("pick an asset class")
    classes = load_classes(finance_dir)
    classes[commodity] = asset_class
    path = Path(finance_dir) / CLASS_FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(classes, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def holdings(ledger: Ledger, today: date, finance_dir: Path | None = None) -> list[Holding]:
    classes = load_classes(finance_dir) if finance_dir else {}
    units: dict[tuple[str, str], Decimal] = {}
    cost: dict[tuple[str, str], Decimal] = {}
    for t in ledger.transactions:
        if t.date > today:
            break
        for p in t.postings:
            if p.units is None or not any(under(p.account, r) for r in INVEST_ROOTS):
                continue
            key = (p.account, p.units.currency)
            units[key] = units.get(key, Decimal(0)) + p.units.number
            if p.cost is not None and p.cost.number is not None and p.cost.currency == CURRENCY:
                cost[key] = cost.get(key, Decimal(0)) + p.units.number * p.cost.number
    out = []
    for (acct, cur), n in sorted(units.items()):
        if n == 0:
            continue
        meta = ledger.commodity_meta.get(cur, {})
        if cur == CURRENCY:
            out.append(Holding(acct, cur, "Cash", n, Decimal(1), None, n, n, "Cash"))
            continue
        when, price = prices.get_price(ledger.price_map, (cur, CURRENCY), today)
        c = cost.get((acct, cur))
        value = n * price if price is not None else (c or Decimal(0))
        default = "Crypto" if under(acct, "Assets:Crypto") else "Other"
        out.append(Holding(acct, cur, meta.get("name", cur), n, price, when, value, c,
                           classes.get(cur) or meta.get("asset_class") or default))
    return sorted(out, key=lambda h: -h.value)


def allocation(items: list[Holding]) -> list[tuple[str, Decimal, Decimal]]:
    """(asset class, value, share %) largest first."""
    total = sum((h.value for h in items if h.value > 0), Decimal(0))
    by: dict[str, Decimal] = {}
    for h in items:
        by[h.asset_class] = by.get(h.asset_class, Decimal(0)) + h.value
    return [(k, v, (v / total * 100).quantize(Decimal("0.1")) if total else Decimal(0))
            for k, v in sorted(by.items(), key=lambda kv: -kv[1])]


def contributions(ledger: Ledger, start: date, end: date) -> Decimal:
    """Money moved into investment accounts from outside them (deposits minus withdrawals)."""
    total = Decimal(0)
    for t in ledger.transactions:
        if not start <= t.date < end or any(under(p.account, "Equity") for p in t.postings):
            continue  # opening balances and value updates aren't contributions
        inside = [p for p in t.postings if any(under(p.account, r) for r in INVEST_ROOTS)]
        outside = [p for p in t.postings if p not in inside and p.units is not None and p.units.currency == CURRENCY]
        if inside and outside:
            total -= sum((p.units.number for p in outside if p.account.split(":")[0] in ("Assets", "Liabilities")),
                         Decimal(0))
    return total
