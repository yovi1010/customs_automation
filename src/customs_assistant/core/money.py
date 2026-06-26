"""Shared money parsing helpers for document-derived customs facts."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Final

from pydantic import BaseModel, Field


class MoneyAmount(BaseModel):
    """Parsed money amount with optional explicit currency evidence.

    Args:
        amount: Parsed numeric amount.
        currency: ISO 4217 currency code when explicitly present or defaulted.
        original_text: Original source text.

    Returns:
        Validated money amount.

    Raises:
        pydantic.ValidationError: If fields are invalid.
    """

    amount: Decimal = Field(ge=0)
    currency: str | None = None
    original_text: str = ""


_ISO_CURRENCY_CODES: Final[frozenset[str]] = frozenset(
    {
        "BGN",
        "CAD",
        "CHF",
        "CNY",
        "CZK",
        "DKK",
        "EUR",
        "GBP",
        "HUF",
        "JPY",
        "KRW",
        "MXN",
        "NOK",
        "PLN",
        "RON",
        "SEK",
        "TRY",
        "UAH",
        "USD",
    }
)
_UNIT_LIKE_CURRENCY_TOKENS: Final[frozenset[str]] = frozenset(
    {
        "KG",
        "KGS",
        "KGM",
        "MT",
        "T",
        "TON",
        "TONS",
        "TONNE",
        "TONNES",
        "PC",
        "PCS",
        "PIECE",
        "PIECES",
        "UNIT",
        "UNITS",
        "PX",
        "PKG",
        "PKGS",
        "PACKAGE",
        "PACKAGES",
        "BAG",
        "BAGS",
        "BIGBAG",
        "BIGBAGS",
        "PALLET",
        "PALLETS",
        "CARTON",
        "CARTONS",
        "CTN",
        "CTNS",
    }
)
_CURRENCY_SYMBOLS: Final[dict[str, str | None]] = {
    "\u20ac": "EUR",
    "\u00a3": "GBP",
    "\u00a5": "JPY",
    "$": None,
}


def normalize_monetary_currency(value: str | None) -> str | None:
    """Normalize a monetary currency token without accepting quantity units.

    Args:
        value: Raw OCR/extraction currency text or amount text.

    Returns:
        ISO currency code, or ``None`` when the value is blank, ambiguous, or a
        mass/quantity unit such as KG, KGS, or KGM.

    Raises:
        None.
    """

    text = (value or "").strip().upper()
    if not text or text in _UNIT_LIKE_CURRENCY_TOKENS:
        return None
    if text in _CURRENCY_SYMBOLS:
        return _CURRENCY_SYMBOLS[text]
    return _extract_currency(text)


def parse_money_amount(value: str | None, default_currency: str | None = None) -> MoneyAmount | None:
    """Parse a document-derived money amount without guessing ambiguous currency.

    Args:
        value: Raw amount text from OCR or extraction.
        default_currency: Currency to apply only when the source text is silent.

    Returns:
        Parsed money amount, or ``None`` when no numeric amount is present.

    Raises:
        None.
    """

    original_text = (value or "").strip()
    if not original_text:
        return None

    currency = _extract_currency(original_text)
    amount = _parse_decimal_amount(original_text)
    if amount is None:
        return None

    if currency is None and "$" not in original_text:
        currency = default_currency.upper() if default_currency else None

    return MoneyAmount(amount=amount, currency=currency, original_text=original_text)


def _extract_currency(value: str) -> str | None:
    """Extract an explicit ISO currency code or unambiguous symbol."""

    for match in re.finditer(r"\b[A-Za-z]{3}\b", value):
        code = match.group(0).upper()
        if code in _ISO_CURRENCY_CODES:
            return code
    for symbol, currency in _CURRENCY_SYMBOLS.items():
        if symbol in value:
            return currency
    return None


def _parse_decimal_amount(value: str) -> Decimal | None:
    """Parse a locale-tolerant decimal amount from text."""

    numeric_text = re.sub(r"[A-Za-z\u20ac\u00a3\u00a5$]", " ", value)
    candidates = re.findall(r"\d[\d\s.,']*", numeric_text)
    if not candidates:
        return None
    candidate = max((candidate.strip() for candidate in candidates), key=len)
    cleaned = candidate.replace(" ", "").replace("\u00a0", "").replace("'", "")
    if not cleaned:
        return None

    decimal_separator = _decimal_separator(cleaned)
    if decimal_separator == ",":
        normalized = cleaned.replace(".", "").replace(",", ".")
    elif decimal_separator == ".":
        normalized = cleaned.replace(",", "")
    else:
        normalized = cleaned.replace(".", "").replace(",", "")

    try:
        return Decimal(normalized)
    except InvalidOperation:
        return None


def _decimal_separator(value: str) -> str | None:
    """Infer the decimal separator from a compact numeric token."""

    last_comma = value.rfind(",")
    last_dot = value.rfind(".")
    if last_comma >= 0 and last_dot >= 0:
        return "," if last_comma > last_dot else "."

    if last_comma >= 0:
        return _single_separator_role(value, ",")
    if last_dot >= 0:
        return _single_separator_role(value, ".")
    return None


def _single_separator_role(value: str, separator: str) -> str | None:
    """Classify a single separator as decimal or thousands."""

    parts = value.split(separator)
    if len(parts) > 2:
        return None if all(len(part) == 3 for part in parts[1:]) else separator
    fractional_length = len(parts[-1])
    if fractional_length in {1, 2}:
        return separator
    return None
