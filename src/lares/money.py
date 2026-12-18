from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CENT = Decimal("0.01")
ZERO = Decimal("0")


def q(value: Decimal | int | str) -> Decimal:
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def fmt(value: Decimal | int | str) -> str:
    return f"{q(value):.2f}"


def parse_money(value: str | int | float | Decimal) -> Decimal:
    """Parse a user/LLM supplied amount strictly (no floats sneaking in)."""
    try:
        number = Decimal(str(value).strip().replace(",", "").lstrip("$"))
    except (InvalidOperation, AttributeError) as exc:
        raise ValueError(f"Not a valid amount: {value!r}") from exc
    if not number.is_finite():
        raise ValueError(f"Not a valid amount: {value!r}")
    return q(number)


def pct(part: Decimal, whole: Decimal) -> str | None:
    if whole == 0:
        return None
    return f"{(part / whole * 100).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)}"
