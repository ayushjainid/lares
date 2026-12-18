"""SQLite store for the broker: cached Splitwise friends, proposals, TOTP replay state."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .. import db

SCHEMA = """
CREATE TABLE IF NOT EXISTS friends (
  id INTEGER PRIMARY KEY,
  display_name TEXT NOT NULL,
  alias TEXT UNIQUE COLLATE NOCASE,
  is_me INTEGER NOT NULL DEFAULT 0,
  synced_at TEXT
);
CREATE TABLE IF NOT EXISTS proposals (
  id TEXT PRIMARY KEY,
  created_at TEXT NOT NULL,
  requested_by TEXT NOT NULL,
  txn_id TEXT NOT NULL,
  txn_date TEXT NOT NULL,
  expense_account TEXT NOT NULL,
  friend_id INTEGER NOT NULL,
  cost TEXT NOT NULL,
  friend_share TEXT NOT NULL,
  description TEXT NOT NULL,
  payload TEXT NOT NULL,
  payload_sha256 TEXT NOT NULL,
  status TEXT NOT NULL,
  decided_at TEXT,
  approver TEXT,
  splitwise_expense_id INTEGER,
  error TEXT
);
-- Idempotency: one live proposal per (transaction, friend).
CREATE UNIQUE INDEX IF NOT EXISTS one_live_split
  ON proposals(txn_id, friend_id) WHERE status IN ('pending', 'pushing', 'pushed', 'uncertain');
-- Manual mode: splits recorded on this Mac, then added to Splitwise by hand as one lump per friend.
CREATE TABLE IF NOT EXISTS settlements (
  id TEXT PRIMARY KEY,
  friend_id INTEGER NOT NULL,
  created_at TEXT NOT NULL,
  total TEXT NOT NULL,
  count INTEGER NOT NULL,
  first_date TEXT NOT NULL,
  last_date TEXT NOT NULL,
  description TEXT NOT NULL,
  status TEXT NOT NULL,          -- added | confirmed (seen in a Splitwise export)
  confirmed_at TEXT
);
-- Balances from a Splitwise CSV export (counts and totals only; no names of other people).
CREATE TABLE IF NOT EXISTS splitwise_snapshots (
  name TEXT PRIMARY KEY,         -- the friend or group the export was for
  friend_id INTEGER,
  imported_at TEXT NOT NULL,
  as_of TEXT,
  expenses INTEGER NOT NULL,
  my_net TEXT NOT NULL,          -- positive: they owe you
  currency TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS totp_state (id INTEGER PRIMARY KEY CHECK (id = 1), last_counter INTEGER NOT NULL);
"""

LIVE = ("pending", "pushing", "pushed", "uncertain", "recorded")
MIGRATIONS = ("ALTER TABLE proposals ADD COLUMN settlement_id TEXT",)


@dataclass(frozen=True)
class Friend:
    id: int
    display_name: str
    alias: str | None
    is_me: bool


@dataclass(frozen=True)
class Proposal:
    id: str
    created_at: str
    requested_by: str
    txn_id: str
    txn_date: str
    expense_account: str
    friend_id: int
    cost: str
    friend_share: str
    description: str
    payload: str
    payload_sha256: str
    status: str
    decided_at: str | None
    approver: str | None
    splitwise_expense_id: int | None
    error: str | None
    settlement_id: str | None = None


@dataclass(frozen=True)
class Settlement:
    id: str
    friend_id: int
    created_at: str
    total: str
    count: int
    first_date: str
    last_date: str
    description: str
    status: str
    confirmed_at: str | None


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(SCHEMA)
            cols = {r["name"] for r in c.execute("PRAGMA table_info(proposals)")}
            if "settlement_id" not in cols:
                for m in MIGRATIONS:
                    c.execute(m)
            c.execute("DROP INDEX IF EXISTS one_live_split")
            c.execute("CREATE UNIQUE INDEX IF NOT EXISTS one_live_split2 ON proposals(txn_id, friend_id) "
                      "WHERE status IN ('pending', 'pushing', 'pushed', 'uncertain', 'recorded')")

    @contextmanager
    def _conn(self):
        conn = db.connect(self.path, timeout=10, isolation_level=None)
        conn.execute("PRAGMA journal_mode=WAL")
        try:
            yield conn
        finally:
            conn.close()

    # friends ---------------------------------------------------------------
    def replace_friends(self, me: dict, friends: list[dict], synced_at: str) -> None:
        with self._conn() as c:
            aliases = {r["id"]: r["alias"] for r in c.execute("SELECT id, alias FROM friends")}
            c.execute("BEGIN IMMEDIATE")
            c.execute("DELETE FROM friends")
            c.execute("INSERT INTO friends VALUES (?, ?, ?, 1, ?)", (me["id"], me["first_name"] or "Me", None, synced_at))
            for f in friends:
                name = (f["first_name"] + (" " + f["last_name"][:1] + "." if f["last_name"] else "")).strip()
                c.execute("INSERT INTO friends VALUES (?, ?, ?, 0, ?)",
                          (f["id"], name or str(f["id"]), aliases.get(f["id"]), synced_at))
            c.execute("COMMIT")

    def add_friend(self, name: str, me_name: str = "Me") -> Friend:
        """Manual mode: people you split with, kept on this Mac (no Splitwise account needed)."""
        name = " ".join(name.split())[:40]
        if not name:
            raise ValueError("a name is needed")
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            if not c.execute("SELECT 1 FROM friends WHERE is_me=1").fetchone():
                c.execute("INSERT INTO friends VALUES (0, ?, NULL, 1, NULL)", (me_name,))
            if c.execute("SELECT 1 FROM friends WHERE display_name=? COLLATE NOCASE AND is_me=0", (name,)).fetchone():
                c.execute("ROLLBACK")
                raise ValueError(f"{name} is already in your list")
            fid = (c.execute("SELECT COALESCE(MAX(id), 0) FROM friends").fetchone()[0] or 0) + 1
            c.execute("INSERT INTO friends VALUES (?, ?, NULL, 0, NULL)", (fid, name))
            c.execute("COMMIT")
        return Friend(fid, name, None, False)

    def set_alias(self, friend_id: int, alias: str) -> None:
        with self._conn() as c:
            if c.execute("UPDATE friends SET alias=? WHERE id=? AND is_me=0", (alias, friend_id)).rowcount != 1:
                raise KeyError(f"No cached friend with id {friend_id}")

    def me(self) -> Friend | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM friends WHERE is_me=1").fetchone()
        return Friend(r["id"], r["display_name"], r["alias"], True) if r else None

    def friends(self) -> list[Friend]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM friends WHERE is_me=0 ORDER BY display_name").fetchall()
        return [Friend(r["id"], r["display_name"], r["alias"], False) for r in rows]

    def resolve_friend(self, key: str | int) -> Friend | None:
        key_s = str(key).strip()
        for f in self.friends():
            if key_s == str(f.id) or (f.alias and key_s.lower() == f.alias.lower()) or key_s.lower() == f.display_name.lower():
                return f
        # "Alex" for "Alex T.": only when exactly one friend has that first name (the owner still approves)
        first = [f for f in self.friends() if key_s and f.display_name.split()[0].lower() == key_s.lower()]
        return first[0] if len(first) == 1 else None

    # proposals -------------------------------------------------------------
    def insert_proposal(self, p: Proposal) -> None:
        with self._conn() as c:
            cols = ",".join(p.__dict__)
            c.execute(f"INSERT INTO proposals ({cols}) VALUES ({','.join('?' * len(p.__dict__))})",  # noqa: S608
                      tuple(p.__dict__.values()))

    def get(self, pid: str) -> Proposal | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM proposals WHERE id=?", (pid,)).fetchone()
        return Proposal(**dict(r)) if r else None

    def list(self, status: str | None = None, limit: int = 50) -> list[Proposal]:
        with self._conn() as c:
            if status:
                rows = c.execute("SELECT * FROM proposals WHERE status=? ORDER BY created_at DESC LIMIT ?", (status, limit))
            else:
                rows = c.execute("SELECT * FROM proposals ORDER BY created_at DESC LIMIT ?", (limit,))
            return [Proposal(**dict(r)) for r in rows.fetchall()]

    def find_live(self, txn_id: str, friend_id: int) -> Proposal | None:
        with self._conn() as c:
            r = c.execute(
                f"SELECT * FROM proposals WHERE txn_id=? AND friend_id=? AND status IN ({','.join('?' * len(LIVE))})",  # noqa: S608
                (txn_id, friend_id, *LIVE)).fetchone()
        return Proposal(**dict(r)) if r else None

    def transition(self, pid: str, from_status: str, to_status: str, **fields) -> bool:
        """Atomic compare-and-set on status; returns False if someone else moved it first."""
        bad = set(fields) - set(Proposal.__dataclass_fields__)
        if bad:
            raise ValueError(f"unknown proposal fields: {sorted(bad)}")
        sets = ", ".join(["status=?"] + [f"{k}=?" for k in fields])  # column names checked above
        with self._conn() as c:
            cur = c.execute(f"UPDATE proposals SET {sets} WHERE id=? AND status=?",  # noqa: S608
                            (to_status, *fields.values(), pid, from_status))
            return cur.rowcount == 1

    def count_pushed_since(self, iso_ts: str) -> int:
        with self._conn() as c:
            return c.execute(
                "SELECT COUNT(*) FROM proposals WHERE status IN ('pushing','pushed','uncertain') AND decided_at >= ?",
                (iso_ts,)).fetchone()[0]

    # manual mode: unsettled splits and settlements ------------------------------
    def unsettled(self, friend_id: int | None = None) -> list[Proposal]:
        with self._conn() as c:
            q = "SELECT * FROM proposals WHERE status='recorded' AND settlement_id IS NULL"
            args: tuple = ()
            if friend_id is not None:
                q += " AND friend_id=?"
                args = (friend_id,)
            return [Proposal(**dict(r)) for r in c.execute(q + " ORDER BY txn_date", args).fetchall()]

    def settle(self, st: Settlement, proposal_ids: list[str]) -> bool:
        """Mark exactly these recorded splits as added to Splitwise in one lump. All or nothing."""
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            marks = ",".join("?" * len(proposal_ids))
            n = c.execute(f"UPDATE proposals SET settlement_id=? WHERE id IN ({marks}) AND status='recorded' "  # noqa: S608
                          "AND settlement_id IS NULL AND friend_id=?", (st.id, *proposal_ids, st.friend_id)).rowcount
            if n != len(proposal_ids):
                c.execute("ROLLBACK")
                return False
            c.execute(f"INSERT INTO settlements VALUES ({','.join('?' * 10)})", tuple(st.__dict__.values()))  # noqa: S608
            c.execute("COMMIT")
            return True

    def settlements(self, friend_id: int | None = None, limit: int = 50) -> list[Settlement]:
        with self._conn() as c:
            if friend_id is None:
                rows = c.execute("SELECT * FROM settlements ORDER BY created_at DESC LIMIT ?", (limit,))
            else:
                rows = c.execute("SELECT * FROM settlements WHERE friend_id=? ORDER BY created_at DESC LIMIT ?",
                                 (friend_id, limit))
            return [Settlement(**dict(r)) for r in rows.fetchall()]

    def confirm_settlement(self, sid: str, at: str) -> None:
        with self._conn() as c:
            c.execute("UPDATE settlements SET status='confirmed', confirmed_at=? WHERE id=? AND status='added'", (at, sid))

    def save_snapshot(self, name: str, friend_id: int | None, imported_at: str, as_of: str | None, expenses: int,
                      my_net: str, currency: str) -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO splitwise_snapshots VALUES (?,?,?,?,?,?,?)",
                      (name, friend_id, imported_at, as_of, expenses, my_net, currency))

    def snapshots(self) -> list[dict]:
        with self._conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM splitwise_snapshots ORDER BY name").fetchall()]

    # totp replay protection --------------------------------------------------
    def claim_totp_counter(self, counter: int) -> bool:
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            r = c.execute("SELECT last_counter FROM totp_state WHERE id=1").fetchone()
            if r and counter <= r["last_counter"]:
                c.execute("ROLLBACK")
                return False
            c.execute("INSERT INTO totp_state VALUES (1, ?) "
                      "ON CONFLICT(id) DO UPDATE SET last_counter=excluded.last_counter", (counter,))
            c.execute("COMMIT")
            return True
