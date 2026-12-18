"""Loading the Beancount ledger and giving every transaction a stable id."""

from __future__ import annotations

import hashlib
import threading
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from beancount import loader
from beancount.core import data, prices
from beancount.core.amount import Amount

PERIOD_TO_MONTHLY = {
    "monthly": Decimal(1),
    "yearly": Decimal(1) / Decimal(12),
    "quarterly": Decimal(1) / Decimal(3),
    "weekly": Decimal(52) / Decimal(12),
}


class LedgerError(RuntimeError):
    pass


@dataclass(frozen=True)
class Txn:
    id: str
    date: date
    flag: str
    payee: str  # untrusted (bank merchant string) - sanitise before showing to a model
    narration: str  # untrusted
    postings: tuple[data.Posting, ...]
    entry: data.Transaction

    def expense_postings(self, currency: str = "USD") -> list[data.Posting]:
        return [
            p for p in self.postings
            if p.account.startswith("Expenses:") and p.units is not None and p.units.currency == currency
        ]


@dataclass(frozen=True)
class Budget:
    start: date
    account: str
    period: str
    amount: Amount

    @property
    def monthly_amount(self) -> Decimal:
        return self.amount.number * PERIOD_TO_MONTHLY[self.period]


@dataclass(frozen=True)
class Goal:
    start: date
    name: str
    account: str
    target: Amount
    deadline: date


def txn_id(entry: data.Transaction) -> str:
    """Importer-assigned id if present, otherwise a content hash (stable while unedited)."""
    meta_id = (entry.meta or {}).get("lares_id")
    if meta_id:
        return str(meta_id)
    parts = [entry.date.isoformat(), entry.flag or "", entry.payee or "", entry.narration or ""]
    for p in entry.postings:
        parts.extend([p.account, str(p.units)])
    return "h_" + hashlib.sha1("|".join(parts).encode("utf-8"), usedforsecurity=False).hexdigest()[:12]


def _custom_values(entry: data.Custom) -> list:
    return [v.value for v in entry.values]


class Ledger:
    def __init__(self, path: Path, entries: list, errors: list, options: dict):
        self.path = path
        self.entries = entries
        self.errors = errors
        self.options = options
        self.transactions: list[Txn] = []
        self.by_id: dict[str, Txn] = {}
        self.open_accounts: set[str] = set()
        self.account_meta: dict[str, dict] = {}  # lares_* metadata on open directives (e.g. debt details)
        self.commodity_meta: dict[str, dict] = {}  # name / asset_class on commodity directives
        self.budgets: list[Budget] = []
        self.goals: list[Goal] = []

        for entry in entries:
            if isinstance(entry, data.Transaction):
                tid = txn_id(entry)
                base, n = tid, 2
                while tid in self.by_id:  # identical hand-entered transactions
                    tid = f"{base}-{n}"
                    n += 1
                txn = Txn(tid, entry.date, entry.flag, entry.payee or "", entry.narration or "",
                          tuple(entry.postings), entry)
                self.transactions.append(txn)
                self.by_id[tid] = txn
            elif isinstance(entry, data.Open):
                self.open_accounts.add(entry.account)
                meta = {k: v for k, v in (entry.meta or {}).items() if str(k).startswith("lares_")}
                if meta:
                    self.account_meta[entry.account] = meta
            elif isinstance(entry, data.Commodity):
                self.commodity_meta[entry.currency] = {k: str(v) for k, v in (entry.meta or {}).items()
                                                       if k in ("name", "asset_class")}
            elif isinstance(entry, data.Custom):
                vals = _custom_values(entry)
                if entry.type == "budget" and len(vals) >= 3 and isinstance(vals[2], Amount):
                    period = str(vals[1])
                    if period in PERIOD_TO_MONTHLY:
                        self.budgets.append(Budget(entry.date, str(vals[0]), period, vals[2]))
                elif entry.type == "goal" and len(vals) >= 4 and isinstance(vals[2], Amount):
                    self.goals.append(Goal(entry.date, str(vals[0]), str(vals[1]), vals[2], vals[3]))

        self.transactions.sort(key=lambda t: t.date)
        self.price_map = prices.build_price_map(entries)

    @classmethod
    def load(cls, path: Path, fresh: bool = False) -> Ledger:
        """Parse the ledger, or return the copy parsed earlier if no .beancount file beside it has changed.

        Parsing years of transactions takes a while on a laptop, and one page can ask several times.
        Loaded ledgers are treated as read-only everywhere; writers change files, which changes the key.
        """
        path = Path(path)
        if not path.exists():
            raise LedgerError(f"Ledger not found: {path}")
        key = str(path.resolve())
        sig = _signature(path)
        with _LOCK:
            hit = _CACHE.get(key)
            if hit is not None and hit[0] == sig and not fresh:
                return hit[1]
        entries, errors, options = loader.load_file(str(path))
        led = cls(path, entries, errors, options)
        with _LOCK:
            _CACHE[key] = (sig, led)
            while len(_CACHE) > 4:
                _CACHE.pop(next(iter(_CACHE)))
        return led

    def budgets_for_month(self, month_start: date) -> list[Budget]:
        """Latest budget per account that is in effect on the first of the month."""
        latest: dict[str, Budget] = {}
        for b in sorted(self.budgets, key=lambda b: b.start):
            if b.start <= month_start:
                latest[b.account] = b
        return list(latest.values())


_CACHE: dict[str, tuple[tuple, Ledger]] = {}
_LOCK = threading.Lock()


def _signature(path: Path) -> tuple:
    files = sorted(path.parent.rglob("*.beancount"))
    return tuple((str(f), f.stat().st_mtime_ns, f.stat().st_size) for f in files)


class LedgerCache:
    """Reloads the ledger only when a .beancount file under the finance dir changes."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._ledger: Ledger | None = None

    def get(self) -> Ledger:
        self._ledger = Ledger.load(self.path)
        return self._ledger
