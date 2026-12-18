"""Cloud requests: proposed (redacted) -> approved and answered | rejected | failed."""

from __future__ import annotations

import json
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .. import db

SCHEMA = """
create table if not exists requests(
  id text primary key, created_at text not null, requested_by text not null,
  purpose text not null, redacted text not null, mapping text not null, counts text not null,
  status text not null, decided_at text, approver text,
  answer_redacted text, answer text, error text, usage text
);
"""


@dataclass
class CloudRequest:
    id: str
    created_at: str
    requested_by: str
    purpose: str
    redacted: str
    mapping: str
    counts: str
    status: str
    decided_at: str | None = None
    approver: str | None = None
    answer_redacted: str | None = None
    answer: str | None = None
    error: str | None = None
    usage: str | None = None

    def counts_dict(self) -> dict:
        return json.loads(self.counts)


class GatewayStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self._conn() as c:
            c.executescript(SCHEMA)

    @contextmanager
    def _conn(self):
        c = db.connect(self.path, timeout=10)
        try:
            yield c
            c.commit()
        finally:
            c.close()

    def insert(self, r: CloudRequest) -> None:
        with self._conn() as c:
            cols = list(CloudRequest.__dataclass_fields__)
            c.execute(f"insert into requests({','.join(cols)}) values({','.join('?' * len(cols))})",  # noqa: S608
                      tuple(getattr(r, k) for k in cols))

    def get(self, rid: str) -> CloudRequest | None:
        with self._conn() as c:
            row = c.execute("select * from requests where id=?", (rid,)).fetchone()
        return CloudRequest(**dict(row)) if row else None

    def list(self, status: str | None = None, limit: int = 50) -> list[CloudRequest]:
        with self._conn() as c:
            if status:
                rows = c.execute("select * from requests where status=? order by created_at desc limit ?",
                                 (status, limit)).fetchall()
            else:
                rows = c.execute("select * from requests order by created_at desc limit ?", (limit,)).fetchall()
        return [CloudRequest(**dict(r)) for r in rows]

    def count_since(self, iso: str, statuses: tuple[str, ...]) -> int:
        with self._conn() as c:
            q = f"select count(*) from requests where decided_at>=? and status in ({','.join('?' * len(statuses))})"  # noqa: S608
            return c.execute(q, (iso, *statuses)).fetchone()[0]

    def transition(self, rid: str, frm: str, to: str, **fields) -> bool:
        allowed = set(CloudRequest.__dataclass_fields__)
        if set(fields) - allowed:
            raise ValueError("unknown fields")
        sets = ", ".join(["status=?"] + [f"{k}=?" for k in fields])
        with self._conn() as c:
            cur = c.execute(f"update requests set {sets} where id=? and status=?",  # noqa: S608
                            (to, *fields.values(), rid, frm))
            return cur.rowcount == 1
