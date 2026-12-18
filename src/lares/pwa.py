"""Add to Home Screen: a web app manifest and plain icons drawn in code (no image files, nothing fetched).

No service worker: personal pages are never cached on the phone, so Lares still needs the Mac to show
anything, and nothing is left behind if the phone is lost.
"""

from __future__ import annotations

import json
import struct
import zlib
from functools import lru_cache

BG = (31, 92, 78)  # deep green, the Money colour family
FG = (250, 247, 240)
SIZES = (180, 192, 512)


def manifest(name: str = "Lares") -> str:
    return json.dumps({
        "name": name, "short_name": name, "start_url": "/", "scope": "/", "display": "standalone",
        "background_color": "#faf7f0", "theme_color": "#1f5c4e",
        "icons": [{"src": f"/static/icon-{s}.png", "sizes": f"{s}x{s}", "type": "image/png",
                   "purpose": "any maskable"} for s in SIZES[1:]],
        "shortcuts": [{"name": "Log something", "url": "/log"}, {"name": "Today", "url": "/"}],
    })


def _png(w: int, h: int, rows: list[bytes]) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    raw = b"".join(b"\x00" + r for r in rows)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


@lru_cache(maxsize=4)
def icon(size: int) -> bytes:
    """A ring with a dot: the 'now' marker from the Today day line."""
    if size not in SIZES:
        raise ValueError("unknown icon size")
    c = (size - 1) / 2
    outer, inner, dot = size * 0.30, size * 0.22, size * 0.09
    rows = []
    for y in range(size):
        row = bytearray()
        for x in range(size):
            d = ((x - c) ** 2 + (y - c) ** 2) ** 0.5
            on = inner <= d <= outer or d <= dot
            row += bytes(FG if on else BG)
        rows.append(bytes(row))
    return _png(size, size, rows)
