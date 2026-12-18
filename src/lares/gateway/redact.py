"""Least-information redaction for anything that might go to a cloud model.

Code, not the model, decides what leaves: identifiers become placeholders that are mapped back
locally when the answer returns; exact amounts become rounded figures; known names (people,
Splitwise friends, owner-listed terms) become [PERSON_n] / [TERM_n]. The owner then sees the exact
redacted text before anything is sent.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
PHONE = re.compile(r"(?<!\w)(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}\b")
LONG_NUMBER = re.compile(r"\b(?:\d[ -]?){8,19}\b")  # card, account, routing, policy, passport-like
PASSPORT_ISH = re.compile(r"\b[A-Z]{1,2}\d{6,9}\b")
MONEY = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?")
URL_QUERY = re.compile(r"(https?://[^\s?#]+)[?#][^\s]*")


@dataclass
class Redaction:
    text: str
    mapping: dict[str, str] = field(default_factory=dict)  # placeholder -> original
    counts: dict[str, int] = field(default_factory=dict)

    def restore(self, answer: str) -> str:
        # longest placeholders first so [PERSON_10] isn't hit by [PERSON_1]
        for ph in sorted(self.mapping, key=len, reverse=True):
            answer = answer.replace(ph, self.mapping[ph])
        return answer


def round_money(digits: str) -> str:
    v = Decimal(digits.replace(",", ""))
    if v < 10:
        return "under $10"
    exp = len(str(int(v))) - 2  # keep two significant figures
    q = Decimal(10) ** exp
    r = (v / q).quantize(Decimal(1), rounding=ROUND_HALF_UP) * q
    return f"about ${int(r):,}"


def redact(text: str, names: list[str] | None = None, terms: list[str] | None = None) -> Redaction:
    red = Redaction(text)
    seen: dict[tuple[str, str], str] = {}

    def placeholder(kind: str, original: str) -> str:
        key = (kind, original.lower())
        if key not in seen:
            n = sum(1 for k in seen if k[0] == kind) + 1
            seen[key] = f"[{kind}_{n}]"
            red.mapping[seen[key]] = original
        red.counts[kind] = red.counts.get(kind, 0) + 1
        return seen[key]

    t = text
    t = URL_QUERY.sub(lambda m: m.group(1), t)
    for kind, pat in (("EMAIL", EMAIL), ("ID", SSN), ("PHONE", PHONE), ("NUMBER", LONG_NUMBER),
                      ("ID", PASSPORT_ISH)):
        t = pat.sub(lambda m, k=kind: placeholder(k, m.group(0)), t)
    for kind, words in (("PERSON", names or []), ("TERM", terms or [])):
        for w in sorted({w.strip() for w in words if w and len(w.strip()) >= 2}, key=len, reverse=True):
            t = re.sub(rf"(?<!\w){re.escape(w)}(?!\w)", lambda m, k=kind: placeholder(k, m.group(0)), t,
                       flags=re.IGNORECASE)

    def money(m: re.Match) -> str:
        red.counts["AMOUNT"] = red.counts.get("AMOUNT", 0) + 1
        return round_money(m.group(1))

    t = MONEY.sub(money, t)
    red.text = t
    return red
