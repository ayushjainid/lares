"""Bank CSV -> Beancount importer (local, deterministic, no network, no LLM).

Each bank export is described by a profile in import_rules.toml; categorisation is
regex rules, and anything unmatched is flagged `!` so you (or, later, a local model)
can review it in Fava. Every transaction gets a stable `lares_id`, so re-importing
an overlapping export adds nothing twice.
"""

from __future__ import annotations

import csv
import hashlib
import re
import tomllib
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from beancount.core import data
from beancount.core.amount import Amount
from beancount.parser import printer

from ..money import parse_money
from ..textsafe import clean_untrusted
from .ledger import Ledger


class ImportErrorLares(RuntimeError):
    pass


@dataclass(frozen=True)
class CsvProfile:
    name: str
    account: str
    date_column: str
    date_format: str
    description_column: str
    amount_column: str | None = None  # signed: negative = money leaving `account`
    debit_column: str | None = None  # positive numbers = money out
    credit_column: str | None = None  # positive numbers = money in
    amount_sign: int = 1  # use -1 for exports where purchases are positive
    currency: str = "USD"


@dataclass(frozen=True)
class Rule:
    pattern: re.Pattern
    account: str | None
    skip: bool = False


@dataclass
class ImportRules:
    profiles: dict[str, CsvProfile]
    rules: list[Rule] = field(default_factory=list)
    default_expense: str = "Expenses:Uncategorized"
    default_income: str = "Income:Uncategorized"
    simplefin_accounts: dict[str, str] = field(default_factory=dict)  # SimpleFIN account id -> profile name
    memory: dict[str, str] = field(default_factory=dict)  # merchant -> category you chose on the Finance page
    user_rules: list[dict] = field(default_factory=list)  # "contains X" -> category, made on the Finance page


@dataclass(frozen=True)
class Row:
    date: date
    description: str
    amount: Decimal  # from the perspective of the profile account
    source_id: str | None = None  # the bank's own transaction id, when the source has one (SimpleFIN)


@dataclass
class ImportResult:
    entries: list[data.Directive]
    new_transactions: int
    duplicates_skipped: int
    rows_skipped_by_rule: int
    needs_review: int
    output_path: Path | None = None


def load_rules(path: Path) -> ImportRules:
    with open(path, "rb") as fh:
        raw = tomllib.load(fh)
    profiles = {}
    for name, p in raw.get("profiles", {}).items():
        profiles[name] = CsvProfile(name=name, **p)
        if not (profiles[name].amount_column or profiles[name].debit_column or profiles[name].credit_column):
            raise ImportErrorLares(f"profile {name}: needs amount_column or debit/credit columns")
    rules = [
        Rule(re.compile(r["pattern"], re.IGNORECASE), r.get("account"), bool(r.get("skip", False)))
        for r in raw.get("rules", [])
    ]
    defaults = raw.get("defaults", {})
    sf = {str(k): str(v) for k, v in raw.get("simplefin", {}).get("accounts", {}).items()}
    for acct_id, prof in sf.items():
        if prof not in profiles:
            raise ImportErrorLares(f"simplefin account {acct_id!r} maps to unknown profile {prof!r}")
    from .categorize import load_memory
    from .categorize import load_rules as load_user_rules

    return ImportRules(
        memory=load_memory(path.parent),
        user_rules=load_user_rules(path.parent),
        simplefin_accounts=sf,
        profiles=profiles,
        rules=rules,
        default_expense=defaults.get("expense", "Expenses:Uncategorized"),
        default_income=defaults.get("income", "Income:Uncategorized"),
    )


def read_rows(path: Path, profile: CsvProfile) -> list[Row]:
    rows: list[Row] = []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        for lineno, rec in enumerate(csv.DictReader(fh), start=2):
            raw_date = (rec.get(profile.date_column) or "").strip()
            if not raw_date:
                continue
            try:
                d = datetime.strptime(raw_date, profile.date_format).date()
                if profile.amount_column:
                    amount = parse_money(rec[profile.amount_column]) * profile.amount_sign
                else:
                    debit = parse_money(rec.get(profile.debit_column or "", "") or "0")
                    credit = parse_money(rec.get(profile.credit_column or "", "") or "0")
                    amount = credit - debit
            except (KeyError, ValueError) as exc:
                raise ImportErrorLares(f"{path.name}:{lineno}: {exc}") from exc
            rows.append(Row(d, clean_untrusted(rec.get(profile.description_column), 120), amount))
    return rows


def categorize(row: Row, rules: ImportRules) -> tuple[str | None, bool]:
    """Return (counter-account, matched). None account means: skip this row.

    Order: regex rules in import_rules.toml, your "contains" rules from the Finance page, then merchants
    you've categorized there, then the default (flagged for review)."""
    for rule in rules.rules:
        if rule.pattern.search(row.description):
            return (None, True) if rule.skip else (rule.account, True)
    if rules.user_rules:
        from .categorize import rule_for

        found = rule_for(row.description, rules.user_rules, row.amount > 0)
        if found:
            return found, True
    if rules.memory:
        from .categorize import merchant_key

        remembered = rules.memory.get(merchant_key(row.description))
        if remembered and (remembered.startswith("Income:") == (row.amount > 0)):
            return remembered, True
    return (rules.default_income if row.amount > 0 else rules.default_expense), False


def build_entries(rows: list[Row], profile: CsvProfile, rules: ImportRules,
                  existing_ids: set[str], open_accounts: set[str]) -> ImportResult:
    occurrences: Counter = Counter()
    txns: list[data.Transaction] = []
    dup = skipped = review = 0
    needed_opens: dict[str, date] = {}
    for row in rows:
        key = (row.date, row.amount, row.description)
        occurrences[key] += 1
        raw_id = (f"{profile.name}|id|{row.source_id}" if row.source_id else
                  f"{profile.name}|{row.date.isoformat()}|{row.amount}|{row.description}|{occurrences[key]}")
        tid = "t_" + hashlib.sha1(raw_id.encode("utf-8"), usedforsecurity=False).hexdigest()[:12]
        if tid in existing_ids:
            dup += 1
            continue
        counter, matched = categorize(row, rules)
        if counter is None:
            skipped += 1
            continue
        if not matched:
            review += 1
        for acct in (profile.account, counter):
            if acct not in open_accounts:
                needed_opens[acct] = min(needed_opens.get(acct, row.date), row.date)
        meta = data.new_metadata("<lares-import>", 0, {"lares_id": tid, "lares_source": profile.name})
        postings = [
            data.Posting(profile.account, Amount(row.amount, profile.currency), None, None, None, None),
            data.Posting(counter, Amount(-row.amount, profile.currency), None, None, None, None),
        ]
        txns.append(data.Transaction(meta, row.date, "*" if matched else "!", row.description, "",
                                     frozenset(), frozenset(), postings))
        existing_ids.add(tid)
    opens = [
        data.Open(data.new_metadata("<lares-import>", 0), d, acct, None, None)
        for acct, d in sorted(needed_opens.items())
    ]
    open_accounts.update(needed_opens)
    return ImportResult(opens + sorted(txns, key=lambda t: t.date), len(txns), dup, skipped, review)


def render(entries: list[data.Directive], header: str) -> str:
    body = "\n".join(printer.format_entry(e) for e in entries)
    return f"; {header}\n; Generated by `lares finance import`. Review entries flagged ! in Fava.\n\n{body}"


def import_csv(csv_path: Path, profile_name: str, rules_path: Path, ledger_path: Path,
               imports_dir: Path, today: date, dry_run: bool = False) -> ImportResult:
    rules = load_rules(rules_path)
    if profile_name not in rules.profiles:
        raise ImportErrorLares(f"Unknown profile {profile_name!r}. Known: {', '.join(rules.profiles)}")
    profile = rules.profiles[profile_name]
    ledger = Ledger.load(ledger_path)
    result = build_entries(read_rows(csv_path, profile), profile, rules, existing_ids(ledger), set(ledger.open_accounts))
    if dry_run or result.new_transactions == 0:
        return result
    return write_import(result, profile.name, f"Import of {csv_path.name} via profile {profile.name}",
                        ledger_path, imports_dir, today)


def existing_ids(ledger: Ledger) -> set[str]:
    return {str((t.entry.meta or {}).get("lares_id")) for t in ledger.transactions if (t.entry.meta or {}).get("lares_id")}


def write_import(result: ImportResult, name: str, header: str, ledger_path: Path, imports_dir: Path,
                 today: date) -> ImportResult:
    """Write one imports/ file, then validate the whole ledger with it in place; roll back if it breaks."""
    imports_dir.mkdir(parents=True, exist_ok=True)
    out = imports_dir / f"{today.isoformat()}-{name}.beancount"
    n = 2
    while out.exists():
        out = imports_dir / f"{today.isoformat()}-{name}-{n}.beancount"
        n += 1
    out.write_text(render(result.entries, header), encoding="utf-8")
    result.output_path = out
    check = Ledger.load(ledger_path)
    if check.errors:
        out.unlink()
        msgs = "; ".join(str(e.message) for e in check.errors[:5])
        raise ImportErrorLares(f"Import would break the ledger, nothing written: {msgs}")
    return result
