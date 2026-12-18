"""Keys for iPhone Shortcuts: log by voice and send files from the share sheet, over your tailnet.

A request must come through Tailscale as the owner AND carry a key made on Settings. Keys are shown once;
only their SHA-256 is stored, and each can be revoked. A spoken note becomes the same confirm card as the
Log page (nothing is saved until you tap Save, and splits still wait for your code). A shared file lands in
the drop folder and is filed by the usual 15-minute job.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from datetime import datetime
from pathlib import Path

from .config import Settings

KEYS = "shortcut_keys.json"
PREFIX = "lsk_"
MAX_KEYS = 5
PER_MINUTE = 20
_recent: list[float] = []


def _path(s: Settings) -> Path:
    return s.data_dir / KEYS


def _load(s: Settings) -> list[dict]:
    try:
        return json.loads(_path(s).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def _save(s: Settings, keys: list[dict]) -> None:
    p = _path(s)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(keys, indent=1), encoding="utf-8")
    tmp.chmod(0o600)
    tmp.replace(p)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def keys(s: Settings) -> list[dict]:
    return [{"id": k["id"], "label": k["label"], "created": k["created"], "used": k.get("used", "")} for k in _load(s)]


def create(s: Settings, label: str, now: datetime) -> str:
    have = _load(s)
    if len(have) >= MAX_KEYS:
        raise ValueError(f"at most {MAX_KEYS} keys; revoke one first")
    token = PREFIX + secrets.token_urlsafe(24)
    clean = "".join(c for c in (label or "iPhone") if c.isalnum() or c in " -'")[:30].strip() or "iPhone"
    have.append({"id": secrets.token_hex(4), "label": clean, "hash": _hash(token),
                 "created": now.isoformat(timespec="minutes")})
    _save(s, have)
    return token


def revoke(s: Settings, kid: str) -> bool:
    have = _load(s)
    left = [k for k in have if k["id"] != kid]
    _save(s, left)
    return len(left) < len(have)


def check(s: Settings, header: str | None, now: datetime) -> bool:
    """True for a valid 'Bearer lsk_…' header; records when the key was last used. Rate limited."""
    tok = (header or "").removeprefix("Bearer ").strip()
    if not tok.startswith(PREFIX) or len(tok) > 80:
        return False
    t = time.monotonic()
    _recent[:] = [x for x in _recent if t - x < 60]
    if len(_recent) >= PER_MINUTE:
        return False
    _recent.append(t)
    have, h, ok = _load(s), _hash(tok), False
    for k in have:
        if secrets.compare_digest(k["hash"], h):
            k["used"], ok = now.isoformat(timespec="minutes"), True
    if ok:
        _save(s, have)
    return ok


def kind_for(filename: str) -> str:
    suffix = Path(filename).suffix.lower()
    return "statement" if suffix == ".csv" else "document"


def settings_card(s: Settings, csrf: str, new_token: str = "") -> str:
    import html

    from . import ui

    E = html.escape
    rows = "".join(f"<li><span class=grow>{E(k['label'])} · made {E(k['created'][:10])}"
                   + (f" · last used {E(k['used'][:10])}" if k["used"] else " · not used yet") + "</span>"
                   f"<form method=post action=/settings/shortcut/revoke><input type=hidden name=csrf value='{E(csrf)}'>"
                   f"<input type=hidden name=id value='{E(k['id'])}'><button class='btn sm'>Revoke</button></form></li>"
                   for k in keys(s))
    fresh = (f"<div class='flash keyshow' role=status><p><strong>Your new key (shown once):</strong></p>"
             f"<p><code class=key>{E(new_token)}</code></p><p class=muted>Paste it into the Shortcut's Authorization "
             "header as <code>Bearer</code> followed by the key. See docs/SETUP.md, section 48.</p></div>") if new_token else ""
    return (f"<section class=card id=shortcuts><span class='tile a-other'>{ui.icon('send', 20)}</span><div class=grow>"
            "<h3>iPhone Shortcuts</h3><p class=muted>Say “log lunch $18” with Siri, or send a PDF or photo from the "
            "share sheet. It works only over your tailnet and with a key from here. Spoken notes open a card to "
            "confirm; files go to the drop folder.</p>" + fresh
            + (f"<ul class='rec keys'>{rows}</ul>" if rows else "")
            + f"<form method=post action=/settings/shortcut class=wact><input type=hidden name=csrf value='{E(csrf)}'>"
              "<label class=sr for=sk-label>Device name</label><input id=sk-label name=label maxlength=30 "
              "placeholder='iPhone'><button class='btn primary sm'>Make a key</button></form></div></section>")
