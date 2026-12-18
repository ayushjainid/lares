"""Setup without the manual: drop folders, one run that files them, and a checklist of what's left.

Drop folders (all inside the data folder; the Setup page uploads into them too):
    finance/inbox/            bank and card statements (CSV or PDF)
    documents/inbox/          passports, insurance cards, lab reports, leases, receipts
    wardrobe/inbox/           photos of clothes
    relationships/inbox/      a contacts export (.vcf) for birthdays

`run_inbox` files everything (statements -> ledger, documents -> vault, photos -> proposed
wardrobe items), then asks the local model to guess categories still missing. It runs every 15
minutes from launchd and right after an upload. Results keep only file names and counts.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path

from .config import Settings
from .textsafe import clean_untrusted

LAST = "inbox_last.json"
WARDROBE_SUFFIXES = {".jpg", ".jpeg", ".png", ".heic", ".heif"}
UPLOAD_KINDS = {  # form value -> (folder under the data dir, allowed suffixes, max bytes)
    "statement": ("finance/inbox", {".csv", ".pdf"}, 10 * 1024 * 1024),
    "document": ("documents/inbox", {".pdf", ".jpg", ".jpeg", ".png", ".heic", ".heif", ".tif", ".tiff"},
                 25 * 1024 * 1024),
    "clothes": ("wardrobe/inbox", WARDROBE_SUFFIXES, 25 * 1024 * 1024),
    "contacts": ("relationships/inbox", {".vcf"}, 5 * 1024 * 1024),
}


@dataclass
class InboxRun:
    at: str
    statements: list[dict] = field(default_factory=list)
    documents: list[dict] = field(default_factory=list)
    clothes: list[str] = field(default_factory=list)
    guessed: int = 0
    flagged: int = 0


def _ocr():
    from .documents import ocr

    return ocr.default_engine()


def wardrobe_inbox(settings: Settings) -> Path:
    return settings.wardrobe_path.parent / "inbox"


def run_inbox(settings: Settings, today: date, now: datetime, ask=None, ocr=..., vision=None) -> InboxRun:
    from .finance import batch, statements
    from .localmodel import asker

    ask = ask if ask is not None else asker(settings)
    ocr = _ocr() if ocr is ... else ocr
    run = InboxRun(at=now.isoformat(timespec="seconds"))
    if statements.pending(settings):
        run.statements = [asdict(r) for r in statements.process_inbox(settings, today, ask, ocr)]
    from .documents import inbox as docs

    if docs.pending(settings):
        run.documents = [asdict(r) for r in docs.process_inbox(settings, today, ask, ocr)]
    photos = sorted(p for p in wardrobe_inbox(settings).glob("*") if p.suffix.lower() in WARDROBE_SUFFIXES) \
        if wardrobe_inbox(settings).is_dir() else []
    if photos:
        run.clothes = _wardrobe(settings, photos, vision)
    _record(settings, run, now)
    if settings.ledger_path.exists() and settings.finance.auto_categorize:
        run.guessed, run.flagged = batch.guess_pending(settings.ledger_path, settings.imports_dir, settings.finance_dir,
                                                       ask, settings.finance.accept_confidence)
    path = settings.data_dir / LAST
    if run.statements or run.documents or run.clothes or run.guessed or run.flagged or not path.exists():
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(run), indent=1), encoding="utf-8")
        tmp.replace(path)
    return run


def _record(settings: Settings, run: InboxRun, now: datetime) -> None:
    """Every file ends as done, needs review or failed (see joblog)."""
    from . import joblog as J

    def setup_issue(err: str) -> bool:  # not the file's fault: don't count attempts or park it
        return err.startswith("set up") or "no local model" in err or "needs the local model" in err

    for r in run.statements:
        if r.get("error") and setup_issue(r["error"]):
            J.record(settings, "statements", r["file"], J.REVIEW, r["error"], now)
        elif r.get("error"):
            J.record(settings, "statements", r["file"], J.FAILED, r["error"], now)
        elif r.get("review"):
            J.record(settings, "statements", r["file"], J.REVIEW, f"{r['review']} purchases to categorize", now)
        else:
            J.record(settings, "statements", r["file"], J.DONE, f"{r.get('new', 0)} new", now)
    for r in run.documents:
        if r.get("error", "").startswith("already in the vault"):
            J.record(settings, "documents", r["file"], J.DONE, r["error"], now)
        elif r.get("error") and setup_issue(r["error"]):
            J.record(settings, "documents", r["file"], J.REVIEW, r["error"], now)
        elif r.get("error"):
            J.record(settings, "documents", r["file"], J.FAILED, r["error"], now)
        else:
            J.record(settings, "documents", r["file"], J.DONE, f"filed as {r.get('kind') or 'document'}", now)


def _wardrobe(settings: Settings, photos: list[Path], vision) -> list[str]:
    from .lifestyle import wardrobe_photos as W

    if vision is None:
        if not settings.wardrobe.vision_model:
            return [f"{clean_untrusted(p.name, 60)}: waiting (set [wardrobe] vision_model)" for p in photos]
        vision = W.LocalVision(settings.wardrobe.vision_model, settings.wardrobe.ollama_url)
    out = []
    done = wardrobe_inbox(settings) / ".done"
    done.mkdir(parents=True, exist_ok=True, mode=0o700)
    for name, msg in W.import_photos(photos, settings.wardrobe_path, vision):
        out.append(f"{clean_untrusted(name, 60)}: {msg}")
    for p in photos:
        if p.exists():
            shutil.move(str(p), done / p.name)
    return out


def last_run(settings: Settings) -> dict:
    try:
        return json.loads((settings.data_dir / LAST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_upload(settings: Settings, kind: str, filename: str, data: bytes, subfolder: str | None = None) -> Path:
    if kind not in UPLOAD_KINDS:
        raise ValueError("pick what kind of file this is")
    folder, suffixes, limit = UPLOAD_KINDS[kind]
    name = Path(clean_untrusted(filename, 120)).name
    safe = "".join(c if c.isalnum() or c in "._- " else "_" for c in name).strip(" .") or "upload"
    if Path(safe).suffix.lower() not in suffixes:
        raise ValueError(f"{kind}: use " + ", ".join(sorted(suffixes)))
    if len(data) > limit:
        raise ValueError(f"{kind}: larger than {limit // (1024 * 1024)} MB")
    if not data:
        raise ValueError("that file is empty")
    d = settings.data_dir / folder
    if subfolder:  # a person's inbox (documents/inbox/<person id>/); the caller checks the id
        if not subfolder.replace("-", "").isalnum():
            raise ValueError("unknown person")
        d = d / subfolder
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    target, n = d / safe, 2
    while target.exists():
        target = d / f"{Path(safe).stem}-{n}{Path(safe).suffix}"
        n += 1
    target.write_bytes(data)
    target.chmod(0o600)
    return target


# ---- checklist -----------------------------------------------------------------------------------

@dataclass
class Step:
    key: str
    title: str
    done: bool
    detail: str
    action: str = ""  # a link on this site
    command: str = ""  # or one command to run on the Mac
    optional: bool = False


def checklist(settings: Settings, today: date, service_states=None, model_names=None) -> list[Step]:
    from .finance import batch
    from .finance.ledger import Ledger

    steps: list[Step] = []
    want = settings.finance.model or settings.chat.default_model
    names = set(model_names or [])
    steps.append(Step("model", "Local model ready", want in names or f"{want}:latest" in names,
                      f"{want} answers chat and reads your statements" if want in names
                      else f"{want} isn't installed in Ollama yet", command="see docs/SETUP.md section 3"))
    states = dict(service_states or [])
    down = [k for k, v in states.items() if not v.startswith("running") and "last exit 0" not in v]
    steps.append(Step("services", "Background services", bool(states) and not down,
                      "running" if states and not down else ("not installed" if not states else f"{len(down)} stopped"),
                      command="uv run lares services install"))
    from .broker.secrets import get_secret

    try:
        totp = bool(get_secret(settings, "approval_totp_secret"))
    except Exception:  # noqa: BLE001
        totp = False
    steps.append(Step("approvals", "Approval code", totp, "a one-time code guards anything that leaves the Mac",
                      command="uv run lares broker setup-totp"))
    led = Ledger.load(settings.ledger_path) if settings.ledger_path.exists() else None
    imported = bool(led and any((t.entry.meta or {}).get("lares_id") for t in led.transactions))
    steps.append(Step("statements", "Bank and card statements", imported,
                      "imported" if imported else "drop CSV or PDF statements, or connect SimpleFIN",
                      action="/setup#add"))
    if led is not None:
        from .finance import setup as FS

        sugg = FS.suggestions(led, today, settings.finance_dir) if imported else []
        steps.append(Step("money", "Budgets, cards and debts", imported and not sugg,
                          f"{len(sugg)} suggestion(s) from your transactions" if sugg else
                          ("set" if imported else "after your first import"), action="/finance/setup"))
        groups = batch.pending_groups(led, settings.finance_dir)
        steps.append(Step("review", "Categories", imported and not groups,
                          f"{sum(g.count for g in groups)} transaction(s) from {len(groups)} merchant(s) to confirm"
                          if groups else ("all categorized" if imported else "after your first import"),
                          action="/finance/review"))
    vault = (settings.data_dir / "documents" / "recipients.txt").exists()
    steps.append(Step("vault", "Document vault", vault, "encrypted on this Mac" if vault else "not set up",
                      command="uv run lares docs init-key"))
    from .documents.inbox import pending as docs_pending

    waiting = len(docs_pending(settings))
    steps.append(Step("documents", "Documents", vault and waiting == 0,
                      f"{waiting} waiting to be filed" if waiting else "drop passports, insurance cards, lab reports",
                      action="/setup#add", optional=True))
    from . import suggest

    try:
        pend = suggest.collect(settings, today)
    except Exception:  # noqa: BLE001 - a broken file shows on its own page
        pend = []
    steps.append(Step("suggestions", "Checkups, people and food", not pend,
                      f"{len(pend)} suggestion(s) to confirm" if pend else "nothing waiting", action="/setup#suggest",
                      optional=True))
    steps.append(Step("backup", "Backups", bool(settings.backup.repositories),
                      "on" if settings.backup.repositories else "not set up", command="see docs/SETUP.md section 9"))
    steps.append(Step("phone", "Phone access", bool(settings.approval.extra_allowed_hosts),
                      "via Tailscale" if settings.approval.extra_allowed_hosts else "not set up",
                      command="see docs/SETUP.md section 2", optional=True))
    steps.append(Step("email", "Email receipts and bills", settings.email.enabled,
                      "on" if settings.email.enabled else "off", command="see docs/SETUP.md section 38", optional=True))
    return steps
