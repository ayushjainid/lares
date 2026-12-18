"""Emails from the chosen folders, parsed and kept on this Mac (encrypted with the other databases).

Each message is reduced to: sender name and domain (no address), the first recipient's name, subject,
date, a kind (receipt, bill, appointment, other), an amount and due date found by code, the cleaned
text, whether you sent it, whether it's bulk mail, a hashed thread id (so replies can be matched without
keeping message ids) and, for invitations, the event (title, time, place). Attachments are not kept.
Email text is untrusted: anyone can send you mail, so tools label it and the model is told never to
follow instructions in it.
"""

from __future__ import annotations

import email
import email.policy
import hashlib
import html
import json
import re
from dataclasses import asdict, dataclass
from datetime import date, datetime
from email.utils import parseaddr, parsedate_to_datetime
from pathlib import Path

from ..cal import ics
from ..textsafe import clean_untrusted, strip_invisible

BODY_CHARS = 20_000
COLUMNS = ("id", "uid", "sender", "domain", "subject", "sent", "kind", "amount", "due", "body", "fetched", "folder",
           "mine", "thread", "to_name", "bulk", "invite")
ADDED = {"folder": "text default ''", "mine": "integer default 0", "thread": "text default ''",
         "to_name": "text default ''", "bulk": "integer default 0", "invite": "text default ''"}
NOREPLY = re.compile(r"(?i)^(no-?reply|do-?not-?reply|notifications?|newsletter|news|info|updates?|alerts?|mailer|"
                     r"marketing|hello|support|team|bounce)[^@]*@")
SCHEMA = """
create table if not exists messages(id text primary key, uid integer, sender text, domain text, subject text,
  sent text, kind text, amount text, due text, body text, fetched text);
create table if not exists sync(k text primary key, v text);
create table if not exists triage_state(key text primary key, state text, until text, at text);
create table if not exists sorted(id text primary key, label text, todo text, due text, model text);
create virtual table if not exists messages_fts using fts5(id unindexed, subject, sender, body);
"""
KINDS = {
    "bill": ("amount due", "payment due", "due date", "statement is ready", "minimum payment", "your bill",
             "invoice", "autopay"),
    "receipt": ("receipt", "order confirmation", "your order", "thank you for your purchase", "payment received",
                "order #", "total charged"),
    "appointment": ("appointment", "reservation", "booking confirmed", "check-in", "your visit", "scheduled for"),
}
MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                       "dec"), 1)}
AMOUNT = re.compile(r"(?:total|amount due|balance due|amount|charged|payment of)[^$\d]{0,20}\$\s?([\d,]+\.\d{2})", re.I)
ANY_AMOUNT = re.compile(r"\$\s?([\d,]+\.\d{2})")
DATE_WORDS = r"(?:due(?: date)?|due on|due by|pay by|scheduled for|appointment on|on)"
DATE_PATTERNS = (
    re.compile(DATE_WORDS + r"[:\s]+(\d{4})-(\d{2})-(\d{2})", re.I),
    re.compile(DATE_WORDS + r"[:\s]+(\d{1,2})/(\d{1,2})/(\d{4})", re.I),
    re.compile(DATE_WORDS + r"[:\s]+(?:[A-Za-z]+,\s+)?([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})", re.I),
)


@dataclass
class Mail:
    id: str
    sender: str
    domain: str
    subject: str
    sent: str
    kind: str
    amount: str | None
    due: str | None
    body: str
    folder: str = ""
    mine: bool = False
    thread: str = ""
    to_name: str = ""
    bulk: bool = False
    invite: dict | None = None

    def public(self, chars: int = 1500) -> dict:
        d = asdict(self)
        d.pop("body")
        d.pop("thread")
        d["untrusted_text"] = self.body[:chars]
        return d


def _text(msg) -> str:
    plain = msg.get_body(preferencelist=("plain",))
    if plain is not None:
        return plain.get_content()
    rich = msg.get_body(preferencelist=("html",))
    if rich is None:
        return ""
    h = rich.get_content()
    h = re.sub(r"(?is)<(script|style|head)[^>]*>.*?</\1>", " ", h)
    h = re.sub(r"(?is)<[^>]*(display\s*:\s*none|font-size\s*:\s*0)[^>]*>.*?</[a-z0-9]+>", " ", h)  # hidden text
    h = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>", "\n", h)
    return html.unescape(re.sub(r"<[^>]+>", " ", h))


def _due(text: str) -> str | None:
    for i, pat in enumerate(DATE_PATTERNS):
        m = pat.search(text)
        if not m:
            continue
        try:
            if i == 0:
                d = date(int(m[1]), int(m[2]), int(m[3]))
            elif i == 1:
                d = date(int(m[3]), int(m[1]), int(m[2]))
            else:
                mon = MONTHS.get(m[1][:3].lower())
                if mon is None:
                    continue
                d = date(int(m[3]), mon, int(m[2]))
        except ValueError:
            continue
        return d.isoformat()
    return None


def classify(subject: str, body: str) -> tuple[str, str | None, str | None]:
    """(kind, amount, due date) from the text, by code."""
    low = f"{subject}\n{body}".lower()
    kind = next((k for k, words in KINDS.items() if any(w in low for w in words)), "other")
    m = AMOUNT.search(body) or AMOUNT.search(subject) or ANY_AMOUNT.search(body)
    amount = m.group(1).replace(",", "") if m and kind in ("bill", "receipt") else None
    due = _due(body) if kind in ("bill", "appointment") else None
    return kind, amount, due


def _hash(v: str) -> str:
    return hashlib.sha256(v.strip().encode()).hexdigest()[:16]


def _invite(msg) -> dict | None:
    for part in msg.walk():
        ctype = part.get_content_type()
        name = (part.get_filename() or "").lower()
        if ctype not in ("text/calendar", "application/ics") and not name.endswith(".ics"):
            continue
        try:
            text = part.get_content()
            text = text.decode("utf-8", "replace") if isinstance(text, bytes) else str(text)
        except (LookupError, ValueError, KeyError):
            continue
        evs = ics.parse(text[:200_000])
        if evs:
            e = evs[0]
            return {"title": e.title, "start": e.start.isoformat(), "end": e.end.isoformat(), "time": e.time,
                    "end_time": e.end_time, "location": e.location, "method": e.method or "REQUEST",
                    "organizer": e.organizer, "uid": _hash(e.uid) if e.uid else "", "status": e.status}
    return None


def _new_text(body: str) -> str:
    """The part of a message its sender wrote, without the quoted thread below it."""
    out = []
    for line in body.splitlines():
        if line.lstrip().startswith(">") or re.match(r"\s*On .{4,120} wrote:\s*$", line) or \
                re.match(r"\s*-{2,}\s*(Original|Forwarded) Message", line, re.I) or re.match(r"\s*From: .+", line):
            break
        out.append(line)
    return "\n".join(out)


def parse(raw: bytes, me: str = "", folder: str = "", mine: bool = False) -> Mail:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    name, addr = parseaddr(str(msg.get("From", "")))
    mine = mine or bool(me and addr.lower() == me.lower())
    to_name, to_addr = parseaddr(str(msg.get("To", "")).split(",")[0])
    refs = str(msg.get("References", "")).split() or str(msg.get("In-Reply-To", "")).split()
    own_id = str(msg.get("Message-ID", "")).strip()
    bulk = bool(msg.get("List-Unsubscribe") or msg.get("List-Id")) or \
        str(msg.get("Precedence", "")).lower() in ("bulk", "list", "junk") or \
        str(msg.get("Auto-Submitted", "no")).lower() not in ("", "no") or bool(NOREPLY.match(addr))
    domain = addr.rsplit("@", 1)[-1].lower() if "@" in addr else ""
    subject = clean_untrusted(str(msg.get("Subject", "")), 200)
    try:
        sent = parsedate_to_datetime(str(msg.get("Date"))).isoformat()
    except (TypeError, ValueError):
        sent = ""
    body = strip_invisible(re.sub(r"[ \t]+", " ", _text(msg)), BODY_CHARS)
    body = re.sub(r"\n\s*\n+", "\n\n", body).strip()
    kind, amount, due = classify(subject, body)
    mid = own_id or f"{domain}|{subject}|{sent}"
    to = clean_untrusted(to_name, 80) or (to_addr.rsplit("@", 1)[-1].lower() if "@" in to_addr else "")
    return Mail("m_" + hashlib.sha256(mid.encode()).hexdigest()[:16], clean_untrusted(name, 80) or domain,
                clean_untrusted(domain, 80), subject, sent, kind, amount, due, body, folder, mine,
                _hash(refs[0] if refs else mid), clean_untrusted(to, 80), bulk and not mine, _invite(msg))


class MailStore:
    def __init__(self, data_dir: Path):
        self.path = data_dir / "email" / "email.db"

    def conn(self):
        from .. import db

        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        c = db.connect(self.path)
        c.executescript(SCHEMA)
        have = {r[1] for r in c.execute("pragma table_info(messages)").fetchall()}
        for col, decl in ADDED.items():
            if col not in have:
                c.execute(f"alter table messages add column {col} {decl}")
        try:
            self.path.chmod(0o600)
        except OSError:
            pass
        return c

    def get_sync(self, k: str) -> str:
        c = self.conn()
        try:
            r = c.execute("select v from sync where k=?", (k,)).fetchone()
            return r["v"] if r else ""
        finally:
            c.close()

    def set_sync(self, **kv: str) -> None:
        c = self.conn()
        try:
            with c:
                c.executemany("insert or replace into sync values(?,?)", list(kv.items()))
        finally:
            c.close()

    def add(self, m: Mail, uid: int, now: datetime) -> bool:
        c = self.conn()
        try:
            with c:
                if c.execute("select 1 from messages where id=?", (m.id,)).fetchone():
                    return False
                c.execute(f"insert into messages({','.join(COLUMNS)}) values({','.join('?' * len(COLUMNS))})",
                          (m.id, uid, m.sender, m.domain, m.subject, m.sent, m.kind, m.amount, m.due, m.body,
                           now.isoformat(timespec="seconds"), m.folder, int(m.mine), m.thread, m.to_name,
                           int(m.bulk), json.dumps(m.invite) if m.invite else ""))
                c.execute("insert into messages_fts values(?,?,?,?)", (m.id, m.subject, m.sender, m.body))
            return True
        finally:
            c.close()

    def _rows(self, sql: str, args=()) -> list[Mail]:
        if not self.path.exists():
            return []
        c = self.conn()
        try:
            return [Mail(r["id"], r["sender"], r["domain"], r["subject"], r["sent"], r["kind"], r["amount"], r["due"],
                         r["body"], r["folder"] or "", bool(r["mine"]), r["thread"] or "", r["to_name"] or "",
                         bool(r["bulk"]), json.loads(r["invite"]) if r["invite"] else None)
                    for r in c.execute(sql, args).fetchall()]
        finally:
            c.close()

    def recent(self, since_iso: str, kind: str | None = None, limit: int = 20) -> list[Mail]:
        if kind:
            return self._rows("select * from messages where sent >= ? and kind = ? order by sent desc limit ?",
                              (since_iso, kind, limit))
        return self._rows("select * from messages where sent >= ? order by sent desc limit ?", (since_iso, limit))

    def search(self, query: str, limit: int = 10) -> list[Mail]:
        words = re.findall(r"[A-Za-z0-9]{2,}", query)[:8]
        if not words:
            return []
        fts = " OR ".join(f'"{w}"' for w in words)
        return self._rows("select m.* from messages_fts f join messages m on m.id = f.id where messages_fts match ? "
                          "order by rank limit ?", (fts, limit))

    def bills_due(self, start: date, end: date) -> list[Mail]:
        return self._rows("select * from messages where kind = 'bill' and due between ? and ? order by due",
                          (start.isoformat(), end.isoformat()))

    def count(self) -> int:
        if not self.path.exists():
            return 0
        c = self.conn()
        try:
            return c.execute("select count(*) from messages").fetchone()[0]
        finally:
            c.close()

    def since(self, since_iso: str) -> list[Mail]:
        return self._rows("select * from messages where sent >= ? order by sent", (since_iso,))

    def states(self) -> dict[str, tuple[str, str]]:
        if not self.path.exists():
            return {}
        c = self.conn()
        try:
            return {r["key"]: (r["state"], r["until"] or "") for r in c.execute("select * from triage_state")}
        finally:
            c.close()

    def set_state(self, key: str, state: str, until: str, now: datetime) -> None:
        c = self.conn()
        try:
            with c:
                c.execute("insert or replace into triage_state values(?,?,?,?)",
                          (key, state, until, now.isoformat(timespec="seconds")))
        finally:
            c.close()

    def sorted_labels(self) -> dict[str, dict]:
        if not self.path.exists():
            return {}
        c = self.conn()
        try:
            return {r["id"]: dict(r) for r in c.execute("select * from sorted")}
        finally:
            c.close()

    def save_sorted(self, msg_id: str, label: str, todo: str, due: str, model: str) -> None:
        c = self.conn()
        try:
            with c:
                c.execute("insert or replace into sorted values(?,?,?,?,?)", (msg_id, label, todo, due, model))
        finally:
            c.close()
