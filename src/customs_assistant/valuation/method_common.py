"""Shared helpers for valuation method calculators."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from customs_assistant.core.countries import normalize_country_code
from customs_assistant.core.models import ConfidenceLevel, ValuationResult

METHOD_AWAITING_D = "Awaiting Method D Data"
METHOD_AWAITING_E = "Awaiting Method E Data"
MISSING_METHOD_B_C_ORIGIN = (
    "REQUIRES_MORE_INFO: country_of_origin is required before Methods B/C can "
    "search same-country identical or similar goods under UCC Article 74(2)."
)

_MONEY = Decimal("0.01")
_COUNTRY_NAME_TO_ISO2: dict[str, str] = {
    "australia": "AU",
    "austria": "AT",
    "bangladesh": "BD",
    "belgium": "BE",
    "brazil": "BR",
    "bulgaria": "BG",
    "canada": "CA",
    "canadian": "CA",
    "china": "CN",
    "chinese": "CN",
    "czech republic": "CZ",
    "czechia": "CZ",
    "denmark": "DK",
    "finland": "FI",
    "france": "FR",
    "germany": "DE",
    "great britain": "GB",
    "greece": "GR",
    "hong kong": "HK",
    "hungary": "HU",
    "india": "IN",
    "indonesia": "ID",
    "ireland": "IE",
    "italy": "IT",
    "japan": "JP",
    "japanese": "JP",
    "malaysia": "MY",
    "mexico": "MX",
    "morocco": "MA",
    "netherlands": "NL",
    "norway": "NO",
    "poland": "PL",
    "portugal": "PT",
    "republic of korea": "KR",
    "romania": "RO",
    "south africa": "ZA",
    "south korea": "KR",
    "spain": "ES",
    "sweden": "SE",
    "switzerland": "CH",
    "taiwan": "TW",
    "thailand": "TH",
    "turkey": "TR",
    "turkiye": "TR",
    "uk": "GB",
    "united kingdom": "GB",
    "united states": "US",
    "united states of america": "US",
    "us": "US",
    "usa": "US",
    "u s": "US",
    "u s a": "US",
    "vietnam": "VN",
    "viet nam": "VN",
}


@dataclass(frozen=True, slots=True)
class ValuationMethodMetadata:
    """Lineage metadata applied to valuation method results.

    Args:
        model_provider: LLM provider configured for valuation prompts.
        model_id: Model identifier configured for valuation prompts.
        prompt_sha: Short hash of the primary valuation prompt.
        taric_version: TARIC content version used by the app.

    Returns:
        A reusable immutable metadata bundle.

    Raises:
        None.
    """

    model_provider: str
    model_id: str
    prompt_sha: str
    taric_version: str

    def apply_to_result(self, result: ValuationResult) -> ValuationResult:
        """Apply metadata fields to a valuation result.

        Args:
            result: Result to mutate with lineage metadata.

        Returns:
            The same result with metadata populated.

        Raises:
            None.
        """

        result.model_provider = self.model_provider
        result.model_id = self.model_id
        result.prompt_sha = self.prompt_sha
        result.taric_version = self.taric_version
        result.decided_at = datetime.now(UTC)
        return result


def lineage_text(value: object) -> str | None:
    """Return a text value only when it is a concrete item fact."""

    if isinstance(value, str):
        return value
    return None


def item_text(item_info: object, attr_name: str) -> str | None:
    """Return a stripped item attribute only when it is concrete text."""

    value = getattr(item_info, attr_name, None)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def normalize_country_of_origin(value: object) -> str | None:
    """Return a normalized country of origin or None for missing placeholders."""

    if not isinstance(value, str):
        return None
    normalized = value.strip().strip(".,;:")
    if not normalized or normalized.lower() in {"unknown", "none", "null", "n/a", "na"}:
        return None
    lookup_key = " ".join(
        normalized.replace("_", " ")
        .replace("-", " ")
        .replace(".", "")
        .replace(",", " ")
        .split()
    ).lower()
    mapped_code = _COUNTRY_NAME_TO_ISO2.get(lookup_key)
    if mapped_code:
        return mapped_code
    shared_code = normalize_country_code(normalized)
    if shared_code:
        return shared_code
    return normalized.upper() if len(normalized) == 2 else normalized


def money(value: Decimal) -> Decimal:
    """Round a Decimal amount to cents for audit-facing money values."""

    return value.quantize(_MONEY, rounding=ROUND_HALF_UP)


def item_bool(item_info: object, attr_name: str) -> bool:
    """Return a bool item attribute without treating mocks as truthy."""

    value = getattr(item_info, attr_name, None)
    return value if isinstance(value, bool) else False


def lower_confidence(
    current: ConfidenceLevel | None,
    candidate: ConfidenceLevel,
) -> ConfidenceLevel:
    """Return the lower-confidence value from two confidence levels."""

    if current is None:
        return candidate
    current_level = ConfidenceLevel(current)
    rank = {
        ConfidenceLevel.LOW: 0,
        ConfidenceLevel.MEDIUM: 1,
        ConfidenceLevel.HIGH: 2,
    }
    return current_level if rank[current_level] <= rank[candidate] else candidate


def ecb_customs_reference_date(invoice_date: date) -> date:
    """Return the ECB customs reference date for an invoice date."""

    first_day_of_current_month = invoice_date.replace(day=1)
    previous_month_day = first_day_of_current_month - timedelta(days=1)
    current_day = previous_month_day
    wednesdays: list[date] = []

    while current_day.month == previous_month_day.month:
        if current_day.weekday() == 2:
            wednesdays.append(current_day)
        current_day -= timedelta(days=1)

    if len(wednesdays) >= 2:
        return wednesdays[1]
    if wednesdays:
        return wednesdays[0]
    raise ValueError("No Wednesday found in previous month for ECB customs reference date.")


def create_failure_result(reason: str) -> ValuationResult:
    """Create a placeholder result when valuation fails completely."""

    return ValuationResult(
        transaction_value=Decimal("0"),
        currency="EUR",
        customs_value=Decimal("0"),
        valuation_method="Failed",
        fallback_reason=reason,
        notes=[reason],
    )
