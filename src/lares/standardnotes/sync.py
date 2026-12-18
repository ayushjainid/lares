"""Two-way journal sync with a dedicated, journal-only Standard Notes account.

Scope, in layers:
1. The account itself. Lares signs in to an account that holds only your journal; your main
   Standard Notes account, its password and its notes never reach Lares.
2. The tag. Inside that account, only notes in the configured tag (default "journal") are
   decrypted; every other note is skipped without being decrypted.
3. Direction. `[standardnotes] pull` and `push` switch each direction on or off.

Rules: Lares never deletes or empties anything in Standard Notes. If a note was changed both
here and there since the last sync, neither side is overwritten; it's reported as a conflict.
Pulled text is untrusted (it may contain instructions) and is cleaned before it's written.
The audit log gets counts only.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid as uuidlib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from ..audit import AuditLog
from ..config import Settings
from ..textsafe import strip_invisible
from . import crypto as C
from .client import Session, SNAuthError, SNError, StandardNotesClient

SESSION_ENTRY = "standardnotes_session"  # Keychain entry name
MARKER = "org.lares"
DAY_FILE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.md$")
PULLED_FILE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.sn-([0-9a-f]{8})\.md$")
MAX_TEXT = 100_000

SCHEMA = """
create table if not exists sn_items(
  uuid text primary key, role text not null, local_name text not null, local_sha text not null,
  remote_ts integer, deleted_remotely int not null default 0);
"""


@dataclass
class SyncResult:
    scoped_notes: int = 0
    skipped_out_of_scope: int = 0
    pulled: int = 0
    updated_from_remote: int = 0
    removed_local_mirrors: int = 0
    pushed_new: int = 0
    pushed_updates: int = 0
    conflicts: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def counts(self) -> dict:
        return {k: (len(v) if isinstance(v, list) else v) for k, v in self.__dict__.items()}


# ------------------------------------------------------------------ session in the Keychain
def save_session(settings: Settings, email: str, master_key: str, s: Session, set_secret) -> None:
    set_secret(settings, SESSION_ENTRY, json.dumps({"email": email, "master_key": master_key, **s.__dict__}))


def load_session(settings: Settings, get_secret) -> tuple[str, str, Session]:
    raw = get_secret(settings, SESSION_ENTRY)
    if not raw:
        raise SNAuthError("not signed in: run `lares journal sn-login` with your journal-only account")
    d = json.loads(raw)
    return d["email"], d["master_key"], Session(d["access_token"], d["refresh_token"], int(d["access_expiration"]),
                                                int(d["refresh_expiration"]))


def login(settings: Settings, client: StandardNotesClient, email: str, password: str, set_secret,
          mfa_code: str | None = None) -> None:
    kp, verifier = client.login_params(email, mfa_code)
    root = C.derive_root_key(password, kp["identifier"], kp["pw_nonce"])
    session = client.login(email, root.server_password, verifier)
    save_session(settings, email, root.master_key, session, set_secret)


# ------------------------------------------------------------------ helpers
def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _db(settings: Settings):
    from ..lifestyle.store import LifestyleStore

    store = LifestyleStore(settings.lifestyle_db_path)
    with store.conn() as c:
        c.executescript(SCHEMA)
    return store


def _download_all(client: StandardNotesClient, token: str) -> tuple[list[dict], str | None]:
    items, cursor, sync_token = [], None, None
    for _ in range(200):  # a journal account is small; this bounds a misbehaving server
        body = client.sync(token, [], cursor_token=cursor)
        items += [i for i in body.get("retrieved_items", []) if isinstance(i, dict)]
        sync_token = body.get("sync_token") or sync_token
        cursor = body.get("cursor_token")
        if not cursor:
            return items, sync_token
    raise SNError("Standard Notes kept paging; stopped")


def _local_day(created_at: str, tz) -> str:
    try:
        return datetime.fromisoformat(created_at.replace("Z", "+00:00")).astimezone(tz).date().isoformat()
    except (ValueError, AttributeError):
        return "1970-01-01"


def _pulled_file_text(content: dict) -> str:
    title = strip_invisible(str(content.get("title", "")), 200).replace("\n", " ").strip()
    body = strip_invisible(str(content.get("text", "")), MAX_TEXT).strip()
    head = "---\ntags: [standardnotes]\nsource: standardnotes (untrusted text)\n---\n\n"
    return head + (f"# {title}\n\n" if title else "") + body + "\n"


def _payload(item: dict) -> dict:
    return {k: v for k, v in item.items() if v is not None}


# ------------------------------------------------------------------ the sync
def run(settings: Settings, client: StandardNotesClient, now: datetime, get_secret, set_secret,
        audit: AuditLog | None = None) -> SyncResult:
    cfg = settings.standardnotes
    res = SyncResult()
    email, master, session = load_session(settings, get_secret)
    now_ms = int(now.timestamp() * 1000)
    if session.access_expiration < now_ms + 60_000:
        if session.refresh_expiration < now_ms:
            raise SNAuthError("the Standard Notes session expired: run `lares journal sn-login` again")
        session = client.refresh(session)
        save_session(settings, email, master, session, set_secret)

    try:
        items, sync_token = _download_all(client, session.access_token)
    except SNAuthError:
        session = client.refresh(session)
        save_session(settings, email, master, session, set_secret)
        items, sync_token = _download_all(client, session.access_token)

    live = [i for i in items if not i.get("deleted")]
    by_uuid = {i["uuid"]: i for i in items if i.get("uuid")}

    # items keys: decrypted with the master key, held in memory only
    keys: dict[str, str] = {}
    default_key: str | None = None
    for i in live:
        if i.get("content_type") == "SN|ItemsKey":
            try:
                k = C.decrypt_item(i, master)
            except C.SNCryptoError:
                res.errors.append("an items key couldn't be decrypted (password changed? sign in again)")
                continue
            if isinstance(k.get("itemsKey"), str) and re.fullmatch(r"[0-9a-f]{64}", k["itemsKey"]):
                keys[i["uuid"]] = k["itemsKey"]
                if k.get("isDefault") or default_key is None:
                    default_key = i["uuid"]

    def dec(i: dict) -> dict | None:
        k = keys.get(i.get("items_key_id") or "")
        if not k:
            return None
        try:
            return C.decrypt_item(i, k)
        except C.SNCryptoError:
            return None

    # the scope tag
    tags = []
    for i in live:
        if i.get("content_type") == "Tag":
            c = dec(i)
            if c and str(c.get("title", "")).strip().casefold() == cfg.tag.casefold():
                tags.append((i, c))
    tags.sort(key=lambda t: str(t[0].get("created_at", "")))
    scope_tag, scope_content = tags[0] if tags else (None, None)
    in_scope: set[str] = set()
    for _i, c in tags:
        for ref in c.get("references", []) or []:
            if isinstance(ref, dict) and ref.get("content_type") == "Note" and isinstance(ref.get("uuid"), str):
                in_scope.add(ref["uuid"])

    notes: dict[str, dict] = {}
    for i in live:
        if i.get("content_type") != "Note":
            continue
        if i["uuid"] not in in_scope:
            res.skipped_out_of_scope += 1  # never decrypted
            continue
        c = dec(i)
        if c is None:
            res.errors.append("a journal note couldn't be decrypted")
            continue
        notes[i["uuid"]] = c
    res.scoped_notes = len(notes)

    store = _db(settings)
    jdir = settings.journal_dir
    tz = now.tzinfo
    with store.conn() as db:
        rows = {r["uuid"]: dict(r) for r in db.execute("select * from sn_items")}

    pushes: list[dict] = []
    new_refs: list[str] = []

    with store.conn() as db:
        # ---------------------------------------------------------- pull (notes written in Standard Notes)
        if cfg.pull:
            for u, c in notes.items():
                item = by_uuid[u]
                if isinstance(c.get("appData"), dict) and MARKER in c["appData"]:
                    continue  # ours; handled below
                day = _local_day(str(item.get("created_at", "")), tz)
                name = f"{day}.sn-{u.replace('-', '')[:8].lower()}.md"
                text = _pulled_file_text(c)
                path = jdir / day[:4] / name
                row = rows.get(u)
                if row and row["local_sha"] == _sha(text) and path.exists():
                    continue
                path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                path.write_text(text, encoding="utf-8")
                path.chmod(0o600)
                db.execute("insert or replace into sn_items(uuid, role, local_name, local_sha, remote_ts) values(?,?,?,?,?)",
                           (u, "pulled", f"{day[:4]}/{name}", _sha(text), item.get("updated_at_timestamp")))
                if row:
                    res.updated_from_remote += 1
                else:
                    res.pulled += 1
            for u, row in rows.items():  # untagged or deleted there -> drop our mirror copy (never theirs)
                if row["role"] == "pulled" and u not in notes:
                    (jdir / row["local_name"]).unlink(missing_ok=True)
                    db.execute("delete from sn_items where uuid=?", (u,))
                    res.removed_local_mirrors += 1

        # ---------------------------------------------------------- push (Lares journal days)
        if cfg.push:
            if default_key is None:
                res.errors.append("no items key in the account; open it once in the Standard Notes app")
            else:
                mine = {row["local_name"]: (u, row) for u, row in rows.items() if row["role"] == "pushed"}
                for path in sorted(jdir.glob("*/*.md")):
                    if not DAY_FILE.match(path.name):
                        continue
                    rel = f"{path.parent.name}/{path.name}"
                    text = path.read_text(encoding="utf-8", errors="replace")[:MAX_TEXT]
                    sha = _sha(text)
                    day = path.name[:10]
                    if rel in mine:
                        u, row = mine[rel]
                        remote = by_uuid.get(u)
                        if remote is None or remote.get("deleted") or row["deleted_remotely"]:
                            db.execute("update sn_items set deleted_remotely=1 where uuid=?", (u,))
                            continue  # you deleted it in Standard Notes; respect that
                        remote_changed = remote.get("updated_at_timestamp") != row["remote_ts"]
                        local_changed = sha != row["local_sha"]
                        c = notes.get(u)
                        if remote_changed and c is not None and not local_changed:
                            # edited in Standard Notes only: bring the edit home
                            new = strip_invisible(str(c.get("text", "")), MAX_TEXT)
                            path.write_text(new, encoding="utf-8")
                            db.execute("update sn_items set local_sha=?, remote_ts=? where uuid=?",
                                       (_sha(new), remote.get("updated_at_timestamp"), u))
                            res.updated_from_remote += 1
                            continue
                        if not local_changed:
                            continue
                        if remote_changed or c is None:
                            res.conflicts.append(day)
                            continue
                        content = {**c, "title": f"Journal · {day}", "text": text}
                        enc = C.encrypt_item(u, "Note", content, keys[default_key], default_key)
                        pushes.append(_payload({**enc, "created_at": remote.get("created_at"),
                                                "updated_at": remote.get("updated_at"),
                                                "updated_at_timestamp": remote.get("updated_at_timestamp")}))
                        db.execute("update sn_items set local_sha=? where uuid=?", (sha, u))
                        res.pushed_updates += 1
                    else:
                        u = str(uuidlib.uuid4())
                        content = {"title": f"Journal · {day}", "text": text, "references": [],
                                   "appData": {MARKER: {"day": day}}}
                        pushes.append(_payload(C.encrypt_item(u, "Note", content, keys[default_key], default_key)))
                        db.execute("insert into sn_items(uuid, role, local_name, local_sha, remote_ts) values(?,?,?,?,?)",
                                   (u, "pushed", rel, sha, None))
                        new_refs.append(u)
                        res.pushed_new += 1
                if new_refs:
                    refs = [{"uuid": u, "content_type": "Note"} for u in new_refs]
                    if scope_tag is None:
                        tag_uuid = str(uuidlib.uuid4())
                        tag_content = {"title": cfg.tag, "references": refs}
                        pushes.append(_payload(C.encrypt_item(tag_uuid, "Tag", tag_content, keys[default_key], default_key)))
                    else:
                        tag_content = {**scope_content, "references": list(scope_content.get("references") or []) + refs}
                        enc = C.encrypt_item(scope_tag["uuid"], "Tag", tag_content, keys[default_key], default_key)
                        pushes.append(_payload({**enc, "created_at": scope_tag.get("created_at"),
                                                "updated_at": scope_tag.get("updated_at"),
                                                "updated_at_timestamp": scope_tag.get("updated_at_timestamp")}))

        if pushes:
            body = client.sync(session.access_token, pushes, sync_token=sync_token)
            for s in body.get("saved_items", []) or []:
                if isinstance(s, dict) and s.get("uuid"):
                    db.execute("update sn_items set remote_ts=? where uuid=?", (s.get("updated_at_timestamp"), s["uuid"]))
            for cf in body.get("conflicts", []) or []:
                server = (cf or {}).get("server_item") or (cf or {}).get("unsaved_item") or {}
                u = server.get("uuid")
                if u:  # let the next run retry from the server's copy
                    db.execute("update sn_items set local_sha='' where uuid=?", (u,))
                res.conflicts.append("server")

    if audit is not None:
        audit.append("standardnotes", "journal_synced", **res.counts())
    return res


def status(settings: Settings, get_secret) -> dict:
    try:
        email, _m, s = load_session(settings, get_secret)
    except SNAuthError:
        return {"signed_in": False}
    store = _db(settings)
    with store.conn() as c:
        counts = dict(c.execute("select role, count(*) from sn_items group by role").fetchall())
    return {"signed_in": True, "account": email.split("@")[0][:2] + "…@" + email.split("@")[-1],
            "session_expires_ms": s.refresh_expiration, "pushed_days": counts.get("pushed", 0),
            "pulled_notes": counts.get("pulled", 0)}


def local_path(settings: Settings, rel: str) -> Path:
    return settings.journal_dir / rel
