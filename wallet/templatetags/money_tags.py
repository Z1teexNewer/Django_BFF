from django import template

from wallet.clients.money import format_minor

register = template.Library()


@register.filter
def format_amount(value, currency: str = "") -> str:
    try:
        return format_minor(int(value), currency=currency, signed=False)
    except (TypeError, ValueError):
        return str(value)


@register.filter
def format_signed_amount(value, currency: str = "") -> str:
    try:
        return format_minor(int(value), currency=currency, signed=True)
    except (TypeError, ValueError):
        return str(value)


@register.filter
def short_uuid(value) -> str:
    text = str(value or "").strip()
    if len(text) <= 13:
        return text
    return f"{text[:8]}…{text[-4:]}"
