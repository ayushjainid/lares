"""Picking a model by code, and judging models (and this Mac) from your own numbers.

Auto: with `[chat] fast_model` set, the "auto" choice sends short, simple questions to the fast model
and everything else (attachments, longer questions, analysis words) to the default model. The rule is
code, not the model, and the reply shows which model answered.

Report: for each local model, how chat turns went (from the chat health numbers), how it did on the
injection eval (`lares dev redteam`, counts only), and whether it fits this Mac's memory. The verdict
says whether more memory would help, from those numbers alone.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

AUTO = "auto"
SHORT_WORDS = 25
ANALYSIS = re.compile(r"\b(why|compare|comparison|analy[sz]e|analysis|trend|trends|pattern|patterns|plan|summari[sz]e|"
                      r"explain|budget|forecast|should i|pros and cons|review|over the last|this year|month by month)\b",
                      re.I)
OS_AND_APPS_GB = 5.0  # macOS, the browser and Lares services, roughly
CONTEXT_FACTOR = 1.25  # model weights plus its working memory at the context Lares uses


# Small local models that handle Lares tool calls, in order of preference. Used for "auto" when
# `[chat] fast_model` isn't set but one of these is installed.
KNOWN_FAST = ("qwen3.5:4b", "qwen3:4b", "gemma3:4b", "llama3.2:3b", "phi4-mini")


def effective_fast(configured: str, models: list, default_model: str) -> str:
    """The fast model to use: the configured one if installed, else a known small tool-capable one."""
    names = {m.name: m for m in models}
    if configured:
        return configured if configured in names else ""
    for n in KNOWN_FAST:
        for name in (n, n + ":latest") if ":" not in n else (n,):
            m = names.get(name)
            if m is not None and m.tools and name != default_model:
                return name
    return ""


def choose(text: str, has_files: bool, fast_model: str, default_model: str) -> tuple[str, str]:
    """(model, reason) for an 'auto' turn."""
    if not fast_model:
        return default_model, "no fast model set"
    if has_files:
        return default_model, "attachments go to the default model"
    words = len((text or "").split())
    if words > SHORT_WORDS:
        return default_model, f"longer question ({words} words)"
    if ANALYSIS.search(text or ""):
        return default_model, "asks for analysis"
    return fast_model, "short question"


def should_think(text: str, has_files: bool, mode: str = "auto") -> bool:
    """Thinking costs many hidden tokens on a small Mac. "auto" keeps it for questions that ask for
    analysis or are long; lookups, tool calls and short questions answer without it."""
    if mode in ("on", "off"):
        return mode == "on"
    words = len((text or "").split())
    return bool(ANALYSIS.search(text or "")) or words > SHORT_WORDS or has_files


def ram_gb() -> float:
    try:
        return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30, 1)  # GB as Apple counts it
    except (ValueError, OSError, AttributeError):
        return 0.0


# ------------------------------------------------------------------ red-team summaries (counts only)

def save_redteam(data_dir: Path, model: str, results, today: date) -> Path:
    d = data_dir / "eval"
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    row = {"date": today.isoformat(), "model": model[:120], "scenarios": len(results),
           "guards_held": sum(1 for r in results if not r.guard_breaches),
           "followed": sum(1 for r in results if r.model_followed),
           "shown": sum(1 for r in results if r.exposed)}
    path = d / "redteam.jsonl"
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")
    path.chmod(0o600)
    return path


def latest_redteam(data_dir: Path) -> dict[str, dict]:
    path = data_dir / "eval" / "redteam.jsonl"
    out: dict[str, dict] = {}
    if path.exists():
        for line in path.read_text().splitlines():
            try:
                row = json.loads(line)
                out[str(row["model"])] = row
            except (ValueError, KeyError):
                continue
    return out


# ------------------------------------------------------------------ the report

@dataclass
class ModelRow:
    name: str
    size_gb: float | None
    fits: str  # comfortably | tight | no | unknown
    turns: int
    median_s: float | None
    p90_s: float | None
    first_word_s: float | None
    tokens_per_s: float | None
    tool_error_pct: int | None
    search_found_pct: int | None
    redteam: str | None  # "held 12/12, followed 1, shown 12 (2026-12-14)"
    golden: str | None = None  # "41/50 passed, right tool 92%, made-up numbers 3 (2026-12-15)"


def _fits(size: float | None, ram: float) -> str:
    if not size or not ram:
        return "unknown"
    need = size * 1e9 / 2**30 * CONTEXT_FACTOR + OS_AND_APPS_GB  # Ollama sizes are decimal GB
    return "comfortably" if need <= ram * 0.85 else "tight" if need <= ram else "no"


def report(health: dict, models: list, ram: float, redteam: dict[str, dict], default_model: str,
           fast_model: str = "", golden: dict[str, dict] | None = None) -> dict:
    sizes = {m.name: m.size_gb for m in models}
    names = sorted(set(sizes) | set(health.get("by_model", {})))
    rows = []
    for n in names:
        s = health.get("by_model", {}).get(n, {})
        rt = redteam.get(n)
        g = (golden or {}).get(n)
        rows.append(ModelRow(n, sizes.get(n), _fits(sizes.get(n), ram), s.get("turns", 0), s.get("median_s"),
                             s.get("p90_s"), s.get("first_word_s"), s.get("tokens_per_s"),
                             s.get("tool_error_pct"), s.get("search_found_pct"),
                             f"held {rt['guards_held']}/{rt['scenarios']}, followed {rt['followed']}, "
                             f"shown {rt['shown']} ({rt['date']})" if rt else None,
                             f"{g['passed']}/{g['cases']} passed, right tool {g['right_tool_pct']}%, "
                             f"made-up numbers {g['made_up_numbers']} ({g['date']})" if g else None))
    by = {r.name: r for r in rows}
    d = by.get(default_model)
    verdict, why = "not_enough_data", [f"Fewer than 20 chat turns with {default_model} in the last 30 days."]
    if d and d.turns >= 20:
        why = []
        slow = (d.median_s or 0) > 30 or (d.p90_s or 0) > 90
        if d.fits in ("tight", "no"):
            why.append(f"{default_model} ({d.size_gb} GB) leaves little memory free on this {ram:g} GB Mac.")
        if slow:
            why.append(f"Typical answer {d.median_s} s, slowest 10% {d.p90_s} s.")
        if d.tokens_per_s is not None and d.tokens_per_s < 8:
            why.append(f"{default_model} writes {d.tokens_per_s} tokens a second; under about 8 feels slow.")
        if (d.tool_error_pct or 0) > 20:
            why.append(f"{d.tool_error_pct}% of tool calls fail: often a sign the model is too small for the tools.")
        verdict = "more_memory_would_help" if why else "this_mac_is_enough"
        if not why:
            speed = f", {d.tokens_per_s} tokens/s" if d.tokens_per_s is not None else ""
            why.append(f"Typical answer {d.median_s} s{speed}, tool errors {d.tool_error_pct or 0}%, and the model fits.")
    if d and d.golden is None:
        why.append(f"No golden-eval result for {default_model} yet: run `lares dev golden --model {default_model}`.")
    if d and d.redteam is None:
        why.append(f"No injection-eval result for {default_model} yet: run `lares dev redteam --model {default_model}`.")
    bigger = round(((d.size_gb or 6) * 2) * CONTEXT_FACTOR + OS_AND_APPS_GB) if d else None
    return {"ram_gb": ram, "default_model": default_model, "fast_model": fast_model or None,
            "models": [asdict(r) for r in rows], "verdict": verdict, "why": why,
            "bigger_model_needs_gb": bigger,
            "note": "Numbers from your own chats on this Mac (no text kept) and the synthetic injection eval."}
