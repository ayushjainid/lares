"""Checks on the local model setup, for `lares status`: Ollama's version, which engine runs the chat
model and at what context size, and whether a model changed since you last tested it.

Pinning: `lares chat pin-models` records the digest of each model Lares uses (chat, fast, embeddings,
learning) after you've run the golden and injection evals on them. If `ollama pull` or `ollama create`
later changes one, status says so, so a new model never goes into use untested. Loopback only.
"""

from __future__ import annotations

import json
import platform
from collections.abc import Callable
from pathlib import Path

from ..config import Settings
from .status import Check

# Ollama releases older than this have a published flaw in how they load model files (reported in 2026);
# raise this when a new advisory says so.
MIN_OLLAMA = (0, 17, 1)

Fetch = Callable[[str, str, dict | None], dict]  # (method, path, body) -> JSON from Ollama on this Mac


def ollama_fetch(base_url: str = "http://127.0.0.1:11434", timeout: float = 5) -> Fetch:
    import httpx

    from ..chat.models import Ollama

    Ollama(base_url)  # refuses anything but loopback
    client = httpx.Client(timeout=timeout, follow_redirects=False)

    def fetch(method: str, path: str, body: dict | None = None) -> dict:
        r = client.request(method, base_url.rstrip("/") + path, json=body)
        r.raise_for_status()
        return r.json()

    return fetch


def _version(v: str) -> tuple[int, ...]:
    out = []
    for part in v.split("-")[0].split(".")[:3]:
        out.append(int("".join(ch for ch in part if ch.isdigit()) or 0))
    return tuple(out + [0] * (3 - len(out)))


def models_in_use(settings: Settings) -> list[str]:
    names = [settings.chat.default_model, settings.chat.fast_model, settings.chat.learn_model, settings.semantic.model]
    return sorted({n.removesuffix(":latest") for n in names if n})


def _pins_path(settings: Settings) -> Path:
    return settings.data_dir / "eval" / "model_digests.json"


def digests(fetch: Fetch) -> dict[str, str]:
    return {str(m.get("name") or m.get("model")).removesuffix(":latest"): str(m.get("digest") or "")
            for m in fetch("GET", "/api/tags", None).get("models") or []}


def pin(settings: Settings, fetch: Fetch) -> dict[str, str]:
    have = digests(fetch)
    pins = {n: have[n] for n in models_in_use(settings) if n in have}
    p = _pins_path(settings)
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    p.write_text(json.dumps(pins, indent=2, sort_keys=True) + "\n")
    p.chmod(0o600)
    return pins


def checks(settings: Settings, fetch: Fetch | None, apple_silicon: bool | None = None) -> list[Check]:
    if fetch is None:
        return []
    try:
        version = str(fetch("GET", "/api/version", None).get("version") or "")
        loaded = fetch("GET", "/api/ps", None).get("models") or []
        have = digests(fetch)
    except Exception:  # noqa: BLE001 - Ollama stopped or unreachable
        return [Check("ollama", "warn", "Ollama isn't answering on this Mac: chat and search by meaning are off")]
    out = []
    floor = ".".join(map(str, MIN_OLLAMA))
    if version and _version(version) < MIN_OLLAMA:
        out.append(Check("ollama_version", "alert", f"Ollama {version} is older than {floor}, which fixed a flaw "
                                                    "in loading model files: update it (brew upgrade ollama)"))
    else:
        out.append(Check("ollama_version", "ok", f"Ollama {version or 'version unknown'}"))

    want = settings.chat.default_model.removesuffix(":latest")
    run = next((m for m in loaded if str(m.get("name") or "").removesuffix(":latest") == want), None)
    apple = platform.machine() == "arm64" and platform.system() == "Darwin" if apple_silicon is None else apple_silicon
    if run is None:
        out.append(Check("model_engine", "off", f"{want} isn't loaded right now (engine checked when it is)"))
    else:
        runner, ctx = str(run.get("runner") or "unknown"), int(run.get("context_length") or 0)
        if apple and runner != "mlx":
            out.append(Check("model_engine", "warn", f"{want} runs on the {runner} engine, not MLX: on Apple chips "
                                                     "an MLX build (a tag ending in -nvfp4 or -mlx) is faster"))
        elif ctx > settings.chat.num_ctx * 2:
            out.append(Check("model_engine", "warn", f"{want} is loaded with a {ctx:,}-token context, far above "
                                                     f"[chat] num_ctx {settings.chat.num_ctx:,}: it uses extra memory"))
        else:
            out.append(Check("model_engine", "ok", f"{want} on the {runner} engine, {ctx:,}-token context"))

    missing = [n for n in models_in_use(settings) if n not in have]
    if missing:
        out.append(Check("models_missing", "warn", f"Not installed: {', '.join(missing)} (ollama pull / ollama create)"))
    p = _pins_path(settings)
    if not p.exists():
        out.append(Check("model_pins", "off", "Models not pinned: run the evals, then `lares chat pin-models`"))
    else:
        try:
            pins = json.loads(p.read_text())
        except ValueError:
            pins = {}
        changed = [n for n, d in pins.items() if n in have and have[n] != d]
        unpinned = [n for n in models_in_use(settings) if n in have and n not in pins]
        if changed:
            out.append(Check("model_pins", "warn", f"Changed since you tested them: {', '.join(changed)}. Run "
                                                   "`lares dev golden` and `lares dev redteam`, then pin again"))
        elif unpinned:
            out.append(Check("model_pins", "warn", f"Not tested and pinned yet: {', '.join(unpinned)}"))
        else:
            out.append(Check("model_pins", "ok", f"{len(pins)} model(s) unchanged since you tested them"))
    return out
