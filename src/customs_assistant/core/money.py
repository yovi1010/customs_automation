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


class MoneyReconciliationInput(BaseModel):
    """Exact document-level monetary equation inputs."""

    line_subtotal: Decimal | None = None
    goods_subtotal: Decimal | None = None
    discount: Decimal = Decimal("0")
    credit: Decimal = Decimal("0")
    tax: Decimal = Decimal("0")
    freight: Decimal = Decimal("0")
    insurance: Decimal = Decimal("0")
    document_total: Decimal | None = None
    currency: str | None = None
    tolerance: Decimal = Field(default=Decimal("0.01"), ge=0)


class MoneyEquationFailure(BaseModel):
    """Stable non-waivable failure from an exact monetary equation."""

    issue_id: str
    expected: Decimal
    actual: Decimal
    difference: Decimal
    currency: str | None = None
    message: str


class MoneyReconciliationResult(BaseModel):
    """Result of deterministic invoice monetary reconciliation."""

    passed: bool
    failures: list[MoneyEquationFailure] = Field(default_factory=list)


# ISO 4217 List One currencies and funds, maintained locally so document
# parsing never depends on a runtime network call. BGN is retained for
# historical customs documents.
_ISO_CURRENCY_CODES: Final[frozenset[str]] = frozenset(
    {
        "AED",
        "AFN",
        "ALL",
        "AMD",
        "AOA",
        "ARS",
        "AUD",
        "AWG",
        "AZN",
        "BAM",
        "BBD",
        "BDT",
        "BGN",
        "BHD",
        "BIF",
        "BMD",
        "BND",
        "BOB",
        "BOV",
        "BRL",
        "BSD",
        "BTN",
        "BWP",
        "BYN",
        "BZD",
        "CAD",
        "CDF",
        "CHE",
        "CHF",
        "CHW",
        "CLF",
        "CLP",
        "CNY",
        "COP",
        "COU",
        "CRC",
        "CUP",
        "CVE",
        "CZK",
        "DJF",
        "DKK",
        "DOP",
        "DZD",
        "EGP",
        "ERN",
        "ETB",
        "EUR",
        "FJD",
        "FKP",
        "GBP",
        "GEL",
        "GHS",
        "GIP",
        "GMD",
        "GNF",
        "GTQ",
        "GYD",
        "HKD",
        "HNL",
        "HTG",
        "HUF",
        "IDR",
        "ILS",
        "INR",
        "IQD",
        "IRR",
        "ISK",
        "JMD",
        "JOD",
        "JPY",
        "KES",
        "KGS",
        "KHR",
        "KMF",
        "KPW",
        "KRW",
        "KWD",
        "KYD",
        "KZT",
        "LAK",
        "LBP",
        "LKR",
        "LRD",
        "LSL",
        "LYD",
        "MAD",
        "MDL",
        "MGA",
        "MKD",
        "MMK",
        "MNT",
        "MOP",
        "MRU",
        "MUR",
        "MVR",
        "MWK",
        "MXN",
        "MXV",
        "MYR",
        "MZN",
        "NAD",
        "NGN",
        "NIO",
        "NOK",
        "NPR",
        "NZD",
        "OMR",
        "PAB",
        "PEN",
        "PGK",
        "PHP",
        "PKR",
        "PLN",
        "PYG",
        "QAR",
        "RON",
        "RSD",
        "RUB",
        "RWF",
        "SAR",
        "SBD",
        "SCR",
        "SDG",
        "SEK",
        "SGD",
        "SHP",
        "SLE",
        "SOS",
        "SRD",
        "SSP",
        "STN",
        "SVC",
        "SYP",
        "SZL",
        "THB",
        "TJS",
        "TMT",
        "TND",
        "TOP",
        "TRY",
        "TTD",
        "TWD",
        "TZS",
        "UAH",
        "UGX",
        "USD",
        "USN",
        "UYI",
        "UYU",
        "UYW",
        "UZS",
        "VED",
        "VES",
        "VND",
        "VUV",
        "WST",
        "XAD",
        "XAF",
        "XAG",
        "XAU",
        "XBA",
        "XBB",
        "XBC",
        "XBD",
        "XCD",
        "XCG",
        "XDR",
        "XOF",
        "XPD",
        "XPF",
        "XPT",
        "XSU",
        "XUA",
        "YER",
        "ZAR",
        "ZMW",
        "ZWG",
    }
)
_UNIT_LIKE_CURRENCY_TOKENS: Final[frozenset[str]] = frozenset(
    {
        "KG",
        "KGS",
        "CBM",
        "M3",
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
_IDENTIFIER_CONTEXT_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:eori|vat|tax)\s*(?:id|no\.?|number|registration)\b",
    flags=re.IGNORECASE,
)
_PERCENTAGE_CONTEXT_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:%|\bpercent(?:age)?\b|\b\u043f\u0440\u043e\u0446\u0435\u043d\u0442(?:\u0430|\u044a\u0442|\u0438)?\b)",
    flags=re.IGNORECASE,
)
_REFERENCE_CONTEXT_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:transport|order|invoice|shipment)\s*(?:ref(?:erence)?|no\.?|number)\b",
    flags=re.IGNORECASE,
)
_MONEY_LABEL_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:amount|value|price|total|subtotal|freight|insurance|tax|vat|duty|charge|cost)\b",
    flags=re.IGNORECASE,
)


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


def normalize_iso_currency_code(value: str | None) -> str | None:
    """Normalize an explicitly labeled ISO 4217 transaction-currency code.

    Unlike the generic OCR money normalizer, this accepts codes such as KGS
    when they arrive through a typed currency field. ISO testing/no-currency
    sentinels are intentionally absent from the authoritative code set.
    """

    text = (value or "").strip().upper()
    if text in _ISO_CURRENCY_CODES:
        return text
    if text in _CURRENCY_SYMBOLS:
        return _CURRENCY_SYMBOLS[text]
    return None


def parse_money_amount(
    value: str | None,
    default_currency: str | None = None,
    *,
    source_excerpt: str = "",
    field_key: str = "",
) -> MoneyAmount | None:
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

    if money_candidate_rejection_reason(
        original_text,
        source_excerpt,
        field_key=field_key,
    ):
        return None

    currency = _extract_currency(original_text)
    amount = _parse_decimal_amount(original_text)
    if amount is None:
        return None

    if currency is None and "$" not in original_text:
        currency = default_currency.upper() if default_currency else None

    return MoneyAmount(amount=amount, currency=currency, original_text=original_text)


_MONEY_ONLY_REMAINDER_RE = re.compile(
    r"(?i)[\d\s.,'’\u00a0]|eur|usd|gbp|bgn|try|jpy|chf|ron|pln|czk|huf|"
    r"euro|лева?|лв\.?|[€$£¥]"
)


def looks_like_money_only_text(value: str | None) -> bool:
    """Return whether text is an amount-plus-currency with no goods wording."""

    text = " ".join(str(value or "").split()).strip()
    if not text:
        return False
    parsed = parse_money_amount(text)
    if parsed is None or parsed.currency is None:
        return False
    remainder = _MONEY_ONLY_REMAINDER_RE.sub("", text)
    return not remainder.strip(" -/&()")


def money_candidate_rejection_reason(
    value: object,
    source_excerpt: str,
    *,
    field_key: str,
) -> str | None:
    """Return why a source token cannot safely populate a monetary field."""

    value_text = " ".join(str(value or "").split()).strip()
    source_text = " ".join((source_excerpt or "").split()).strip()
    combined = f"{value_text} {source_text}"
    if not value_text:
        return "Money candidate is blank."
    if _IDENTIFIER_CONTEXT_RE.search(combined):
        return "Identifier evidence cannot populate a monetary amount."
    if _PERCENTAGE_CONTEXT_RE.search(source_text):
        return "Percentage evidence cannot populate a currency/amount pair."
    if _REFERENCE_CONTEXT_RE.search(source_text):
        has_money_label = bool(_MONEY_LABEL_RE.search(source_text))
        has_currency = _extract_currency(combined) is not None
        if not (has_money_label and has_currency):
            return (
                "Reference evidence requires an explicit monetary label and currency "
                f"before it can populate {field_key or 'a money field'}."
            )
    return None


def reconcile_money_equations(
    values: MoneyReconciliationInput,
) -> MoneyReconciliationResult:
    """Reconcile line, goods, adjustment, tax, freight, and total equations."""

    failures: list[MoneyEquationFailure] = []
    if values.line_subtotal is not None and values.goods_subtotal is not None:
        _append_failure(
            failures,
            issue_id="invoice_arithmetic:line_subtotal",
            expected=values.line_subtotal,
            actual=values.goods_subtotal,
            tolerance=values.tolerance,
            currency=values.currency,
            label="Goods subtotal does not equal the exact sum of invoice lines",
        )
    base = values.goods_subtotal if values.goods_subtotal is not None else values.line_subtotal
    if base is not None and values.document_total is not None:
        expected_total = (
            base
            - values.discount
            - values.credit
            + values.tax
            + values.freight
            + values.insurance
        )
        _append_failure(
            failures,
            issue_id="invoice_arithmetic:document_total",
            expected=expected_total,
            actual=values.document_total,
            tolerance=values.tolerance,
            currency=values.currency,
            label=(
                "Document total does not equal subtotal minus discounts/credits "
                "plus tax/freight/insurance"
            ),
        )
    return MoneyReconciliationResult(passed=not failures, failures=failures)


def _append_failure(
    failures: list[MoneyEquationFailure],
    *,
    issue_id: str,
    expected: Decimal,
    actual: Decimal,
    tolerance: Decimal,
    currency: str | None,
    label: str,
) -> None:
    difference = actual - expected
    if abs(difference) <= tolerance:
        return
    suffix = f" {currency}" if currency else ""
    failures.append(
        MoneyEquationFailure(
            issue_id=issue_id,
            expected=expected,
            actual=actual,
            difference=difference,
            currency=currency,
            message=(
                f"{label}: expected {expected}{suffix}, actual {actual}{suffix}, "
                f"difference {difference}{suffix}."
            ),
        )
    )


def _extract_currency(value: str) -> str | None:
    """Extract an explicit ISO currency code or unambiguous symbol."""

    for match in re.finditer(r"\b[A-Za-z]{3}\b", value):
        code = match.group(0).upper()
        if code in _ISO_CURRENCY_CODES and code not in _UNIT_LIKE_CURRENCY_TOKENS:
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
    if fractional_length in {1, 2} or fractional_length > 3 or parts[0] == "0":
        return separator
    return None
