"""One rule for background jobs: every item ends as done, needs review, or failed, and nothing loops forever.

Background jobs (the drop-folder inbox: statements, documents, clothes photos) record each file's
outcome here by file name. A failed file is retried on the next runs; after MAX_ATTEMPTS it moves to
the folder's `.failed/` and stops being retried, and Today's Inbox shows it with Retry and Dismiss.
Only file names, counts and short code-made reasons are kept, never file contents.

The local model's JSON replies are checked by `check_output` before any caller sees them: missing
keys, wrong types, empty answers and refusals count as a failed item, not as data.
"""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from .config import Settings
from .textsafe import clean_untrusted

STATE = "jobs_state.json"
MAX_ATTEMPTS = 3
DONE, REVIEW, FAILED, DISMISSED = "done", "review", "failed", "dismissed"
KEEP_DONE = 200  # old done records are trimmed

# folder under the data dir for each job's drop folder
FOLDERS = {"statements": "finance/inbox", "documents": "documents/inbox", "clothes": "wardrobe/inbox"}
LABELS = {"statements": "Statement", "documents": "Document", "clothes": "Clothes photo"}


@dataclass
class Item:
    job: str
    key: str  # the file name
    status: str
    reason: str = ""
    attempts: int = 0
    updated: str = ""
    parked: bool = False  # moved to .failed/ and no longer retried

    @property
    def id(self) -> str:
        return f"{self.job}:{self.key}"


def _path(settings: Settings) -> Path:
    return settings.data_dir / STATE


def load(settings: Settings) -> dict[str, Item]:
    try:
        raw = json.loads(_path(settings).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}
    for v in raw.get("items", []):
        try:
            it = Item(**v)
        except TypeError:
            continue
        out[it.id] = it
    return out


def _save(settings: Settings, items: dict[str, Item]) -> None:
    done = sorted((i for i in items.values() if i.status == DONE), key=lambda i: i.updated, reverse=True)
    keep = [i for i in items.values() if i.status != DONE] + done[:KEEP_DONE]
    p = _path(settings)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"items": [asdict(i) for i in keep]}, indent=1), encoding="utf-8")
    tmp.replace(p)


def _key(name: str) -> str:
    return Path(clean_untrusted(name, 120)).name


def record(settings: Settings, job: str, name: str, status: str, reason: str, now: datetime) -> Item:
    """Record one item's outcome. A failure counts an attempt and parks the file after MAX_ATTEMPTS."""
    items = load(settings)
    key = _key(name)
    old = items.get(f"{job}:{key}")
    attempts = (old.attempts if old and old.status == FAILED else 0) + (status == FAILED)
    it = Item(job, key, status, clean_untrusted(reason, 160), attempts, now.isoformat(timespec="seconds"))
    if status == FAILED and attempts >= MAX_ATTEMPTS:
        it.parked = _park(settings, job, key)
    items[it.id] = it
    _save(settings, items)
    return it


def _folder(settings: Settings, job: str) -> Path | None:
    f = FOLDERS.get(job)
    return settings.data_dir / f if f else None


def _park(settings: Settings, job: str, key: str) -> bool:
    d = _folder(settings, job)
    if d is None or not (d / key).is_file():
        return False
    target = d / ".failed"
    target.mkdir(parents=True, exist_ok=True, mode=0o700)
    shutil.move(str(d / key), target / key)
    return True


def open_items(settings: Settings) -> list[Item]:
    """Failed (and not dismissed) items, newest first."""
    return sorted((i for i in load(settings).values() if i.status == FAILED), key=lambda i: i.updated, reverse=True)


def counts(settings: Settings) -> dict[str, int]:
    out = {DONE: 0, REVIEW: 0, FAILED: 0}
    for i in load(settings).values():
        if i.status in out:
            out[i.status] += 1
    return out


def retry(settings: Settings, item_id: str) -> bool:
    """Put a parked file back in its drop folder and reset its attempts. True if there is something to run."""
    items = load(settings)
    it = items.get(item_id)
    if it is None or it.status != FAILED:
        return False
    d = _folder(settings, it.job)
    if d is not None and (d / ".failed" / it.key).is_file():
        shutil.move(str(d / ".failed" / it.key), d / it.key)
    it.attempts, it.parked = 0, False
    _save(settings, items)
    return d is not None and (d / it.key).is_file()


def dismiss(settings: Settings, item_id: str) -> bool:
    items = load(settings)
    it = items.get(item_id)
    if it is None:
        return False
    it.status = DISMISSED
    _save(settings, items)
    return True


# ---- checking the local model's JSON ------------------------------------------------------------

REFUSAL = re.compile(r"^\s*(?:i'?m sorry|i am sorry|i can(?:no|')t|i cannot|as an ai|i'?m unable|i am unable|"
                     r"unfortunately,? i)\b", re.I)
_TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "array": list, "object": dict}


class OutputError(ValueError):
    pass


def check_output(obj, schema: dict, where: str = "reply") -> None:
    """Raise OutputError if the model's JSON doesn't fit the schema's required keys and types, or refuses."""
    want = schema.get("type")
    if want in _TYPES:
        t = _TYPES[want]
        if want in ("integer", "number") and isinstance(obj, bool):
            raise OutputError(f"{where}: expected a {want}")
        if not isinstance(obj, t):
            raise OutputError(f"{where}: expected a {want}")
    if isinstance(obj, str) and REFUSAL.search(obj):
        raise OutputError(f"{where}: the model refused instead of answering")
    if "enum" in schema and obj not in schema["enum"]:
        raise OutputError(f"{where}: not one of the allowed values")
    if isinstance(obj, dict):
        if not obj and schema.get("required"):
            raise OutputError(f"{where}: empty answer")
        for k in schema.get("required", []):
            if k not in obj:
                raise OutputError(f"{where}: missing {k}")
        for k, sub in (schema.get("properties") or {}).items():
            if k in obj and obj[k] is not None and isinstance(sub, dict):
                check_output(obj[k], sub, f"{where}.{k}")
    if isinstance(obj, list) and isinstance(schema.get("items"), dict):
        for n, v in enumerate(obj[:500]):
            check_output(v, schema["items"], f"{where}[{n}]")
