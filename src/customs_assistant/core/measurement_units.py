"""Deterministic commercial-measurement unit families.

Maps extracted unit tokens onto mass, count, packages, or volume. Family
assignment is a closed lexicon, not an LLM judgment.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Final

_AMOUNT_RE = re.compile(
    r"[-+]?\d{1,3}(?:[.,\s]\d{3})+(?:[.,]\d+)?|[-+]?\d+(?:[.,]\d+)?"
)
_NON_TOKEN_RE = re.compile(r"[^a-z0-9³]+")


class MeasurementFamily(StrEnum):
    """Commercial quantity family for one unit token."""

    MASS = "mass"
    COUNT = "count"
    PACKAGES = "packages"
    VOLUME = "volume"
    UNKNOWN = "unknown"


_MASS_ALIASES: Final[dict[str, str]] = {
    "kg": "KG",
    "kgs": "KG",
    "kgm": "KG",
    "kilogram": "KG",
    "kilograms": "KG",
    "g": "G",
    "gram": "G",
    "grams": "G",
    "grammes": "G",
    "mt": "MT",
    "t": "T",
    "ton": "T",
    "tons": "T",
    "tonne": "T",
    "tonnes": "T",
    "lb": "LB",
    "lbs": "LB",
    "pound": "LB",
    "pounds": "LB",
}

_COUNT_ALIASES: Final[dict[str, str]] = {
    "pcs": "PCS",
    "pc": "PCS",
    "pce": "PCS",
    "piece": "PCS",
    "pieces": "PCS",
    "unit": "PCS",
    "units": "PCS",
    "nar": "PCS",
    "npr": "PCS",
}

_PACKAGE_ALIASES: Final[dict[str, str]] = {
    "bag": "BAGS",
    "bags": "BAGS",
    "carton": "CARTON",
    "cartons": "CARTON",
    "ctn": "CARTON",
    "ctns": "CARTON",
    "box": "BOX",
    "boxes": "BOX",
    "case": "CASE",
    "cases": "CASE",
    "pallet": "PALLET",
    "pallets": "PALLET",
    "pal": "PALLET",
    "colli": "COLLI",
    "kolli": "COLLI",
    "package": "PACKAGE",
    "packages": "PACKAGE",
    "pkg": "PACKAGE",
    "pkgs": "PACKAGE",
}

_VOLUME_ALIASES: Final[dict[str, str]] = {
    "l": "L",
    "lt": "L",
    "ltr": "L",
    "litre": "L",
    "litres": "L",
    "liter": "L",
    "liters": "L",
    "ml": "ML",
    "m3": "M3",
    "cbm": "M3",
    "m³": "M3",
}

_CANONICAL_TO_FAMILY: Final[dict[str, MeasurementFamily]] = {}
_TOKEN_TO_CANONICAL: Final[dict[str, str]] = {}
for _aliases, _family in (
    (_MASS_ALIASES, MeasurementFamily.MASS),
    (_COUNT_ALIASES, MeasurementFamily.COUNT),
    (_PACKAGE_ALIASES, MeasurementFamily.PACKAGES),
    (_VOLUME_ALIASES, MeasurementFamily.VOLUME),
):
    for _token, _canonical in _aliases.items():
        _TOKEN_TO_CANONICAL[_token] = _canonical
        _CANONICAL_TO_FAMILY[_canonical] = _family

_LB_TO_KG = Decimal("0.45359237")
COMMERCIAL_FAMILIES: Final[frozenset[MeasurementFamily]] = frozenset(
    {
        MeasurementFamily.MASS,
        MeasurementFamily.COUNT,
        MeasurementFamily.VOLUME,
    }
)


def _normalize_token(text: str) -> str:
    folded = str(text or "").strip().casefold().replace("³", "3")
    return _NON_TOKEN_RE.sub("", folded)


def canonical_unit(unit_text: object) -> str:
    """Return the canonical unit code for a token, or empty when unknown.

    Args:
        unit_text: Raw unit token or quantity blob that may embed a unit.

    Returns:
        Canonical unit such as ``KG`` or ``PCS``. Empty when unrecognized.
    """

    raw = str(unit_text or "").strip()
    token = _normalize_token(raw)
    if not token:
        return ""
    if token in _TOKEN_TO_CANONICAL:
        return _TOKEN_TO_CANONICAL[token]
    # OCR commonly joins a quantity to its unit ("13300.00KGS"). Require
    # an entire quantity/unit expression so product identifiers are not units.
    attached = re.fullmatch(r"[-+]?\d[\d.,\s]*\s*([a-zA-Z³]+[23]?)", raw)
    if attached:
        canonical = _TOKEN_TO_CANONICAL.get(_normalize_token(attached[1]))
        if canonical:
            return canonical
    for part in _NON_TOKEN_RE.split(raw.casefold().replace("³", "3")):
        if part in _TOKEN_TO_CANONICAL:
            return _TOKEN_TO_CANONICAL[part]
    return ""


def classify_unit(unit_text: object) -> MeasurementFamily:
    """Return the measurement family for a unit token.

    Args:
        unit_text: Raw unit token or quantity blob that may embed a unit.

    Returns:
        Family for a known alias; ``unknown`` when the token is not in the
        lexicon.
    """

    canonical = canonical_unit(unit_text)
    if not canonical:
        return MeasurementFamily.UNKNOWN
    return _CANONICAL_TO_FAMILY[canonical]


def parse_amount(value: object) -> Decimal | None:
    """Parse the first numeric amount from a quantity value.

    Args:
        value: Quantity fact value or display text.

    Returns:
        Parsed decimal, or ``None`` when no amount is present.
    """

    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(str(value))
    match = _AMOUNT_RE.search(str(value))
    if match is None:
        return None
    raw = match.group(0).replace(" ", "")
    if "," in raw and "." in raw:
        if raw.rfind(",") > raw.rfind("."):
            raw = raw.replace(".", "").replace(",", ".")
        else:
            raw = raw.replace(",", "")
    elif "," in raw:
        fractional = raw.rsplit(",", 1)[-1]
        raw = raw.replace(",", ".") if len(fractional) != 3 else raw.replace(",", "")
    try:
        return Decimal(raw)
    except InvalidOperation:
        return None


def to_kg(amount: object, unit_text: object) -> Decimal | None:
    """Convert a mass amount to kilograms.

    Args:
        amount: Numeric quantity or quantity text.
        unit_text: Unit token. Non-mass families return ``None``.

    Returns:
        Kilogram amount, or ``None`` when the unit is not mass or the amount
        cannot be parsed.
    """

    if classify_unit(unit_text) is not MeasurementFamily.MASS:
        return None
    parsed = parse_amount(amount)
    if parsed is None:
        return None
    canonical = canonical_unit(unit_text)
    if canonical in {"KG"}:
        return parsed
    if canonical == "G":
        return parsed / Decimal("1000")
    if canonical in {"MT", "T"}:
        return parsed * Decimal("1000")
    if canonical == "LB":
        return parsed * _LB_TO_KG
    return None


def format_kg(amount: Decimal) -> str:
    """Return a stable kilogram display string.

    Args:
        amount: Kilogram quantity.

    Returns:
        Text such as ``23375 kg``.
    """

    text = format(amount.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return f"{text or '0'} kg"
