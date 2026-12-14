"""Decimal helpers and exact column types.

Money is persisted as integer cents (exact, summable in SQL) and always surfaced to Python
as ``Decimal``. Rates/percentages are persisted as Decimal strings.
"""
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation

from sqlalchemy.types import Integer, String, TypeDecorator

CENT = Decimal("0.01")
ZERO = Decimal("0")
HUNDRED = Decimal("100")


def D(value) -> Decimal:
    """Coerce anything numeric-ish to Decimal (None/'' -> 0). Never goes through float math."""
    if value is None or value == "":
        return ZERO
    if isinstance(value, Decimal):
        return value
    if isinstance(value, float):
        return Decimal(repr(value))
    try:
        return Decimal(str(value).replace(",", "").replace("$", "").strip())
    except InvalidOperation:
        raise ValueError(f"Not a number: {value!r}")


def q2(value) -> Decimal:
    """Round to cents, half-up (commission statements round this way)."""
    return D(value).quantize(CENT, rounding=ROUND_HALF_UP)


def safe_div(num, den):
    """Return num/den as Decimal, or None when the denominator is zero/None."""
    den = D(den)
    if den == 0:
        return None
    return D(num) / den


def pct(num, den):
    r = safe_div(num, den)
    return None if r is None else r * HUNDRED


class Money(TypeDecorator):
    """Decimal dollars <-> integer cents."""
    impl = Integer
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        return int((D(value) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return (Decimal(value) / 100).quantize(CENT)


class Rate(TypeDecorator):
    """Exact Decimal stored as a string (e.g. '75', '0.5')."""
    impl = String(24)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None or value == "":
            return None
        return format(D(value).normalize(), "f")

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return Decimal(value)
