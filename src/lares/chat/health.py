"""Chat health: how the local model is doing, from per-turn numbers only (no text is ever kept).

Shows whether answers are quick enough on this Mac, whether tools fail, and whether searches find
anything: the signal for "good enough" vs "needs a bigger model or a bigger Mac".
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from .store import ChatStore


def _pct(values: list[int], q: float) -> int | None:
    if not values:
        return None
    v = sorted(values)
    return v[min(len(v) - 1, int(round(q * (len(v) - 1))))]


def _rate(n: int, d: int) -> int | None:
    return round(100 * n / d) if d else None


def _tps(rows: list[dict], tokens: str, ms: str) -> float | None:
    n = sum(r.get(tokens) or 0 for r in rows)
    t = sum(r.get(ms) or 0 for r in rows)
    return round(n * 1000 / t, 1) if n and t else None


def summarize(rows: list[dict]) -> dict:
    total = [r["total_ms"] for r in rows if not r["error"]]
    first = [r["first_ms"] for r in rows if r["first_ms"] is not None]
    tools = sum(r["tools"] for r in rows)
    searches = sum(r["searches"] for r in rows)
    return {"turns": len(rows), "errors": sum(r["error"] for r in rows),
            "median_s": _sec(_pct(total, 0.5)), "p90_s": _sec(_pct(total, 0.9)),
            "first_word_s": _sec(_pct(first, 0.5)),
            "tokens_per_s": _tps(rows, "out_tokens", "gen_ms"),
            "reading_tokens_per_s": _tps(rows, "in_tokens", "prompt_ms"),
            "tool_calls": tools, "tool_error_pct": _rate(sum(r["tool_errors"] for r in rows), tools),
            "searches": searches, "search_found_pct": _rate(sum(r["search_hits"] for r in rows), searches)}


def _sec(ms: int | None) -> float | None:
    return None if ms is None else round(ms / 1000, 1)


def report(store: ChatStore, now: datetime | None = None) -> dict:
    now = now or datetime.now(UTC)
    rows30 = store.stats((now - timedelta(days=30)).isoformat()) if store.path.exists() else []
    cut7 = (now - timedelta(days=7)).isoformat()
    rows7 = [r for r in rows30 if r["at"] >= cut7]
    models = sorted({r["model"] for r in rows30})
    out = {"week": summarize(rows7), "month": summarize(rows30),
           "by_model": {m: summarize([r for r in rows30 if r["model"] == m]) for m in models}, "hints": []}
    w = out["month"]
    if w["turns"] >= 5:
        if (w["median_s"] or 0) > 30:
            out["hints"].append("Answers take over 30 seconds: try a smaller model, or this is the case for more memory.")
        if w["tokens_per_s"] is not None and w["tokens_per_s"] < 8:
            out["hints"].append(f"The model writes {w['tokens_per_s']} tokens a second; under about 8 feels slow. "
                                "A smaller model, or a Mac with more memory, would be faster.")
        if (w["tool_error_pct"] or 0) > 20:
            out["hints"].append("Over 1 in 5 tool calls fail: check `lares status` for stopped tool servers.")
        if w["searches"] >= 5 and (w["search_found_pct"] or 0) < 40:
            out["hints"].append("Most searches find nothing: set up search by meaning (SETUP.md section 30).")
        if w["errors"] * 5 > w["turns"]:
            out["hints"].append("Many turns end in an error: check that Ollama is running.")
    return out
