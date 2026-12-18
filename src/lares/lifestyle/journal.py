"""Journal (Markdown files) and hobby practice (guitar) tracking.

Journal entries live at data_dir/journal/YYYY/YYYY-MM-DD.md with simple front matter:
    ---
    mood: 4          # 1-5
    energy: 3        # 1-5
    tags: [guitar, dating]
    ---
    free text...
Plain files: readable in any editor, Obsidian-compatible, easy to back up.
"""

from __future__ import annotations

import csv
import re
import statistics
import tomllib
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from .store import LifestyleStore


@dataclass
class Entry:
    day: date
    mood: int | None
    energy: int | None
    tags: list[str] = field(default_factory=list)
    text: str = ""
    path: Path | None = None


def _value(raw: str):
    raw = raw.strip()
    if raw.startswith("[") and raw.endswith("]"):
        return [x.strip().strip("'\"") for x in raw[1:-1].split(",") if x.strip()]
    if re.fullmatch(r"-?\d+", raw):
        return int(raw)
    return raw.strip("'\"")


def parse_entry(path: Path) -> Entry | None:
    m = re.match(r"(\d{4}-\d{2}-\d{2})", path.name)
    if not m:
        return None
    text = path.read_text(encoding="utf-8", errors="replace")
    meta: dict = {}
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            for line in parts[1].splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    meta[k.strip()] = _value(v.split("#", 1)[0])
            text = parts[2]
    mood, energy = meta.get("mood"), meta.get("energy")
    return Entry(date.fromisoformat(m.group(1)), mood if isinstance(mood, int) else None,
                 energy if isinstance(energy, int) else None,
                 [t.lower() for t in meta.get("tags", [])] if isinstance(meta.get("tags"), list) else [],
                 text.strip(), path)


def entries(journal_dir: Path, since: date) -> list[Entry]:
    out = []
    for p in sorted(journal_dir.glob("*/*.md")):
        e = parse_entry(p)
        if e and e.day >= since:
            out.append(e)
    return out


def append_entry(journal_dir: Path, day: date, text: str, mood: int | None, energy: int | None,
                 tags: list[str], now: datetime) -> Path:
    path = journal_dir / f"{day.year}" / f"{day.isoformat()}.md"
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tags = [re.sub(r"[^a-z0-9_-]", "", t.lower()) for t in tags if t.strip()][:8]
    if not path.exists():
        head = ["---"]
        if mood is not None:
            head.append(f"mood: {mood}")
        if energy is not None:
            head.append(f"energy: {energy}")
        head += [f"tags: [{', '.join(tags)}]", "---", ""]
        path.write_text("\n".join(head) + "\n")
        path.chmod(0o600)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(f"\n## {now.strftime('%H:%M')}\n\n{text.strip()}\n")
    return path


def journal_overview(journal_dir: Path, today: date, days: int = 30) -> dict:
    es = entries(journal_dir, today - timedelta(days=days - 1))
    by_tag: dict[str, list[int]] = defaultdict(list)
    for e in es:
        for t in e.tags:
            if e.mood is not None:
                by_tag[t].append(e.mood)
    streak, d = 0, today
    days_with = {e.day for e in es}
    if today not in days_with:
        d = today - timedelta(days=1)
    while d in days_with:
        streak += 1
        d -= timedelta(days=1)
    moods = [e.mood for e in es if e.mood is not None]
    half = today - timedelta(days=days // 2)
    first = [e.mood for e in es if e.mood is not None and e.day < half]
    second = [e.mood for e in es if e.mood is not None and e.day >= half]
    return {
        "as_of": today.isoformat(), "days": days, "entries": len(es), "current_streak_days": streak,
        "avg_mood": round(statistics.mean(moods), 2) if moods else None,
        "mood_first_half_vs_second": [round(statistics.mean(first), 2) if first else None,
                                      round(statistics.mean(second), 2) if second else None],
        "mood_by_tag": {t: {"entries": len(v), "avg_mood": round(statistics.mean(v), 2)}
                        for t, v in sorted(by_tag.items(), key=lambda x: -len(x[1]))},
    }


# ------------------------------------------------------------------ practice

def import_practice_csv(path: Path, store: LifestyleStore, hobby: str = "guitar") -> tuple[int, int]:
    """Generic practice CSV (e.g. exported from Andante or a spreadsheet). Recognised headers
    (case-insensitive): date; minutes or duration (minutes, or h:mm:ss); focus/item/piece/exercise;
    quality/rating (1-5); bpm/tempo."""
    added = dupes = 0
    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        cols = {c.lower().strip(): c for c in reader.fieldnames or []}

        def col(*names):
            return next((cols[n] for n in names if n in cols), None)

        c_date, c_min = col("date", "day", "session date"), col("minutes", "duration", "time", "length")
        c_focus, c_q, c_bpm = col("focus", "item", "piece", "exercise", "song"), col("quality", "rating"), col("bpm", "tempo")
        if not (c_date and c_min):
            raise ValueError("CSV needs at least a date column and a minutes/duration column")
        for row in reader:
            raw_min = (row.get(c_min) or "").strip()
            if ":" in raw_min:
                parts = [int(x) for x in raw_min.split(":")]
                minutes = round((parts[-3] * 3600 if len(parts) == 3 else 0) / 60 + parts[-2] + parts[-1] / 60)
            else:
                minutes = round(float(raw_min or 0))
            if minutes <= 0:
                continue
            day = date.fromisoformat(row[c_date].strip()[:10]).isoformat()
            q = int(row[c_q]) if c_q and (row.get(c_q) or "").strip() else None
            bpm = int(float(row[c_bpm])) if c_bpm and (row.get(c_bpm) or "").strip() else None
            focus = (row.get(c_focus) or "").strip()[:80] if c_focus else None
            if store.add_practice(day, hobby, minutes, focus or None, q, bpm, f"csv:{path.name}"):
                added += 1
            else:
                dupes += 1
    return added, dupes


def load_hobby_goals(path: Path) -> dict:
    if not path.exists():
        return {}
    with open(path, "rb") as fh:
        return tomllib.load(fh)


def practice_summary(store: LifestyleStore, hobby: str, today: date, weeks: int = 8, goals: dict | None = None) -> dict:
    start = today - timedelta(days=today.weekday()) - timedelta(weeks=weeks - 1)
    rows = store.practice(hobby, start.isoformat())
    per_week = {(start + timedelta(weeks=i)).isoformat(): {"minutes": 0, "deliberate_minutes": 0.0, "sessions": 0}
                for i in range(weeks)}
    focus_minutes: dict[str, int] = defaultdict(int)
    bpm: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for r in rows:
        d = date.fromisoformat(r["day"])
        wk = (d - timedelta(days=d.weekday())).isoformat()
        if wk in per_week:
            w = per_week[wk]
            w["minutes"] += r["minutes"]
            w["deliberate_minutes"] += r["minutes"] * ((r["quality"] or 3) / 5)
            w["sessions"] += 1
        if r["focus"]:
            focus_minutes[r["focus"]] += r["minutes"]
            if r["bpm"]:
                bpm[r["focus"]].append((r["day"], r["bpm"]))
    days = {r["day"] for r in rows}
    streak, d = 0, today if today.isoformat() in days else today - timedelta(days=1)
    while d.isoformat() in days:
        streak += 1
        d -= timedelta(days=1)
    full = [w["minutes"] for k, w in per_week.items() if k < (today - timedelta(days=today.weekday())).isoformat()]
    g = (goals or {}).get(hobby, {})
    target = g.get("minutes_per_week")
    out = {
        "hobby": hobby, "as_of": today.isoformat(),
        "weeks": [{"week_of": k, **{**v, "deliberate_minutes": round(v["deliberate_minutes"])}} for k, v in per_week.items()],
        "avg_minutes_per_week": round(statistics.mean(full)) if full else None,
        "current_streak_days": streak,
        "time_by_focus": dict(sorted(focus_minutes.items(), key=lambda x: -x[1])[:8]),
        "tempo_progress": {f: {"first": v[0], "latest": v[-1], "best_bpm": max(b for _, b in v)} for f, v in bpm.items()},
        "note": "deliberate minutes = minutes × self-rated focus (1-5) / 5",
    }
    if target:
        out["goal_minutes_per_week"] = target
        out["goal_status"] = "on_track" if (out["avg_minutes_per_week"] or 0) >= target else "behind"
    for f, want in (g.get("bpm_targets") or {}).items():
        best = out["tempo_progress"].get(f, {}).get("best_bpm")
        out.setdefault("tempo_goals", []).append({"focus": f, "target_bpm": want, "best_bpm": best,
                                                  "status": "achieved" if best and best >= want else "working"})
    return out
