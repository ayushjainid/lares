"""Quick capture from the iPhone (iOS Shortcuts) into Lares.

POST /api/capture on the approvals app, reached over `tailscale serve` only, with
`Authorization: Bearer <capture token>` (Keychain item "capture_token"). JSON body:

  {"kind": "journal", "text": "...", "mood": 1-5, "energy": 1-5, "tags": ["guitar"]}
  {"kind": "interaction", "person": "<alias in people.toml>", "how": "call|message|coffee|dinner|date|visit|other",
   "energy": -2..2}
  {"kind": "practice", "hobby": "guitar", "minutes": 1-600, "focus": "...", "quality": 1-5, "bpm": 20-400}
  {"kind": "note", "text": "..."}   -> appended to the inbox for later (untrusted; never acted on)

Everything stays on the Mac. Text is stripped of invisible characters and stored as data; nothing
captured here is executed or sent anywhere. The audit log records the kind and sizes, never text.
"""

from __future__ import annotations

import json
import secrets
import time
from collections import deque
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path

from starlette.requests import Request
from starlette.responses import JSONResponse

from .audit import AuditLog
from .config import Settings
from .textsafe import clean_untrusted, strip_invisible

CAPTURE_TOKEN = "capture_token"  # noqa: S105 (Keychain item name, not a secret)
MAX_BODY = 16 * 1024
RATE_PER_HOUR = 120
HOW = {"call", "message", "coffee", "dinner", "date", "visit", "other"}


class CaptureError(ValueError):
    pass


def _int(body: dict, key: str, lo: int, hi: int, required: bool = False) -> int | None:
    v = body.get(key)
    if v is None or v == "":
        if required:
            raise CaptureError(f"{key} is required")
        return None
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise CaptureError(f"{key} must be a whole number") from None
    if not lo <= n <= hi:
        raise CaptureError(f"{key} must be {lo}-{hi}")
    return n


def _text(body: dict, key: str, max_len: int, required: bool = True) -> str | None:
    v = body.get(key)
    if v is None or (isinstance(v, str) and not v.strip()):
        if required:
            raise CaptureError(f"{key} is required")
        return None
    if not isinstance(v, str):
        raise CaptureError(f"{key} must be text")
    out = strip_invisible(v, max_len + 1).strip()
    if len(out) > max_len:
        raise CaptureError(f"{key} is longer than {max_len} characters")
    return out


def inbox_path(settings: Settings, day: date) -> Path:
    return settings.data_dir / "inbox" / f"{day.isoformat()}.md"


def save(settings: Settings, body: dict, today: date, now: datetime) -> dict:
    """Validate and store one capture. Returns a small receipt (no echo of the text)."""
    if not isinstance(body, dict):
        raise CaptureError("expected a JSON object")
    kind = body.get("kind")
    if kind == "journal":
        from .lifestyle import journal as J

        text = _text(body, "text", 8000)
        tags = body.get("tags") or []
        if isinstance(tags, str):
            tags = [t for t in tags.replace(",", " ").split() if t]
        if not isinstance(tags, list) or len(tags) > 8:
            raise CaptureError("tags must be a list of up to 8 words")
        path = J.append_entry(settings.journal_dir, today, text, _int(body, "mood", 1, 5),
                              _int(body, "energy", 1, 5), [str(t)[:30] for t in tags], now)
        return {"saved": "journal", "file": path.name, "chars": len(text)}
    if kind == "interaction":
        from .lifestyle import wellbeing as W
        from .lifestyle.store import LifestyleStore

        how = body.get("how")
        if how not in HOW:
            raise CaptureError(f"how must be one of {', '.join(sorted(HOW))}")
        who = " ".join(str(body.get("person", "")).split()).lower()
        aliases = {p.alias.lower() for p in W.load_people(settings.people_path)} if settings.people_path.exists() else set()
        if who not in aliases:
            raise CaptureError("unknown person: add them to people.toml first")
        LifestyleStore(settings.lifestyle_db_path).log_interaction(today.isoformat(), who, how,
                                                                    _int(body, "energy", -2, 2))
        return {"saved": "interaction", "person": who, "how": how}
    if kind == "practice":
        from .lifestyle.store import LifestyleStore

        hobby = clean_untrusted(_text(body, "hobby", 30), 30).lower()
        minutes = _int(body, "minutes", 1, 600, required=True)
        focus = _text(body, "focus", 60, required=False)
        added = LifestyleStore(settings.lifestyle_db_path).add_practice(
            today.isoformat(), hobby, minutes, clean_untrusted(focus, 60) if focus else None,
            _int(body, "quality", 1, 5), _int(body, "bpm", 20, 400), "shortcut")
        return {"saved": "practice" if added else "duplicate", "hobby": hobby, "minutes": minutes}
    if kind == "note":
        text = _text(body, "text", 2000)
        p = inbox_path(settings, today)
        p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        quoted = "\n".join("> " + line for line in text.splitlines())
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(f"\n## {now.strftime('%H:%M')} (captured note, untrusted)\n{quoted}\n")
        return {"saved": "note", "file": p.name, "chars": len(text)}
    raise CaptureError("kind must be journal, interaction, practice or note")


def make_route(settings: Settings, token: str | None, owner: Callable[[Request], str | None],
               today: Callable[[], date], now: Callable[[], datetime]):
    audit = AuditLog(settings.audit_log_path)
    recent: deque[float] = deque()

    async def capture(request: Request):
        if not token:
            return JSONResponse({"error": "capture is not set up (lares capture set-token)"}, status_code=503)
        auth = request.headers.get("authorization", "")
        if not secrets.compare_digest(auth.encode(), f"Bearer {token}".encode()) or owner(request) is None:
            audit.append("capture", "capture_refused", reason="auth")
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if "application/json" not in request.headers.get("content-type", ""):
            return JSONResponse({"error": "send JSON (Content-Type: application/json)"}, status_code=415)
        t = time.monotonic()
        while recent and t - recent[0] > 3600:
            recent.popleft()
        if len(recent) >= RATE_PER_HOUR:
            return JSONResponse({"error": "too many captures this hour"}, status_code=429)
        body = await request.body()
        if len(body) > MAX_BODY:
            return JSONResponse({"error": "too large"}, status_code=413)
        try:
            receipt = save(settings, json.loads(body), today(), now())
        except (CaptureError, json.JSONDecodeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        recent.append(t)
        audit.append("capture", "captured", kind=receipt["saved"], chars=receipt.get("chars"))
        return JSONResponse({"ok": True, **receipt})

    return capture


def inbox(settings: Settings, days: int = 14, today: date | None = None) -> list[tuple[str, str]]:
    """Recent inbox files (name, text) for review on the Mac."""
    d = settings.data_dir / "inbox"
    if not d.is_dir():
        return []
    files = sorted(d.glob("*.md"), reverse=True)[:days]
    return [(f.stem, f.read_text(encoding="utf-8")) for f in files]
