"""Append-only, hash-chained JSONL audit log.

Every tool call and every outbound request is recorded. Each record carries the hash
of the previous record, so deleting or editing a line breaks the chain and
`lares audit verify` reports where. Multiple processes (MCP servers, approval page)
append safely through an exclusive file lock.

For the production setup the log file should be owned by a separate macOS user that
the agents cannot write as (see docs/SETUP.md); the chain then makes tampering visible.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

GENESIS = "0" * 64
_TAIL_BYTES = 1 << 16


def _canonical(record: dict[str, Any]) -> str:
    return json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _hash(record_without_hash: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical(record_without_hash).encode("utf-8")).hexdigest()


@dataclass
class VerifyResult:
    ok: bool
    records: int
    error: str | None = None


class AuditLog:
    def __init__(self, path: Path):
        self.path = Path(path)

    def append(self, actor: str, event: str, **details: Any) -> dict[str, Any]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a+", encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                prev = self._last_hash(fh)
                record: dict[str, Any] = {
                    "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
                    "actor": actor,
                    "event": event,
                    "details": json.loads(_canonical(details)),
                    "prev": prev,
                }
                record["hash"] = _hash(record)
                fh.seek(0, os.SEEK_END)
                fh.write(_canonical(record) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)
        return record

    @staticmethod
    def _last_hash(fh) -> str:
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        if size == 0:
            return GENESIS
        fh.seek(max(0, size - _TAIL_BYTES))
        lines = [ln for ln in fh.read().splitlines() if ln.strip()]
        if not lines:
            return GENESIS
        return json.loads(lines[-1])["hash"]

    def verify(self) -> VerifyResult:
        if not self.path.exists():
            return VerifyResult(True, 0)
        prev = GENESIS
        count = 0
        with open(self.path, encoding="utf-8") as fh:
            for lineno, line in enumerate(fh, start=1):
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    return VerifyResult(False, count, f"line {lineno}: not valid JSON")
                claimed = record.pop("hash", None)
                if record.get("prev") != prev:
                    return VerifyResult(False, count, f"line {lineno}: chain broken (prev hash mismatch)")
                if _hash(record) != claimed:
                    return VerifyResult(False, count, f"line {lineno}: record was modified")
                prev = claimed
                count += 1
        return VerifyResult(True, count)
