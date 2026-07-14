"""Parse specific and compound duty expressions from TARIC SOAP responses.

Handles three duty types found in EU TARIC data:
- **Ad valorem**: a percentage rate (e.g. "12.5 %")
- **Specific**: a monetary amount per unit (e.g. "203.3 EUR / 100 kg")
- **Compound**: an ad valorem rate + a specific amount (e.g. "12.5 % + 53.4 EUR / 100 kg")

The parser extracts structured ``DutyExpression`` objects from the
``<measure_components>`` elements in a TARIC SOAP response.  This replaces
the previous sentinel ``-1.0`` that was returned for any non-percentage duty.

MVP scope (MVP-204):
- Parse and display the expression string.
- Auto-compute only when user-provided quantity matches the duty unit.
- No Meursing codes (deferred).
"""

import logging
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from customs_assistant.core.log_safety import log_safe_event

logger = logging.getLogger(__name__)


class DutyType(str, Enum):
    AD_VALOREM = "ad_valorem"
    SPECIFIC = "specific"
    COMPOUND = "compound"


MEASUREMENT_UNITS: dict[str, str] = {
    "ASV": "100 l",
    "CTM": "carat",
    "DTH": "100 kg",
    "DTN": "100 kg",
    "GFA": "Gross kg",
    "HAR": "100 kg",
    "KGM": "kg",
    "KPH": "1 000 kWh",
    "LPA": "litre of alcohol 100%",
    "LTR": "litre",
    "MIL": "1 000 items",
    "MTQ": "m\u00b3",
    "PCE": "piece",
    "PRI": "pair",
    "SET": "set",
    "TNE": "tonne",
    "WTH": "kg of saccharin",
    "WNT": "kg 85% dry matter",
}

QUALIFIER_UNITS: dict[str, str] = {
    "A": "/100 kg",
    "B": "/tonne",
    "C": "/1 000 pieces",
    "D": "/hectolitre",
    "E": "/litre",
    "H": "/10 000 items",
    "I": "/Gross kg of sugar",
    "J": "/kg of starch",
    "K": "/kg of sucrose",
    "L": "/1 000 kWh",
    "M": "/carat",
    "P": "/pair",
    "R": "/1 000 pieces",
    "S": "/100 l of alcohol 100% vol",
    "T": "/m\u00b3",
    "W": "/kg of lead",
    "X": "/kg of saccharin",
    "Z": "/kg 85% dry matter",
}


class DutyExpression(BaseModel):
    model_config = ConfigDict(use_enum_values=True)

    duty_type: DutyType = Field(..., description="Whether the duty is ad valorem, specific, or compound")
    advalorem_pct: Decimal | None = Field(
        default=None,
        description="Ad valorem rate as a percentage. None for pure specific duties.",
    )
    specific_amount: Decimal | None = Field(
        default=None,
        description="Specific duty monetary amount. None for pure ad valorem duties.",
    )
    specific_currency: str | None = Field(default=None, description="Currency code, e.g. 'EUR'")
    specific_unit: str | None = Field(
        default=None,
        description="Human-readable unit, e.g. '/100 kg'. None for ad valorem duties.",
    )
    raw_text: str | None = Field(default=None, description="Original duty expression text from TARIC")


def _find_text_in_element(node: Any, tag_name: str) -> str | None:
    for elem in node.iter():
        if elem.tag.endswith(tag_name) and elem.text:
            return elem.text.strip()
    return None


def parse_duty_expression_from_measure(measure: Any) -> DutyExpression | None:
    """Parse a single <measure> XML element into a DutyExpression.

    Looks for <measure_components> children containing duty_amount,
    monetary_unit_code, measurement_unit_code, and
    measurement_unit_qualifier_code.

    Returns None if no parseable duty data is found.
    """
    advalorem_amount: Decimal | None = None
    specific_amount: Decimal | None = None
    specific_currency: str | None = None
    specific_unit: str | None = None

    for component in measure.iter():
        if not (component.tag.endswith("measure_components") or component.tag.endswith("duty_expression")):
            continue

        amount_str = _find_text_in_element(component, "duty_amount")
        monetary_code = _find_text_in_element(component, "monetary_unit_code")
        meas_code = _find_text_in_element(component, "measurement_unit_code")
        qualifier_code = _find_text_in_element(component, "measurement_unit_qualifier_code")

        if not amount_str:
            continue

        try:
            amount = Decimal(amount_str.strip())
        except InvalidOperation as exc:
            log_safe_event(
                logger,
                logging.WARNING,
                "taric.duty_amount_parse_failed",
                content=amount_str,
                error=exc,
            )
            continue

        if monetary_code:
            specific_amount = amount
            specific_currency = monetary_code

            unit_parts: list[str] = []
            if meas_code and meas_code in MEASUREMENT_UNITS:
                unit_parts.append(MEASUREMENT_UNITS[meas_code])
            elif meas_code:
                unit_parts.append(meas_code)

            if qualifier_code and qualifier_code in QUALIFIER_UNITS:
                unit_parts.append(QUALIFIER_UNITS[qualifier_code])
            elif qualifier_code:
                unit_parts.append(qualifier_code)

            specific_unit = " ".join(unit_parts) if unit_parts else None
        else:
            advalorem_amount = amount

    if specific_amount is not None and advalorem_amount is not None:
        raw_text = f"{advalorem_amount} % + {specific_amount} {specific_currency or '???'}"
        if specific_unit:
            raw_text += f"/{specific_unit}"
        return DutyExpression(
            duty_type=DutyType.COMPOUND,
            advalorem_pct=advalorem_amount,
            specific_amount=specific_amount,
            specific_currency=specific_currency,
            specific_unit=specific_unit,
            raw_text=raw_text,
        )

    if specific_amount is not None:
        raw_text = f"{specific_amount} {specific_currency or '???'}"
        if specific_unit:
            raw_text += f"/{specific_unit}"
        return DutyExpression(
            duty_type=DutyType.SPECIFIC,
            specific_amount=specific_amount,
            specific_currency=specific_currency,
            specific_unit=specific_unit,
            raw_text=raw_text,
        )

    if advalorem_amount is not None:
        return DutyExpression(
            duty_type=DutyType.AD_VALOREM,
            advalorem_pct=advalorem_amount,
            raw_text=f"{advalorem_amount} %",
        )

    return None


def parse_all_duty_expressions(xml_content: str) -> list[DutyExpression]:
    """Parse all duty expressions from a TARIC SOAP measures response.

    Returns an empty list if no expressions can be parsed.
    """
    import defusedxml.ElementTree as ET

    try:
        root = ET.fromstring(xml_content)
    except ET.ParseError:
        logger.warning("Malformed XML in duty expression parse")
        return []

    expressions: list[DutyExpression] = []
    seen_raw: set[str] = set()

    for measure in root.iter():
        if measure.tag.endswith("measure"):
            expr = parse_duty_expression_from_measure(measure)
            if expr and expr.raw_text not in seen_raw:
                expressions.append(expr)
                seen_raw.add(expr.raw_text)

    return expressions


def compute_specific_duty(
    expr: DutyExpression,
    quantity: Decimal,
    quantity_unit: str,
) -> Decimal | None:
    """Compute the specific duty amount for a given quantity.

    Matches the duty's unit against the provided quantity unit.  Returns
    the computed amount in the duty's currency, or None if the units
    don't match or the duty is not specific/compound.

    Args:
        expr: Parsed DutyExpression.
        quantity: Quantity of goods (e.g. Decimal('500') for 500 kg).
        quantity_unit: Unit of the quantity (e.g. 'kg', '100 kg', 'tonne').

    Returns:
        The specific duty amount, or None if units don't match.
    """
    if expr.duty_type == DutyType.AD_VALOREM:
        return None

    if expr.specific_amount is None or not expr.specific_unit:
        return None

    normalized = _normalize_unit_pair(
        quantity_unit.lower().strip().rstrip("."),
        expr.specific_unit.lower().strip().rstrip("."),
    )
    if normalized is None:
        return None

    qty_factor, duty_factor = normalized

    if duty_factor == Decimal("0") or qty_factor == Decimal("0"):
        return None

    return (quantity * qty_factor) * (expr.specific_amount / duty_factor)


def display_duty_expression(expr: DutyExpression) -> str:
    """Format a DutyExpression as a human-readable string.

    Examples:
        - Ad valorem: "12.5%"
        - Specific: "203.3 EUR/100 kg"
        - Compound: "12.5% + 203.3 EUR/100 kg"
        - Specific with uncomputable unit: "203.3 EUR/100 kg (provide quantity in 100 kg to compute)"
    """
    if expr.duty_type == DutyType.AD_VALOREM and expr.advalorem_pct is not None:
        return f"{expr.advalorem_pct}%"

    parts: list[str] = []
    if expr.advalorem_pct is not None:
        parts.append(f"{expr.advalorem_pct}%")

    if expr.specific_amount is not None:
        specific = f"{expr.specific_amount} {expr.specific_currency or '???'}"
        if expr.specific_unit:
            specific += f"/{expr.specific_unit}"
        parts.append(specific)

    return " + ".join(parts) if parts else "Duty details unavailable"


def format_duty_expression_with_guidance(expr: DutyExpression) -> str:
    """Format a DutyExpression with user guidance when computation isn't possible.

    For specific/compound duties, appends a note asking for quantity if the
    unit can't be auto-computed.
    """
    display = display_duty_expression(expr)

    if expr.duty_type in (DutyType.SPECIFIC, DutyType.COMPOUND) and expr.specific_unit:
        display += f" — provide quantity in {expr.specific_unit} to compute"

    return display


def _normalize_unit_pair(
    quantity_unit: str,
    duty_unit: str,
) -> tuple[Decimal, Decimal] | None:
    """Return conversion factors (qty_factor, duty_factor) for unit matching.

    Units in different categories (mass, volume, piece) are incompatible and
    return None.  Within the same category, conversion is by mass/volume factor.
    """
    mass_units: dict[str, Decimal] = {
        "kg": Decimal("1"),
        "kilo": Decimal("1"),
        "kilogram": Decimal("1"),
        "kilograms": Decimal("1"),
        "100 kg": Decimal("100"),
        "100kg": Decimal("100"),
        "t": Decimal("1000"),
        "tonne": Decimal("1000"),
        "tonnes": Decimal("1000"),
        "g": Decimal("0.001"),
        "gram": Decimal("0.001"),
        "grams": Decimal("0.001"),
        "lb": Decimal("0.453592"),
        "lbs": Decimal("0.453592"),
        "gross kg": Decimal("100"),
    }
    volume_units: dict[str, Decimal] = {
        "l": Decimal("1"),
        "litre": Decimal("1"),
        "liters": Decimal("1"),
        "100 l": Decimal("100"),
        "hl": Decimal("100"),
        "hectolitre": Decimal("100"),
        "hectoliter": Decimal("100"),
        "m3": Decimal("1"),
    }
    piece_units: dict[str, Decimal] = {
        "pce": Decimal("1"),
        "piece": Decimal("1"),
        "pieces": Decimal("1"),
        "1000 items": Decimal("1000"),
        "1 000 items": Decimal("1000"),
    }

    categories = [
        ("mass", mass_units),
        ("volume", volume_units),
        ("piece", piece_units),
    ]

    qty_factor: Decimal | None = None
    duty_factor: Decimal | None = None
    qty_cat: str | None = None
    duty_cat: str | None = None

    for cat_name, cat_units in categories:
        if quantity_unit in cat_units:
            qty_factor = cat_units[quantity_unit]
            qty_cat = cat_name
        if duty_unit in cat_units:
            duty_factor = cat_units[duty_unit]
            duty_cat = cat_name

    if qty_factor is None or duty_factor is None:
        return None

    if qty_cat != duty_cat:
        return None

    if duty_factor == Decimal("0") or qty_factor == Decimal("0"):
        return None

    return (qty_factor, duty_factor)
