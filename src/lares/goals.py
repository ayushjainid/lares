"""Up to three goals for the week, set in the Sunday review and ticked off on Today."""

from __future__ import annotations

import json
import secrets
from datetime import date, timedelta
from pathlib import Path

from .config import Settings
from .textsafe import clean_untrusted

MAX = 3


def monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _path(settings: Settings) -> Path:
    return settings.data_dir / "goals" / "weekly.json"


def _load(settings: Settings) -> dict:
    try:
        return json.loads(_path(settings).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(settings: Settings, data: dict) -> None:
    p = _path(settings)
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(dict(sorted(data.items())[-60:]), indent=1), encoding="utf-8")
    tmp.replace(p)


def week(settings: Settings, d: date) -> list[dict]:
    return list(_load(settings).get(monday(d).isoformat(), []))


def set_week(settings: Settings, d: date, texts: list[str]) -> list[dict]:
    goals = [{"id": secrets.token_hex(4), "text": t, "done": False}
             for t in (clean_untrusted(x, 120).strip() for x in texts) if t][:MAX]
    data = _load(settings)
    data[monday(d).isoformat()] = goals
    _save(settings, data)
    return goals


def active(settings: Settings, d: date) -> date:
    """The week Today shows: this week, or on Sunday next week once its goals are set in the review."""
    if d.weekday() == 6 and week(settings, d + timedelta(days=1)):
        return d + timedelta(days=1)
    return d


def toggle(settings: Settings, d: date, gid: str) -> bool:
    data = _load(settings)
    key = monday(active(settings, d)).isoformat()
    for g in data.get(key, []):
        if g["id"] == gid:
            g["done"] = not g["done"]
            _save(settings, data)
            return True
    return False


def remove(settings: Settings, d: date, gid: str) -> bool:
    data = _load(settings)
    key = monday(active(settings, d)).isoformat()
    before = len(data.get(key, []))
    data[key] = [g for g in data.get(key, []) if g["id"] != gid]
    if len(data[key]) != before:
        _save(settings, data)
        return True
    return False


def history(settings: Settings, weeks: int = 8) -> list[tuple[str, list[dict]]]:
    return sorted(_load(settings).items(), reverse=True)[:weeks]
