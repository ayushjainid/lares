"""The broker: splits, and the only component allowed to talk to Splitwise.

Manual mode (the default; Splitwise's API needs Pro): approving a split records it on this Mac
only, as money the friend owes you. Later, the Splits page adds up each friend's unsettled splits
into one lump you enter in Splitwise yourself (one expense instead of many, inside the free daily
limit), and you mark it added. Nothing is sent anywhere.

API mode:
Flow (Vitalik's "human + LLM" 2-of-2):
  1. The LLM calls `propose` with a transaction id and a friend. Code (not the model)
     builds the exact Splitwise payload from the ledger: amount from the ledger,
     description from a fixed vocabulary, friend id from the local cache. Nothing is sent.
  2. You open the approval page, see the exact JSON, and approve with a one-time code.
  3. The broker sends exactly the stored payload, checks Splitwise's `errors` field,
     records the result, appends a ledger entry for the friend's share and audits it all.
"""

from __future__ import annotations

import fcntl
import hashlib
import hmac
import json
import secrets as pysecrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_DOWN, Decimal

import pyotp
from beancount.core import data
from beancount.core.amount import Amount
from beancount.parser import printer

from ..audit import AuditLog
from ..config import Settings
from ..finance.ledger import Ledger, LedgerCache
from ..money import CENT, ZERO, fmt, parse_money, q
from .secrets import APPROVAL_TOTP, SPLITWISE_API_KEY, get_secret
from .splitwise import SplitwiseClient, SplitwiseError, SplitwiseUncertain
from .store import Proposal, Store

MODES = ("equal", "friend_owes_all", "custom")


class BrokerError(RuntimeError):
    pass


@dataclass(frozen=True)
class SplitRequest:
    txn_id: str
    friend: str
    mode: str = "equal"
    friend_share: str | None = None
    description: str | None = None


def settlement_description(count: int, first: str, last: str) -> str:
    """Fixed wording, so a later Splitwise export can recognise the lump as ours."""
    a, b = (datetime.fromisoformat(x).date() for x in (first, last))
    span = f"{a:%b} {a.day}" if a == b else (f"{a:%b} {a.day}-{b.day}" if (a.year, a.month) == (b.year, b.month)
                                            else f"{a:%b} {a.day}-{b:%b} {b.day}")
    return f"Lares: {count} shared expense{'s' if count != 1 else ''}, {span}"


def _now() -> datetime:
    return datetime.now(UTC)


def payload_json(payload: dict) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


class Broker:
    def __init__(
        self,
        settings: Settings,
        store: Store | None = None,
        audit: AuditLog | None = None,
        client_factory: Callable[[], SplitwiseClient] | None = None,
        now: Callable[[], datetime] = _now,
    ):
        self.settings = settings
        self.policy = settings.policy
        self.store = store or Store(settings.broker_db_path)
        self.audit = audit or AuditLog(settings.audit_log_path)
        self.ledger = LedgerCache(settings.ledger_path)
        self._client_factory = client_factory or self._default_client
        self.now = now

    @property
    def manual(self) -> bool:
        return self.settings.splitwise_mode == "manual"

    def _default_client(self) -> SplitwiseClient:
        return SplitwiseClient(self.settings.splitwise_base_url, get_secret(self.settings, SPLITWISE_API_KEY) or "")

    # ------------------------------------------------------------------ friends
    def sync_friends(self) -> int:
        client = self._client_factory()
        try:
            me = client.get_current_user()
            friends = client.get_friends()
        finally:
            client.close()
        self.store.replace_friends(me, friends, self.now().isoformat())
        self.audit.append("broker", "splitwise_sync_friends", friends=len(friends))
        return len(friends)

    # ------------------------------------------------------------------ propose
    def _description(self, account: str, requested: str | None) -> str:
        allowed = self.policy.allowed_descriptions
        if requested:
            for label in allowed:
                if requested.strip().lower() == label.lower():
                    return label
            raise BrokerError(f"description must be one of: {', '.join(allowed)}")
        best = max((p for p in self.policy.category_labels if account == p or account.startswith(p + ":")),
                   key=len, default=None)
        return self.policy.category_labels[best] if best else "Shared expense"

    def propose(self, req: SplitRequest, requested_by: str = "mcp") -> Proposal:
        try:
            proposal = self._build(req, requested_by)
        except BrokerError as exc:
            self.audit.append("broker", "proposal_refused", requested_by=requested_by, txn_id=req.txn_id,
                              friend=req.friend, mode=req.mode, reason=str(exc))
            raise
        self.store.insert_proposal(proposal)
        self.audit.append("broker", "proposal_created", requested_by=requested_by, proposal_id=proposal.id,
                          txn_id=proposal.txn_id, payload_sha256=proposal.payload_sha256, cost=proposal.cost,
                          friend_share=proposal.friend_share)
        return proposal

    def _build(self, req: SplitRequest, requested_by: str) -> Proposal:
        if req.mode not in MODES:
            raise BrokerError(f"mode must be one of {MODES}")
        ledger: Ledger = self.ledger.get()
        if self.settings.receivable_account not in ledger.open_accounts:
            raise BrokerError(f"Open {self.settings.receivable_account} in the ledger first")
        txn = ledger.by_id.get(req.txn_id)
        if txn is None:
            raise BrokerError("unknown transaction id")
        exp = txn.expense_postings(self.policy.currency)
        if len(exp) != 1 or exp[0].units.number <= 0:
            raise BrokerError("only transactions with exactly one positive expense posting can be split")
        cost = q(exp[0].units.number)
        if cost > self.policy.max_cost:
            raise BrokerError(f"amount {fmt(cost)} exceeds the per-split cap of {fmt(self.policy.max_cost)}")

        me = self.store.me()
        if me is None:
            raise BrokerError("no people to split with yet (run `lares splits add-friend NAME`)"
                              if self.manual else "friends not synced yet (run `lares broker sync-friends`)")
        friend = self.store.resolve_friend(req.friend)
        if friend is None:
            raise BrokerError("unknown friend; use one returned by list_split_friends")
        if self.store.find_live(txn.id, friend.id):
            raise BrokerError("this transaction already has a live split with this friend")

        if req.mode == "equal":
            friend_share = (cost / 2).quantize(CENT, rounding=ROUND_DOWN)
        elif req.mode == "friend_owes_all":
            friend_share = cost
        else:
            if req.friend_share is None:
                raise BrokerError("custom mode needs friend_share")
            friend_share = parse_money(req.friend_share)
            if not ZERO < friend_share <= cost:
                raise BrokerError("friend_share must be > 0 and <= the transaction amount")
        my_share = cost - friend_share
        description = self._description(exp[0].account, req.description)

        payload = {
            "cost": fmt(cost),
            "currency_code": self.policy.currency,
            "date": f"{txn.date.isoformat()}T12:00:00Z",
            "description": description,
            "group_id": 0,
            "users__0__user_id": me.id,
            "users__0__paid_share": fmt(cost),
            "users__0__owed_share": fmt(my_share),
            "users__1__user_id": friend.id,
            "users__1__paid_share": "0.00",
            "users__1__owed_share": fmt(friend_share),
        }
        body = payload_json(payload)
        return Proposal(
            id="p_" + pysecrets.token_hex(6),
            created_at=self.now().isoformat(),
            requested_by=requested_by,
            txn_id=txn.id,
            txn_date=txn.date.isoformat(),
            expense_account=exp[0].account,
            friend_id=friend.id,
            cost=fmt(cost),
            friend_share=fmt(friend_share),
            description=description,
            payload=body,
            payload_sha256=hashlib.sha256(body.encode()).hexdigest(),
            status="pending",
            decided_at=None,
            approver=None,
            splitwise_expense_id=None,
            error=None,
        )

    # ------------------------------------------------------------------ decide
    def _expired(self, p: Proposal) -> bool:
        created = datetime.fromisoformat(p.created_at)
        return self.now() - created > timedelta(hours=self.policy.proposal_ttl_hours)

    def verify_code(self, code: str) -> None:
        """Check a one-time approval code (shared replay protection for every approval type)."""
        self._check_totp(code)

    def _check_totp(self, code: str) -> None:
        secret = get_secret(self.settings, APPROVAL_TOTP)
        if not secret:
            raise BrokerError("approval code not set up (run `lares broker setup-totp`)")
        code = (code or "").strip()
        if not (code.isdigit() and len(code) == 6):
            raise BrokerError("invalid approval code")
        totp = pyotp.TOTP(secret)
        current = totp.timecode(self.now())
        for counter in (current - 1, current, current + 1):
            if hmac.compare_digest(totp.generate_otp(counter), code):
                if not self.store.claim_totp_counter(counter):
                    raise BrokerError("approval code already used; wait for the next one")
                return
        raise BrokerError("invalid approval code")

    def reject(self, pid: str, approver: str) -> Proposal:
        if not self.store.transition(pid, "pending", "rejected", decided_at=self.now().isoformat(), approver=approver):
            raise BrokerError("proposal is not pending")
        self.audit.append("broker", "proposal_rejected", proposal_id=pid, approver=approver)
        return self.store.get(pid)

    def record(self, pid: str, approver: str) -> Proposal:
        """Manual mode: the owner confirms a split; it's kept on this Mac only (nothing is sent)."""
        if not self.manual:
            raise BrokerError("recording locally is for manual mode; in API mode approve with a code")
        p = self.store.get(pid)
        if p is None or p.status != "pending":
            raise BrokerError("proposal is not pending")
        if self._expired(p):
            self.store.transition(pid, "pending", "expired", decided_at=self.now().isoformat())
            self.audit.append("broker", "proposal_expired", proposal_id=pid)
            raise BrokerError("proposal expired; ask for a new one")
        if not self.store.transition(pid, "pending", "recorded", decided_at=self.now().isoformat(), approver=approver):
            raise BrokerError("proposal is not pending")
        self.audit.append("broker", "split_recorded", proposal_id=pid, approver=approver)
        self._write_back(self.store.get(pid))
        return self.store.get(pid)

    def add_split(self, req: SplitRequest, approver: str) -> Proposal:
        """Manual mode, owner only (CLI or the Splits page): propose and record in one step."""
        p = self.propose(req, requested_by=f"owner:{approver}")
        return self.record(p.id, approver)

    # ------------------------------------------------------------------ settle (manual mode)
    def settle_view(self) -> list[dict]:
        """Per friend: unsettled splits and the one Splitwise expense that would cover them."""
        names = {f.id: f.display_name for f in self.store.friends()}
        by: dict[int, list[Proposal]] = {}
        for p in self.store.unsettled():
            by.setdefault(p.friend_id, []).append(p)
        snaps = {s["friend_id"]: s for s in self.store.snapshots() if s["friend_id"] is not None}
        out = []
        for fid, ps in sorted(by.items(), key=lambda kv: names.get(kv[0], "")):
            total = sum((Decimal(p.friend_share) for p in ps), ZERO)
            out.append({"friend_id": fid, "friend": names.get(fid, str(fid)), "count": len(ps), "total": fmt(total),
                        "first_date": ps[0].txn_date, "last_date": ps[-1].txn_date,
                        "oldest_days": (self.now().date() - datetime.fromisoformat(ps[0].txn_date).date()).days,
                        "description": settlement_description(len(ps), ps[0].txn_date, ps[-1].txn_date),
                        "ids": [p.id for p in ps],
                        "items": [{"date": p.txn_date, "description": p.description, "friend_owes": p.friend_share,
                                   "total": p.cost} for p in ps],
                        "splitwise_balance": snaps[fid]["my_net"] if fid in snaps else None})
        return out

    def mark_added(self, friend_id: int, proposal_ids: list[str], approver: str) -> str:
        """The owner entered the lump in Splitwise: tie exactly these splits to one settlement."""
        ps = [self.store.get(i) for i in proposal_ids]
        if not ps or any(p is None or p.friend_id != friend_id or p.status != "recorded" or p.settlement_id
                         for p in ps):
            raise BrokerError("those splits changed since the page loaded; reload and try again")
        ps.sort(key=lambda p: p.txn_date)
        from .store import Settlement

        st = Settlement("s_" + pysecrets.token_hex(6), friend_id, self.now().isoformat(),
                        fmt(sum((Decimal(p.friend_share) for p in ps), ZERO)), len(ps), ps[0].txn_date,
                        ps[-1].txn_date, settlement_description(len(ps), ps[0].txn_date, ps[-1].txn_date),
                        "added", None)
        if not self.store.settle(st, [p.id for p in ps]):
            raise BrokerError("those splits changed since the page loaded; reload and try again")
        self.audit.append("broker", "settlement_added", settlement_id=st.id, splits=len(ps), approver=approver)
        return st.id

    def approve(self, pid: str, code: str, approver: str, verify=None) -> Proposal:
        """verify: optional callable that checks another factor (a passkey) instead of the code."""
        if self.manual:
            return self.record(pid, approver)
        p = self.store.get(pid)
        if p is None or p.status != "pending":
            raise BrokerError("proposal is not pending")
        if self._expired(p):
            self.store.transition(pid, "pending", "expired", decided_at=self.now().isoformat())
            self.audit.append("broker", "proposal_expired", proposal_id=pid)
            raise BrokerError("proposal expired; ask for a new one")
        try:
            verify() if verify else self._check_totp(code)
        except BrokerError as exc:
            self.audit.append("broker", "approval_denied", proposal_id=pid, approver=approver, reason=str(exc))
            raise
        since = (self.now() - timedelta(hours=24)).isoformat()
        if self.store.count_pushed_since(since) >= self.policy.max_pushes_per_day:
            self.audit.append("broker", "approval_denied", proposal_id=pid, approver=approver, reason="daily cap")
            raise BrokerError(f"daily cap of {self.policy.max_pushes_per_day} splits reached")
        if not self.store.transition(pid, "pending", "pushing", decided_at=self.now().isoformat(), approver=approver):
            raise BrokerError("proposal is not pending")

        payload = json.loads(p.payload)  # exactly what was shown and hashed
        self.audit.append("broker", "splitwise_request", proposal_id=pid, host="splitwise",
                          endpoint="create_expense", payload=payload, payload_sha256=p.payload_sha256)
        client = self._client_factory()
        try:
            expense_id = client.create_expense(payload)
        except SplitwiseError as exc:
            self.store.transition(pid, "pushing", "failed", error=str(exc))
            self.audit.append("broker", "splitwise_failed", proposal_id=pid, error=str(exc))
            raise BrokerError(f"Splitwise refused it, nothing was created: {exc}") from exc
        except SplitwiseUncertain as exc:
            self.store.transition(pid, "pushing", "uncertain", error=str(exc))
            self.audit.append("broker", "splitwise_uncertain", proposal_id=pid, error=str(exc))
            raise BrokerError(f"Result unknown - check Splitwise before trying again: {exc}") from exc
        finally:
            client.close()
        self.store.transition(pid, "pushing", "pushed", splitwise_expense_id=expense_id)
        self.audit.append("broker", "splitwise_pushed", proposal_id=pid, splitwise_expense_id=expense_id)
        self._write_back(self.store.get(pid))
        return self.store.get(pid)

    def _write_back(self, p: Proposal) -> None:
        """Move the friend's share from your expense into a receivable, dated like the original."""
        share = Decimal(p.friend_share)
        extra = {"splitwise_expense_id": str(p.splitwise_expense_id)} if p.splitwise_expense_id else {}
        meta = data.new_metadata("<lares-broker>", 0, {"lares_proposal": p.id, **extra, "source_txn": p.txn_id})
        entry = data.Transaction(
            meta, datetime.fromisoformat(p.txn_date).date(), "*", "Splitwise",
            f"Friend share of {p.description}", frozenset(), frozenset(),
            [data.Posting(self.settings.receivable_account, Amount(share, self.policy.currency), None, None, None, None),
             data.Posting(p.expense_account, Amount(-share, self.policy.currency), None, None, None, None)])
        path = self.settings.splitwise_ledger_path
        with open(path, "a", encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                fh.write("\n" + printer.format_entry(entry))
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)
        self.audit.append("broker", "ledger_writeback", proposal_id=p.id, file=path.name)
