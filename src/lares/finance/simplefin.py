"""Read-only bank sync through SimpleFIN Bridge (simplefin.org, about $15/yr).

SimpleFIN gives one "access URL" (with credentials inside) that can only READ accounts and
transactions. Lares keeps it in the Keychain ("simplefin_access_url"), sends GET requests to
bridge.simplefin.org only, and never sends anything about you beyond that URL and a date range.

Two modes:
- transactions: new posted transactions go through the same rules, duplicate check and ledger
  validation as CSV imports (pending ones are skipped until they post);
- balances only (`--balances-only`, least information): just today's balance per account, saved
  locally so `lares status` can tell you when the ledger has drifted from the bank.

Bank descriptions are untrusted text and are cleaned like CSV descriptions.
"""

from __future__ import annotations

import base64
import binascii
import json
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlparse

import httpx

from ..audit import AuditLog
from ..config import Settings
from ..textsafe import clean_untrusted
from . import analytics
from .importer import ImportErrorLares, Row, build_entries, existing_ids, load_rules, write_import
from .ledger import Ledger

ACCESS_SECRET = "simplefin_access_url"  # noqa: S105 - Keychain item name, not a secret
ALLOWED = {"bridge.simplefin.org", "beta-bridge.simplefin.org"}
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
MAX_DAYS = 90
OVERLAP_DAYS = 7


class SimpleFinError(RuntimeError):
    pass


def check_url(url: str) -> str:
    u = urlparse(url)
    if (u.scheme == "https" and u.hostname in ALLOWED) or (u.scheme == "http" and u.hostname in LOOPBACK):
        return url
    raise SimpleFinError("refusing SimpleFIN URL: only https://bridge.simplefin.org (or a localhost fake)")


def _client(transport: httpx.BaseTransport | None) -> httpx.Client:
    return httpx.Client(transport=transport, timeout=60, follow_redirects=False)


def claim(setup_token: str, transport: httpx.BaseTransport | None = None) -> str:
    """Exchange a one-time setup token for the long-lived access URL (done once, at setup)."""
    try:
        claim_url = base64.b64decode(setup_token.strip(), validate=True).decode("ascii").strip()
    except (binascii.Error, UnicodeDecodeError, ValueError):
        raise SimpleFinError("that doesn't look like a SimpleFIN setup token") from None
    check_url(claim_url)
    with _client(transport) as c:
        r = c.post(claim_url, headers={"Content-Length": "0"})
    if r.status_code == 403:
        raise SimpleFinError("setup token already used or revoked; make a new one at bridge.simplefin.org")
    if r.status_code != 200:
        raise SimpleFinError(f"SimpleFIN claim failed (HTTP {r.status_code})")
    access = r.text.strip()
    u = urlparse(check_url(access))
    if not (u.username and u.password):
        raise SimpleFinError("SimpleFIN returned an access URL without credentials")
    return access


@dataclass
class Account:
    id: str
    name: str
    currency: str
    balance: Decimal
    balance_date: date | None
    transactions: list[dict] = field(default_factory=list)


class SimpleFinClient:
    def __init__(self, access_url: str, transport: httpx.BaseTransport | None = None):
        if not access_url:
            raise SimpleFinError("SimpleFIN not connected: run `lares finance simplefin-connect`")
        u = urlparse(check_url(access_url))
        if not (u.username and u.password):
            raise SimpleFinError("SimpleFIN access URL is missing its credentials")
        port = f":{u.port}" if u.port else ""
        self.base = f"{u.scheme}://{u.hostname}{port}{u.path.rstrip('/')}"
        self.auth = (u.username, u.password)
        self.transport = transport

    def accounts(self, start: date | None = None, end: date | None = None,
                 balances_only: bool = False) -> tuple[list[Account], list[str]]:
        params: dict[str, str] = {}
        if balances_only:
            params["balances-only"] = "1"
        else:
            if start:
                params["start-date"] = str(int(datetime.combine(start, datetime.min.time(), UTC).timestamp()))
            if end:
                params["end-date"] = str(int(datetime.combine(end + timedelta(days=1), datetime.min.time(),
                                                              UTC).timestamp()))
        with _client(self.transport) as c:
            r = c.get(f"{self.base}/accounts", params=params, auth=self.auth)
        if r.status_code == 403:
            raise SimpleFinError("SimpleFIN refused the access URL (revoked?); reconnect with a new setup token")
        if r.status_code == 402:
            raise SimpleFinError("SimpleFIN subscription needs payment")
        if r.status_code != 200:
            raise SimpleFinError(f"SimpleFIN returned HTTP {r.status_code}")
        try:
            body = r.json()
        except ValueError:
            raise SimpleFinError("SimpleFIN sent something that isn't JSON") from None
        errors = [clean_untrusted(str(e), 160) for e in body.get("errors", []) or []][:10]
        out = []
        for a in body.get("accounts", []) or []:
            try:
                bal = Decimal(str(a.get("balance", "0")))
            except InvalidOperation:
                bal = Decimal(0)
            bd = a.get("balance-date")
            out.append(Account(
                id=str(a.get("id", ""))[:80], name=clean_untrusted(str(a.get("name", "")), 60),
                currency=str(a.get("currency", "USD"))[:8], balance=bal,
                balance_date=datetime.fromtimestamp(int(bd), UTC).date() if isinstance(bd, int | float) else None,
                transactions=list(a.get("transactions", []) or [])))
        return out, errors


def _rows(acct: Account) -> tuple[list[Row], int]:
    rows, pending = [], 0
    for t in acct.transactions:
        if t.get("pending"):
            pending += 1
            continue
        try:
            when = datetime.fromtimestamp(int(t.get("transacted_at") or t["posted"]), UTC).date()
            amount = Decimal(str(t["amount"]))
        except (KeyError, TypeError, ValueError, InvalidOperation):
            continue
        desc = t.get("payee") or t.get("description") or ""
        rows.append(Row(when, clean_untrusted(str(desc), 120), amount, source_id=str(t.get("id", ""))[:120] or None))
    return rows, pending


def state_path(settings: Settings) -> Path:
    return settings.finance_dir / "simplefin_state.json"


def load_state(settings: Settings) -> dict:
    p = state_path(settings)
    return json.loads(p.read_text()) if p.exists() else {}


def _save_state(settings: Settings, state: dict) -> None:
    p = state_path(settings)
    p.write_text(json.dumps(state, indent=2, sort_keys=True))
    p.chmod(0o600)


@dataclass
class SyncResult:
    accounts: int = 0
    new_transactions: int = 0
    duplicates: int = 0
    needs_review: int = 0
    pending_skipped: int = 0
    unmapped_accounts: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    files: list[Path] = field(default_factory=list)


def sync(settings: Settings, client: SimpleFinClient, today: date, balances_only: bool = False,
         days: int | None = None, dry_run: bool = False) -> SyncResult:
    rules = load_rules(settings.import_rules_path)
    if not rules.simplefin_accounts:
        raise ImportErrorLares("map your SimpleFIN accounts first: [simplefin.accounts] in import_rules.toml "
                                "(`lares finance simplefin-accounts` lists their ids)")
    state = load_state(settings)
    if balances_only:
        start = None
    else:
        last = state.get("last_sync_date")
        start = (date.fromisoformat(last) - timedelta(days=OVERLAP_DAYS)) if last and not days \
            else today - timedelta(days=days or 30)
        start = max(start, today - timedelta(days=MAX_DAYS))
    accounts, errors = client.accounts(start=start, end=None if balances_only else today, balances_only=balances_only)
    res = SyncResult(accounts=len(accounts), errors=errors)
    balances = {}
    ledger = Ledger.load(settings.ledger_path)
    seen, opens = existing_ids(ledger), set(ledger.open_accounts)
    for acct in accounts:
        prof_name = rules.simplefin_accounts.get(acct.id)
        if prof_name is None:
            res.unmapped_accounts.append(acct.name or acct.id)
            continue
        profile = rules.profiles[prof_name]
        balances[profile.account] = {"balance": str(acct.balance), "currency": acct.currency,
                                     "as_of": (acct.balance_date or today).isoformat()}
        if balances_only:
            continue
        rows, pending = _rows(acct)
        res.pending_skipped += pending
        r = build_entries(rows, profile, rules, seen, opens)
        res.duplicates += r.duplicates_skipped
        if r.new_transactions == 0:
            continue
        res.new_transactions += r.new_transactions
        res.needs_review += r.needs_review
        if not dry_run:
            write_import(r, f"simplefin-{prof_name}", f"SimpleFIN sync of {prof_name}", settings.ledger_path,
                         settings.imports_dir, today)
            res.files.append(r.output_path)
    if not dry_run:
        state["balances"] = {**state.get("balances", {}), **balances}
        state["last_balance_check"] = datetime.now(UTC).isoformat(timespec="seconds")
        if not balances_only:
            state["last_sync_date"] = today.isoformat()
        _save_state(settings, state)
    AuditLog(settings.audit_log_path).append(
        "finance", "simplefin_sync", mode="balances" if balances_only else "transactions", accounts=res.accounts,
        new=res.new_transactions, duplicates=res.duplicates, pending=res.pending_skipped,
        unmapped=len(res.unmapped_accounts), errors=len(res.errors), dry_run=dry_run)
    return res


def drift(settings: Settings, ledger: Ledger, tolerance: Decimal = Decimal("1.00")) -> list[dict]:
    """Accounts whose ledger balance differs from the bank's last reported balance."""
    out = []
    for account, b in load_state(settings).get("balances", {}).items():
        bank = Decimal(b["balance"])
        try:
            book, _ = analytics.balance(ledger, account, date.fromisoformat(b["as_of"]))
        except (KeyError, ValueError):
            continue
        if abs(book - bank) > tolerance:
            out.append({"account": account, "bank": str(bank), "ledger": str(book), "as_of": b["as_of"],
                        "difference": str(bank - book)})
    return out
