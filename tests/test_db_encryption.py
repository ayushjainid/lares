"""Encrypted databases: the stores work unchanged on SQLCipher files, migration keeps every row,
plain SQLite can't read the result, and backups stay encrypted."""

import secrets
import sqlite3

import pytest

from lares import db
from lares.health.store import HealthStore
from lares.lifestyle.store import LifestyleStore

KEY = secrets.token_hex(32)


@pytest.fixture
def keyed():
    db.set_key(KEY)
    yield KEY
    db.set_key(None)


def test_migrate_fixture_databases(settings, keyed):
    from datetime import date

    from lares.documents.vault import Vault
    from lares.health import analysis as H
    from lares.lifestyle import wellbeing as W

    dbs = db.find_databases(settings.data_dir)
    assert dbs and all(db.is_plaintext(p) for p in dbs)
    before = {p.name: _counts_plain(p) for p in dbs}
    for p in dbs:
        db.encrypt_file(p, KEY)
    for p in dbs:
        assert not db.is_plaintext(p)
        plain = sqlite3.connect(p)
        with pytest.raises(sqlite3.DatabaseError):
            plain.execute("select count(*) from sqlite_master").fetchone()
        plain.close()
        c = db.connect(p)
        assert {t: c.execute(f'select count(*) from "{t}"').fetchone()[0] for t in before[p.name]} == before[p.name]
        c.close()
    # the real stores and analyses run on the encrypted files
    assert H.lab_flags(HealthStore(settings.health_db_path))
    assert W.assess(LifestyleStore(settings.lifestyle_db_path), date(2026, 12, 13))["status"] == "amber"
    assert Vault(settings).expiring(date(2026, 12, 13), 365)


def _counts_plain(p):
    c = sqlite3.connect(p)
    try:
        tables = [r[0] for r in c.execute("select name from sqlite_master where type='table'")]
        return {t: c.execute(f'select count(*) from "{t}"').fetchone()[0] for t in tables}
    finally:
        c.close()


def test_new_database_is_encrypted_when_key_set(tmp_path, keyed):
    s = LifestyleStore(tmp_path / "l.db")
    s.log_interaction("2026-12-13", "sam", "call", 1)
    assert not db.is_plaintext(tmp_path / "l.db")
    assert len(s.interactions("2026-12-01")) == 1


def test_encrypted_file_without_key_fails_clearly(tmp_path, keyed):
    LifestyleStore(tmp_path / "l.db")
    db.set_key(None)
    with pytest.raises(db.DbKeyError, match="encrypted"):
        db.connect(tmp_path / "l.db")


def test_plaintext_still_opens_after_key_exists(tmp_path):
    LifestyleStore(tmp_path / "l.db").log_interaction("2026-12-13", "sam", "call", 1)
    db.set_key(KEY)
    try:
        assert len(LifestyleStore(tmp_path / "l.db").interactions()) == 1
    finally:
        db.set_key(None)


def test_bad_key_rejected():
    with pytest.raises(db.DbKeyError):
        db.set_key("x'; drop table t; --")


def test_backup_snapshot_of_encrypted_db_stays_encrypted(settings, keyed):
    from lares.ops import backup as B

    db.encrypt_file(settings.lifestyle_db_path, KEY)
    snaps = B.stage_databases(settings.data_dir)
    snap = next(p for p in snaps if "lifestyle" in p.name)
    assert not db.is_plaintext(snap)
    c = db.connect(snap)
    assert c.execute("select count(*) from checkins").fetchone()[0] > 0
    c.close()


def test_status_flags_plain_databases(settings):
    from lares.ops.status import collect

    from .conftest import TODAY

    c = {x.name: x for x in collect(settings, TODAY).checks}
    assert c["databases"].level == "warn" and "not encrypted" in c["databases"].detail
