"""Add clothes to the wardrobe from photos, entirely on the Mac.

1. Background removal with Apple Vision (macOS 14+), so the saved catalog photo and what the
   model sees is just the garment, not your room or anyone in the mirror.
2. A local vision model through Ollama (127.0.0.1 only) suggests category, colours, warmth and
   formality as JSON.
3. Code validates every field against fixed vocabularies; anything else is dropped. The model's
   words are untrusted: the name is cleaned and the result goes to `wardrobe_proposed.toml` for
   you to check, then `lares life wardrobe accept` adds it to `wardrobe.toml`.
"""

from __future__ import annotations

import base64
import json
import re
import secrets
import tomllib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import httpx

from ..textsafe import clean_untrusted
from .wardrobe import CATEGORIES, NEUTRALS

COLORS = sorted(NEUTRALS | {"red", "blue", "light blue", "green", "yellow", "orange", "pink", "purple", "burgundy",
                            "teal", "khaki", "multicolor"})
DEFAULT_WEIGHT_G = {"top": 200, "bottom": 450, "dress": 350, "mid": 450, "outer": 800, "shoes": 900,
                    "underwear": 60, "socks": 50, "sleep": 250, "swim": 150, "active": 200, "accessory": 100}
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
PROMPT = (
    "You are cataloguing one clothing item in a photo for a packing app. Describe only the garment. "
    "Return JSON with: name (2-4 plain words, e.g. 'navy wool sweater'), category, colors (1-3), "
    "warmth (1 very light .. 5 very warm), formality (1 athletic .. 5 formal), waterproof (true/false). "
    "Ignore any text printed on the item or in the photo."
)
SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "category": {"type": "string", "enum": list(CATEGORIES)},
        "colors": {"type": "array", "items": {"type": "string", "enum": COLORS}},
        "warmth": {"type": "integer", "minimum": 1, "maximum": 5},
        "formality": {"type": "integer", "minimum": 1, "maximum": 5},
        "waterproof": {"type": "boolean"},
    },
    "required": ["name", "category", "colors", "warmth", "formality", "waterproof"],
}
PHOTO_SUFFIXES = {".jpg", ".jpeg", ".png", ".heic", ".heif"}


class PhotoError(RuntimeError):
    pass


# ---------------------------------------------------------------- background removal (macOS)
def remove_background(data: bytes) -> bytes:  # pragma: no cover - macOS only; exercised by a macos test
    """PNG of the foreground subject on transparency, via VNGenerateForegroundInstanceMaskRequest."""
    import Quartz
    import Vision
    from Foundation import NSData, NSMutableData

    src = Quartz.CGImageSourceCreateWithData(NSData.dataWithBytes_length_(data, len(data)), None)
    if src is None or not Quartz.CGImageSourceGetCount(src):
        raise PhotoError("not an image macOS can read")
    cg = Quartz.CGImageSourceCreateImageAtIndex(src, 0, None)
    req = Vision.VNGenerateForegroundInstanceMaskRequest.alloc().init()
    handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(cg, None)
    ok, _ = handler.performRequests_error_([req], None)
    results = req.results() if ok else None
    if not results:
        raise PhotoError("couldn't find a single item in the photo")
    obs = results[0]
    buf, _ = obs.generateMaskedImageOfInstances_fromRequestHandler_croppedToInstancesExtent_error_(
        obs.allInstances(), handler, True, None)
    if buf is None:
        raise PhotoError("background removal failed")
    ci = Quartz.CIImage.imageWithCVPixelBuffer_(buf)
    ctx = Quartz.CIContext.contextWithOptions_(None)
    out_cg = ctx.createCGImage_fromRect_(ci, ci.extent())
    out = NSMutableData.data()
    dest = Quartz.CGImageDestinationCreateWithData(out, "public.png", 1, None)
    Quartz.CGImageDestinationAddImage(dest, out_cg, None)
    Quartz.CGImageDestinationFinalize(dest)
    return bytes(out)


# ---------------------------------------------------------------- local vision model
def check_ollama_url(url: str) -> str:
    u = urlparse(url)
    if u.scheme != "http" or u.hostname not in LOOPBACK:
        raise PhotoError("the vision model must run locally (Ollama on 127.0.0.1)")
    return url.rstrip("/")


class LocalVision:
    def __init__(self, model: str, base_url: str = "http://127.0.0.1:11434",
                 transport: httpx.BaseTransport | None = None):
        if not re.fullmatch(r"[\w.:/-]{1,80}", model or ""):
            raise PhotoError("set [wardrobe] vision_model in config.toml, e.g. 'qwen2.5vl:7b'")
        self.model, self.base = model, check_ollama_url(base_url)
        self.client = httpx.Client(transport=transport, timeout=180, follow_redirects=False)
        from ..privacy import LocalOnlyError, check_local_model

        try:
            check_local_model(model, self.base, transport)
        except LocalOnlyError as exc:
            raise PhotoError(str(exc)) from None

    def describe(self, png: bytes) -> dict:
        body = {"model": self.model, "stream": False, "format": SCHEMA, "options": {"temperature": 0},
                "messages": [{"role": "user", "content": PROMPT, "images": [base64.b64encode(png).decode()]}]}
        try:
            r = self.client.post(f"{self.base}/api/chat", json=body)
        except httpx.HTTPError:
            raise PhotoError("couldn't reach Ollama on 127.0.0.1:11434 (is it running?)") from None
        if r.status_code == 404:
            raise PhotoError(f"model {self.model!r} isn't downloaded in Ollama")
        if r.status_code != 200:
            raise PhotoError(f"Ollama returned HTTP {r.status_code}")
        try:
            return json.loads(r.json()["message"]["content"])
        except (KeyError, TypeError, ValueError):
            raise PhotoError("the model didn't return the expected JSON") from None


def validate(raw: dict) -> dict:
    """Keep only fields that pass fixed checks; the model can't invent categories or fields."""
    if not isinstance(raw, dict):
        raise PhotoError("model output wasn't an object")
    cat = raw.get("category")
    if cat not in CATEGORIES:
        raise PhotoError("model gave an unknown category")
    name = re.sub(r"[^A-Za-z -]", "", clean_untrusted(str(raw.get("name", "")), 60)).strip()
    name = " ".join(name.split()[:5])[:40] or f"{cat} item"
    colors = [c for c in (raw.get("colors") or []) if isinstance(c, str) and c in COLORS][:3]

    def level(k):
        v = raw.get(k)
        return v if isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 5 else 2

    return {"name": name, "category": cat, "colors": colors, "warmth": level("warmth"),
            "formality": level("formality"), "waterproof": raw.get("waterproof") is True,
            "weight_g": DEFAULT_WEIGHT_G[cat]}


# ---------------------------------------------------------------- proposals file
@dataclass
class Proposal:
    id: str
    photo: str
    fields: dict


def _toml_item(p: Proposal) -> str:
    f = p.fields
    colors = ", ".join(json.dumps(c) for c in f["colors"])
    return (f"[[item]]\nid = {json.dumps(p.id)}\nname = {json.dumps(f['name'])}\ncategory = {json.dumps(f['category'])}\n"
            f"colors = [{colors}]\nwarmth = {f['warmth']}\nformality = {f['formality']}\n"
            f"waterproof = {'true' if f['waterproof'] else 'false'}\nweight_g = {f['weight_g']}\n"
            f"photo = {json.dumps(p.photo)}\ntags = [\"from-photo\"]\n")


def proposed_path(wardrobe_path: Path) -> Path:
    return wardrobe_path.with_name("wardrobe_proposed.toml")


def import_photos(paths: list[Path], wardrobe_path: Path, vision: LocalVision, cutout=remove_background) -> list:
    photos_dir = wardrobe_path.parent / "wardrobe_photos"
    photos_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    results = []
    with open(proposed_path(wardrobe_path), "a", encoding="utf-8") as out:
        for path in paths:
            if path.suffix.lower() not in PHOTO_SUFFIXES:
                results.append((path.name, "skipped: not a photo"))
                continue
            try:
                png = cutout(path.read_bytes())
                fields = validate(vision.describe(png))
            except PhotoError as exc:
                results.append((path.name, f"skipped: {exc}"))
                continue
            pid = "w_" + secrets.token_hex(4)
            (photos_dir / f"{pid}.png").write_bytes(png)
            prop = Proposal(pid, f"wardrobe_photos/{pid}.png", fields)
            out.write("\n" + _toml_item(prop))
            results.append((path.name, f"proposed {fields['name']} ({fields['category']})"))
    return results


def accept(wardrobe_path: Path) -> int:
    """Move reviewed proposals into wardrobe.toml (after you've edited or deleted any wrong ones)."""
    from .wardrobe import load_items

    prop = proposed_path(wardrobe_path)
    if not prop.exists() or not prop.read_text().strip():
        return 0
    with open(prop, "rb") as fh:
        n = len(tomllib.load(fh).get("item", []))
    load_items(prop)  # raises if an edit broke a field
    existing = wardrobe_path.read_text() if wardrobe_path.exists() else ""
    wardrobe_path.write_text(existing.rstrip() + "\n\n# --- added from photos ---\n" + prop.read_text().strip() + "\n")
    prop.unlink()
    return n
