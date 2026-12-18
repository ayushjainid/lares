"""Files you attach in chat: PDFs, images and text files, read on this Mac.

- The type is decided from the file's first bytes, not its name.
- PDFs: text layer (hidden text dropped), Apple's on-device OCR for scans. Only the text is kept.
- Images: kept (readable only by you) so a local vision model can look at them; on-device OCR text
  too. HEIC isn't accepted (Safari normally sends iPhone photos as JPEG).
- Text, Markdown, CSV and JSON: read as UTF-8.
Everything extracted is untrusted text and private, like the journal.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..textsafe import clean_untrusted, strip_invisible

TEXT_SUFFIXES = {".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".log"}
MAX_TEXT = 200_000


class FileRefused(ValueError):
    pass


@dataclass
class Extracted:
    name: str
    kind: str  # pdf | image | text
    text: str
    pages: int
    keep_bytes: bool
    suffix: str


def _sniff(data: bytes) -> str | None:
    if data.startswith(b"%PDF-"):
        return "pdf"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[4:12] in (b"ftypheic", b"ftypheix", b"ftypmif1", b"ftyphevc"):
        return "heic"
    return None


def extract(name: str, data: bytes, ocr=None) -> Extracted:
    clean_name = clean_untrusted(name, 120).replace("/", "_") or "file"
    suffix = ("." + clean_name.rsplit(".", 1)[-1].lower()) if "." in clean_name else ""
    if not data:
        raise FileRefused("that file is empty")
    kind = _sniff(data)
    if kind == "pdf":
        from ..pdf import PdfError, read_pdf

        try:
            doc = read_pdf(data, ocr=ocr)
        except PdfError as exc:
            raise FileRefused(f"couldn't read that PDF: {exc}") from None
        return Extracted(clean_name, "pdf", strip_invisible(doc.text, MAX_TEXT), len(doc.pages), False, ".pdf")
    if kind == "heic":
        raise FileRefused("HEIC photos aren't supported yet; share the photo as JPEG")
    if kind in ("png", "jpg", "webp", "gif"):
        text = ""
        if ocr is not None:
            try:
                text = strip_invisible(ocr(data, "." + kind), MAX_TEXT)
            except Exception:  # noqa: BLE001 - OCR is a bonus; the image itself still goes to a vision model
                text = ""
        return Extracted(clean_name, "image", text, 1, True, "." + kind)
    if suffix in TEXT_SUFFIXES:
        try:
            raw = data.decode("utf-8")
        except UnicodeDecodeError:
            raise FileRefused("that text file isn't UTF-8") from None
        return Extracted(clean_name, "text", strip_invisible(raw, MAX_TEXT), 1, False, suffix)
    raise FileRefused("Lares chat reads PDFs, images (PNG, JPEG, WebP, GIF) and text files (txt, md, csv, json)")
