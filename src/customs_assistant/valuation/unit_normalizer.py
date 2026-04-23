"""Unit normalization for customs valuation historical matching.

Maps LLM-extracted free-text units to canonical forms so that Method B/C SQL
queries match regardless of case/format differences (e.g. "kg" vs "KG" vs
"kilogram").
"""

from typing import Optional, Tuple

_UNIT_CANONICAL: dict[str, str] = {
    # Mass
    "g": "G",
    "gram": "G",
    "grams": "G",
    "kg": "KG",
    "kilogram": "KG",
    "kilograms": "KG",
    "kilo": "KG",
    "kilos": "KG",
    "t": "T",
    "ton": "T",
    "tons": "T",
    "tonne": "T",
    "tonnes": "T",
    "lb": "LB",
    "lbs": "LB",
    "pound": "LB",
    "pounds": "LB",
    "oz": "OZ",
    "ounce": "OZ",
    "ounces": "OZ",
    # Count / Pieces
    "pc": "PCS",
    "pcs": "PCS",
    "piece": "PCS",
    "pieces": "PCS",
    "pce": "PCS",
    "pces": "PCS",
    "pk": "PK",
    "pack": "PK",
    "packs": "PK",
    "pkg": "PKG",
    "package": "PKG",
    "packages": "PKG",
    "set": "SET",
    "sets": "SET",
    "pair": "PR",
    "pairs": "PR",
    "pr": "PR",
    "unit": "UNIT",
    "units": "UNIT",
    "dozen": "DZN",
    "dzn": "DZN",
    # Length
    "m": "M",
    "meter": "M",
    "meters": "M",
    "metre": "M",
    "metres": "M",
    "cm": "CM",
    "centimeter": "CM",
    "centimeters": "CM",
    "centimetre": "CM",
    "centimetres": "CM",
    "mm": "MM",
    "millimeter": "MM",
    "millimeters": "MM",
    "millimetre": "MM",
    "millimetres": "MM",
    "km": "KM",
    "kilometer": "KM",
    "kilometers": "KM",
    "kilometre": "KM",
    "kilometres": "KM",
    "ft": "FT",
    "foot": "FT",
    "feet": "FT",
    "in": "IN",
    "inch": "IN",
    "inches": "IN",
    "yd": "YD",
    "yard": "YD",
    "yards": "YD",
    # Volume
    "l": "L",
    "liter": "L",
    "liters": "L",
    "litre": "L",
    "litres": "L",
    "ml": "ML",
    "milliliter": "ML",
    "milliliters": "ML",
    "millilitre": "ML",
    "millilitres": "ML",
    "m3": "M3",
    "cbm": "M3",
    "cubic meter": "M3",
    "cubic meters": "M3",
    "cubic metre": "M3",
    "cubic metres": "M3",
    "gal": "GAL",
    "gallon": "GAL",
    "gallons": "GAL",
    # Area
    "m2": "M2",
    "sqm": "M2",
    "square meter": "M2",
    "square meters": "M2",
    "square metre": "M2",
    "square metres": "M2",
    # Weight (other)
    "ct": "CT",
    "carat": "CT",
    "carats": "CT",
    "kwt": "KWT",
    "kilowatt": "KWT",
    "kilowatts": "KWT",
}


_NON_STANDARD_WARNING_TEMPLATE = (
    "Warning: Non-standard unit '{unit}' used. "
    "Historical matching may be unreliable."
)


def normalize_unit(unit: str) -> Tuple[str, Optional[str]]:
    """Normalize a unit string to its canonical form.

    Args:
        unit: Raw unit string (may be free-text from LLM extraction).

    Returns:
        Tuple of (canonical_unit, warning_or_none).  If the unit is not
        recognised, it is returned upper-cased as-is and a warning is
        emitted.
    """
    if not unit:
        return "", None

    key = unit.strip().lower()
    canonical = _UNIT_CANONICAL.get(key)

    if canonical is not None:
        return canonical, None

    # Fallback: upper-case the raw input
    upper = unit.strip().upper()
    return upper, _NON_STANDARD_WARNING_TEMPLATE.format(unit=unit.strip())
