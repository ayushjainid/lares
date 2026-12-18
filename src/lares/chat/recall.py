"""Searching your past Lares chats, for the local model's `search_past_chats` tool.

Each turn (your message and the reply to it) is one searchable passage. Attached files aren't
included, only their names. With `[semantic] model` set, chats are searched by meaning through the
same local index as everything else (source "chat"); otherwise by words. Chat passages are private,
like the journal: returning one starts the cloud pause.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from datetime import datetime

from ..config import Settings
from ..textsafe import strip_invisible
from .store import ChatStore

PASSAGE_CHARS = 1800
EXCERPT_CHARS = 600


@dataclass
class ChatHit:
    conversation_id: str
    title: str
    date: str
    text: str
    score: float
    match: str  # meaning | words

    def public(self) -> dict:
        return {"conversation_id": self.conversation_id, "title": self.title, "date": self.date,
                "score": round(self.score, 3), "match": self.match, "local_only": True,
                "untrusted_text": self.text[:EXCERPT_CHARS]}


def _local_day(stamp: str) -> str:
    try:
        return datetime.fromisoformat(stamp).astimezone().date().isoformat()
    except ValueError:
        return stamp[:10]


def passages(settings: Settings) -> list[tuple[str, str, str, str]]:
    """(ref, title, date, text) for every turn of every saved chat."""
    store = ChatStore(settings.data_dir)
    if not store.path.exists():
        return []
    out = []
    for conv, user, reply in store.exchanges():
        files = f" [attached {len(user.files)} file(s)]" if user.files else ""
        body = f"You: {user.content}{files}"
        if reply is not None and reply.content:
            body += f"\nLares: {reply.content}"
        out.append((f"chat/{conv.id}/{user.id}", conv.title, _local_day(user.created),
                    strip_invisible(body, PASSAGE_CHARS)))
    return out


def _by_words(settings: Settings, query: str, limit: int) -> list[ChatHit]:
    from ..memory import _terms

    items = passages(settings)
    q = _terms(query)
    if not items or not q:
        return []
    docs = [Counter(_terms(t + " " + title)) for _, title, _, t in items]
    n, avg = len(docs), (sum(sum(d.values()) for d in docs) / len(docs)) or 1
    df = Counter(t for d in docs for t in set(d))
    scored = []
    for (ref, title, day, text), d in zip(items, docs, strict=True):
        length = sum(d.values()) or 1
        s = sum(math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5)) * d[t] * 2.2 / (d[t] + 1.2 * (0.25 + 0.75 * length / avg))
                for t in q if t in d)
        if s > 0:
            scored.append(ChatHit(ref.split("/")[1], title, day, text, s, "words"))
    return sorted(scored, key=lambda h: -h.score)[:limit]


def search(settings: Settings, query: str, limit: int = 6, index=None) -> list[ChatHit]:
    limit = max(1, min(int(limit), 15))
    if settings.semantic.model or index is not None:
        from ..semantic import SemanticError, SemanticIndex

        try:
            hits = (index or SemanticIndex(settings)).search(query, limit, ["chat"])
            if hits:
                dates = {ref: day for ref, _, day, _ in passages(settings)}
                return [ChatHit(h.ref.split("/")[1], h.title, dates.get(h.ref, ""), h.text, h.score, "meaning")
                        for h in hits]
        except SemanticError:
            pass  # no index yet: fall back to words
    return _by_words(settings, query, limit)
