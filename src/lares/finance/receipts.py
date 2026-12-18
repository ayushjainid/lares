"""Receipts: read one (on-device text recognition, or pasted text), find the transaction it belongs to,
and keep the image with that transaction on this Mac.

Code reads the receipt: the total, date, store name and line items. Receipt text is untrusted (a
printed line can say anything), so it's cleaned, never followed, and never written to the audit log.
Matching scores expense transactions by amount (exact, or up to 25% more for a tip), date (within a
week) and shared words in the merchant name. Attaching moves the image to finance/receipts/<id>.<ext>
and tags the transaction #receipt. Nothing leaves the Mac.
"""

from __future__ import annotations

import re
import secrets
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from ..textsafe import clean_untrusted
from .analytics import _txn_amount
from .categorize import merchant_key, set_tags
from .ledger import Ledger

KINDS = {"image/jpeg": ".jpg", "image/png": ".png", "image/heic": ".heic", "application/pdf": ".pdf"}
MAX_BYTES = 10 * 1024 * 1024
PENDING_HOURS = 24
_AMT = r"\$?\s?(\d{1,5}(?:,\d{3})*\.\d{2})"
TOTAL = re.compile(rf"^(?!.*sub\s*-?\s*total)(?:.*\b(?:total|amount due|balance due|grand total|charged)\b).*?{_AMT}",
                   re.I | re.M)
LINE = re.compile(rf"^(.{{2,40}}?)\s+{_AMT}\s*$", re.M)
DATES = ((re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b"), "ymd"), (re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{2,4})\b"), "mdy"),
         (re.compile(r"\b([A-Z][a-z]{2})[a-z]* (\d{1,2}),? (\d{4})\b"), "bdy"))
SKIP = re.compile(r"total|tax|tip|change|cash|visa|mastercard|amex|card|balance|subtotal|payment", re.I)


class ReceiptError(RuntimeError):
    pass


@dataclass
class Receipt:
    merchant: str
    total: Decimal | None
    when: date | None
    items: list[tuple[str, Decimal]] = field(default_factory=list)


def _date(text: str) -> date | None:
    for rx, kind in DATES:
        for m in rx.finditer(text):
            try:
                if kind == "ymd":
                    d = date(int(m[1]), int(m[2]), int(m[3]))
                elif kind == "mdy":
                    y = int(m[3]) + (2000 if len(m[3]) == 2 else 0)
                    d = date(y, int(m[1]), int(m[2]))
                else:
                    d = datetime.strptime(f"{m[1]} {m[2]} {m[3]}", "%b %d %Y").date()
            except ValueError:
                continue
            if 2000 <= d.year <= 2100:
                return d
    return None


def parse(text: str) -> Receipt:
    lines = [clean_untrusted(ln, 200).strip() for ln in text[:8000].splitlines()]
    lines = [ln for ln in lines if ln]
    text = "\n".join(lines)
    merchant = next((ln for ln in lines[:5] if re.search(r"[A-Za-z]{3}", ln) and not _date(ln)), "")[:60]
    totals = [Decimal(m[1].replace(",", "")) for m in TOTAL.finditer(text)]
    amounts = [Decimal(a.replace(",", "")) for a in re.findall(_AMT, text)]
    total = max(totals) if totals else (max(amounts) if amounts else None)
    items = [(m[1].strip(" .:-")[:40], Decimal(m[2].replace(",", ""))) for m in LINE.finditer(text)
             if not SKIP.search(m[1])][:40]
    return Receipt(merchant, total, _date(text), items)


@dataclass
class Match:
    id: str
    payee: str
    when: date
    amount: Decimal
    score: float
    why: str


def match(ledger: Ledger, r: Receipt, today: date, limit: int = 3) -> list[Match]:
    words = set(merchant_key(r.merchant).split())
    out = []
    for t in ledger.transactions:
        amount, kind = _txn_amount(t)
        if kind != "expense" or abs((t.date - (r.when or today)).days) > (7 if r.when else 45):
            continue
        score, why = 0.0, []
        if r.total is not None:
            diff = amount - r.total
            if abs(diff) <= Decimal("0.01"):
                score, why = score + 3, ["same amount"]
            elif Decimal(0) < diff <= r.total * Decimal("0.25"):
                score, why = score + 1.5, [f"{diff:.2f} more (tip?)"]
            else:
                continue
        if r.when:
            gap = abs((t.date - r.when).days)
            score += 2 - min(gap, 7) * 0.25
            why.append("same day" if gap == 0 else f"{gap} day{'s' if gap != 1 else ''} apart")
        shared = words & set(merchant_key(t.payee).split())
        if shared:
            score += 1.5
            why.append("name matches")
        if score >= 2:
            out.append(Match(t.id, clean_untrusted(t.payee, 80), t.date, amount, score, ", ".join(why)))
    return sorted(out, key=lambda m: (-m.score, abs((m.when - (r.when or today)).days)))[:limit]


# ---- files ----

def _dir(finance_dir: Path) -> Path:
    d = Path(finance_dir) / "receipts"
    (d / "pending").mkdir(parents=True, exist_ok=True)
    return d


def stash(finance_dir: Path, data: bytes, content_type: str) -> str:
    """Keep an upload for a day while you pick the match. Returns a random token."""
    if content_type not in KINDS:
        raise ReceiptError("send a photo (JPEG, PNG, HEIC) or a PDF")
    if not data or len(data) > MAX_BYTES:
        raise ReceiptError("the file is empty or over 10 MB")
    d = _dir(finance_dir) / "pending"
    cutoff = time.time() - PENDING_HOURS * 3600
    for old in d.iterdir():
        if old.stat().st_mtime < cutoff:
            old.unlink(missing_ok=True)
    token = secrets.token_urlsafe(12)
    (d / f"{token}{KINDS[content_type]}").write_bytes(data)
    return token


def _pending(finance_dir: Path, token: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]{16}", token):
        raise ReceiptError("that receipt upload has expired; add it again")
    found = [p for p in (_dir(finance_dir) / "pending").glob(f"{token}.*")]
    if not found:
        raise ReceiptError("that receipt upload has expired; add it again")
    return found[0]


def attach(ledger_path: Path, imports_dir: Path, finance_dir: Path, txn_id: str, token: str = "") -> None:
    ledger = Ledger.load(ledger_path)
    t = ledger.by_id.get(txn_id)
    if t is None:
        raise ReceiptError("unknown transaction")
    if token:
        src = _pending(finance_dir, token)
        for old in _dir(finance_dir).glob(f"{txn_id}.*"):
            old.unlink()
        src.replace(_dir(finance_dir) / f"{txn_id}{src.suffix}")
    if (t.entry.meta or {}).get("lares_id"):
        set_tags(ledger_path, imports_dir, txn_id, sorted(set(t.entry.tags or ()) | {"receipt"}))


def stored(finance_dir: Path, txn_id: str) -> Path | None:
    if not re.fullmatch(r"[A-Za-z0-9_]{1,40}", txn_id):
        return None
    d = Path(finance_dir) / "receipts"
    return next(iter(sorted(d.glob(f"{txn_id}.*"))), None) if d.exists() else None
