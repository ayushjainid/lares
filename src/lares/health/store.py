"""SQLite store for workouts, daily body metrics and lab results (data_dir/health/health.db)."""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .. import db

SCHEMA = """
create table if not exists workouts(
  id text primary key, title text, start_time text not null, end_time text, updated_at text, source text not null);
create table if not exists sets(
  workout_id text not null references workouts(id) on delete cascade,
  exercise_index int not null, exercise text not null, template_id text,
  set_index int not null, set_type text, weight_kg real, reps int, distance_m real, duration_s real, rpe real,
  primary key (workout_id, exercise_index, set_index));
create table if not exists daily_metrics(
  day text not null, metric text not null, value real not null, unit text, source text not null,
  primary key (day, metric, source));
create table if not exists labs(
  id integer primary key, collected_on text not null, analyte text, test_name text not null, loinc text,
  value text not null, unit text not null, value_raw text not null, unit_raw text,
  ref_low text, ref_high text, lab_flag text, lab_name text, fasting int, source text not null, source_ref text,
  unique (collected_on, test_name, value_raw));
create index if not exists labs_analyte on labs(analyte, collected_on);
create table if not exists sync_state(key text primary key, value text not null);
"""


@dataclass(frozen=True)
class LabRow:
    collected_on: str
    analyte: str | None
    test_name: str
    loinc: str | None
    value: str
    unit: str
    value_raw: str
    unit_raw: str | None
    ref_low: str | None
    ref_high: str | None
    lab_flag: str | None
    lab_name: str | None
    fasting: bool | None
    source: str
    source_ref: str | None = None


class HealthStore:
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
        c.execute("pragma foreign_keys=on")
        c.execute("pragma journal_mode=wal")
        try:
            with c:
                yield c
        finally:
            c.close()

    # -------------------------------------------------------------- sync state
    def get_state(self, key: str) -> str | None:
        with self.conn() as c:
            r = c.execute("select value from sync_state where key=?", (key,)).fetchone()
        return r["value"] if r else None

    def set_state(self, key: str, value: str) -> None:
        with self.conn() as c:
            c.execute("insert into sync_state values(?,?) on conflict(key) do update set value=excluded.value",
                      (key, value))

    # -------------------------------------------------------------- workouts
    def upsert_workout(self, w: dict, source: str) -> None:
        with self.conn() as c:
            c.execute("delete from workouts where id=?", (w["id"],))
            c.execute("insert into workouts values(?,?,?,?,?,?)",
                      (w["id"], w.get("title"), w["start_time"], w.get("end_time"), w.get("updated_at"), source))
            for ex in w.get("exercises", []):
                for s in ex.get("sets", []):
                    c.execute("insert into sets values(?,?,?,?,?,?,?,?,?,?,?)", (
                        w["id"], ex.get("index", 0), ex.get("title") or "Unknown exercise",
                        ex.get("exercise_template_id"), s.get("index", 0), s.get("type"), s.get("weight_kg"),
                        s.get("reps"), s.get("distance_meters"), s.get("duration_seconds"), s.get("rpe")))

    def delete_workout(self, wid: str) -> None:
        with self.conn() as c:
            c.execute("delete from workouts where id=?", (wid,))

    def workouts(self, since: str | None = None) -> list[sqlite3.Row]:
        with self.conn() as c:
            return c.execute("select * from workouts where start_time >= ? order by start_time",
                             (since or "",)).fetchall()

    def sets(self, since: str | None = None) -> list[sqlite3.Row]:
        with self.conn() as c:
            return c.execute("""select s.*, w.start_time from sets s join workouts w on w.id = s.workout_id
                                where w.start_time >= ? order by w.start_time, s.exercise_index, s.set_index""",
                             (since or "",)).fetchall()

    # -------------------------------------------------------------- metrics
    def upsert_metric(self, day: str, metric: str, value: float, unit: str | None, source: str) -> None:
        with self.conn() as c:
            c.execute("""insert into daily_metrics values(?,?,?,?,?) on conflict(day, metric, source)
                         do update set value=excluded.value, unit=excluded.unit""", (day, metric, value, unit, source))

    def metrics(self, metric: str, since: str | None = None) -> list[sqlite3.Row]:
        with self.conn() as c:
            return c.execute("select day, value, unit from daily_metrics where metric=? and day >= ? order by day",
                             (metric, since or "")).fetchall()

    # -------------------------------------------------------------- labs
    def add_lab(self, r: LabRow) -> bool:
        with self.conn() as c:
            cur = c.execute(
                """insert or ignore into labs(collected_on, analyte, test_name, loinc, value, unit, value_raw, unit_raw,
                   ref_low, ref_high, lab_flag, lab_name, fasting, source, source_ref)
                   values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (r.collected_on, r.analyte, r.test_name, r.loinc, r.value, r.unit, r.value_raw, r.unit_raw,
                 r.ref_low, r.ref_high, r.lab_flag, r.lab_name,
                 None if r.fasting is None else int(r.fasting), r.source, r.source_ref))
            return cur.rowcount == 1

    def labs(self, analyte: str | None = None) -> list[sqlite3.Row]:
        with self.conn() as c:
            if analyte:
                return c.execute("select * from labs where analyte=? order by collected_on, id", (analyte,)).fetchall()
            return c.execute("select * from labs order by collected_on, id").fetchall()
