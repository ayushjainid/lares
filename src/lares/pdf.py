"""Read text out of PDFs on this Mac: the text layer first, Apple's on-device OCR only for scans.

- Layout-preserving extraction (pypdf), so results tables keep their columns.
- Text a reader can't see is detected and dropped: runs drawn in white or near-white, in
  invisible render mode (Tr 3), or at a size under 1 pt. That is a common way to hide
  instructions for an AI, or a fake row in a results table. What was dropped is counted.
- Hidden Unicode characters are stripped (textsafe). The text is still untrusted: callers label it.
- Limits: 50 MB, 200 pages, and password-protected PDFs are refused rather than cracked.
Nothing here touches the network.
"""

from __future__ import annotations

import io
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from .textsafe import strip_invisible

MAX_BYTES = 50 * 1024 * 1024
MAX_PAGES = 200
MAX_PAGE_CHARS = 60_000
CELL_SPLIT = re.compile(r"\s{2,}")


class PdfError(ValueError):
    pass


@dataclass
class PdfPage:
    number: int  # 1-based
    text: str  # layout text with hidden runs removed
    hidden: list[str] = field(default_factory=list)  # runs a reader can't see (dropped from text)


@dataclass
class PdfText:
    pages: list[PdfPage]
    ocr_used: bool = False
    truncated: bool = False

    @property
    def text(self) -> str:
        return "\n\n".join(p.text for p in self.pages if p.text.strip())

    @property
    def hidden_runs(self) -> int:
        return sum(len(p.hidden) for p in self.pages)


def _invisible_fill(fill: tuple[float, ...]) -> bool:
    if len(fill) == 4:  # CMYK: white is no ink
        return all(v <= 0.05 for v in fill)
    return bool(fill) and all(v >= 0.95 for v in fill)


def _hidden_runs(page) -> list[str]:
    state = {"fill": (0.0, 0.0, 0.0), "tr": 0}
    hidden: list[str] = []

    def before(op, args, cm, tm):
        try:
            if op == b"rg" and len(args) == 3:
                state["fill"] = tuple(float(a) for a in args)
            elif op == b"g" and args:
                state["fill"] = (float(args[0]),) * 3
            elif op == b"k" and len(args) == 4:
                state["fill"] = tuple(float(a) for a in args)
            elif op in (b"sc", b"scn") and args and all(isinstance(a, (int, float)) for a in args):
                state["fill"] = tuple(float(a) for a in args) if len(args) in (3, 4) else (float(args[0]),) * 3
            elif op == b"Tr" and args:
                state["tr"] = int(args[0])
        except (TypeError, ValueError):
            pass

    def visit(text, cm, tm, font, size):
        t = (text or "").strip()
        if not t:
            return
        try:
            scale = abs(float(tm[0]) * float(cm[0])) or 1.0
        except (TypeError, ValueError, IndexError):
            scale = 1.0
        if _invisible_fill(state["fill"]) or state["tr"] == 3 or (size or 0) * scale < 1.0:
            hidden.append(t)

    try:
        page.extract_text(visitor_operand_before=before, visitor_text=visit)
    except Exception:  # noqa: BLE001 - detection is best effort; the text layer is still read
        return []
    return hidden


def drop_hidden(text: str, hidden: list[str]) -> str:
    """Remove lines made only of hidden runs (cells split on 2+ spaces)."""
    if not hidden:
        return text
    hidden_set = {h.strip() for h in hidden}
    out = []
    for line in text.splitlines():
        cells = [c for c in CELL_SPLIT.split(line.strip()) if c]
        if cells and all(c in hidden_set for c in cells):
            continue
        for h in hidden_set:  # a hidden run sitting inside a visible line
            if len(h) > 3 and h in line:
                line = line.replace(h, " " * len(h))
        out.append(line.rstrip())
    return "\n".join(out)


def read_pdf(data: bytes, ocr: Callable[[bytes, str], str] | None = None, max_pages: int = MAX_PAGES) -> PdfText:
    """Pages of text. ocr: callable(bytes, ".pdf") -> text, used only when there is no text layer."""
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    if len(data) > MAX_BYTES:
        raise PdfError("PDF larger than 50 MB")
    if not data.lstrip()[:5].startswith(b"%PDF"):
        raise PdfError("not a PDF file")
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise PdfError("this PDF is password-protected; save an unlocked copy first")
        pages = list(reader.pages)
    except PdfError:
        raise
    except (PdfReadError, ValueError, KeyError, TypeError) as exc:
        raise PdfError(f"couldn't read this PDF ({type(exc).__name__})") from exc
    out: list[PdfPage] = []
    for n, page in enumerate(pages[:max_pages], 1):
        try:
            raw = page.extract_text(extraction_mode="layout") or ""
        except Exception:  # noqa: BLE001 - layout mode fails on some odd PDFs; fall back to plain
            try:
                raw = page.extract_text() or ""
            except Exception:  # noqa: BLE001
                raw = ""
        hidden = _hidden_runs(page) if raw.strip() else []
        text = strip_invisible(drop_hidden(raw, hidden), MAX_PAGE_CHARS)
        out.append(PdfPage(n, text, hidden))
    result = PdfText(out, truncated=len(pages) > max_pages)
    if not result.text.strip() and ocr is not None:
        try:
            scanned = strip_invisible(ocr(data, ".pdf"), MAX_PAGE_CHARS * 4)
        except Exception:  # noqa: BLE001 - OCR is best effort
            scanned = ""
        if scanned.strip():
            return PdfText([PdfPage(1, scanned)], ocr_used=True, truncated=result.truncated)
    return result
