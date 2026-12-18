"""Long-term memory: short facts the owner asked the assistant to keep, as plain Markdown files.

<data dir>/memory/<id>.md, one fact per file, in Basic Memory's note format, so the folder can
be opened as a Basic Memory project or an Obsidian vault and edited in any editor:

    ---
    title: Prefers aisle seats on long flights
    type: note
    permalink: 20261213-a1b2c3
    tags: [travel]
    created: 2026-12-13T09:00:00-08:00
    local_only: false
    ---

    # Prefers aisle seats on long flights

    ## Observations
    - [preference] Prefers aisle seats on long flights #travel

    ## Relations
    - about [[Travel]]

Notes you write yourself (any folder below memory/, Basic Memory or Obsidian style) are read too and
count as private (local_only) unless their header says `local_only: false`. The older Lares header
(created/tags only) still reads.

- remember() refuses identifiers (card/account/ID numbers, SSNs, emails, phones): those belong
  in the encrypted vault, not in text the model reads back.
- recall() is local keyword search (no embeddings, nothing leaves the Mac).
- forget() moves the file to memory/.forgotten/ so a mistaken forget can be undone by hand.
- A memory saved while the journal was open to the model, tagged journal/mood, or copying journal
  text is marked `local_only`: local models may read it, the cloud gateway never sends it.
Memory text is returned labelled untrusted: it was typed by the model from the owner's words.
"""

from __future__ import annotations

import math
import re
import secrets
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .config import Settings
from .gateway.redact import EMAIL, LONG_NUMBER, PASSPORT_ISH, PHONE, SSN
from .textsafe import strip_invisible

MAX_CHARS = 600
MAX_MEMORIES = 2000
MAX_NOTE_CHARS = 4000  # hand-written notes can be longer; only this much is searched and returned
CATEGORIES = ("fact", "preference", "person", "plan", "health", "habit", "place", "other")
ENTITY = re.compile(r"[A-Za-z0-9][A-Za-z0-9 '&.-]{0,39}")
OBSERVATION = re.compile(r"^\s*-\s*\[([^\]]{1,30})\]\s*(.+?)\s*$")
RELATION = re.compile(r"^\s*-\s*([a-z_]{1,30})\s*\[\[([^\]]{1,80})\]\]")
SKIP_DIRS = {".forgotten", ".obsidian", ".basic-memory", ".git", ".trash"}
WORD =re.compile(r"[a-z0-9]+")
STOP = set("a an and are as at be but by for from has have i i'm in is it its me my of on or our so that the "
           "this to was we were what when where which who will with you your".split())


class MemoryError_(ValueError):  # noqa: N801 - avoid shadowing the builtin MemoryError
    pass


@dataclass
class Memory:
    id: str
    created: str
    tags: list[str]
    text: str
    local_only: bool = False
    title: str = ""
    category: str | None = None
    about: list[str] = field(default_factory=list)

    def public(self) -> dict:
        d = {"memory_id": self.id, "created": self.created[:10], "tags": self.tags, "local_only": self.local_only,
             "untrusted_text": self.text}
        if self.category:
            d["category"] = self.category
        if self.about:
            d["about"] = self.about
        return d


def memory_dir(settings: Settings) -> Path:
    return settings.data_dir / "memory"


def _terms(text: str) -> list[str]:
    out = []
    for w in WORD.findall(text.lower()):
        if w in STOP or len(w) < 2:
            continue
        for suf in ("ing", "ed", "es", "s"):  # tiny stemmer: aisle/aisles, prefer/preferred
            if len(w) > len(suf) + 3 and w.endswith(suf):
                w = w[: -len(suf)]
                break
        out.append(w)
    return out


def _frontmatter(raw: str) -> tuple[dict[str, str], str]:
    """Simple `key: value` front matter (what Lares and Basic Memory write); no YAML engine needed."""
    if not raw.startswith("---\n"):
        return {}, raw
    end = raw.find("\n---", 4)
    if end < 0:
        return {}, raw
    meta = {}
    for line in raw[4:end].splitlines():
        if ":" in line and not line.startswith((" ", "-")):
            k, v = line.split(":", 1)
            meta[k.strip().lower()] = v.strip()
    return meta, raw[end + 4:].lstrip("-").lstrip("\n")


def _list(value: str | None) -> list[str]:
    items = [t.strip().strip("'\"#") for t in (value or "").strip("[]").split(",")]
    return [t for t in items if t]


def _parse(path: Path, root: Path) -> Memory | None:
    raw = strip_invisible(path.read_text(encoding="utf-8", errors="replace"), 200_000)
    meta, body = _frontmatter(raw)
    mid = path.relative_to(root).with_suffix("").as_posix()
    observations, relations, prose, category = [], [], [], None
    for line in body.splitlines():
        if m := OBSERVATION.match(line):
            category = category or m.group(1).strip().lower()
            observations.append(re.sub(r"(\s#[\w-]+)+\s*$", "", m.group(2)).strip())
        elif m := RELATION.match(line):
            relations.append(m.group(2).strip())
        elif line.strip() and not line.startswith("#"):
            prose.append(line.strip())
    text = " ".join(observations) if observations else " ".join(prose)
    text = text or meta.get("title", "")
    if not text:
        return None
    # Only remember() writes local_only; anything else (hand-written, old files without it) is private.
    local_only = meta.get("local_only", "true").lower() != "false"
    return Memory(mid, meta.get("created", ""), _list(meta.get("tags")), text[:MAX_NOTE_CHARS], local_only,
                  meta.get("title", ""), category, relations[:6])


def all_memories(settings: Settings) -> list[Memory]:
    d = memory_dir(settings)
    if not d.is_dir():
        return []
    paths = [p for p in sorted(d.rglob("*.md"))
             if not (set(p.relative_to(d).parts[:-1]) & SKIP_DIRS) and not p.name.startswith(".")]
    return [m for p in paths if (m := _parse(p, d))]


def _title(text: str) -> str:
    t = re.split(r"(?<=[.!?;])\s", text, maxsplit=1)[0].rstrip(".")
    return (t[:77].rstrip() + "...") if len(t) > 80 else t


def remember(settings: Settings, text: str, tags: list[str] | None, now: datetime, category: str | None = None,
             about: str | None = None) -> Memory:
    body = " ".join(strip_invisible(text, MAX_CHARS + 1).split())
    if not body:
        raise MemoryError_("nothing to remember")
    if len(body) > MAX_CHARS:
        raise MemoryError_(f"keep memories under {MAX_CHARS} characters; save longer notes in the journal")
    for pat in (EMAIL, SSN, PHONE, LONG_NUMBER, PASSPORT_ISH):
        if pat.search(body):
            raise MemoryError_("that looks like an identifier (number, email or phone); keep those in the "
                               "document vault, not in memory")
    clean_tags = sorted({re.sub(r"[^a-z0-9_-]", "", t.lower())[:24] for t in (tags or [])} - {""})[:6]
    category = (category or "fact").strip().lower()
    if category not in CATEGORIES:
        raise MemoryError_(f"category must be one of {', '.join(CATEGORIES)}")
    entity = " ".join((about or "").split())
    if entity and not ENTITY.fullmatch(entity):
        raise MemoryError_("about: a short name like 'Travel' or 'Robin' (letters, digits, spaces)")
    if entity and any(p.search(entity) for p in (EMAIL, SSN, PHONE, LONG_NUMBER, PASSPORT_ISH)):
        raise MemoryError_("that looks like an identifier; keep those in the document vault")
    d = memory_dir(settings)
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    if sum(1 for _ in d.glob("*.md")) >= MAX_MEMORIES:
        raise MemoryError_("memory is full; review and forget old entries first")
    for existing in all_memories(settings):
        if existing.text.lower() == body.lower():
            return existing
    from . import privacy

    aware = now if now.tzinfo else now.astimezone()
    local_only = (bool(set(clean_tags) & privacy.LOCAL_ONLY_TAGS)
                  or privacy.lockout_until(settings, aware) is not None
                  or privacy.copied_from_local_only(settings, body) > 0)
    mid = now.strftime("%Y%m%d") + "-" + secrets.token_hex(3)
    path = d / f"{mid}.md"
    title = _title(body)
    hashtags = "".join(f" #{t}" for t in clean_tags)
    relations = f"\n## Relations\n- about [[{entity}]]\n" if entity else ""
    path.write_text(
        f"---\ntitle: {title}\ntype: note\npermalink: {mid}\ntags: [{', '.join(clean_tags)}]\n"
        f"created: {now.isoformat(timespec='seconds')}\nlocal_only: {'true' if local_only else 'false'}\n---\n\n"
        f"# {title}\n\n## Observations\n- [{category}] {body}{hashtags}\n{relations}", encoding="utf-8")
    path.chmod(0o600)
    return Memory(mid, now.isoformat(timespec="seconds"), clean_tags, body, local_only, title, category,
                  [entity] if entity else [])


def recall(settings: Settings, query: str, limit: int = 8, tag: str | None = None) -> list[tuple[float, Memory]]:
    mems = [m for m in all_memories(settings) if tag is None or tag in m.tags]
    if not mems:
        return []
    q = _terms(query)
    if not q:
        return [(0.0, m) for m in sorted(mems, key=lambda m: m.created, reverse=True)[:limit]]
    docs = [Counter(_terms(" ".join([m.title, m.text, *m.tags, *m.about]))) for m in mems]
    n = len(docs)
    avg = sum(sum(d.values()) for d in docs) / n or 1
    df = Counter(t for d in docs for t in set(d))
    scored = []
    for m, d in zip(mems, docs, strict=True):
        length = sum(d.values()) or 1
        s = 0.0
        for t in q:
            if t in d:  # BM25
                idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
                s += idf * d[t] * 2.2 / (d[t] + 1.2 * (0.25 + 0.75 * length / avg))
        if s > 0:
            scored.append((round(s, 3), m))
    return sorted(scored, key=lambda x: (-x[0], x[1].created))[:limit]


def forget(settings: Settings, memory_id: str) -> bool:
    if not re.fullmatch(r"[0-9]{8}-[0-9a-f]{6}", memory_id):
        raise MemoryError_("not a memory id")
    src = memory_dir(settings) / f"{memory_id}.md"
    if not src.exists():
        return False
    dest = memory_dir(settings) / ".forgotten"
    dest.mkdir(exist_ok=True, mode=0o700)
    src.rename(dest / src.name)
    return True
