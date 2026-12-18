"""`lares email sync`: read new messages from the chosen folders into the local store, then sort them."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from ..audit import AuditLog
from ..config import Settings
from .imap import EMAIL_SECRET, IMAPReader, MailError, since
from .store import MailStore, parse


@dataclass
class SyncResult:
    fetched: int = 0
    added: int = 0
    skipped_large: int = 0
    unreadable: int = 0


def reader_from_settings(settings: Settings, folder: str | None = None) -> IMAPReader:
    from ..broker.secrets import get_secret

    cfg = settings.email
    if not cfg.enabled:
        raise MailError("email is off: set [email] enabled = true in config.toml")
    if not cfg.host or not cfg.user:
        raise MailError("set [email] host and user in config.toml")
    password = get_secret(settings, EMAIL_SECRET)
    if not password:
        raise MailError("no app password stored: run `lares email set-password`")
    return IMAPReader(cfg.host, cfg.port, cfg.user, password, folder or cfg.all_folders()[0])


def _key(folder: str, name: str, single: bool) -> str:
    return name if single else f"{name}:{folder}"  # one folder keeps the old keys, so nothing is read twice


def sync(settings: Settings, today: date, now: datetime, reader: IMAPReader | None = None,
         readers: dict[str, IMAPReader] | None = None) -> SyncResult:
    """Read each folder (EXAMINE, BODY.PEEK: nothing on the server changes)."""
    cfg = settings.email
    folders = cfg.all_folders()
    single = len(folders) == 1
    store = MailStore(settings.data_dir)
    audit = AuditLog(settings.audit_log_path)
    res = SyncResult()
    for folder in folders:
        rd = (readers or {}).get(folder) or (reader if single and reader else None) or \
            reader_from_settings(settings, folder)
        k_uid, k_val = _key(folder, "last_uid", single), _key(folder, "uidvalidity", single)
        try:
            validity, msgs, skipped = rd.fetch(since(today, cfg.days), int(store.get_sync(k_uid) or 0),
                                               store.get_sync(k_val), cfg.max_messages)
        except (MailError, OSError) as exc:
            audit.append("email", "email_sync_failed", error=type(exc).__name__)
            raise MailError(str(exc) if isinstance(exc, MailError) else f"couldn't reach the mail server ({exc})") \
                from exc
        res.skipped_large += skipped
        last = int(store.get_sync(k_uid) or 0) if validity == store.get_sync(k_val) else 0
        mine = bool(cfg.sent_folder) and folder == cfg.sent_folder
        for f in msgs:
            res.fetched += 1
            try:
                m = parse(f.raw, me=cfg.user, folder=folder, mine=mine)
            except Exception:  # noqa: BLE001 - one malformed message mustn't stop the sync
                res.unreadable += 1
                continue
            res.added += store.add(m, f.uid, now)
            last = max(last, f.uid)
        store.set_sync(**{k_val: validity, k_uid: str(last)})
    store.set_sync(synced_at=now.isoformat(timespec="seconds"))
    audit.append("email", "email_synced", fetched=res.fetched, added=res.added, skipped_large=res.skipped_large,
                 unreadable=res.unreadable, folders=len(folders))
    return res
