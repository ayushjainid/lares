"""Read-only client for Paperless-ngx running on this Mac (everyday documents: bills, letters, receipts).

- Loopback only: Paperless runs in OrbStack/Docker on 127.0.0.1, so documents never cross the network.
  Any other host is refused, and redirects are never followed.
- GET only. The API token lives in the Keychain as "paperless_api_token"; give Lares a Paperless
  user that can only view documents (docs/SETUP.md section 28).
- Documents tagged with one of [paperless] hide_tags (default: "private", "identity") are never
  returned, not even their title. Identity documents belong in the Lares vault, not Paperless.
- Text that comes back is untrusted: cleaned with textsafe and labelled by the MCP tools.
- Only ids, titles, dates, names of tags/correspondents/types, search snippets and text a tool
  asked for are kept; nothing is written back to Paperless.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from urllib.parse import urlparse

import httpx

from ..textsafe import clean_untrusted, strip_invisible

PAPERLESS_TOKEN = "paperless_api_token"  # noqa: S105 - Keychain entry name, not a secret
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
API_VERSION = "10"
MAX_RESULTS = 25
TAG_RE = re.compile(r"<[^>]{0,200}>")


class PaperlessError(RuntimeError):
    pass


def check_base_url(url: str) -> str:
    u = urlparse(url)
    if u.scheme in ("http", "https") and u.hostname in LOOPBACK and not u.username and not u.password:
        return url.rstrip("/")
    raise PaperlessError(f"refusing Paperless URL {url!r}: Paperless must run on this Mac (127.0.0.1)")


@dataclass
class PaperlessDoc:
    id: int
    title: str
    created: str | None
    added: str | None
    correspondent: str | None
    document_type: str | None
    tags: list[str] = field(default_factory=list)
    snippet: str | None = None
    page_count: int | None = None

    def public(self) -> dict:
        d = {"doc_id": self.id, "title": self.title, "created": self.created, "added": self.added,
             "correspondent": self.correspondent, "document_type": self.document_type, "tags": self.tags}
        if self.page_count:
            d["pages"] = self.page_count
        if self.snippet:
            d["untrusted_snippet"] = self.snippet
        return d


class PaperlessClient:
    def __init__(self, base_url: str, token: str, transport: httpx.BaseTransport | None = None,
                 hide_tags: tuple[str, ...] = ("private", "identity")):
        if not token:
            raise PaperlessError("no Paperless token: run `lares paperless set-token`")
        self.base = check_base_url(base_url)
        self.http = httpx.Client(transport=transport, timeout=30, follow_redirects=False, headers={
            "Authorization": f"Token {token}", "Accept": f"application/json; version={API_VERSION}"})
        self.hide = {t.strip().lower() for t in hide_tags if t.strip()}
        self._names: dict[str, dict[int, str]] = {}

    # ------------------------------------------------------------ transport
    def _get(self, path: str, params: dict | None = None) -> dict:
        try:
            r = self.http.get(f"{self.base}{path}", params=params or {})
        except httpx.HTTPError:
            raise PaperlessError("couldn't reach Paperless on this Mac (is it running in OrbStack?)") from None
        if r.status_code in (401, 403):
            raise PaperlessError("Paperless refused the token (run `lares paperless set-token`)")
        if r.status_code == 404:
            raise PaperlessError("not found in Paperless")
        if r.status_code == 406:
            raise PaperlessError("this Paperless version doesn't support API version 10; update Paperless-ngx")
        if r.status_code >= 300:
            raise PaperlessError(f"Paperless returned HTTP {r.status_code}")
        try:
            data = r.json()
        except ValueError:
            raise PaperlessError("Paperless sent something that isn't JSON") from None
        if not isinstance(data, dict):
            raise PaperlessError("unexpected reply from Paperless")
        return data

    def _lookup(self, kind: str) -> dict[int, str]:
        if kind not in self._names:
            names: dict[int, str] = {}
            page = 1
            while page <= 20:  # up to 2,000 tags/correspondents/types
                data = self._get(f"/api/{kind}/", {"page": page, "page_size": 100})
                for item in data.get("results") or []:
                    if isinstance(item, dict) and isinstance(item.get("id"), int):
                        names[item["id"]] = clean_untrusted(str(item.get("name", "")), 60)
                if not data.get("next"):
                    break
                page += 1
            self._names[kind] = names
        return self._names[kind]

    # ------------------------------------------------------------ mapping
    def _hidden(self, raw: dict) -> bool:
        tags = self._lookup("tags")
        return any(tags.get(t, "").lower() in self.hide for t in raw.get("tags") or [] if isinstance(t, int))

    def _doc(self, raw: dict, snippet: str | None = None) -> PaperlessDoc:
        tags = self._lookup("tags")
        corr = self._lookup("correspondents").get(raw.get("correspondent")) if raw.get("correspondent") else None
        dtype = self._lookup("document_types").get(raw.get("document_type")) if raw.get("document_type") else None
        created = str(raw.get("created") or "")[:10] or None
        added = str(raw.get("added") or "")[:10] or None
        return PaperlessDoc(int(raw["id"]), clean_untrusted(str(raw.get("title", "")), 120) or "(untitled)", created,
                            added, corr, dtype, [tags[t] for t in raw.get("tags") or [] if t in tags], snippet,
                            raw.get("page_count") if isinstance(raw.get("page_count"), int) else None)

    def _results(self, data: dict) -> list[dict]:
        return [r for r in data.get("results") or [] if isinstance(r, dict) and isinstance(r.get("id"), int)]

    # ------------------------------------------------------------ queries
    def search(self, query: str, limit: int = 10) -> list[PaperlessDoc]:
        query = strip_invisible(query, 200).strip()
        if not query:
            raise PaperlessError("search needs some words")
        limit = max(1, min(int(limit), MAX_RESULTS))
        data = self._get("/api/documents/", {"query": query, "page_size": limit, "truncate_content": "true"})
        out = []
        for raw in self._results(data):
            if self._hidden(raw):
                continue
            hit = raw.get("__search_hit__") or {}
            snippet = clean_untrusted(TAG_RE.sub("", str(hit.get("highlights") or "")), 300) or None
            out.append(self._doc(raw, snippet))
        return out[:limit]

    def recent(self, days: int = 30, today: date | None = None, limit: int = 20) -> list[PaperlessDoc]:
        days = max(1, min(int(days), 366))
        since = (today or date.today()) - timedelta(days=days)
        data = self._get("/api/documents/", {"added__date__gt": since.isoformat(), "ordering": "-added",
                                             "page_size": max(1, min(int(limit), MAX_RESULTS)),
                                             "truncate_content": "true"})
        return [self._doc(r) for r in self._results(data) if not self._hidden(r)]

    def document(self, doc_id: int) -> tuple[PaperlessDoc, str]:
        """(metadata, full text). Refused for hidden documents, exactly as if it didn't exist."""
        raw = self._get(f"/api/documents/{int(doc_id)}/")
        if not isinstance(raw.get("id"), int) or self._hidden(raw):
            raise PaperlessError("not found in Paperless")
        return self._doc(raw), strip_invisible(str(raw.get("content") or ""), 200_000)

    def all_documents(self, max_docs: int = 5000):
        """Every visible document with its text, for the local meaning-based index."""
        page, seen = 1, 0
        while seen < max_docs:
            data = self._get("/api/documents/", {"page": page, "page_size": 50, "ordering": "id"})
            for raw in self._results(data):
                if not self._hidden(raw):
                    seen += 1
                    yield self._doc(raw), strip_invisible(str(raw.get("content") or ""), 200_000)
            if not data.get("next"):
                return
            page += 1

    def check(self) -> dict:
        """Counts only: whether the token works and how much Lares can see."""
        r = self.http.get(f"{self.base}/api/documents/", params={"page_size": 1})
        if r.status_code in (401, 403):
            raise PaperlessError("Paperless refused the token")
        r.raise_for_status()
        return {"documents": int(r.json().get("count", 0)), "api_version": r.headers.get("X-Api-Version"),
                "server_version": r.headers.get("X-Version"), "hidden_tags": sorted(self.hide)}


def client_from_settings(settings, transport: httpx.BaseTransport | None = None) -> PaperlessClient:
    from ..broker.secrets import get_secret

    if not settings.paperless.enabled:
        raise PaperlessError("Paperless isn't turned on: set [paperless] enabled = true")
    return PaperlessClient(settings.paperless.base_url, get_secret(settings, PAPERLESS_TOKEN) or "", transport,
                           settings.paperless.hide_tags)
