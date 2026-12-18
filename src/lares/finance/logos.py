"""Bank and card logos from files on this Mac. Nothing is looked up online.

Put an image in `<finance dir>/logos/` named after a word in the account, e.g. `chase.svg` for
`Liabilities:CreditCard:Chase` or `amex.png` for `Liabilities:Amex:Gold`. A logo service would learn
which banks you use, so Lares never fetches one; you add the files yourself.
"""

from __future__ import annotations

import re
from pathlib import Path

LOGO_DIR = "logos"
EXTS = (".svg", ".png", ".webp", ".jpg", ".jpeg")
MAX_BYTES = 512 * 1024
NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}\.(?:svg|png|webp|jpe?g)")
TYPES = {".svg": "image/svg+xml", ".png": "image/png", ".webp": "image/webp", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}

_dir: Path | None = None
_cache: tuple[float, dict[str, str]] | None = None


def configure(finance_dir: Path | None) -> None:
    global _dir, _cache
    _dir = Path(finance_dir) / LOGO_DIR if finance_dir else None
    _cache = None


def _files() -> dict[str, str]:
    """stem -> file name, for valid logo files; re-read when the folder changes."""
    global _cache
    if _dir is None or not _dir.is_dir():
        return {}
    stamp = _dir.stat().st_mtime
    if _cache and _cache[0] == stamp:
        return _cache[1]
    found = {}
    for p in sorted(_dir.iterdir()):
        name = p.name.lower()
        if NAME_RE.fullmatch(name) and p.is_file() and not p.is_symlink() and p.stat().st_size <= MAX_BYTES:
            found.setdefault(p.stem.lower(), p.name)
    _cache = (stamp, found)
    return found


def _words(account: str) -> list[str]:
    parts = account.split(":")[1:]
    out = []
    for seg in reversed(parts):  # most specific first: Liabilities:Card:Chase:Sapphire -> sapphire, chase, card
        w = re.sub(r"[^a-z0-9]", "", seg.lower())
        if w:
            out.append(w)
        out += [x for x in re.split(r"[^a-z0-9]+", re.sub(r"([a-z])([A-Z])", r"\1-\2", seg).lower()) if x and x != w]
    return out


def logo_url(account: str) -> str | None:
    files = _files()
    if not files:
        return None
    for w in _words(account):
        if w in files:
            return f"/finance/icon/{files[w]}"
    return None


def read(name: str) -> tuple[bytes, str] | None:
    """The bytes and type of one logo file, or None. Only plain files directly in the logos folder."""
    if _dir is None or not NAME_RE.fullmatch(name.lower()):
        return None
    files = {v: v for v in _files().values()}
    if name not in files:
        return None
    path = _dir / name
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if len(data) > MAX_BYTES:
        return None
    return data, TYPES[path.suffix.lower()]
