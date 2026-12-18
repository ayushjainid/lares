"""Every number in a model answer must come from Lares: a tool result, the question, or the date.

Shared by chat (which asks the model once more when an answer has numbers of its own) and the golden eval
(which counts such answers). Code computes; the model only repeats what code gave it.
"""

from __future__ import annotations

import re

NUM = re.compile(r"(?<![\w.])-?\$?\d[\d,]*(?:\.\d+)?")


LIST_MARK = re.compile(r"(?m)^\s*\d{1,2}[.)]\s")  # "1. " at the start of a line is numbering, not data
ESCAPE = re.compile(r"\\u([0-9a-fA-F]{4})")
IN_NAME = re.compile(r"(?<=[A-Za-z_])\d+(?=[A-Za-z_])")  # last_7_days, top3


def numbers(text: str, source: bool = False) -> list[tuple[float, int]]:
    """(value, decimals) for every number in text; $ and thousands commas ignored. In sources, numbers inside
    names (last_7_days) count too; in answers, list numbering doesn't."""
    out = []
    text = text or ""
    if source:
        text = ESCAPE.sub(lambda m: chr(int(m.group(1), 16)), text)  # "7\u201355" is "7–55"
        out += [(float(m.group()), 0) for m in IN_NAME.finditer(text)]
    else:
        text = LIST_MARK.sub(" ", text)
    for m in NUM.finditer(text):
        tok = m.group().replace("$", "").replace(",", "")
        try:
            v = float(tok)
        except ValueError:
            continue
        out.append((abs(v), len(tok.split(".")[1]) if "." in tok else 0))
    return out


def list_lengths(body) -> set[int]:
    """Sizes of every list in a tool result, so "you have 3 subscriptions" counts as supported."""
    out: set[int] = set()
    if isinstance(body, list):
        out.add(len(body))
        for x in body:
            out |= list_lengths(x)
    elif isinstance(body, dict):
        for v in body.values():
            out |= list_lengths(v)
    return out


def unsupported(answer: str, sources: list[str], counts: set[int] | None = None) -> list[str]:
    """Numbers in the answer that no source supports, allowing the answer to round."""
    known = [v for s in sources for v, _ in numbers(s, source=True)]
    counts = counts or set()
    bad = []
    for v, dec in numbers(answer):
        tol = 0.5 * 10 ** -dec + 1e-9
        if any(abs(v - k) <= tol for k in known):
            continue
        if dec == 0 and v in counts:
            continue
        label = f"{v:g}"
        if label not in bad:
            bad.append(label)
    return bad


def retry_message(bad: list[str]) -> str:
    """What the model is told when its answer had numbers of its own."""
    shown = ", ".join(bad[:6])
    return ("Your answer used numbers that are not in the tool results: " + shown + ". Write the answer again "
            "using only numbers that appear in the tool results, copied as they are. Don't add, subtract, "
            "average, convert or estimate. If the owner needs a number no tool gave, say you don't have it, or "
            "call a tool that returns it. Reply with the answer only.")


NOTE = "Check these numbers: they aren't in your Lares data ({})."
