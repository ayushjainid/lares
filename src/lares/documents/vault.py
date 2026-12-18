"""Encrypted document vault.

- Originals are encrypted with age (X25519) before they touch disk: data_dir/documents/vault/<id>.age.
  The private key lives in the Keychain ("vault_age_identity"); the public recipients are in
  documents/recipients.txt. Files are standard age format, so `age -d -i key.txt` can recover them
  with the paper copy of the key if Lares is ever gone.
- Identity documents (tier T3: passport, driver's licence, ID card, SSN card, birth certificate)
  keep NO searchable text. Only non-secret fields are stored: kind, title, expiry date, issuing
  country, last 3 characters of the number.
- Other documents (tier T2: medical, insurance, tax, ...) also get their text extracted into a
  local full-text index, so the local model can search and summarise them.
- Each document belongs to a person (you, or a family member you add) and sits in a folder decided
  by its kind: data_dir/documents/vault/<person>/<folder>/<id>.age. Folder and person are code
  lookups, so a document moves when you change its kind or owner.
- Expiry reminders come at a year, 9 months and 6 months before (each until you mark it seen),
  then stay on Today from 3 months out.
- Getting an original back is a release request: you approve it on the approval page with your
  one-time code, which yields a single-use download link valid for 10 minutes. The model can only
  *request* a release.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from .. import db
from ..audit import AuditLog
from ..config import Settings
from ..textsafe import clean_untrusted, strip_invisible
from .mrz import MRZError, parse_td3
from .ocr import IMAGE_SUFFIXES, default_engine, find_mrz

VAULT_IDENTITY = "vault_age_identity"
T3_KINDS = ("passport", "drivers_license", "id_card", "ssn_card", "birth_certificate", "visa", "green_card")
T2_KINDS = ("medical", "insurance", "tax", "financial", "academic", "employment", "lease", "vehicle", "legal",
            "travel", "warranty", "receipt", "other")
KIND_LABELS = {"passport": "Passport", "drivers_license": "Driver's licence", "id_card": "ID card",
               "ssn_card": "Social Security card", "birth_certificate": "Birth certificate", "visa": "Visa",
               "green_card": "Green card", "medical": "Medical record", "insurance": "Insurance",
               "tax": "Tax document", "financial": "Bank or investment statement",
               "academic": "Academic record", "employment": "Employment document", "lease": "Lease or property",
               "vehicle": "Vehicle document", "legal": "Legal document", "travel": "Travel document",
               "warranty": "Warranty", "receipt": "Receipt", "other": "Other"}
# Folder by kind: code decides, so the model can only ever choose a kind.
FOLDERS = (("identity", "Identity", T3_KINDS), ("health", "Health", ("medical",)),
           ("insurance", "Insurance", ("insurance",)), ("money", "Money and tax", ("tax", "financial")),
           ("education", "Education", ("academic",)), ("work", "Work", ("employment",)),
           ("home", "Home and vehicle", ("lease", "vehicle")), ("legal", "Legal", ("legal",)),
           ("travel", "Travel", ("travel",)), ("purchases", "Purchases and warranties", ("warranty", "receipt")),
           ("other", "Other", ("other",)))
FOLDER_OF = {k: f for f, _, kinds in FOLDERS for k in kinds}
FOLDER_LABEL = {f: lbl for f, lbl, _ in FOLDERS}
ME = "me"
_STOP = {"my", "the", "a", "an", "of", "for", "me", "mine", "please", "show", "find", "get", "bring", "open", "where",
         "is", "doc", "document", "documents", "copy", "file", "and", "to", "our", "her", "his", "their", "can", "you",
         "pull", "up", "need", "i", "s"}
_KIND_WORDS = {"drivers_license": ("license", "licence", "driving", "dl"), "id_card": ("id", "identity"),
               "ssn_card": ("ssn", "social", "security"), "passport": ("passport",), "green_card": ("gc", "pr"),
               "academic": ("transcript", "degree", "diploma", "marksheet", "mark", "sheet", "certificate", "grades",
                            "school", "college", "university"), "medical": ("health", "doctor", "hospital", "lab"),
               "insurance": ("insurance", "card", "policy"), "tax": ("w2", "1099", "return", "irs"),
               "employment": ("offer", "letter", "payslip", "paystub", "job", "work"),
               "vehicle": ("car", "registration", "title", "dmv"), "lease": ("rent", "apartment", "house", "deed"),
               "travel": ("ticket", "itinerary", "boarding"), "financial": ("bank", "statement", "brokerage")}
_RELATION_WORDS = {"mother": ("mom", "mum", "mother", "mommy", "ma"), "father": ("dad", "father", "papa", "pa"),
                   "spouse": ("wife", "husband", "spouse"), "partner": ("partner", "girlfriend", "boyfriend"),
                   "sister": ("sister", "sis"), "brother": ("brother", "bro"), "son": ("son",),
                   "daughter": ("daughter",), "grandparent": ("grandma", "grandpa", "grandmother", "grandfather")}
RELATIONS = ("me", "spouse", "partner", "mother", "father", "son", "daughter", "brother", "sister", "grandparent",
             "relative", "other")
# Reminder stages in days before expiry: the first three wait for "Got it"; from 90 days it stays on Today.
STAGES = ((365, "a year"), (270, "9 months"), (180, "6 months"), (90, "3 months"), (30, "a month"))
ASK_STAGES = (365, 270, 180)


def folder_for(kind: str) -> str:
    return FOLDER_OF.get(kind, "other")


def stage_for(days_left: int) -> int | None:
    """The reminder stage a document is in: the smallest milestone not yet passed, or None if over a year out."""
    if days_left > STAGES[0][0]:
        return None
    hit = [d for d, _ in STAGES if days_left <= d]
    return min(hit) if hit else None
TEXT_SUFFIXES = (".txt", ".md")
LINK_TTL = timedelta(minutes=10)
REQUEST_TTL = timedelta(hours=24)
MAX_FILE = 50 * 1024 * 1024

SCHEMA = """
create table if not exists documents(
  id text primary key, title text not null, kind text not null, tier text not null, added_at text not null,
  ext text not null, sha256 text not null unique, size int not null, fields text not null default '{}',
  expires_on text, issuer text, number_hint text);
create virtual table if not exists doc_text using fts5(id unindexed, title, body);
create table if not exists people(
  id text primary key, name text not null, relation text not null, aliases text not null default '[]',
  added_at text not null);
create table if not exists expiry_seen(
  doc_id text not null, stage int not null, seen_at text not null, primary key(doc_id, stage));
create table if not exists releases(
  id text primary key, doc_id text not null references documents(id), purpose text not null,
  requested_by text not null, status text not null, created_at text not null, decided_at text,
  token_sha256 text, link_expires_at text, downloaded_at text);
"""


class VaultError(RuntimeError):
    pass


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Document:
    id: str
    title: str
    kind: str
    tier: str
    added_at: str
    ext: str
    sha256: str
    size: int
    fields: dict
    expires_on: str | None
    issuer: str | None
    number_hint: str | None
    person: str = ME
    filed_via: str = "manual"

    @property
    def folder(self) -> str:
        return folder_for(self.kind)

    def public(self) -> dict:
        """What the local model may see: never the full number or the file itself."""
        return {"id": self.id, "title": self.title, "kind": self.kind, "tier": self.tier, "added": self.added_at[:10],
                "expires_on": self.expires_on, "issuer": self.issuer, "number_hint": self.number_hint,
                "fields": self.fields, "file_type": self.ext.lstrip("."), "person": self.person,
                "folder": FOLDER_LABEL[self.folder]}


@dataclass(frozen=True)
class Person:
    id: str
    name: str
    relation: str
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class Release:
    id: str
    doc_id: str
    purpose: str
    requested_by: str
    status: str
    created_at: str
    decided_at: str | None
    token_sha256: str | None
    link_expires_at: str | None
    downloaded_at: str | None


OCR_MAX_CHARS = 200_000


def extract_text(path: Path, data: bytes, ocr=None) -> str:
    """Text for search. Photos and scanned PDFs (no text layer) use on-device OCR when available."""
    suffix = path.suffix.lower()
    if suffix in TEXT_SUFFIXES:
        return data.decode("utf-8", errors="replace")
    text = ""
    if suffix == ".pdf":
        from ..pdf import PdfError, read_pdf

        try:  # text layer first (hidden white/invisible text dropped), OCR only for scans
            return read_pdf(data, ocr=ocr).text
        except PdfError:  # malformed or locked PDFs are stored, just not indexed
            return ""
    if not text.strip() and ocr is not None and suffix in IMAGE_SUFFIXES:
        try:
            text = strip_invisible(ocr(data, suffix), OCR_MAX_CHARS)
        except Exception:  # noqa: BLE001 - OCR is best-effort; the file is still stored
            text = ""
    return text


class Vault:
    def __init__(self, settings: Settings, now=_now, ocr=...):
        self.settings = settings
        self.ocr = default_engine() if ocr is ... else ocr  # callable(bytes, suffix) -> text, or None
        self.root = settings.data_dir / "documents"
        self.files = self.root / "vault"
        self.files.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db_path = self.root / "documents.db"
        self.recipients_path = self.root / "recipients.txt"
        self.audit = AuditLog(settings.audit_log_path)
        self.now = now
        new = not self.db_path.exists()
        with self.conn() as c:
            c.executescript(SCHEMA)
            cols = {r[1] for r in c.execute("pragma table_info(documents)")}
            if "person" not in cols:
                c.execute(f"alter table documents add column person text not null default '{ME}'")
            if "filed_via" not in cols:
                c.execute("alter table documents add column filed_via text not null default 'manual'")
            c.execute("insert or ignore into people values(?,?,?,?,?)", (ME, "", "me", "[]", "1970-01-01"))
        if new:
            os.chmod(self.db_path, 0o600)

    @contextmanager
    def conn(self):
        c = db.connect(self.db_path, timeout=10)
        try:
            with c:
                yield c
        finally:
            c.close()

    # ------------------------------------------------------------------ keys
    def init_key(self) -> str:
        """Create the vault key pair. Returns the private key ONCE, for the paper key sheet."""
        from pyrage import x25519

        from ..broker.secrets import get_secret, set_secret

        if get_secret(self.settings, VAULT_IDENTITY):
            raise VaultError("a vault key already exists; replacing it would make existing documents unreadable")
        ident = x25519.Identity.generate()
        set_secret(self.settings, VAULT_IDENTITY, str(ident))
        self.recipients_path.write_text(f"# vault key (Keychain)\n{ident.to_public()}\n")
        os.chmod(self.recipients_path, 0o600)
        return str(ident)

    def _recipients(self):
        from pyrage import x25519

        if not self.recipients_path.exists():
            raise VaultError("no vault key yet: run `lares docs init-key`")
        lines = [ln.strip() for ln in self.recipients_path.read_text().splitlines()]
        recips = [x25519.Recipient.from_str(ln) for ln in lines if ln.startswith("age1") and not ln.startswith("age1se")]
        if not recips:
            raise VaultError("recipients.txt has no age1… recipient")
        return recips

    def _identity(self):
        from pyrage import x25519

        from ..broker.secrets import get_secret

        secret = get_secret(self.settings, VAULT_IDENTITY)
        if not secret:
            raise VaultError("vault key not found in the Keychain")
        return x25519.Identity.from_str(secret)

    # ------------------------------------------------------------------ add
    def add(self, path: Path, kind: str, title: str | None = None, mrz: str | None = None,
            expires_on: date | None = None, issuer: str | None = None, number: str | None = None,
            today: date | None = None, person: str = ME, filed_via: str = "manual") -> Document:
        import pyrage

        if kind not in (*T3_KINDS, *T2_KINDS):
            raise VaultError(f"kind must be one of: {', '.join((*T3_KINDS, *T2_KINDS))}")
        if person not in self.person_ids():
            raise VaultError("unknown person; add them on the Vault page first")
        data = path.read_bytes()
        if len(data) > MAX_FILE:
            raise VaultError("file larger than 50 MB")
        digest = hashlib.sha256(data).hexdigest()
        tier = "T3" if kind in T3_KINDS else "T2"
        fields: dict = {}
        ocr_text = None
        if not mrz and kind == "passport" and self.ocr and (path.suffix.lower() in IMAGE_SUFFIXES
                                                            or path.suffix.lower() == ".pdf"):
            ocr_text = extract_text(path, data, self.ocr)  # read the MRZ; this text is never stored (T3)
            found = find_mrz(ocr_text)
            if found:
                try:
                    parse_td3(found, today)
                    mrz = found
                except MRZError:
                    mrz = None  # check digits failed: don't trust an OCR misread
        if mrz:
            try:
                p = parse_td3(mrz, today)
            except MRZError as exc:
                raise VaultError(str(exc)) from exc
            expires_on, issuer, number = p.expiry_date, p.issuing_state, p.number
            fields = {"nationality": p.nationality, "issue_country": p.issuing_state, "mrz_verified": True,
                      "mrz_source": "ocr" if ocr_text is not None else "typed"}
            if person == ME and filed_via != "manual":  # the passport's own name says whose it is
                person = self.match_person(f"{p.given_names} {p.surname}") or person
        hint = ("•" * max(0, len(number) - 3) + number[-3:]) if number else None
        doc_id = "d_" + secrets.token_hex(6)
        blob = pyrage.encrypt(data, self._recipients())
        target = self._path(doc_id, person, kind)
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(blob)
        text = extract_text(path, data, self.ocr) if tier == "T2" else ""
        clean_title = clean_untrusted(title or path.stem, 120)
        try:
            with self.conn() as c:
                c.execute("insert into documents(id, title, kind, tier, added_at, ext, sha256, size, fields, "
                          "expires_on, issuer, number_hint, person, filed_via) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                              doc_id, clean_title, kind, tier, self.now().isoformat(timespec="seconds"),
                              path.suffix.lower() or ".bin", digest, len(data), json.dumps(fields),
                              expires_on.isoformat() if expires_on else None, issuer, hint, person, filed_via))
                if text:
                    c.execute("insert into doc_text values(?,?,?)", (doc_id, clean_title, text))
        except db.IntegrityError as exc:
            target.unlink()
            raise VaultError("this exact file is already in the vault") from exc
        self.audit.append("vault", "document_added", doc_id=doc_id, kind=kind, tier=tier, size=len(data),
                          indexed=bool(text), mrz=fields.get("mrz_source"), person=person, via=filed_via)
        return self.get(doc_id)

    # ------------------------------------------------------------------ files, people, folders
    def _path(self, doc_id: str, person: str, kind: str) -> Path:
        return self.files / person / folder_for(kind) / f"{doc_id}.age"

    def _file(self, d: Document) -> Path:
        p = self._path(d.id, d.person, d.kind)
        legacy = self.files / f"{d.id}.age"  # documents added before folders
        return p if p.exists() or not legacy.exists() else legacy

    def people(self) -> list[Person]:
        with self.conn() as c:
            rows = c.execute("select * from people order by id != ?, added_at, name", (ME,)).fetchall()
        return [Person(r["id"], r["name"], r["relation"], tuple(json.loads(r["aliases"]))) for r in rows]

    def person_ids(self) -> set[str]:
        return {p.id for p in self.people()}

    def person_name(self, pid: str) -> str:
        for p in self.people():
            if p.id == pid:
                return "You" if p.id == ME else p.name
        return pid

    def add_person(self, name: str, relation: str, aliases: list[str] | None = None) -> Person:
        import re

        name = " ".join(clean_untrusted(name, 60).split())
        if not name:
            raise VaultError("give a name")
        if relation not in RELATIONS or relation == "me":
            raise VaultError("pick how they're related to you")
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:24] or "person"
        pid, n = slug, 2
        while pid in self.person_ids() or pid == ME:
            pid, n = f"{slug}-{n}", n + 1
        al = [" ".join(clean_untrusted(a, 60).split()) for a in (aliases or []) if a.strip()][:5]
        with self.conn() as c:
            c.execute("insert into people values(?,?,?,?,?)", (pid, name, relation, json.dumps(al),
                                                               self.now().isoformat(timespec="seconds")))
        self.audit.append("vault", "person_added", person=pid, relation=relation)
        return Person(pid, name, relation, tuple(al))

    def set_my_name(self, name: str, aliases: list[str] | None = None) -> None:
        name = " ".join(clean_untrusted(name, 60).split())
        al = [" ".join(clean_untrusted(a, 60).split()) for a in (aliases or []) if a.strip()][:5]
        with self.conn() as c:
            c.execute("update people set name=?, aliases=? where id=?", (name, json.dumps(al), ME))

    def remove_person(self, pid: str) -> None:
        if pid == ME:
            raise VaultError("you can't remove yourself")
        if any(d.person == pid for d in self.list()):
            raise VaultError("move or remove their documents first")
        with self.conn() as c:
            c.execute("delete from people where id=?", (pid,))
        self.audit.append("vault", "person_removed", person=pid)

    def match_person(self, text: str) -> str | None:
        """Whose document this is, from names printed in it. Code only: every part of a name must appear."""
        import re

        words = set(re.findall(r"[a-z]+", text.lower()))
        best, best_n = None, 0
        for p in self.people():
            for nm in (p.name, *p.aliases):
                parts = [w for w in re.findall(r"[a-z]+", nm.lower()) if len(w) > 1]
                if len(parts) >= 2 and all(w in words for w in parts) and len(parts) > best_n:
                    best, best_n = p.id, len(parts)
        return best

    def refile(self, doc_id: str, *, person: str | None = None, kind: str | None = None, title: str | None = None,
               expires_on: date | None | str = "keep") -> Document:
        """Change whose it is, its kind (and so its folder), title or expiry; the encrypted file moves with it."""
        d = self.get(doc_id)
        person = person or d.person
        kind = kind or d.kind
        if person not in self.person_ids():
            raise VaultError("unknown person")
        if kind not in (*T3_KINDS, *T2_KINDS):
            raise VaultError("unknown kind")
        if (kind in T3_KINDS) != (d.tier == "T3"):
            raise VaultError("identity documents and other documents can't swap kinds (identity keeps no text)")
        old, new = self._file(d), self._path(d.id, person, kind)
        if old != new:
            new.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            old.rename(new)
        exp = d.expires_on if expires_on == "keep" else (expires_on.isoformat() if expires_on else None)
        t = clean_untrusted(title, 120) if title else d.title
        with self.conn() as c:
            c.execute("update documents set person=?, kind=?, title=?, expires_on=?, filed_via=? where id=?",
                      (person, kind, t, exp, "checked", doc_id))
        self.audit.append("vault", "document_refiled", doc_id=doc_id, person=person, kind=kind)
        return self.get(doc_id)

    # ------------------------------------------------------------------ expiry reminders
    def reminders(self, today: date) -> list[dict]:
        """Documents in a reminder stage: 12/9/6 months until marked seen, then always from 3 months."""
        with self.conn() as c:
            seen = {(r["doc_id"], r["stage"]) for r in c.execute("select doc_id, stage from expiry_seen")}
        out = []
        for d in self.list():
            if not d.expires_on:
                continue
            left = (date.fromisoformat(d.expires_on) - today).days
            stage = stage_for(left)
            if stage is None or (stage in ASK_STAGES and (d.id, stage) in seen):
                continue
            out.append({"doc": d, "days_left": left, "stage": stage, "stage_label": dict(STAGES)[stage],
                        "dismissable": stage in ASK_STAGES})
        return sorted(out, key=lambda r: r["days_left"])

    def mark_seen(self, doc_id: str, stage: int) -> None:
        if stage not in ASK_STAGES:
            raise VaultError("that reminder stays until the document is renewed")
        self.get(doc_id)
        with self.conn() as c:
            c.execute("insert or ignore into expiry_seen values(?,?,?)",
                      (doc_id, stage, self.now().isoformat(timespec="seconds")))

    # ------------------------------------------------------------------ read
    def _doc(self, r) -> Document:
        return Document(**{**dict(r), "fields": json.loads(r["fields"])})

    def get(self, doc_id: str) -> Document:
        with self.conn() as c:
            r = c.execute("select * from documents where id=?", (doc_id,)).fetchone()
        if not r:
            raise VaultError(f"no document {doc_id}")
        return self._doc(r)

    def list(self, kind: str | None = None, person: str | None = None) -> list[Document]:
        with self.conn() as c:
            rows = c.execute("select * from documents where (? is null or kind=?) and (? is null or person=?) "
                             "order by added_at desc", (kind, kind, person, person)).fetchall()
        return [self._doc(r) for r in rows]

    def expiring(self, today: date, days: int = 180) -> list[Document]:
        limit = (today + timedelta(days=days)).isoformat()
        return [d for d in self.list() if d.expires_on and d.expires_on <= limit]

    def search(self, query: str, limit: int = 8) -> list[dict]:
        terms = [t for t in "".join(ch if ch.isalnum() else " " for ch in query).split() if len(t) > 1][:8]
        if not terms:
            return []
        fts = " OR ".join(f'"{t}"' for t in terms)
        with self.conn() as c:
            rows = c.execute("""select d.id, d.title, d.kind, snippet(doc_text, 2, '[', ']', '…', 16) as snip
                                from doc_text join documents d on d.id = doc_text.id
                                where doc_text match ? order by rank limit ?""", (fts, limit)).fetchall()
        return [{"id": r["id"], "title": r["title"], "kind": r["kind"], "snippet": clean_untrusted(r["snip"], 300)}
                for r in rows]

    def find(self, query: str, person: str | None = None, limit: int = 5) -> list[tuple[Document, int]]:
        """Documents that match what the owner asked for, best first: words in the title, the kind ("license",
        "transcript"), the person ("mom", a name), the folder, and the text of non-identity documents. Code only."""
        q = query.lower()
        plain = re.findall(r"[a-z0-9]+", q)
        words = [w for w in plain if len(w) > 1 and w not in _STOP]
        people = {p.id: p for p in self.people()}
        want: set[str] = set()
        for pid, p in people.items():
            if pid == ME:
                continue
            names = [p.name.lower(), *[a.lower() for a in p.aliases]] if p.name else []
            if any(n and n.split()[0] in plain for n in names) or \
                    any(w in _RELATION_WORDS.get(p.relation, (p.relation,)) for w in plain):
                want.add(pid)
        if person:
            want = {person}
        elif not want and any(w in ("my", "mine") for w in plain):
            want = {ME}
        text_hits = {r["id"]: 1 for r in self.search(query, 20)} if words else {}
        scored = []
        for d in self.list():
            if want and d.person not in want:
                continue
            hay = f"{d.title} {KIND_LABELS.get(d.kind, d.kind)} {d.kind.replace('_', ' ')} " \
                  f"{FOLDER_LABEL.get(d.folder, '')} {' '.join(_KIND_WORDS.get(d.kind, ()))}".lower()
            score = sum(3 for w in words if re.search(rf"\b{re.escape(w)}", hay))
            score += 2 * text_hits.get(d.id, 0)
            if want:
                score += 1
            if score:
                scored.append((d, score))
        scored.sort(key=lambda x: (-x[1], x[0].title))
        return scored[:max(1, min(limit, 10))]

    def text(self, doc_id: str, max_chars: int = 4000) -> str:
        doc = self.get(doc_id)
        if doc.tier == "T3":
            raise VaultError("identity documents have no readable text; request a release instead")
        with self.conn() as c:
            r = c.execute("select body from doc_text where id=?", (doc_id,)).fetchone()
        return clean_untrusted(r["body"] if r else "", max_chars)

    def decrypt(self, doc_id: str) -> bytes:
        import pyrage

        return pyrage.decrypt(self._file(self.get(doc_id)).read_bytes(), [self._identity()])

    # ------------------------------------------------------------------ releases
    def _release(self, r) -> Release:
        return Release(**dict(r))

    def request_release(self, doc_id: str, purpose: str, requested_by: str) -> Release:
        self.get(doc_id)
        rid = "r_" + secrets.token_hex(6)
        with self.conn() as c:
            c.execute("insert into releases(id, doc_id, purpose, requested_by, status, created_at) values(?,?,?,?,?,?)",
                      (rid, doc_id, clean_untrusted(purpose, 200) or "(no reason given)", requested_by, "pending",
                       self.now().isoformat(timespec="seconds")))
        self.audit.append("vault", "release_requested", release_id=rid, doc_id=doc_id, requested_by=requested_by)
        return self.get_release(rid)

    def get_release(self, rid: str) -> Release:
        with self.conn() as c:
            r = c.execute("select * from releases where id=?", (rid,)).fetchone()
        if not r:
            raise VaultError(f"no release request {rid}")
        return self._release(r)

    def releases(self, status: str | None = None) -> list[Release]:
        cutoff = (self.now() - REQUEST_TTL).isoformat(timespec="seconds")
        with self.conn() as c:
            c.execute("update releases set status='expired' where status='pending' and created_at < ?", (cutoff,))
            rows = c.execute("select * from releases where (? is null or status=?) order by created_at desc limit 50",
                             (status, status)).fetchall()
        return [self._release(r) for r in rows]

    def approve_release(self, rid: str, approver: str) -> str:
        """Caller must already have verified the one-time code. Returns the single-use token."""
        token = secrets.token_urlsafe(32)
        expires = (self.now() + LINK_TTL).isoformat(timespec="seconds")
        self.releases()  # expire stale requests first
        with self.conn() as c:
            cur = c.execute("""update releases set status='approved', decided_at=?, token_sha256=?, link_expires_at=?
                               where id=? and status='pending'""",
                            (self.now().isoformat(timespec="seconds"), hashlib.sha256(token.encode()).hexdigest(),
                             expires, rid))
        if cur.rowcount != 1:
            raise VaultError("request is no longer pending")
        self.audit.append("vault", "release_approved", release_id=rid, approver=approver)
        return token

    def reject_release(self, rid: str, approver: str) -> None:
        with self.conn() as c:
            c.execute("update releases set status='rejected', decided_at=? where id=? and status='pending'",
                      (self.now().isoformat(timespec="seconds"), rid))
        self.audit.append("vault", "release_rejected", release_id=rid, approver=approver)

    def redeem(self, token: str) -> tuple[Document, bytes]:
        """Single use: the first valid redemption consumes the link."""
        digest = hashlib.sha256(token.encode()).hexdigest()
        now = self.now().isoformat(timespec="seconds")
        with self.conn() as c:
            r = c.execute("select * from releases where token_sha256=?", (digest,)).fetchone()
            if not r or r["status"] != "approved" or r["link_expires_at"] < now:
                raise VaultError("link expired, already used, or invalid")
            cur = c.execute("update releases set status='downloaded', downloaded_at=? where id=? and status='approved'",
                            (now, r["id"]))
            if cur.rowcount != 1:
                raise VaultError("link already used")
        doc = self.get(r["doc_id"])
        data = self.decrypt(doc.id)
        if hashlib.sha256(data).hexdigest() != doc.sha256:
            raise VaultError("integrity check failed")
        self.audit.append("vault", "release_downloaded", release_id=r["id"], doc_id=doc.id)
        return doc, data
