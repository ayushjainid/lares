"""Meaning-based search across memory, documents, Paperless and the journal, computed on this Mac.

- A local embedding model (Ollama on 127.0.0.1, e.g. embeddinggemma or qwen3-embedding:0.6b) turns
  text into vectors. Cloud models are refused (privacy.check_local_model), so no text leaves the Mac.
- Vectors can be inverted back into close paraphrases of the text, so they are treated exactly like
  the text: kept in <data>/semantic/index.db (encrypted when database encryption is on), never sent
  anywhere, and identifiers (numbers, emails, phones, SSN- and passport-like strings) are replaced
  with [NUMBER]-style tokens before anything is embedded or stored.
- Identity documents get a metadata card only (title, kind, expiry); their text never enters the index.
  Paperless documents tagged private/identity are skipped by the Paperless client.
- Journal entries and private memories are indexed as local_only. When a search returns any, the
  tool records `local_only_returned`, which starts the cloud pause (privacy.lockout_until).
- The index is rebuilt incrementally: unchanged chunks (same text, same model) are not re-embedded.
"""

from __future__ import annotations

import hashlib
import re
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

import httpx
import numpy as np

from .config import SEMANTIC_SOURCES, Settings
from .gateway.redact import EMAIL, LONG_NUMBER, PASSPORT_ISH, PHONE, SSN
from .textsafe import clean_untrusted, strip_invisible

LOOPBACK = {"127.0.0.1", "localhost", "::1"}
CHUNK_CHARS = 900
OVERLAP = 120
BATCH = 16
MAX_CHUNKS_PER_ITEM = 40
MAX_QUERY_CHARS = 500
DEFAULT_SEARCH = ("memory", "documents", "paperless", "obsidian", "readwise")  # the journal only when named
RELATIVE_CUTOFF = 0.5  # drop hits scoring under half the best one
SCHEMA = """
create table if not exists chunks(
  source text not null, ref text not null, chunk integer not null, title text not null,
  local_only integer not null, digest text not null, model text not null, dim integer not null,
  text text not null, vec blob not null, updated text not null,
  primary key(source, ref, chunk));
create table if not exists meta(key text primary key, value text);
"""


class SemanticError(RuntimeError):
    pass


def mask_identifiers(text: str) -> str:
    for token, pat in (("[EMAIL]", EMAIL), ("[ID]", SSN), ("[PHONE]", PHONE), ("[NUMBER]", LONG_NUMBER),
                       ("[ID]", PASSPORT_ISH)):
        text = pat.sub(token, text)
    return text


def chunks(text: str, size: int = CHUNK_CHARS, overlap: int = OVERLAP) -> list[str]:
    text = re.sub(r"[ \t]+", " ", text).strip()
    if not text:
        return []
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    out, cur = [], ""
    for p in paras:
        while len(p) > size:  # a very long paragraph: hard-split with overlap
            head = p[:size]
            cut = head.rfind(". ")
            cut = cut + 1 if cut > size // 2 else size
            if cur:
                out.append(cur)
                cur = ""
            out.append(p[:cut].strip())
            p = p[max(1, cut - overlap):].strip()
        if len(cur) + len(p) + 2 > size and cur:
            out.append(cur)
            cur = cur[-overlap:].split(" ", 1)[-1] + "\n\n" + p if overlap else p
        else:
            cur = f"{cur}\n\n{p}" if cur else p
    if cur:
        out.append(cur)
    return out[:MAX_CHUNKS_PER_ITEM]


class LocalEmbedder:
    def __init__(self, model: str, base_url: str = "http://127.0.0.1:11434", transport: httpx.BaseTransport | None = None):
        if not re.fullmatch(r"[\w.:/-]{1,80}", model or ""):
            raise SemanticError("set [semantic] model to a local Ollama embedding model, e.g. 'embeddinggemma'")
        u = urlparse(base_url)
        if u.scheme != "http" or u.hostname not in LOOPBACK:
            raise SemanticError("embeddings only run on a local model (Ollama on 127.0.0.1)")
        from .privacy import LocalOnlyError, check_local_model

        try:
            check_local_model(model, base_url, transport)
        except LocalOnlyError as exc:
            raise SemanticError(str(exc)) from None
        self.model, self.base = model, base_url.rstrip("/")
        self.http = httpx.Client(transport=transport, timeout=300, follow_redirects=False)

    def embed(self, texts: list[str]) -> np.ndarray:
        out = []
        for i in range(0, len(texts), BATCH):
            batch = texts[i:i + BATCH]
            try:
                r = self.http.post(f"{self.base}/api/embed", json={"model": self.model, "input": batch, "truncate": True})
            except httpx.HTTPError:
                raise SemanticError("couldn't reach Ollama on 127.0.0.1:11434 (is it running?)") from None
            if r.status_code != 200:
                raise SemanticError(f"Ollama returned HTTP {r.status_code} for embeddings (is the model pulled?)")
            try:
                vecs = r.json()["embeddings"]
            except (KeyError, ValueError):
                raise SemanticError("unexpected embedding reply from Ollama") from None
            if len(vecs) != len(batch):
                raise SemanticError("Ollama returned the wrong number of embeddings")
            out.extend(vecs)
        arr = np.asarray(out, dtype=np.float32)
        if arr.ndim != 2 or not np.isfinite(arr).all():
            raise SemanticError("Ollama returned malformed embeddings")
        norms = np.linalg.norm(arr, axis=1, keepdims=True)
        return arr / np.where(norms == 0, 1, norms)


@dataclass
class Item:
    source: str
    ref: str
    title: str
    text: str
    local_only: bool


@dataclass
class Hit:
    score: float
    source: str
    ref: str
    title: str
    text: str
    local_only: bool

    def public(self) -> dict:
        return {"source": self.source, "ref": self.ref, "title": self.title, "score": round(self.score, 3),
                "local_only": self.local_only, "untrusted_text": self.text}


# ------------------------------------------------------------------ sources
def _memory_items(settings: Settings) -> list[Item]:
    from . import memory as M

    return [Item("memory", m.id, clean_untrusted(m.title or m.text, 80), m.text, m.local_only)
            for m in M.all_memories(settings)]


def _journal_items(settings: Settings) -> list[Item]:
    from .lifestyle import journal as J

    items = [Item("journal", e.day.isoformat(), f"Journal {e.day.isoformat()}", e.text, True)
             for e in J.entries(settings.journal_dir, date(1970, 1, 1)) if e.text.strip()]
    if settings.obsidian.enabled:  # private Obsidian notes (journal folders and tags) count as journal
        from .notes import obsidian as O

        items += [Item("journal", f"obsidian/{n.path}", n.title, n.text, True)
                  for n in O.all_notes(settings) if n.local_only and n.text.strip()]
    return items


def _obsidian_items(settings: Settings) -> list[Item]:
    from .notes import obsidian as O

    return [Item("obsidian", n.path, n.title, f"{n.title}\n\n{n.text}", False)
            for n in O.all_notes(settings) if not n.local_only and n.text.strip()]


def _readwise_items(settings: Settings) -> list[Item]:
    from .notes.readwise import ReadwiseStore, store_path

    return [Item("readwise", str(h.id), f"{h.book} ({h.author})" if h.author else h.book,
                 h.text + (f"\n\nNote: {h.note}" if h.note else ""), False)
            for h in ReadwiseStore(store_path(settings)).all()]


def _chat_items(settings: Settings) -> list[Item]:
    from .chat.recall import passages

    return [Item("chat", ref, title, text, True) for ref, title, _day, text in passages(settings)]


def _vault_items(settings: Settings) -> list[Item]:
    from .documents.vault import Vault

    vault, out = Vault(settings), []
    for d in vault.list():
        card = f"{d.title} ({d.kind.replace('_', ' ')})" + (f", expires {d.expires_on}" if d.expires_on else "")
        if d.tier == "T3":  # identity documents: a card with no number, never their text
            out.append(Item("documents", d.id, d.title, card, False))
        else:
            out.append(Item("documents", d.id, d.title, card + "\n\n" + vault.text(d.id, 200_000), False))
    return out


def _paperless_items(settings: Settings, client=None) -> list[Item]:
    from .documents.paperless import client_from_settings

    client = client or client_from_settings(settings)
    out = []
    for doc, text in client.all_documents():
        head = " · ".join(x for x in (doc.title, doc.correspondent, doc.document_type, doc.created) if x)
        out.append(Item("paperless", str(doc.id), doc.title, head + "\n\n" + text, False))
    return out


# ------------------------------------------------------------------ index
class SemanticIndex:
    def __init__(self, settings: Settings, embedder: LocalEmbedder | None = None):
        self.settings = settings
        self.path = settings.data_dir / "semantic" / "index.db"
        self._embedder = embedder

    @property
    def embedder(self) -> LocalEmbedder:
        if self._embedder is None:
            sc = self.settings.semantic
            if not sc.model:
                raise SemanticError("meaning-based search is off: set [semantic] model (docs/SETUP.md section 30)")
            self._embedder = LocalEmbedder(sc.model, sc.ollama_url)
        return self._embedder

    @contextmanager
    def conn(self):
        """A connection that commits on success and is always closed."""
        from . import db

        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        c = db.connect(self.path)
        try:
            c.executescript(SCHEMA)
            try:
                self.path.chmod(0o600)
            except OSError:
                pass
            with c:
                yield c
        finally:
            c.close()

    def collect(self, sources: tuple[str, ...], paperless_client=None) -> tuple[list[Item], dict[str, str]]:
        loaders = {"memory": _memory_items, "journal": _journal_items, "documents": _vault_items,
                   "paperless": lambda s: _paperless_items(s, paperless_client),
                   "obsidian": _obsidian_items, "readwise": _readwise_items, "chat": _chat_items}
        items, errors = [], {}
        for src in sources:
            if src == "paperless" and not self.settings.paperless.enabled and paperless_client is None:
                continue
            if (src == "obsidian" and not self.settings.obsidian.enabled) or (
                    src == "readwise" and not self.settings.readwise.enabled):
                continue
            try:
                items += loaders[src](self.settings)
            except Exception as exc:  # noqa: BLE001 - one source failing must not stop the others
                errors[src] = type(exc).__name__ + (f": {exc}" if isinstance(exc, (RuntimeError, ValueError)) else "")
        return items, errors

    def rebuild(self, sources: tuple[str, ...] | None = None, paperless_client=None,
                now: datetime | None = None) -> dict:
        sources = tuple(s for s in (sources or self.settings.semantic.sources) if s in SEMANTIC_SOURCES)
        model = self.embedder.model
        items, errors = self.collect(sources, paperless_client)
        stamp = (now or datetime.now(UTC)).isoformat(timespec="seconds")
        wanted: dict[tuple[str, str, int], tuple[Item, str, str]] = {}
        for it in items:
            body = mask_identifiers(strip_invisible(it.text, 400_000))
            for n, ch in enumerate(chunks(body)):
                digest = hashlib.sha256(f"{model}\0{ch}".encode()).hexdigest()
                wanted[(it.source, it.ref, n)] = (it, ch, digest)
        with self.conn() as c:
            have = {(r[0], r[1], r[2]): (r[3], r[4]) for r in
                    c.execute("select source, ref, chunk, digest, local_only from chunks")}
            todo = [(k, v) for k, v in wanted.items()
                    if have.get(k, (None, None))[0] != v[2] or bool(have[k][1]) != v[0].local_only]
            vecs = self.embedder.embed([ch for _, (_, ch, _) in todo]) if todo else np.zeros((0, 0), np.float32)
            for (key, (it, ch, digest)), vec in zip(todo, vecs, strict=True):
                c.execute("insert or replace into chunks values(?,?,?,?,?,?,?,?,?,?,?)",
                          (*key, clean_untrusted(it.title, 120), int(it.local_only), digest, model, len(vec), ch,
                           vec.astype(np.float32).tobytes(), stamp))
            stale = [k for k in have if k[0] in sources and k[0] not in errors and k not in wanted]
            c.executemany("delete from chunks where source=? and ref=? and chunk=?", stale)
            c.execute("delete from chunks where model != ?", (model,))
            c.execute("insert or replace into meta values('built_at', ?)", (stamp,))
            c.execute("insert or replace into meta values('model', ?)", (model,))
            total = c.execute("select count(*) from chunks").fetchone()[0]
        from .audit import AuditLog

        result = {"items": len(items), "chunks": total, "embedded": len(todo), "removed": len(stale),
                  "sources": list(sources), "errors": errors}
        AuditLog(self.settings.audit_log_path).append("semantic", "index_rebuilt", **{
            k: v for k, v in result.items() if k != "errors"}, failed_sources=sorted(errors))
        return result

    def search(self, query: str, limit: int = 8, sources: list[str] | None = None,
               include_local_only: bool = True) -> list[Hit]:
        q = mask_identifiers(strip_invisible(query, MAX_QUERY_CHARS)).strip()
        if not q:
            raise SemanticError("search needs some words")
        limit = max(1, min(int(limit), 25))
        wanted = [s for s in (sources or DEFAULT_SEARCH) if s in SEMANTIC_SOURCES]
        if not wanted:
            return []
        marks = ",".join("?" * len(wanted))  # placeholders only; values are bound
        sql = f"select source, ref, chunk, title, local_only, model, dim, text, vec from chunks where source in ({marks})"  # noqa: S608
        with self.conn() as c:
            rows = c.execute(sql, wanted).fetchall()
        rows = [r for r in rows if include_local_only or not r[4]]
        if not rows:
            return []
        model = self.embedder.model
        rows = [r for r in rows if r[5] == model]
        if not rows:
            raise SemanticError("the index was built with another model: run `lares index rebuild`")
        qv = self.embedder.embed([q])[0]
        mat = np.vstack([np.frombuffer(r[8], dtype=np.float32) for r in rows if r[6] == len(qv)])
        rows = [r for r in rows if r[6] == len(qv)]
        scores = mat @ qv
        best: dict[tuple[str, str], Hit] = {}  # one hit per item: its best chunk
        top = float(scores.max())
        for i in np.argsort(-scores):
            if float(scores[int(i)]) < top * RELATIVE_CUTOFF:  # weak tail: noise, and it may be private
                break
            r = rows[int(i)]
            key = (r[0], r[1])
            if key not in best:
                best[key] = Hit(float(scores[int(i)]), r[0], r[1], r[3], r[7][:600], bool(r[4]))
            if len(best) >= limit:
                break
        return sorted(best.values(), key=lambda h: -h.score)

    def status(self) -> dict:
        if not self.path.exists():
            return {"built_at": None, "chunks": 0, "by_source": {}}
        with self.conn() as c:
            meta = dict(c.execute("select key, value from meta").fetchall())
            by = dict(c.execute("select source, count(distinct ref) from chunks group by source").fetchall())
            total = c.execute("select count(*) from chunks").fetchone()[0]
        return {"built_at": meta.get("built_at"), "model": meta.get("model"), "chunks": total, "by_source": by}


def stale(settings: Settings, now: datetime, max_age: timedelta = timedelta(days=2)) -> bool:
    built = SemanticIndex(settings).status().get("built_at")
    if not built:
        return True
    return now - datetime.fromisoformat(built) > max_age


def index_path(settings: Settings) -> Path:
    return settings.data_dir / "semantic" / "index.db"
