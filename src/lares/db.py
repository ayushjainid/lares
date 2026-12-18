"""One place to open Lares databases, encrypted with SQLCipher when a key exists.

The key is 32 random bytes kept in the Keychain ("db_key"), created by `lares db encrypt`,
which also converts existing plaintext databases. Until then (and in tests, which use no key)
databases are ordinary SQLite. A plaintext file keeps opening as plaintext even after a key
exists, so `lares status` can flag it instead of Lares breaking; an encrypted file without the
key fails with a clear message.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import sqlcipher3

DB_KEY = "db_key"
PLAIN_HEADER = b"SQLite format 3\x00"
IntegrityError = (sqlite3.IntegrityError, sqlcipher3.IntegrityError)
DatabaseError = (sqlite3.DatabaseError, sqlcipher3.DatabaseError)

_key: str | None = None


class DbKeyError(RuntimeError):
    pass


def set_key(hex_key: str | None) -> None:
    global _key
    if hex_key is not None and not re.fullmatch(r"[0-9a-f]{64}", hex_key):
        raise DbKeyError("database key must be 64 lowercase hex characters")
    _key = hex_key


def configure(settings) -> None:
    """Load the key for this process (called when settings load)."""
    from .broker.secrets import get_secret

    try:
        set_key(get_secret(settings, DB_KEY))
    except Exception:  # noqa: BLE001 - no Keychain (e.g. CI) means plaintext, never a crash
        set_key(None)


def is_plaintext(path: Path) -> bool:
    p = Path(path)
    if not p.exists() or p.stat().st_size == 0:
        return False
    with open(p, "rb") as fh:
        return fh.read(16) == PLAIN_HEADER


def _keyed(path: str, key: str, **kw):
    c = sqlcipher3.connect(path, **kw)
    c.execute(f"PRAGMA key = \"x'{key}'\"")  # key validated as hex above; raw key, no KDF needed
    return c


def connect(path, *, row: bool = True, **kw):
    p = str(path)
    if _key is None or is_plaintext(Path(p)):
        if _key is None and Path(p).exists() and Path(p).stat().st_size and not is_plaintext(Path(p)):
            raise DbKeyError(f"{Path(p).name} is encrypted but no database key is available")
        c = sqlite3.connect(p, **kw)
        if row:
            c.row_factory = sqlite3.Row
        return c
    c = _keyed(p, _key, **kw)
    if row:
        c.row_factory = sqlcipher3.Row
    return c


def encrypt_file(path: Path, key: str) -> None:
    """Convert one plaintext database in place (write a new file, verify it, swap)."""
    path = Path(path)
    if not is_plaintext(path):
        return
    tmp = path.with_suffix(path.suffix + ".enc-tmp")
    tmp.unlink(missing_ok=True)
    src = sqlcipher3.connect(str(path))
    try:
        src.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        src.execute(f"ATTACH DATABASE ? AS enc KEY \"x'{key}'\"", (str(tmp),))
        src.execute("SELECT sqlcipher_export('enc')")
        src.execute("DETACH DATABASE enc")
        tables = [r[0] for r in src.execute("select name from sqlite_master where type='table'")]
        counts = {t: src.execute(f'select count(*) from "{t}"').fetchone()[0] for t in tables}  # noqa: S608
    finally:
        src.close()
    chk = _keyed(str(tmp), key)
    try:
        if chk.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise DbKeyError(f"verification failed for {path.name}")
        for t, n in counts.items():
            if chk.execute(f'select count(*) from "{t}"').fetchone()[0] != n:  # noqa: S608
                raise DbKeyError(f"row count mismatch in {path.name}:{t}")
    finally:
        chk.close()
    tmp.chmod(0o600)
    for side in (path.with_name(path.name + "-wal"), path.with_name(path.name + "-shm")):
        side.unlink(missing_ok=True)
    tmp.replace(path)


def find_databases(data_dir: Path) -> list[Path]:
    return sorted(p for p in Path(data_dir).rglob("*.db") if p.is_file() and ".backup-staging" not in p.parts)
