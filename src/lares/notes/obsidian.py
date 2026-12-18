"""Read-only access to the owner's Obsidian vault (docs/SETUP.md section 32).

- Lares never writes to the vault: files are only opened for reading, and nothing is sent anywhere.
- Notes in a private folder (default Journal, Daily, Daily Notes) or with a private tag (default
  journal, diary) are treated like the journal: local models only. Reading one starts the cloud pause,
  the gateway refuses text copied from them, and meaning-based search finds them only when the
  journal is asked for by name.
- Notes with a hide tag (default private, secret) or `lares: hidden` in their front matter are never
  read: not their text, not their title.
- Only Markdown files inside the vault are read. Links that point outside it, hidden folders,
  .obsidian, .trash, excluded folders and files over 1 MB are skipped.
- Note text is untrusted: cleaned with textsafe and labelled by the MCP tools.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from ..config import Settings
from ..memory import _terms
from ..textsafe import clean_untrusted, strip_invisible

ALWAYS_SKIP = {".obsidian", ".trash", ".git", "node_modules"}
MAX_NOTE_BYTES = 1_000_000
MAX_NOTES = 20_000
MAX_TEXT = 60_000  # characters kept per note
MAX_RESULTS = 25
INLINE_TAG = re.compile(r"(?<![\w/#&])#([A-Za-z][\w/-]{0,40})")
LIST_ITEM = re.compile(r"^\s+-\s*(.+?)\s*$")


class ObsidianError(RuntimeError):
    pass


@dataclass
class Note:
    path: str  # relative to the vault, e.g. "Projects/Garden.md"
    title: str
    tags: list[str]
    modified: str  # date the file last changed
    local_only: bool  # private folder or tag: local models only
    text: str = field(repr=False)

    @property
    def folder(self) -> str:
        parent = PurePosixPath(self.path).parent.as_posix()
        return "" if parent == "." else parent

    def public(self) -> dict:
        return {"path": self.path, "title": self.title, "folder": self.folder, "tags": self.tags,
                "modified": self.modified, "local_only": self.local_only}


def vault_root(settings: Settings) -> Path:
    cfg = settings.obsidian
    if not cfg.vault:
        raise ObsidianError('no Obsidian vault set: add [obsidian] vault = "..." to config.toml')
    p = Path(cfg.vault).expanduser()
    if not p.is_absolute():
        p = settings.data_dir / p
    if not p.is_dir():
        raise ObsidianError("the Obsidian vault folder doesn't exist (check [obsidian] vault)")
    return p.resolve()


def _frontmatter(raw: str) -> tuple[dict[str, str | list[str]], str]:
    """`key: value` lines plus `key:` followed by `  - item` lists; enough for tags and a title."""
    if not raw.startswith("---\n"):
        return {}, raw
    end = raw.find("\n---", 4)
    if end < 0:
        return {}, raw
    meta: dict[str, str | list[str]] = {}
    key = None
    for line in raw[4:end].splitlines():
        if (m := LIST_ITEM.match(line)) and key:
            cur = meta.get(key)
            meta[key] = ([*cur] if isinstance(cur, list) else []) + [m.group(1)]
        elif ":" in line and not line.startswith((" ", "-")):
            k, v = line.split(":", 1)
            key = k.strip().lower()
            meta[key] = v.strip()
    return meta, raw[end + 4:].lstrip("-").lstrip("\n")


def _as_list(value) -> list[str]:
    items = value if isinstance(value, list) else str(value or "").strip("[]").split(",")
    return [t for t in (str(x).strip().strip("'\"").lstrip("#") for x in items) if t]


def _skip_dirs(settings: Settings) -> set[str]:
    skip = ALWAYS_SKIP | {f.lower() for f in settings.obsidian.exclude_folders}
    if settings.readwise.enabled:  # highlights come from Readwise itself; skip the plugin's copy
        skip.add("readwise")
    return skip


def _skipped(rel: PurePosixPath | Path, skip: set[str]) -> bool:
    folders = [p.lower() for p in rel.parts[:-1]]
    posix = rel.as_posix().lower()
    return (rel.name.startswith(".") or any(p.startswith(".") or p in skip for p in folders)
            or any(posix.startswith(s + "/") for s in skip if "/" in s))


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root)
        return True
    except (OSError, ValueError):
        return False


def _load(path: Path, rel: PurePosixPath | Path, settings: Settings) -> Note | None:
    try:
        st = path.stat()
        if st.st_size > MAX_NOTE_BYTES:
            return None
        raw = strip_invisible(path.read_text(encoding="utf-8", errors="replace"), MAX_TEXT + 4000)
    except OSError:  # iCloud placeholder not downloaded, permissions, vanished
        return None
    cfg = settings.obsidian
    meta, body = _frontmatter(raw)
    tags = {t.lower() for t in _as_list(meta.get("tags")) + _as_list(meta.get("tag"))}
    tags |= {t.lower() for t in INLINE_TAG.findall(body)}
    roots = tags | {t.split("/")[0] for t in tags}
    flag = str(meta.get("lares", "")).strip().lower()
    if roots & {t.lower() for t in cfg.hide_tags} or flag in ("hidden", "hide", "private"):
        return None
    posix = PurePosixPath(rel).as_posix().lower()
    private = (any(posix.startswith(f.lower().strip("/") + "/") for f in cfg.private_folders)
               or bool(roots & {t.lower() for t in cfg.private_tags}) or flag == "local")
    title = clean_untrusted(str(meta.get("title") or PurePosixPath(rel).stem), 120) or "(untitled)"
    modified = datetime.fromtimestamp(st.st_mtime, UTC).date().isoformat()
    return Note(PurePosixPath(rel).as_posix(), title, sorted(tags)[:20], modified, private, body[:MAX_TEXT])


def all_notes(settings: Settings) -> list[Note]:
    root = vault_root(settings)
    skip = _skip_dirs(settings)
    out: list[Note] = []
    for p in sorted(root.rglob("*.md")):  # rglob doesn't descend into symlinked folders
        rel = p.relative_to(root)
        if _skipped(rel, skip) or (p.is_symlink() and not _inside(p, root)):
            continue
        if note := _load(p, rel, settings):
            out.append(note)
            if len(out) >= MAX_NOTES:
                break
    return out


def snippet(text: str, query: str, width: int = 300) -> str:
    low = text.lower()
    words = [w for w in re.findall(r"[a-z0-9]{3,}", query.lower())]
    hits = [i for w in words if (i := low.find(w)) >= 0]
    start = max(0, min(hits) - 100) if hits else 0
    window = re.sub(r"\s*\n+\s*#*\s*", " ", text[start:start + width + 100])
    return clean_untrusted(window.lstrip("# "), width)


def search(settings: Settings, query: str, limit: int = 8, include_private: bool = False,
           folder: str | None = None) -> list[tuple[float, Note, str]]:
    """Keyword search (BM25) over titles, tags and text. Private notes only when asked for."""
    limit = max(1, min(int(limit), MAX_RESULTS))
    query = strip_invisible(query or "", 300)
    want = (folder or "").strip("/").lower()
    notes = [n for n in all_notes(settings) if (include_private or not n.local_only)
             and (not want or n.path.lower().startswith(want + "/"))]
    q = _terms(query)
    if not q:
        recent = sorted(notes, key=lambda n: (n.modified, n.path), reverse=True)[:limit]
        return [(0.0, n, snippet(n.text, "")) for n in recent]
    docs = [Counter(_terms(" ".join([n.title, n.title, *n.tags, n.text]))) for n in notes]
    if not docs:
        return []
    avg = sum(sum(d.values()) for d in docs) / len(docs) or 1
    df = Counter(t for d in docs for t in set(d))
    scored = []
    for n, d in zip(notes, docs, strict=True):
        length = sum(d.values()) or 1
        s = 0.0
        for t in q:
            if t in d:
                idf = math.log(1 + (len(docs) - df[t] + 0.5) / (df[t] + 0.5))
                s += idf * d[t] * 2.2 / (d[t] + 1.2 * (0.25 + 0.75 * length / avg))
        if s > 0:
            scored.append((round(s, 3), n))
    scored.sort(key=lambda x: (-x[0], x[1].path))
    return [(s, n, snippet(n.text, query)) for s, n in scored[:limit]]


def read(settings: Settings, path: str) -> Note:
    """One note by its vault path. Anything outside the vault, skipped or hidden is 'not found'."""
    raw = strip_invisible(str(path or ""), 400).strip().lstrip("/")
    rel = PurePosixPath(raw if raw.lower().endswith(".md") else raw + ".md")
    not_found = ObsidianError("not found in the vault")
    if not raw or ".." in rel.parts or rel.is_absolute():
        raise not_found
    root = vault_root(settings)
    p = root.joinpath(*rel.parts)
    if _skipped(rel, _skip_dirs(settings)) or not p.is_file() or not _inside(p, root):
        raise not_found
    note = _load(p, rel, settings)
    if note is None:
        raise not_found
    return note


def check(settings: Settings) -> dict:
    """Counts only, for `lares obsidian check`."""
    notes = all_notes(settings)
    return {"notes": len(notes), "private": sum(1 for n in notes if n.local_only),
            "folders": len({n.folder.split("/")[0] for n in notes if n.folder})}
