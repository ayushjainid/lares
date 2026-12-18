"""SQLite store for lifestyle data (data_dir/lifestyle/lifestyle.db)."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .. import db

SCHEMA = """
create table if not exists interactions(
  id integer primary key, day text not null, person text not null, kind text not null, energy int, note text);
create index if not exists interactions_person on interactions(person, day);
create table if not exists checkins(
  week text primary key, answers text not null, cbi real, dating real, phq2 int, gad2 int,
  active_chats int, first_dates int, repeat_dates int, app_minutes int, energy_after real,
  best text, worst text, saved_at text not null);
create table if not exists practice(
  id integer primary key, day text not null, hobby text not null, minutes int not null, focus text,
  quality int, bpm int, source text not null, unique(day, hobby, focus, minutes, source));
create table if not exists geocode_cache(query text primary key, name text, country text, lat real, lon real,
  fetched_at text not null);
create table if not exists egress(day text not null, host text not null, n int not null, primary key(day, host));
"""

CHECKIN_FIELDS = ("cbi", "dating", "phq2", "gad2", "active_chats", "first_dates", "repeat_dates", "app_minutes",
                  "energy_after", "best", "worst")


class LifestyleStore:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        new = not path.exists()
        with self.conn() as c:
            c.executescript(SCHEMA)
        if new:
            os.chmod(path, 0o600)

    @contextmanager
    def conn(self):
        c = db.connect(self.path, timeout=10)
        try:
            with c:
                yield c
        finally:
            c.close()

    # interactions
    def log_interaction(self, day: str, person: str, kind: str, energy: int | None = None, note: str | None = None):
        with self.conn() as c:
            c.execute("insert into interactions(day, person, kind, energy, note) values(?,?,?,?,?)",
                      (day, person, kind, energy, note))

    def interactions(self, since: str = "") -> list[sqlite3.Row]:
        with self.conn() as c:
            return c.execute("select * from interactions where day >= ? order by day", (since,)).fetchall()

    # check-ins
    def save_checkin(self, week: str, answers: dict, scores: dict, saved_at: str) -> None:
        cols = ", ".join(CHECKIN_FIELDS)
        marks = ", ".join("?" for _ in CHECKIN_FIELDS)
        updates = ", ".join(f"{f}=excluded.{f}" for f in CHECKIN_FIELDS)
        with self.conn() as c:
            c.execute(f"""insert into checkins(week, answers, {cols}, saved_at) values(?, ?, {marks}, ?)
                          on conflict(week) do update set answers=excluded.answers, {updates},
                          saved_at=excluded.saved_at""",
                      (week, json.dumps(answers), *[scores.get(f) for f in CHECKIN_FIELDS], saved_at))

    def checkins(self, limit: int = 12) -> list[sqlite3.Row]:
        with self.conn() as c:
            rows = c.execute("select * from checkins order by week desc limit ?", (limit,)).fetchall()
        return list(reversed(rows))

    def checkin(self, week: str) -> sqlite3.Row | None:
        with self.conn() as c:
            return c.execute("select * from checkins where week=?", (week,)).fetchone()

    # practice
    def add_practice(self, day: str, hobby: str, minutes: int, focus: str | None, quality: int | None,
                     bpm: int | None, source: str) -> bool:
        with self.conn() as c:
            cur = c.execute("insert or ignore into practice(day, hobby, minutes, focus, quality, bpm, source) "
                            "values(?,?,?,?,?,?,?)", (day, hobby, minutes, focus, quality, bpm, source))
            return cur.rowcount == 1

    def practice(self, hobby: str, since: str = "") -> list[sqlite3.Row]:
        with self.conn() as c:
            return c.execute("select * from practice where hobby=? and day >= ? order by day", (hobby, since)).fetchall()

    # weather egress bookkeeping
    def cached_geocode(self, query: str) -> sqlite3.Row | None:
        with self.conn() as c:
            return c.execute("select * from geocode_cache where query=?", (query,)).fetchone()

    def cache_geocode(self, query: str, name: str, country: str, lat: float, lon: float, at: str) -> None:
        with self.conn() as c:
            c.execute("insert or replace into geocode_cache values(?,?,?,?,?,?)", (query, name, country, lat, lon, at))

    def count_egress(self, day: str, host: str) -> int:
        with self.conn() as c:
            c.execute("insert into egress values(?,?,1) on conflict(day, host) do update set n = n + 1", (day, host))
            return c.execute("select n from egress where day=? and host=?", (day, host)).fetchone()["n"]
