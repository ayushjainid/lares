"""Automatic categorization that learns from you (all on this Mac, by code, no model).

How a transaction gets its category:
1. Your regex rules in import_rules.toml.
2. Merchant memory: when you pick a category for a merchant on the Finance page and tick "always",
   it's saved in finance/merchant_memory.json and used for that merchant's future imports.
3. Otherwise it lands in Expenses:Uncategorized (or Income:Uncategorized), flagged ! for review.

For transactions waiting for review, code suggests categories from what you chose before for the
same merchant (or one that starts the same way). Choosing a category on the page rewrites only the
imported transaction's category line and flag in its imports/ file, then checks the whole ledger and
puts the file back if anything breaks. Hand-written entries in main.beancount are never edited.

Merchant names are bank text: untrusted. They're cleaned before use and HTML-escaped by the page.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from ..money import parse_money
from ..textsafe import clean_untrusted
from .analytics import CURRENCY, _txn_amount, under
from .ledger import Ledger, Txn

MEMORY_FILE = "merchant_memory.json"
UNCATEGORIZED = ("Expenses:Uncategorized", "Income:Uncategorized")
CATEGORY_RE = re.compile(r"(Expenses|Income)(:[A-Z][A-Za-z0-9-]{0,30}){1,3}")
MAX_MEMORY = 5000


class CategorizeError(RuntimeError):
    pass


def merchant_key(payee: str) -> str:
    """A stable key for a merchant: letters only, first three words ("SUNNY DAY CAFE #1042" -> "SUNNY DAY CAFE")."""
    text = clean_untrusted(payee, 200).upper()
    text = re.sub(r"[^A-Z ]+", " ", text)
    return " ".join(text.split()[:3])


def load_memory(finance_dir: Path) -> dict[str, str]:
    path = Path(finance_dir) / MEMORY_FILE
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {str(k)[:120]: str(v) for k, v in raw.items() if CATEGORY_RE.fullmatch(str(v))}


def remember(finance_dir: Path, payee: str, account: str) -> None:
    key = merchant_key(payee)
    if not key or not CATEGORY_RE.fullmatch(account) or account in UNCATEGORIZED:
        return
    memory = load_memory(finance_dir)
    memory[key] = account
    if len(memory) > MAX_MEMORY:
        memory = dict(list(memory.items())[-MAX_MEMORY:])
    path = Path(finance_dir) / MEMORY_FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(memory, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def categories(ledger: Ledger) -> list[str]:
    """Open expense and income categories you can pick, Uncategorized excluded."""
    return sorted(a for a in ledger.open_accounts
                  if (a.startswith("Expenses:") or a.startswith("Income:")) and a not in UNCATEGORIZED)


def category_of(t: Txn) -> str:
    """The transaction's category: its expense or income account, else 'Transfer'."""
    for p in t.postings:
        if p.units is not None and (under(p.account, "Expenses") or under(p.account, "Income")):
            return p.account
    return "Transfer"


def money_accounts(ledger: Ledger) -> list[str]:
    """Bank, card and cash accounts that money actually moves through (for the account filter)."""
    seen: set[str] = set()
    for t in ledger.transactions:
        if not any(under(p.account, "Expenses") or under(p.account, "Income") for p in t.postings):
            continue
        seen.update(p.account for p in t.postings if under(p.account, "Assets") or under(p.account, "Liabilities"))
    return sorted(seen)


def account_of(t: Txn) -> str:
    """The bank or card side of a transaction ('' if none)."""
    return next((p.account for p in t.postings if under(p.account, "Assets") or under(p.account, "Liabilities")), "")


def split_parts(t: Txn) -> list[tuple[str, Decimal]]:
    """Category postings of a transaction (more than one when it's split)."""
    return [(p.account, p.units.number) for p in t.postings
            if p.units is not None and (under(p.account, "Expenses") or under(p.account, "Income"))]


def needs_review(t: Txn) -> bool:
    return t.flag == "!" or category_of(t) in UNCATEGORIZED


@dataclass
class ReviewItem:
    id: str
    date: date
    merchant: str
    amount: str
    kind: str
    current: str
    suggestions: list[str]
    editable: bool  # imported (has a lares_id), so the page can recategorize it


def suggest(ledger: Ledger, payee: str, memory: dict[str, str], incoming: bool) -> list[str]:
    """Up to three likely categories: remembered, then what this merchant (or a similar one) was before."""
    key = merchant_key(payee)
    first = key.split(" ")[0] if key else ""
    exact: Counter = Counter()
    similar: Counter = Counter()
    for t in ledger.transactions:
        cat = category_of(t)
        if cat in UNCATEGORIZED or cat == "Transfer" or cat.startswith("Income:") != incoming:
            continue
        k = merchant_key(t.payee)
        if k == key:
            exact[cat] += 1
        elif first and len(first) >= 4 and k.split(" ")[0] == first:
            similar[cat] += 1
    out: list[str] = []
    remembered = memory.get(key)
    if remembered and remembered.startswith("Income:") == incoming:
        out.append(remembered)
    for c, _ in exact.most_common() + similar.most_common():
        if c not in out:
            out.append(c)
    return out[:3]


def review_queue(ledger: Ledger, memory: dict[str, str], limit: int = 50) -> list[ReviewItem]:
    items = []
    for t in reversed(ledger.transactions):
        if not needs_review(t):
            continue
        amount, kind = _txn_amount(t)
        items.append(ReviewItem(t.id, t.date, clean_untrusted(t.payee, 80), f"{amount:.2f}", kind, category_of(t),
                                suggest(ledger, t.payee, memory, kind == "income"),
                                bool((t.entry.meta or {}).get("lares_id"))))
        if len(items) >= limit:
            break
    return items


def same_merchant_ids(ledger: Ledger, txn_id: str) -> list[str]:
    """Other transactions waiting for review from the same merchant (to categorize them together)."""
    t = ledger.by_id.get(txn_id)
    if t is None:
        return []
    key = merchant_key(t.payee)
    return [x.id for x in ledger.transactions if needs_review(x) and merchant_key(x.payee) == key]


_BLOCK_START = re.compile(r"^\d{4}-\d{2}-\d{2} [*!] ")
TAG_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,29}")
_TAIL_TAGS = re.compile(r"(\s+[#^][A-Za-z0-9_./-]+)+\s*$")
CENT = Decimal("0.01")


def _edit_blocks(text: str, ids: set[str], fn) -> tuple[str, set[str]]:
    """Apply fn(block lines) -> new lines (or None to leave it) to each imported transaction in `ids`."""
    lines = text.split("\n")
    done: set[str] = set()
    i = 0
    while i < len(lines):
        if not _BLOCK_START.match(lines[i]):
            i += 1
            continue
        j = i + 1
        while j < len(lines) and lines[j].startswith((" ", "\t")):
            j += 1
        m = next((re.search(r'lares_id: "([^"]+)"', b) for b in lines[i:j] if "lares_id:" in b), None)
        if m and m.group(1) in ids:
            new = fn(list(lines[i:j]))
            if new is not None:
                lines[i:j] = new
                done.add(m.group(1))
                j = i + len(new)
        i = j
    return "\n".join(lines), done


def _reviewed(header: str) -> str:
    return re.sub(r"^(\d{4}-\d{2}-\d{2}) ! ", r"\1 * ", header)


def _category_lines(block: list[str]) -> list[int]:
    return [k for k in range(1, len(block)) if re.match(r"\s+(Expenses|Income):", block[k])]


def _set_category(account: str):
    def fn(block: list[str]) -> list[str] | None:
        idx = _category_lines(block)
        if not idx:
            return None
        if len(idx) > 1:  # one category replaces a split: put the parts back together
            parsed = [re.match(r"(\s+)\S+\s+(-?[\d.]+)\s+([A-Z][A-Z0-9._-]*)\s*$", block[k]) for k in idx]
            if not all(parsed):
                return None
            total = sum((Decimal(m.group(2)) for m in parsed), Decimal(0))
            merged = f"{parsed[0].group(1)}{account}  {total:.2f} {parsed[0].group(3)}"
            block = [b for k, b in enumerate(block) if k not in idx] + [merged]
            block[0] = _reviewed(block[0])
            return block
        k = idx[0]
        stripped = block[k].lstrip()
        acct = stripped.split()[0]
        block[k] = block[k][: len(block[k]) - len(stripped)] + account + stripped[len(acct):]
        block[0] = _reviewed(block[0])
        return block
    return fn


def _lares_ids(ledger: Ledger, ids: list[str]) -> set[str]:
    out = {str((ledger.by_id[i].entry.meta or {}).get("lares_id")) for i in ids
           if i in ledger.by_id and (ledger.by_id[i].entry.meta or {}).get("lares_id")}
    if not out:
        raise CategorizeError("only imported transactions can be changed here; edit others in Fava")
    return out


def _apply(ledger_path: Path, imports_dir: Path, lares_ids: set[str], fn) -> int:
    originals: dict[Path, str] = {}
    changed: set[str] = set()
    for f in sorted(Path(imports_dir).glob("*.beancount")):
        text = f.read_text(encoding="utf-8")
        if not any(i in text for i in lares_ids):
            continue
        new, done = _edit_blocks(text, lares_ids, fn)
        if done:
            originals[f] = text
            f.write_text(new, encoding="utf-8")
            changed |= done
    if Ledger.load(ledger_path).errors:
        for f, text in originals.items():
            f.write_text(text, encoding="utf-8")
        raise CategorizeError("that change would break the ledger, so nothing was changed")
    return len(changed)


def _check_category(ledger: Ledger, account: str) -> None:
    if not CATEGORY_RE.fullmatch(account) or account in UNCATEGORIZED:
        raise CategorizeError("pick a category like Expenses:Food:Dining")
    if account not in ledger.open_accounts:
        raise CategorizeError(f"{account} isn't an open category; add it first")


def recategorize(ledger_path: Path, imports_dir: Path, ids: list[str], account: str) -> int:
    """Set the category of imported transactions. Returns how many changed. Rolls back if the ledger breaks."""
    if not CATEGORY_RE.fullmatch(account) or account in UNCATEGORIZED:
        raise CategorizeError("pick a category like Expenses:Food:Dining")
    ledger = Ledger.load(ledger_path)
    _check_category(ledger, account)
    return _apply(ledger_path, imports_dir, _lares_ids(ledger, ids), _set_category(account))


def split(ledger_path: Path, imports_dir: Path, txn_id: str, parts: list[tuple[str, str]]) -> int:
    """Split one imported charge across categories. Amounts must add up to the charge (sign taken from it)."""
    ledger = Ledger.load(ledger_path)
    t = ledger.by_id.get(txn_id)
    if t is None:
        raise CategorizeError("unknown transaction")
    lid = _lares_ids(ledger, [txn_id])
    cats = [p for p in t.postings if p.units is not None and p.account.split(":")[0] in ("Expenses", "Income")]
    total = sum((p.units.number for p in cats), Decimal(0))
    currency = cats[0].units.currency if cats else "USD"
    clean: list[tuple[str, Decimal]] = []
    for account, amount in parts:
        account, amount = account.strip(), amount.strip()
        if not account and not amount:
            continue
        _check_category(ledger, account)
        try:
            value = parse_money(amount)
        except ValueError:
            raise CategorizeError(f"check the amount for {account}") from None
        if value <= 0:
            raise CategorizeError("each part needs an amount above zero")
        clean.append((account, value if total > 0 else -value))
    if not 1 <= len(clean) <= 8:
        raise CategorizeError("split into 1 to 8 parts")
    if sum((v for _, v in clean), Decimal(0)) != total:
        raise CategorizeError(f"the parts add up to {abs(sum((v for _, v in clean), Decimal(0))):.2f}, "
                              f"not {abs(total):.2f}")

    def fn(block: list[str]) -> list[str] | None:
        idx = _category_lines(block)
        if not idx:
            return None
        indent = block[idx[0]][: len(block[idx[0]]) - len(block[idx[0]].lstrip())]
        new_lines = [f"{indent}{a}  {v:.2f} {currency}" for a, v in clean]
        keep = [b for k, b in enumerate(block) if k not in idx]
        keep[0] = _reviewed(keep[0])
        return keep + new_lines
    return _apply(ledger_path, imports_dir, lid, fn)


def set_tags(ledger_path: Path, imports_dir: Path, txn_id: str, tags: list[str]) -> int:
    """Replace the tags on an imported transaction (lowercase words with dashes, up to 8)."""
    clean = []
    for tag in tags:
        tag = tag.strip().lstrip("#").lower()
        if not tag:
            continue
        if not TAG_RE.fullmatch(tag):
            raise CategorizeError("tags are lowercase letters, numbers and dashes, like trip-lisbon")
        if tag not in clean:
            clean.append(tag)
    if len(clean) > 8:
        raise CategorizeError("up to 8 tags")
    ledger = Ledger.load(ledger_path)

    def fn(block: list[str]) -> list[str]:
        head = _TAIL_TAGS.sub("", block[0].rstrip())
        block[0] = head + "".join(f" #{t}" for t in clean)
        return block
    return _apply(ledger_path, imports_dir, _lares_ids(ledger, [txn_id]), fn)


def all_tags(ledger: Ledger) -> list[str]:
    return sorted({tag for t in ledger.transactions for tag in (t.entry.tags or ())})


# ---- your own rules: "description contains X" -> category ----

RULES_FILE = "category_rules.json"


def load_rules(finance_dir: Path) -> list[dict]:
    path = Path(finance_dir) / RULES_FILE
    try:
        raw = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    except (ValueError, OSError):
        return []
    return [{"contains": str(r["contains"])[:60], "account": str(r["account"])} for r in raw
            if isinstance(r, dict) and r.get("contains") and CATEGORY_RE.fullmatch(str(r.get("account", "")))][:500]


def _save_rules(finance_dir: Path, rules: list[dict]) -> None:
    path = Path(finance_dir) / RULES_FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(rules, indent=1), encoding="utf-8")
    tmp.replace(path)


def add_rule(ledger_path: Path, contains: str, account: str) -> None:
    text = re.sub(r"\s+", " ", clean_untrusted(contains, 60)).strip().upper()
    if len(text) < 3:
        raise CategorizeError("a rule needs at least 3 characters to match")
    _check_category(Ledger.load(ledger_path), account)
    finance_dir = Path(ledger_path).parent
    rules = [r for r in load_rules(finance_dir) if r["contains"] != text]
    _save_rules(finance_dir, rules + [{"contains": text, "account": account}])


def delete_rule(finance_dir: Path, contains: str) -> None:
    _save_rules(finance_dir, [r for r in load_rules(finance_dir) if r["contains"] != contains])


def forget_merchant(finance_dir: Path, key: str) -> None:
    memory = load_memory(finance_dir)
    memory.pop(key, None)
    path = Path(finance_dir) / MEMORY_FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(memory, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def rule_for(description: str, rules: list[dict], incoming: bool) -> str | None:
    text = description.upper()
    for r in rules:
        if r["contains"] in text and r["account"].startswith("Income:") == incoming:
            return r["account"]
    return None


def apply_rules_to_review(ledger_path: Path, imports_dir: Path, finance_dir: Path) -> int:
    """Categorize waiting transactions that one of your rules now matches."""
    ledger = Ledger.load(ledger_path)
    rules = load_rules(finance_dir)
    groups: dict[str, list[str]] = defaultdict(list)
    for item in review_queue(ledger, {}, limit=1000):
        acct = rule_for(ledger.by_id[item.id].payee, rules, item.kind == "income") if item.editable else None
        if acct:
            groups[acct].append(item.id)
    return sum(recategorize(ledger_path, imports_dir, ids, acct) for acct, ids in groups.items())


def add_category(ledger_path: Path, imports_dir: Path, account: str, today: date) -> None:
    """Open a new category (written to imports/categories.beancount, checked, rolled back on error)."""
    if not CATEGORY_RE.fullmatch(account) or account in UNCATEGORIZED:
        raise CategorizeError("use a name like Expenses:Food:Bakery (capitalised words, up to 3 levels)")
    ledger = Ledger.load(ledger_path)
    if account in ledger.open_accounts:
        return
    f = Path(imports_dir) / "categories.beancount"
    old = f.read_text(encoding="utf-8") if f.exists() else "; Categories added on the Finance page\n"
    f.write_text(old.rstrip("\n") + f"\n\n{today.isoformat()} open {account} {CURRENCY}\n", encoding="utf-8")
    if Ledger.load(ledger_path).errors:
        f.write_text(old, encoding="utf-8")
        raise CategorizeError("couldn't add that category without breaking the ledger")


def spending_by_merchant(ledger: Ledger, start: date, end: date, limit: int = 8) -> list[tuple[str, Decimal]]:
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for t in ledger.transactions:
        if start <= t.date < end:
            amount, kind = _txn_amount(t)
            if kind == "expense":
                totals[merchant_key(t.payee) or "Unknown"] += amount
    return sorted(totals.items(), key=lambda kv: -kv[1])[:limit]
