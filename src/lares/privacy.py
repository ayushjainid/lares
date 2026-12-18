"""Journal text stays on the Mac: the checks that enforce it in code.

Rule: raw journal text, and anything the model read from it (mood readings, memories saved while
the journal was open), may reach only local models. Nothing here relies on the model obeying.

1. Lockout. Any model-facing tool that exposes the journal (read, add, overview, mood trend), or a
   memory recall that returned a local-only memory, is in the audit log. The cloud gateway refuses
   every request for `journal_lockout_hours` after the latest one, whatever the text says, because
   a summary written by the local model can't be recognised by matching text.
2. Copied text. The gateway also refuses a request that repeats 6 words in a row from any journal
   entry or local-only memory, at any time.
3. Local models only. Ollama can serve "cloud" models (names ending in -cloud) on 127.0.0.1 while
   running them on ollama.com. Every Lares caller of Ollama refuses those names, and refuses a
   model that Ollama itself reports as remote.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx

from .config import Settings

JOURNAL_TOOLS = frozenset({"read_journal", "add_journal_entry", "get_journal_overview", "get_mood_trend",
                           "get_weekly_patterns"})
LOCAL_ONLY_TAGS = frozenset({"journal", "mood", "chat"})  # chat: memories learned from Lares chat
SHINGLE = 6
WORD = re.compile(r"[a-z0-9]+")
CLOUD_NAME = re.compile(r"(^|[:\-_/])cloud($|[:\-_/])")


class LocalOnlyError(ValueError):
    pass


# ------------------------------------------------------------------ local models only
def is_cloud_model_name(name: str) -> bool:
    return bool(CLOUD_NAME.search((name or "").lower()))


def check_local_model(name: str, base_url: str, transport: httpx.BaseTransport | None = None) -> None:
    """Raise unless `name` is a model that runs on this Mac."""
    if is_cloud_model_name(name):
        raise LocalOnlyError(f"{name!r} is an Ollama cloud model (it runs on ollama.com); use a local model")
    try:
        with httpx.Client(transport=transport, timeout=10, follow_redirects=False) as c:
            r = c.post(f"{base_url.rstrip('/')}/api/show", json={"model": name})
    except httpx.HTTPError:
        return  # Ollama not reachable: the real call fails with its own message
    if r.status_code != 200:
        return
    try:
        info = r.json()
    except ValueError:
        return
    if isinstance(info, dict) and (info.get("remote_host") or info.get("remote_model")):
        raise LocalOnlyError(f"Ollama reports {name!r} as a remote model; use a model downloaded to this Mac")


# ------------------------------------------------------------------ lockout
def _tail_records(audit_path: Path, max_bytes: int = 4_000_000):
    if not audit_path.exists():
        return
    size = audit_path.stat().st_size
    with open(audit_path, "rb") as fh:
        fh.seek(max(0, size - max_bytes))
        lines = fh.read().splitlines()
    for raw in reversed(lines):
        try:
            yield json.loads(raw)
        except ValueError:
            continue


def _exposes_journal(rec: dict) -> bool:
    if rec.get("event") != "tool_call":
        return False
    d = rec.get("details") or {}
    tool = d.get("tool")
    if tool in JOURNAL_TOOLS:
        return True
    # recall / search_by_meaning record how many private (journal-derived) items they returned.
    return int((d.get("args") or {}).get("local_only_returned", 0) or 0) > 0


def last_journal_exposure(settings: Settings) -> datetime | None:
    """When a model last received journal text or something derived from it."""
    for rec in _tail_records(settings.audit_log_path):
        if _exposes_journal(rec):
            try:
                return datetime.fromisoformat(rec["ts"])
            except (KeyError, ValueError):
                continue
    return None


def lockout_until(settings: Settings, now: datetime) -> datetime | None:
    last = last_journal_exposure(settings)
    if last is None:
        return None
    until = last + timedelta(hours=settings.gateway.journal_lockout_hours)
    return until if until > now else None


# ------------------------------------------------------------------ copied text
def _words(text: str) -> list[str]:
    return WORD.findall(text.lower())


def _shingles(words: list[str]) -> set[tuple[str, ...]]:
    return {tuple(words[i:i + SHINGLE]) for i in range(len(words) - SHINGLE + 1)}


def local_only_texts(settings: Settings) -> list[str]:
    from . import memory as M
    from .lifestyle import journal as J

    texts = []
    if settings.journal_dir.exists():
        texts += [e.text for e in J.entries(settings.journal_dir, date(1970, 1, 1))]
    texts += [m.text for m in M.all_memories(settings) if m.local_only]
    from .chat.store import ChatStore  # Lares chat history and attached files are private too

    store = ChatStore(settings.data_dir)
    if store.path.exists():
        texts += store.all_texts()
    if settings.obsidian.enabled:  # private Obsidian notes are treated like the journal
        from .notes import obsidian as O

        try:
            texts += [n.text for n in O.all_notes(settings) if n.local_only]
        except O.ObsidianError:
            pass
    return texts


def copied_from_local_only(settings: Settings, text: str, extra: list[str] | None = None) -> int:
    """How many 6-word runs of `text` appear in the journal or in local-only memories.
    A local-only source shorter than 6 words counts if it appears whole."""
    words = _words(text)
    joined = " " + " ".join(words) + " "
    probe = _shingles(words)
    hits = 0
    for src in local_only_texts(settings) + list(extra or []):
        sw = _words(src)
        if len(sw) < SHINGLE:
            if len(sw) >= 3 and (" " + " ".join(sw) + " ") in joined:
                hits += 1
            continue
        hits += len(probe & _shingles(sw))
    return hits
