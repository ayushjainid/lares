"""Readwise highlights, copied to this Mac (docs/SETUP.md section 33).

- One narrow client: GET only, to readwise.io (loopback allowed for the fake), no redirects. It sends
  the access token and, after the first sync, the time of the last sync. Nothing about you is sent.
- The token lives in the Keychain as "readwise_api_token".
- Only what's useful is kept, in `readwise/highlights.db` in the data folder: book title, author,
  category, source, tags, and each highlight's text, note, tags, location, dates and favourite flag.
  Cover images, links, ASINs and Readwise URLs are dropped. Deleted and discarded highlights are removed.
- Highlight text is untrusted (anyone can write a book): cleaned with textsafe and labelled by the MCP
  tools. The audit log records counts, never text.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

import httpx

from ..config import Settings
from ..memory import _terms
from ..textsafe import clean_untrusted, strip_invisible

READWISE_TOKEN = "readwise_api_token"  # noqa: S105 - Keychain entry name, not a secret
HOST = "readwise.io"
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
MAX_PAGES = 500
MAX_RESULTS = 25
MAX_WAIT = 120  # seconds we'll honour in a Retry-After
SCHEMA = """
create table if not exists books(id integer primary key, title text, author text, category text,
    source text, tags text, updated text);
create table if not exists highlights(id integer primary key, book_id integer, text text, note text,
    tags text, location text, highlighted_at text, updated_at text, favorite integer default 0);
create index if not exists highlights_book on highlights(book_id);
create table if not exists meta(key text primary key, value text);
"""


class ReadwiseError(RuntimeError):
    pass


def check_base_url(url: str) -> str:
    u = urlparse(url)
    ok = (u.scheme == "https" and u.hostname == HOST) or (u.scheme in ("http", "https") and u.hostname in LOOPBACK)
    if ok and not u.username and not u.password and u.path in ("", "/"):
        return url.rstrip("/")
    raise ReadwiseError(f"refusing Readwise URL {url!r}: only https://readwise.io (or a local fake) is allowed")


class ReadwiseClient:
    def __init__(self, base_url: str, token: str, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep):
        if not token:
            raise ReadwiseError("no Readwise token: run `lares readwise set-token`")
        self.base = check_base_url(base_url)
        self.http = httpx.Client(transport=transport, timeout=60, follow_redirects=False,
                                 headers={"Authorization": f"Token {token}"})
        self.sleep = sleep

    def _get(self, path: str, params: dict | None = None) -> httpx.Response:
        for _ in range(4):
            try:
                r = self.http.get(f"{self.base}{path}", params=params or {})
            except httpx.HTTPError:
                raise ReadwiseError("couldn't reach Readwise") from None
            if r.status_code != 429:
                break
            try:
                wait = float(r.headers.get("Retry-After", "60"))
            except ValueError:
                wait = 60.0
            if wait > MAX_WAIT:
                raise ReadwiseError("Readwise asked us to slow down; try again later")
            self.sleep(max(1.0, wait))
        if r.status_code in (401, 403):
            raise ReadwiseError("Readwise refused the token (run `lares readwise set-token`)")
        if r.status_code == 429:
            raise ReadwiseError("Readwise is rate-limiting; try again later")
        if r.status_code >= 300:
            raise ReadwiseError(f"Readwise returned HTTP {r.status_code}")
        return r

    def check(self) -> bool:
        return self._get("/api/v2/auth/").status_code == 204

    def export(self, updated_after: str | None = None) -> Iterator[dict]:
        """Books with their highlights, following nextPageCursor."""
        params: dict[str, str] = {}
        if updated_after:
            params = {"updatedAfter": updated_after, "includeDeleted": "true"}
        for _ in range(MAX_PAGES):
            try:
                data = self._get("/api/v2/export/", params).json()
            except ValueError:
                raise ReadwiseError("Readwise sent something that isn't JSON") from None
            if not isinstance(data, dict):
                raise ReadwiseError("unexpected reply from Readwise")
            for book in data.get("results") or []:
                if isinstance(book, dict) and isinstance(book.get("user_book_id"), int):
                    yield book
            cursor = data.get("nextPageCursor")
            if not cursor:
                return
            params = {**params, "pageCursor": str(cursor)}
        raise ReadwiseError("Readwise kept paging; stopped after 500 pages")


def client_from_settings(settings: Settings, transport: httpx.BaseTransport | None = None) -> ReadwiseClient:
    from ..broker.secrets import get_secret

    if not settings.readwise.enabled:
        raise ReadwiseError("Readwise isn't turned on: set [readwise] enabled = true")
    return ReadwiseClient(settings.readwise.base_url, get_secret(settings, READWISE_TOKEN) or "", transport)


# ------------------------------------------------------------------ local store
@dataclass
class Highlight:
    id: int
    book_id: int
    book: str
    author: str
    category: str
    text: str = field(repr=False)
    note: str
    tags: list[str]
    location: str
    highlighted_at: str
    favorite: bool

    def public(self) -> dict:
        d = {"highlight_id": self.id, "book": self.book, "author": self.author, "category": self.category,
             "untrusted_text": self.text, "tags": self.tags, "highlighted_at": self.highlighted_at[:10]}
        if self.note:
            d["untrusted_note"] = self.note
        if self.location:
            d["location"] = self.location
        if self.favorite:
            d["favorite"] = True
        return d


def store_path(settings: Settings) -> Path:
    return settings.data_dir / "readwise" / "highlights.db"


def _tags(raw) -> list[str]:
    out = []
    for t in raw or []:
        name = t.get("name") if isinstance(t, dict) else t
        if name and (clean := clean_untrusted(str(name), 40)):
            out.append(clean)
    return out[:12]


class ReadwiseStore:
    def __init__(self, path: Path):
        self.path = Path(path)

    @contextmanager
    def conn(self):
        """Commit on success, roll back on error, always close."""
        from .. import db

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

    def apply(self, book: dict) -> dict[str, int]:
        """Store one exported book: upsert live highlights, drop deleted or discarded ones."""
        counts = {"added": 0, "updated": 0, "removed": 0}
        bid = int(book["user_book_id"])
        with self.conn() as c:
            if book.get("is_deleted"):
                counts["removed"] += c.execute("delete from highlights where book_id=?", (bid,)).rowcount
                c.execute("delete from books where id=?", (bid,))
                return counts
            c.execute("insert or replace into books values(?,?,?,?,?,?,?)", (
                bid, clean_untrusted(book.get("readable_title") or book.get("title"), 200) or "(untitled)",
                clean_untrusted(book.get("author"), 120), clean_untrusted(book.get("category"), 20),
                clean_untrusted(book.get("source"), 30), json.dumps(_tags(book.get("book_tags"))),
                datetime.now(UTC).isoformat(timespec="seconds")))
            for h in book.get("highlights") or []:
                if not isinstance(h, dict) or not isinstance(h.get("id"), int):
                    continue
                if h.get("is_deleted") or h.get("is_discard"):
                    counts["removed"] += c.execute("delete from highlights where id=?", (h["id"],)).rowcount
                    continue
                text = strip_invisible(str(h.get("text") or ""), 8000).strip()
                if not text:
                    continue
                exists = c.execute("select 1 from highlights where id=?", (h["id"],)).fetchone()
                loc = h.get("location")
                c.execute("insert or replace into highlights values(?,?,?,?,?,?,?,?,?)", (
                    h["id"], bid, text, strip_invisible(str(h.get("note") or ""), 2000).strip(),
                    json.dumps(_tags(h.get("tags"))),
                    f"{clean_untrusted(h.get('location_type'), 12)} {loc}".strip() if isinstance(loc, int) else "",
                    clean_untrusted(h.get("highlighted_at") or h.get("created_at"), 32),
                    clean_untrusted(h.get("updated_at"), 32), int(bool(h.get("is_favorite")))))
                counts["updated" if exists else "added"] += 1
        return counts

    def get_meta(self, key: str) -> str | None:
        if not self.path.exists():
            return None
        with self.conn() as c:
            row = c.execute("select value from meta where key=?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self.conn() as c:
            c.execute("insert or replace into meta values(?,?)", (key, value))

    def all(self) -> list[Highlight]:
        if not self.path.exists():
            return []
        with self.conn() as c:
            rows = c.execute("select h.id, h.book_id, b.title, b.author, b.category, h.text, h.note, h.tags, "
                             "h.location, h.highlighted_at, h.favorite from highlights h join books b "
                             "on b.id = h.book_id order by h.id").fetchall()
        return [Highlight(r[0], r[1], r[2] or "", r[3] or "", r[4] or "", r[5], r[6] or "", json.loads(r[7] or "[]"),
                          r[8] or "", r[9] or "", bool(r[10])) for r in rows]

    def counts(self) -> dict[str, int]:
        if not self.path.exists():
            return {"books": 0, "highlights": 0}
        with self.conn() as c:
            return {"books": c.execute("select count(*) from books").fetchone()[0],
                    "highlights": c.execute("select count(*) from highlights").fetchone()[0]}

    # ------------------------------------------------------------ queries
    def search(self, query: str, limit: int = 10, book: str | None = None) -> list[tuple[float, Highlight]]:
        limit = max(1, min(int(limit), MAX_RESULTS))
        want = clean_untrusted(book, 120).lower()
        items = [h for h in self.all() if not want or want in h.book.lower() or want in h.author.lower()]
        q = _terms(strip_invisible(query or "", 300))
        if not q:
            return [(0.0, h) for h in sorted(items, key=lambda h: h.highlighted_at, reverse=True)[:limit]]
        docs = [Counter(_terms(" ".join([h.text, h.note, h.book, h.author, *h.tags]))) for h in items]
        if not docs:
            return []
        avg = sum(sum(d.values()) for d in docs) / len(docs) or 1
        df = Counter(t for d in docs for t in set(d))
        scored = []
        for h, d in zip(items, docs, strict=True):
            length = sum(d.values()) or 1
            s = sum(math.log(1 + (len(docs) - df[t] + 0.5) / (df[t] + 0.5))
                    * d[t] * 2.2 / (d[t] + 1.2 * (0.25 + 0.75 * length / avg)) for t in q if t in d)
            if s > 0:
                scored.append((round(s, 3), h))
        return sorted(scored, key=lambda x: (-x[0], x[1].id))[:limit]

    def recent(self, days: int, today: date, limit: int = 20) -> list[Highlight]:
        since = (today - timedelta(days=max(1, min(int(days), 366)))).isoformat()
        hs = [h for h in self.all() if h.highlighted_at[:10] > since]
        return sorted(hs, key=lambda h: h.highlighted_at, reverse=True)[:max(1, min(int(limit), MAX_RESULTS))]

    def of_the_day(self, day: date) -> Highlight | None:
        """The same highlight all day, a different one tomorrow: favourites first, readable length."""
        hs = [h for h in self.all() if 40 <= len(h.text) <= 400]
        pool = [h for h in hs if h.favorite] or hs
        if not pool:
            return None
        n = int(hashlib.sha256(day.isoformat().encode()).hexdigest(), 16)
        return pool[n % len(pool)]


def sync(settings: Settings, client: ReadwiseClient | None = None, now: datetime | None = None) -> dict:
    """Pull highlights changed since the last sync (everything the first time)."""
    from ..audit import AuditLog

    store = ReadwiseStore(store_path(settings))
    started = (now or datetime.now(UTC)).astimezone(UTC)
    since = store.get_meta("synced_at")
    client = client or client_from_settings(settings)
    totals = {"books_changed": 0, "added": 0, "updated": 0, "removed": 0}
    for book in client.export(since):
        totals["books_changed"] += 1
        for k, v in store.apply(book).items():
            totals[k] += v
    # Overlap a minute so a highlight saved during the sync isn't missed next time.
    store.set_meta("synced_at", (started - timedelta(minutes=1)).isoformat(timespec="seconds").replace("+00:00", "Z"))
    result = {**totals, "full": since is None, **store.counts()}
    AuditLog(settings.audit_log_path).append("readwise", "readwise_synced", **result)
    return result
