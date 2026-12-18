"""Chat history on this Mac: conversations, messages and uploaded files.

Kept in `chat/chat.db` in the data folder (SQLCipher-encrypted with the other databases once
`lares db encrypt` has run); uploaded files in `chat/files/`, readable only by you. Only your
messages and the model's replies are stored, with the names of tools a reply used; tool results
are not kept. Conversations are private like the journal: nothing here is sent anywhere.
"""

from __future__ import annotations

import json
import secrets
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

SCHEMA = """
create table if not exists conversations(id text primary key, title text, model text, created text, updated text);
create table if not exists messages(id integer primary key autoincrement, conv_id text, role text, content text,
    tools text, files text, model text, created text);
create index if not exists messages_conv on messages(conv_id, id);
create table if not exists doc_cards(msg_id integer, doc_id text, title text, detail text);
create table if not exists suggestions(id text primary key, conv_id text, text text, category text, about text,
    status text, memory_id text, created text, decided text);
create table if not exists learned(conv_id text primary key, upto integer, at text);
create table if not exists turn_stats(id integer primary key autoincrement, at text, model text, first_ms integer,
  total_ms integer, tools integer, tool_errors integer, searches integer, search_hits integer, error integer);
create table if not exists files(id text primary key, conv_id text, name text, kind text, size integer,
    text text, pages integer, image integer, path text, created text);
"""


@dataclass
class Conversation:
    id: str
    title: str
    model: str
    created: str
    updated: str

    def public(self) -> dict:
        return {"id": self.id, "title": self.title, "model": self.model, "updated": self.updated}


@dataclass
class Message:
    id: int
    role: str  # user | assistant
    content: str
    tools: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)  # file ids attached to a user message
    model: str = ""
    created: str = ""

    def public(self) -> dict:
        return {"id": self.id, "role": self.role, "content": self.content, "tools": self.tools,
                "files": self.files, "model": self.model, "created": self.created}


@dataclass
class Suggestion:
    """A memory the local model suggested from your own messages; saved only when you say so."""
    id: str
    conv_id: str
    text: str
    category: str
    about: str
    status: str  # pending | saved | dismissed
    memory_id: str


@dataclass
class ChatFile:
    id: str
    conv_id: str
    name: str
    kind: str  # pdf | image | text
    size: int
    text: str
    pages: int
    image: bool  # bytes kept for a vision model
    path: str

    def public(self) -> dict:
        return {"id": self.id, "name": self.name, "kind": self.kind, "size": self.size, "pages": self.pages,
                "chars": len(self.text), "image": self.image}


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class ChatStore:
    def __init__(self, data_dir: Path):
        self.root = Path(data_dir) / "chat"
        self.path = self.root / "chat.db"
        self.files_dir = self.root / "files"

    @contextmanager
    def conn(self):
        from .. import db

        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        c = db.connect(self.path)
        try:
            c.executescript(SCHEMA)
            cols = {r[1] for r in c.execute("pragma table_info(turn_stats)")}
            for col in ("out_tokens", "gen_ms", "in_tokens", "prompt_ms"):
                if col not in cols:
                    c.execute(f"alter table turn_stats add column {col} integer")  # fixed names above
            try:
                self.path.chmod(0o600)
            except OSError:
                pass
            with c:
                yield c
        finally:
            c.close()

    # ------------------------------------------------------------ conversations
    def create(self, model: str, title: str = "New chat") -> Conversation:
        cid = "c_" + secrets.token_hex(8)
        now = _now()
        with self.conn() as c:
            c.execute("insert into conversations values(?,?,?,?,?)", (cid, title, model, now, now))
        return Conversation(cid, title, model, now, now)

    def get(self, cid: str) -> Conversation | None:
        with self.conn() as c:
            r = c.execute("select id, title, model, created, updated from conversations where id=?",
                          (str(cid),)).fetchone()
        return Conversation(*r) if r else None

    def list(self, limit: int = 50) -> list[Conversation]:
        with self.conn() as c:
            rows = c.execute("select id, title, model, created, updated from conversations "
                             "order by updated desc limit ?", (int(limit),)).fetchall()
        return [Conversation(*r) for r in rows]

    def update(self, cid: str, *, title: str | None = None, model: str | None = None) -> None:
        with self.conn() as c:
            if title is not None:
                c.execute("update conversations set title=? where id=?", (title, cid))
            if model is not None:
                c.execute("update conversations set model=? where id=?", (model, cid))
            c.execute("update conversations set updated=? where id=?", (_now(), cid))

    def delete(self, cid: str) -> bool:
        """Your own chat, removed with its files when you ask (the model has no way to do this)."""
        with self.conn() as c:
            paths = [r[0] for r in c.execute("select path from files where conv_id=?", (cid,))]
            c.execute("delete from messages where conv_id=?", (cid,))
            c.execute("delete from files where conv_id=?", (cid,))
            c.execute("delete from suggestions where conv_id=? and status='pending'", (cid,))  # saved ones stay
            c.execute("delete from learned where conv_id=?", (cid,))
            n = c.execute("delete from conversations where id=?", (cid,)).rowcount
        for p in paths:
            if p:
                (self.files_dir / Path(p).name).unlink(missing_ok=True)
        return n > 0

    # ------------------------------------------------------------ messages
    def add(self, cid: str, role: str, content: str, tools: list[str] | None = None,
            files: list[str] | None = None, model: str = "") -> Message:
        now = _now()
        with self.conn() as c:
            cur = c.execute("insert into messages(conv_id, role, content, tools, files, model, created) "
                            "values(?,?,?,?,?,?,?)", (cid, role, content, json.dumps(tools or []),
                                                      json.dumps(files or []), model, now))
            c.execute("update conversations set updated=? where id=?", (now, cid))
            mid = cur.lastrowid
        return Message(int(mid), role, content, tools or [], files or [], model, now)

    def add_cards(self, msg_id: int, cards: list[dict]) -> None:
        """Document cards shown under an answer: metadata only, from a tool result, never from the model's text."""
        with self.conn() as c:
            c.executemany("insert into doc_cards values(?,?,?,?)",
                          [(msg_id, d["id"], d["title"], d["detail"]) for d in cards])

    def cards(self, cid: str) -> dict[int, list[dict]]:
        out: dict[int, list[dict]] = {}
        with self.conn() as c:
            for r in c.execute("select d.msg_id, d.doc_id, d.title, d.detail from doc_cards d join messages m "
                               "on m.id = d.msg_id where m.conv_id=? order by d.rowid", (cid,)).fetchall():
                out.setdefault(int(r[0]), []).append({"id": r[1], "title": r[2], "detail": r[3]})
        return out

    def messages(self, cid: str) -> list[Message]:
        with self.conn() as c:
            rows = c.execute("select id, role, content, tools, files, model, created from messages "
                             "where conv_id=? order by id", (cid,)).fetchall()
        return [Message(r[0], r[1], r[2], json.loads(r[3] or "[]"), json.loads(r[4] or "[]"), r[5] or "", r[6])
                for r in rows]

    # ------------------------------------------------------------ files
    def add_file(self, cid: str, name: str, kind: str, data: bytes, text: str, pages: int, keep_bytes: bool,
                 suffix: str) -> ChatFile:
        fid = "f_" + secrets.token_hex(8)
        path = ""
        if keep_bytes:
            self.files_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            p = self.files_dir / f"{fid}{suffix}"
            p.write_bytes(data)
            p.chmod(0o600)
            path = p.name
        with self.conn() as c:
            c.execute("insert into files values(?,?,?,?,?,?,?,?,?,?)",
                      (fid, cid, name, kind, len(data), text, pages, int(keep_bytes), path, _now()))
        return ChatFile(fid, cid, name, kind, len(data), text, pages, keep_bytes, path)

    def file(self, fid: str, cid: str | None = None) -> ChatFile | None:
        with self.conn() as c:
            r = c.execute("select id, conv_id, name, kind, size, text, pages, image, path from files where id=?",
                          (str(fid),)).fetchone()
        if not r or (cid is not None and r[1] != cid):
            return None
        return ChatFile(r[0], r[1], r[2], r[3], r[4], r[5] or "", r[6] or 0, bool(r[7]), r[8] or "")

    def file_bytes(self, f: ChatFile) -> bytes | None:
        if not f.path:
            return None
        p = self.files_dir / Path(f.path).name
        return p.read_bytes() if p.is_file() else None

    # ------------------------------------------------------------ memory suggestions
    def learned_upto(self, cid: str) -> int:
        with self.conn() as c:
            r = c.execute("select upto from learned where conv_id=?", (cid,)).fetchone()
        return int(r[0]) if r else 0

    def set_learned(self, cid: str, upto: int) -> None:
        with self.conn() as c:
            c.execute("insert or replace into learned values(?,?,?)", (cid, int(upto), _now()))

    def add_stat(self, model: str, first_ms: int | None, total_ms: int, tools: int, tool_errors: int,
                 searches: int, search_hits: int, error: bool, out_tokens: int = 0, gen_ms: int = 0,
                 in_tokens: int = 0, prompt_ms: int = 0) -> None:
        """Numbers about one turn, for the chat health panel. Never any text."""
        with self.conn() as c:
            c.execute("insert into turn_stats(at, model, first_ms, total_ms, tools, tool_errors, searches, search_hits,"
                      " error, out_tokens, gen_ms, in_tokens, prompt_ms) values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (_now(), model, first_ms, total_ms, tools, tool_errors, searches, search_hits, int(error),
                       out_tokens, gen_ms, in_tokens, prompt_ms))

    def stats(self, since: str) -> list[dict]:
        with self.conn() as c:
            rows = c.execute("select * from turn_stats where at >= ? order by id", (since,)).fetchall()
        return [dict(r) for r in rows]

    def add_suggestion(self, cid: str, text: str, category: str, about: str) -> Suggestion:
        sid = "s_" + secrets.token_hex(6)
        with self.conn() as c:
            c.execute("insert into suggestions values(?,?,?,?,?,?,?,?,?)",
                      (sid, cid, text, category, about, "pending", "", _now(), ""))
        return Suggestion(sid, cid, text, category, about, "pending", "")

    def suggestions(self, status: str | None = "pending", limit: int = 200) -> list[Suggestion]:
        with self.conn() as c:
            q = "select id, conv_id, text, category, about, status, memory_id from suggestions"
            rows = (c.execute(q + " where status=? order by created desc limit ?", (status, int(limit))) if status
                    else c.execute(q + " order by created desc limit ?", (int(limit),))).fetchall()
        return [Suggestion(*r) for r in rows]

    def suggestion(self, sid: str) -> Suggestion | None:
        with self.conn() as c:
            r = c.execute("select id, conv_id, text, category, about, status, memory_id from suggestions where id=?",
                          (str(sid),)).fetchone()
        return Suggestion(*r) if r else None

    def decide(self, sid: str, status: str, text: str | None = None, memory_id: str = "") -> None:
        with self.conn() as c:
            if text is not None:
                c.execute("update suggestions set text=? where id=?", (text, sid))
            c.execute("update suggestions set status=?, memory_id=?, decided=? where id=?",
                      (status, memory_id, _now(), sid))

    def exchanges(self) -> list[tuple[Conversation, Message, Message | None]]:
        """(conversation, your message, the reply after it) for every turn, oldest first."""
        convs = {c.id: c for c in self.list(limit=100_000)}
        out = []
        for cid, conv in convs.items():
            msgs = self.messages(cid)
            for i, m in enumerate(msgs):
                if m.role == "user":
                    nxt = msgs[i + 1] if i + 1 < len(msgs) and msgs[i + 1].role == "assistant" else None
                    out.append((conv, m, nxt))
        return out

    def all_texts(self) -> list[str]:
        """Every message and attached file's text (for the cloud gateway's copy check)."""
        if not self.path.exists():
            return []
        with self.conn() as c:
            return ([r[0] for r in c.execute("select content from messages where content != ''")]
                    + [r[0] for r in c.execute("select text from files where text != ''")]
                    + [r[0] for r in c.execute("select text from suggestions where text != ''")])
