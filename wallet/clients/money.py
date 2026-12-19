from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

MINOR_UNITS_FACTOR = Decimal("100")
QUANTIZE_TWO_PLACES = Decimal("0.01")
MAX_INT64 = (1 << 63) - 1


def decimal_to_minor(amount: Decimal) -> int:
    """Convert a positive Decimal amount (up to 2 decimal places) to int64 minor units."""
    if not isinstance(amount, Decimal) or not amount.is_finite():
        raise ValueError("Сумма должна быть корректным числом")
    if amount <= Decimal("0"):
        raise ValueError("Сумма должна быть больше нуля")

    exponent = amount.as_tuple().exponent
    if isinstance(exponent, int) and exponent < -2:
        raise ValueError("Сумма не может содержать более 2 знаков после запятой")

    try:
        scaled = (amount * MINOR_UNITS_FACTOR).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    except InvalidOperation as exc:
        raise ValueError("Некорректная сумма") from exc

    minor = int(scaled)
    if minor <= 0 or minor > MAX_INT64:
        raise ValueError("Сумма выходит за допустимые пределы")
    return minor


def minor_to_decimal(amount_minor: int) -> Decimal:
    """Convert integer minor units (e.g. kopecks/cents) to a 2-decimal-place Decimal."""
    return (Decimal(amount_minor) / MINOR_UNITS_FACTOR).quantize(QUANTIZE_TWO_PLACES)


def format_minor(amount_minor: int, currency: str = "", signed: bool = False) -> str:
    """Format integer minor units for UI display, e.g. '1 500.50 RUB' or '+15.00'."""
    value = minor_to_decimal(amount_minor)
    abs_formatted = f"{abs(value):,.2f}".replace(",", " ")

    if value < 0:
        sign = "-"
    elif signed and value > 0:
        sign = "+"
    else:
        sign = ""

    suffix = f" {currency}" if currency else ""
    return f"{sign}{abs_formatted}{suffix}"
