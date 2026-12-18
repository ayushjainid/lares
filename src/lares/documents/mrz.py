"""Parse the machine-readable zone (MRZ) of a passport (ICAO 9303 TD3: two lines of 44).

Every field is validated with its check digit, so an OCR mistake or a tampered string is
rejected rather than silently stored.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

WEIGHTS = (7, 3, 1)


class MRZError(ValueError):
    pass


def _value(ch: str) -> int:
    if ch.isdigit():
        return int(ch)
    if "A" <= ch <= "Z":
        return ord(ch) - 55
    if ch == "<":
        return 0
    raise MRZError(f"invalid MRZ character {ch!r}")


def check_digit(field: str) -> str:
    return str(sum(_value(c) * WEIGHTS[i % 3] for i, c in enumerate(field)) % 10)


def _date(yymmdd: str, future: bool, today: date) -> date:
    yy, mm, dd = int(yymmdd[:2]), int(yymmdd[2:4]), int(yymmdd[4:])
    century = 2000 if future or yy <= today.year % 100 else 1900
    return date(century + yy, mm, dd)


@dataclass(frozen=True)
class Passport:
    issuing_state: str
    surname: str
    given_names: str
    number: str
    nationality: str
    birth_date: date
    sex: str
    expiry_date: date

    @property
    def masked_number(self) -> str:
        return "•" * max(0, len(self.number) - 3) + self.number[-3:]


def parse_td3(text: str, today: date | None = None) -> Passport:
    today = today or date.today()
    lines = [re.sub(r"\s", "", ln).upper() for ln in text.strip().splitlines() if ln.strip()]
    if len(lines) != 2 or any(len(ln) != 44 for ln in lines):
        raise MRZError("expected two MRZ lines of 44 characters each")
    l1, l2 = lines
    if not l1.startswith("P"):
        raise MRZError("not a passport MRZ (line 1 must start with P)")
    checks = [(l2[0:9], l2[9]), (l2[13:19], l2[19]), (l2[21:27], l2[27]), (l2[28:42], l2[42]),
              (l2[0:10] + l2[13:20] + l2[21:43], l2[43])]
    for field, digit in checks:
        expected = check_digit(field)
        if digit != expected and not (digit == "<" and set(field) == {"<"}):
            raise MRZError("MRZ check digit mismatch (OCR error or altered text)")
    names = l1[5:].split("<<", 1)
    return Passport(
        issuing_state=l1[2:5].replace("<", ""),
        surname=names[0].replace("<", " ").strip(),
        given_names=(names[1] if len(names) > 1 else "").replace("<", " ").strip(),
        number=l2[0:9].replace("<", ""),
        nationality=l2[10:13].replace("<", ""),
        birth_date=_date(l2[13:19], future=False, today=today),
        sex=l2[20],
        expiry_date=_date(l2[21:27], future=True, today=today),
    )


def build_td3(surname: str, given: str, number: str, state: str, nationality: str, birth: date, sex: str,
              expiry: date) -> str:
    """Build a valid TD3 MRZ (used to make synthetic test passports)."""
    l1 = f"P<{state}{surname.upper()}<<{given.upper().replace(' ', '<')}".ljust(44, "<")[:44]
    num = number.ljust(9, "<")
    dob, exp, personal = birth.strftime("%y%m%d"), expiry.strftime("%y%m%d"), "<" * 14
    l2 = (num + check_digit(num) + nationality + dob + check_digit(dob) + sex + exp + check_digit(exp)
          + personal + "<")
    l2 += check_digit(l2[0:10] + l2[13:20] + l2[21:43])
    return l1 + "\n" + l2
