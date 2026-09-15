"""Exact quantity conversion for explicitly stated invoice price bases."""

import re
from decimal import Decimal

_MASS = {
    "kg": Decimal("1"),
    "kgs": Decimal("1"),
    "kilogram": Decimal("1"),
    "kilograms": Decimal("1"),
    "кг": Decimal("1"),
    "t": Decimal("1000"),
    "mt": Decimal("1000"),
    "ton": Decimal("1000"),
    "tons": Decimal("1000"),
    "tonne": Decimal("1000"),
    "tonnes": Decimal("1000"),
    "g": Decimal("0.001"),
    "gram": Decimal("0.001"),
    "grams": Decimal("0.001"),
}


def priced_quantity(quantity: Decimal, unit: str | None, price_unit: str | None) -> Decimal | None:
    """Convert compatible explicit units; never infer a unit from matching totals."""
    source, target = (unit or "").strip().casefold(), (price_unit or "").strip().casefold()
    if not target or source == target:
        return quantity
    if source in _MASS and target in _MASS:
        return quantity * _MASS[source] / _MASS[target]
    return None


def printed_price_unit(text: str) -> str | None:
    """Recover an unambiguous labelled price unit from cached invoice text."""
    matches = re.findall(
        r"\bunit[ _-]*price\s*(?:\(\s*|/\s*|per\s+|_)(kg|kgs|mt|tonnes?|tons?|t|grams?|g)\b",
        text,
        re.I,
    )
    units = {match.casefold() for match in matches}
    return next(iter(units)) if len(units) == 1 else None
