"""On-device text recognition with Apple's Vision framework (nothing leaves the Mac).

Used for photos and scanned PDFs added to the vault, so they become searchable, and to read a
passport's machine-readable zone (MRZ) automatically: an MRZ is accepted only if all of its
check digits pass, so OCR mistakes can't silently become wrong expiry dates or numbers.
OCR text is untrusted (a scanned letter can say anything); callers clean it before storing.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Callable

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".tif", ".tiff", ".gif", ".bmp", ".webp"}
MAX_PAGES = 20
MRZ_LINE = re.compile(r"^[A-Z0-9<]{44}$")


class OCRUnavailable(RuntimeError):
    pass


def available() -> bool:
    if sys.platform != "darwin":
        return False
    try:
        import Quartz  # noqa: F401
        import Vision  # noqa: F401
    except ImportError:
        return False
    return True


def _cg_images(data: bytes, suffix: str):  # pragma: no cover - macOS only, exercised by the macos-marked test
    import Quartz
    from Foundation import NSData

    nsdata = NSData.dataWithBytes_length_(data, len(data))
    if suffix == ".pdf":
        doc = Quartz.CGPDFDocumentCreateWithProvider(Quartz.CGDataProviderCreateWithCFData(nsdata))
        if doc is None:
            return
        for i in range(1, min(Quartz.CGPDFDocumentGetNumberOfPages(doc), MAX_PAGES) + 1):
            page = Quartz.CGPDFDocumentGetPage(doc, i)
            box = Quartz.CGPDFPageGetBoxRect(page, Quartz.kCGPDFMediaBox)
            scale = 2.0
            w, h = int(box.size.width * scale), int(box.size.height * scale)
            ctx = Quartz.CGBitmapContextCreate(None, w, h, 8, 0, Quartz.CGColorSpaceCreateDeviceRGB(),
                                               Quartz.kCGImageAlphaPremultipliedLast)
            Quartz.CGContextSetRGBFillColor(ctx, 1, 1, 1, 1)
            Quartz.CGContextFillRect(ctx, Quartz.CGRectMake(0, 0, w, h))
            Quartz.CGContextScaleCTM(ctx, scale, scale)
            Quartz.CGContextDrawPDFPage(ctx, page)
            yield Quartz.CGBitmapContextCreateImage(ctx)
    else:
        src = Quartz.CGImageSourceCreateWithData(nsdata, None)
        if src is not None and Quartz.CGImageSourceGetCount(src):
            yield Quartz.CGImageSourceCreateImageAtIndex(src, 0, None)


def recognize_cgimage(img) -> list[str]:  # pragma: no cover - macOS only
    import Vision

    req = Vision.VNRecognizeTextRequest.alloc().init()
    req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    req.setUsesLanguageCorrection_(False)  # documents are full of codes; "correcting" them breaks MRZs
    handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(img, None)
    ok, _err = handler.performRequests_error_([req], None)
    if not ok:
        return []
    found = []
    for obs in req.results() or []:
        cand = obs.topCandidates_(1)
        if cand:
            box = obs.boundingBox()
            found.append((-round(box.origin.y, 2), box.origin.x, str(cand[0].string())))
    return [t for _, _, t in sorted(found)]  # top to bottom, left to right


def recognize(data: bytes, suffix: str) -> str:
    """All text found in an image or the first pages of a PDF, top to bottom."""
    if not available():
        raise OCRUnavailable("on-device OCR needs macOS with pyobjc-framework-Vision")
    lines: list[str] = []
    for img in _cg_images(data, suffix.lower()):  # pragma: no cover - macOS only
        lines += recognize_cgimage(img)
    return "\n".join(lines)


def find_mrz(text: str) -> str | None:
    """Two consecutive TD3 lines (44 chars, line 1 starts with P), after fixing common OCR slips."""
    lines = []
    for raw in text.splitlines():
        s = re.sub(r"\s", "", raw).upper().replace("«", "<<").replace("‹", "<").replace("〈", "<")
        lines.append(s)
    for a, b in zip(lines, lines[1:], strict=False):
        if a.startswith("P") and MRZ_LINE.match(a) and MRZ_LINE.match(b):
            return a + "\n" + b
    return None


def default_engine() -> Callable[[bytes, str], str] | None:
    return recognize if available() else None
