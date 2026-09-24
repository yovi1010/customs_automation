"""Type-aware declaration conflict normalization helpers."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from enum import StrEnum
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING

from customs_assistant.batch.trade_dates import (
    TradeDocumentDateStatus,
    parse_trade_document_date,
)
from customs_assistant.core.countries import normalize_country_code as canonical_country_code

if TYPE_CHECKING:
    from customs_assistant.core.models import CustomsMetadataValue

_AMOUNT_TOKEN_RE = re.compile(r"[-+]?\d{1,3}(?:[,\.\s]\d{3})+(?:[.,]\d+)?|[-+]?\d+(?:[.,]\d+)?")
_INVISIBLE_ID_PUNCTUATION_RE = re.compile(r"[\s._/\-]+")
_UNIT_TOKEN_RE = re.compile(
    r"\b(kg|kgs|kilogram|kilograms|t|tonne|tonnes|lb|lbs|pound|pounds|"
    r"pcs|pieces|units|carton|cartons|case|cases|box|boxes|pallet|pallets)\b",
    re.IGNORECASE,
)
_UNIT_ALIASES: dict[str, str] = {
    "kg": "KG",
    "kgs": "KG",
    "kilogram": "KG",
    "kilograms": "KG",
    "t": "T",
    "tonne": "T",
    "tonnes": "T",
    "lb": "LB",
    "lbs": "LB",
    "pound": "LB",
    "pounds": "LB",
    "pcs": "PCS",
    "pieces": "PCS",
    "units": "PCS",
    "carton": "CARTON",
    "cartons": "CARTON",
    "case": "CASE",
    "cases": "CASE",
    "box": "BOX",
    "boxes": "BOX",
    "pallet": "PALLET",
    "pallets": "PALLET",
}

_CURRENCY_ALIASES: dict[str, str] = {
    "€": "EUR",
    "eur": "EUR",
    "euro": "EUR",
    "euros": "EUR",
    "$": "USD",
    "us$": "USD",
    "usd": "USD",
    "dollar": "USD",
    "dollars": "USD",
    "cad": "CAD",
    "canadian dollar": "CAD",
    "gbp": "GBP",
    "£": "GBP",
    "pound": "GBP",
    "pounds": "GBP",
    "bgn": "BGN",
    "лв": "BGN",
    "lev": "BGN",
    "leva": "BGN",
    "cny": "CNY",
    "rmb": "CNY",
    "yuan": "CNY",
    "jpy": "JPY",
    "¥": "JPY",
    "chf": "CHF",
    "try": "TRY",
    "rub": "RUB",
    "inr": "INR",
    "uah": "UAH",
    "zar": "ZAR",
}
_ISO_4217_CODES = frozenset(
    {
        "AED",
        "AFN",
        "ALL",
        "AMD",
        "ANG",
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
        "CUC",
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
        "SLL",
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
        "XAF",
        "XCD",
        "XOF",
        "XPF",
        "YER",
        "ZAR",
        "ZMW",
        "ZWL",
    }
)
_CURRENCY_TOKEN_RE = re.compile(
    r"(?<![A-Za-z])([A-Z]{3})(?![A-Za-z])|[€$£¥]|лв\b",
    re.IGNORECASE,
)

_COUNTRY_ALIASES: dict[str, str] = {
    "at": "AT",
    "aut": "AT",
    "austria": "AT",
    "be": "BE",
    "bel": "BE",
    "belgium": "BE",
    "bg": "BG",
    "bgr": "BG",
    "bulgaria": "BG",
    "българия": "BG",
    "ca": "CA",
    "can": "CA",
    "canada": "CA",
    "ch": "CH",
    "che": "CH",
    "switzerland": "CH",
    "cn": "CN",
    "chn": "CN",
    "china": "CN",
    "people's republic of china": "CN",
    "cz": "CZ",
    "cze": "CZ",
    "czech republic": "CZ",
    "czechia": "CZ",
    "de": "DE",
    "deu": "DE",
    "germany": "DE",
    "deutschland": "DE",
    "dk": "DK",
    "dnk": "DK",
    "denmark": "DK",
    "ee": "EE",
    "est": "EE",
    "estonia": "EE",
    "es": "ES",
    "esp": "ES",
    "spain": "ES",
    "fi": "FI",
    "fin": "FI",
    "finland": "FI",
    "fr": "FR",
    "fra": "FR",
    "france": "FR",
    "gb": "GB",
    "gbr": "GB",
    "uk": "GB",
    "united kingdom": "GB",
    "great britain": "GB",
    "gr": "GR",
    "grc": "GR",
    "greece": "GR",
    "hr": "HR",
    "hrv": "HR",
    "croatia": "HR",
    "hu": "HU",
    "hun": "HU",
    "hungary": "HU",
    "ie": "IE",
    "irl": "IE",
    "ireland": "IE",
    "it": "IT",
    "ita": "IT",
    "italy": "IT",
    "lt": "LT",
    "ltu": "LT",
    "lithuania": "LT",
    "lu": "LU",
    "lux": "LU",
    "luxembourg": "LU",
    "lv": "LV",
    "lva": "LV",
    "latvia": "LV",
    "nl": "NL",
    "nld": "NL",
    "netherlands": "NL",
    "no": "NO",
    "nor": "NO",
    "norway": "NO",
    "pl": "PL",
    "pol": "PL",
    "poland": "PL",
    "pt": "PT",
    "prt": "PT",
    "portugal": "PT",
    "ro": "RO",
    "rou": "RO",
    "romania": "RO",
    "se": "SE",
    "swe": "SE",
    "sweden": "SE",
    "si": "SI",
    "svn": "SI",
    "slovenia": "SI",
    "sk": "SK",
    "svk": "SK",
    "slovakia": "SK",
    "tr": "TR",
    "tur": "TR",
        "turkey": "TR",
        "türkiye": "TR",
        "turkiye": "TR",
    "us": "US",
    "usa": "US",
    "united states": "US",
    "united states of america": "US",
    "vn": "VN",
    "vnm": "VN",
    "vietnam": "VN",
    "viet nam": "VN",
}


@dataclass(frozen=True)
class NormalizedConflictValue:
    """Normalized comparable declaration value.

    Args:
        kind: Logical normalization family, such as amount or country.
        key: Stable comparable value.
        is_missing: Whether the source explicitly had no material value.
    """

    kind: str
    key: str
    is_missing: bool = False


def normalize_conflict_value(
    field_key: str,
    value: CustomsMetadataValue,
) -> NormalizedConflictValue:
    """Normalize a declaration value for conflict comparison.

    Args:
        field_key: Stable declaration field key.
        value: JSON-compatible fact value.

    Returns:
        Type-aware normalized value.
    """

    if is_missing_value(value):
        return NormalizedConflictValue(kind="missing", key="<missing>", is_missing=True)

    if _is_date_field(field_key):
        date_key = _normalize_date_value(value)
        if date_key is not None:
            return NormalizedConflictValue(kind="date", key=date_key)

    if _is_country_field(field_key):
        country = normalize_country_code(str(value))
        if country is not None:
            return NormalizedConflictValue(kind="country", key=country)

    if _is_currency_field(field_key):
        currency = normalize_currency_code(str(value))
        if currency is not None:
            return NormalizedConflictValue(kind="currency", key=currency)

    if _is_invoice_identifier_field(field_key):
        identifier = normalize_identifier(str(value))
        if identifier:
            return NormalizedConflictValue(kind="identifier", key=identifier)

    if _is_party_field(field_key):
        party = normalize_party_identity(value)
        if party:
            return NormalizedConflictValue(kind="party", key=party)

    if _is_decimal_field(field_key):
        amount = parse_decimal_text(str(value))
        if amount is not None:
            currency = normalize_currency_code(str(value)) if _is_amount_currency_field(field_key) else None
            unit = normalize_unit_code(str(value)) if _is_quantity_unit_field(field_key) else None
            suffix = f"|currency:{currency}" if currency else ""
            if unit:
                suffix = f"{suffix}|unit:{unit}"
            return NormalizedConflictValue(
                kind="decimal",
                key=f"{format_decimal_key(amount)}{suffix}",
            )

    return NormalizedConflictValue(
        kind="text",
        key=_normalize_text_value(str(value)),
    )


def _normalize_text_value(value: str) -> str:
    """Normalize benign Unicode, whitespace, and terminal punctuation differences."""

    normalized = unicodedata.normalize("NFKC", value)
    normalized = re.sub(r"\s+", " ", normalized).strip()
    return normalized.rstrip(" \t\r\n.,;:").casefold()


def is_missing_value(value: CustomsMetadataValue) -> bool:
    """Return whether a value explicitly represents empty source data.

    Args:
        value: JSON-compatible declaration value.

    Returns:
        True when the value is empty or only contains empty nested values.
    """

    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, list):
        return not value or all(is_missing_value(item) for item in value)
    if isinstance(value, dict):
        return not value or all(is_missing_value(item) for item in value.values())
    return False


def parse_decimal_text(value: str) -> Decimal | None:
    """Parse a localized decimal number from text.

    Args:
        value: Text containing a quantity or amount.

    Returns:
        Parsed Decimal, or None when no confident numeric value exists.
    """

    match = _AMOUNT_TOKEN_RE.search(value.replace("\u00a0", " ").replace("\u202f", " "))
    if not match:
        return None
    token = match.group(0)
    normalized = _normalize_decimal_token(token)
    if normalized is None:
        return None
    try:
        return Decimal(normalized)
    except InvalidOperation:
        return None


def normalize_country_code(value: str) -> str | None:
    """Normalize confident country text to ISO 3166 alpha-2.

    Args:
        value: Country name or alpha-2/alpha-3 code.

    Returns:
        Alpha-2 country code, or None when the input is not recognized.
    """

    normalized = re.sub(r"[\s._/-]+", " ", value).strip(" ,.;:()").casefold()
    return canonical_country_code(value) or _COUNTRY_ALIASES.get(normalized)


def normalize_currency_code(value: str) -> str | None:
    """Normalize confident currency text to ISO 4217.

    Args:
        value: Currency code, symbol, or common currency name.

    Returns:
        ISO 4217 code, or None when no confident currency is present.
    """

    lowered = re.sub(r"\s+", " ", value).strip(" ,.;:()").casefold()
    if lowered in _CURRENCY_ALIASES:
        return _CURRENCY_ALIASES[lowered]
    for match in _CURRENCY_TOKEN_RE.finditer(value):
        token = match.group(0).strip()
        alias = _CURRENCY_ALIASES.get(token.casefold())
        if alias:
            return alias
        if len(token) == 3 and token.isalpha() and token.upper() in _ISO_4217_CODES:
            return token.upper()
    return None


def normalize_identifier(value: str) -> str:
    """Normalize invoice/reference identifiers for comparison.

    Args:
        value: Identifier text.

    Returns:
        Uppercase identifier without separator-only differences.
    """

    return _INVISIBLE_ID_PUNCTUATION_RE.sub("", value).strip().upper()


_PARTY_ROLE_WORDS = {
    "buyer",
    "consignee",
    "customer",
    "deliverer",
    "exporter",
    "importer",
    "receiver",
    "seller",
    "shipper",
    "supplier",
    "alacak",
    "alici",
    "gonderen",
    "доставчик",
    "износител",
    "купувач",
    "получател",
    "продавач",
}
_PARTY_SUFFIX_WORDS = {
    "anonim",
    "as",
    "co",
    "company",
    "corp",
    "corporation",
    "eood",
    "gmbh",
    "inc",
    "kim",
    "limited",
    "llc",
    "ltd",
    "mad",
    "ood",
    "plc",
    "sa",
    "san",
    "sanayi",
    "sirket",
    "sirketi",
    "sti",
    "tic",
    "ticaret",
    "ve",
}
_PARTY_ADDRESS_WORDS = {
    "address",
    "bagcilar",
    "blok",
    "blvd",
    "bul",
    "bulgaria",
    "buyukdere",
    "cad",
    "cadde",
    "center",
    "city",
    "country",
    "fl",
    "fulya",
    "haskovo",
    "ic",
    "istanbul",
    "kapi",
    "mah",
    "mahm",
    "mh",
    "no",
    "plaza",
    "road",
    "sisli",
    "sofia",
    "str",
    "street",
    "tasocagi",
    "torun",
    "turkey",
    "turkiye",
    "yolu",
}
_PARTY_FORM_TITLE_WORDS = {
    "cmr",
    "consignment",
    "hamule",
    "note",
    "senedi",
    "uluslararasi",
}
_PARTY_FORM_TAIL_RE = re.compile(
    r"\b(?:uluslararas[ıi]\s+hamule\s+senedi|international\s+consignment\s+note|"
    r"lettre\s+de\s+voiture)\b.*$",
    re.IGNORECASE,
)


def normalize_party_identity(value: CustomsMetadataValue) -> str:
    """Normalize company identity while ignoring addresses and OCR formatting."""

    identifier_value: object | None = None
    if isinstance(value, dict):
        identifier_value = value.get("identifier") or value.get("raw_identifier")
        value = value.get("name") or value.get("value") or identifier_value
    folded = str(value or "").translate(
        str.maketrans(
            {
                "ı": "i",
                "İ": "i",
                "ğ": "g",
                "Ğ": "g",
                "ü": "u",
                "Ü": "u",
                "ş": "s",
                "Ş": "s",
                "ö": "o",
                "Ö": "o",
                "ç": "c",
                "Ç": "c",
            }
        )
    )
    folded = _PARTY_FORM_TAIL_RE.sub("", folded)
    lowered = folded.casefold()
    raw_tokens = re.findall(r"[a-zа-я0-9]{2,}", lowered)
    # Strip leading role labels ("Seller Plasmar") but keep role words inside a
    # legal name ("Synthetic Seller Ltd" must not collapse to "SYNTHETIC").
    while raw_tokens and raw_tokens[0] in _PARTY_ROLE_WORDS:
        raw_tokens = raw_tokens[1:]
    tokens = [
        token
        for token in raw_tokens
        if token not in _PARTY_SUFFIX_WORDS
        and token not in _PARTY_ADDRESS_WORDS
        and token not in _PARTY_FORM_TITLE_WORDS
        and not token.isdigit()
    ]
    if tokens:
        return " ".join(tokens).upper()
    identifier_text = str(identifier_value or value or "")
    identifier = re.search(
        r"\b(?:vat|vkn|eik|bg)\s*[:#-]?\s*([a-z]{0,3}\d{7,})\b",
        identifier_text.casefold(),
    )
    if identifier:
        return re.sub(r"\W+", "", identifier.group(1)).upper()
    return ""


def party_identities_match(
    left: CustomsMetadataValue,
    right: CustomsMetadataValue,
) -> bool:
    """Compare party evidence without discarding identifiers or legal-name tokens."""

    left_identifier = _party_identifier(left)
    right_identifier = _party_identifier(right)
    if left_identifier and right_identifier:
        return left_identifier == right_identifier

    left_country = _party_country(left)
    right_country = _party_country(right)
    if left_country and right_country and left_country != right_country:
        return False

    left_name = normalize_party_identity(left)
    right_name = normalize_party_identity(right)
    if not left_name or not right_name:
        return bool(left_identifier and left_identifier == right_identifier)
    if left_name == right_name:
        return True
    left_tokens = frozenset(left_name.split())
    right_tokens = frozenset(right_name.split())
    smaller = left_tokens if len(left_tokens) <= len(right_tokens) else right_tokens
    larger = right_tokens if smaller is left_tokens else left_tokens
    if not smaller.issubset(larger):
        return False
    if len(smaller) >= 2:
        return True
    token = next(iter(smaller))
    if len(token) < 5:
        return False
    larger_name = left_name if larger is left_tokens else right_name
    return token == larger_name.split()[0]


class PartyIdentityRelation(StrEnum):
    """Evidence relationship between two same-role party observations."""

    EQUIVALENT = "equivalent"
    POSSIBLE_ALIAS = "possible_alias"
    CONFLICT = "conflict"


def party_identity_relation(
    left: CustomsMetadataValue,
    right: CustomsMetadataValue,
) -> PartyIdentityRelation:
    """Classify same-role party evidence using explicit identifiers first."""

    left_country = _party_country(left)
    right_country = _party_country(right)
    if left_country and right_country and left_country != right_country:
        return PartyIdentityRelation.CONFLICT

    left_identifier = _party_identifier(left)
    right_identifier = _party_identifier(right)
    if left_identifier and right_identifier:
        return (
            PartyIdentityRelation.EQUIVALENT
            if left_identifier == right_identifier
            else PartyIdentityRelation.CONFLICT
        )
    left_name = normalize_party_identity(left)
    right_name = normalize_party_identity(right)
    if not left_name or not right_name:
        return PartyIdentityRelation.CONFLICT
    if left_name == right_name:
        return PartyIdentityRelation.EQUIVALENT
    if party_identities_match(left, right):
        return PartyIdentityRelation.POSSIBLE_ALIAS
    return PartyIdentityRelation.CONFLICT


def _party_identifier(value: CustomsMetadataValue) -> str:
    """Return a normalized VAT/VKN/EIK identifier when explicitly present."""

    candidates: list[str] = []
    if isinstance(value, dict):
        for key in (
            "identifier",
            "raw_identifier",
            "vat",
            "vat_number",
            "vkn",
            "eik",
            "tax_id",
            "tax_number",
        ):
            candidate = value.get(key)
            if candidate not in (None, ""):
                candidates.append(str(candidate))
        candidates.extend(str(item) for item in value.values() if item not in (None, ""))
    else:
        candidates.append(str(value or ""))
    for candidate in candidates:
        match = re.search(
            r"\b(?:vat|vkn|eik|tax(?:\s*(?:id|number))?|bg)\s*[:#-]?\s*([a-z]{0,3}\d{7,13})\b",
            candidate.casefold(),
        )
        if match:
            return re.sub(r"\W+", "", match.group(1)).upper()
    if isinstance(value, dict):
        for key in (
            "identifier",
            "raw_identifier",
            "vat",
            "vat_number",
            "vkn",
            "eik",
            "tax_id",
            "tax_number",
        ):
            direct = value.get(key)
            if not direct:
                continue
            normalized = re.sub(r"\W+", "", str(direct)).upper()
            if len(normalized) >= 7 and any(character.isdigit() for character in normalized):
                return normalized
    return ""


def _party_country(value: CustomsMetadataValue) -> str:
    """Return an explicit structured country marker without inferring from address text."""

    if not isinstance(value, dict):
        return ""
    for key in ("country_code", "country", "registered_country"):
        country = str(value.get(key) or "").strip().upper()
        if country:
            return country
    return ""


def normalize_unit_code(value: str) -> str | None:
    """Normalize quantity and weight units where explicitly present.

    Args:
        value: Text containing a quantity or weight unit.

    Returns:
        Normalized unit code, or None when no known unit is present.
    """

    match = _UNIT_TOKEN_RE.search(value)
    if not match:
        return None
    return _UNIT_ALIASES[match.group(1).casefold()]


def format_decimal_key(value: Decimal) -> str:
    """Return a non-exponential Decimal key.

    Args:
        value: Decimal amount.

    Returns:
        Stable string representation for dictionary keys.
    """

    return format(value.normalize(), "f")


def _normalize_decimal_token(token: str) -> str | None:
    """Normalize a locale-formatted numeric token into Decimal text."""

    value = re.sub(r"\s+", "", token.strip())
    if not value:
        return None

    comma_positions = [match.start() for match in re.finditer(",", value)]
    dot_positions = [match.start() for match in re.finditer(r"\.", value)]
    if comma_positions and dot_positions:
        decimal_separator = "," if comma_positions[-1] > dot_positions[-1] else "."
        thousands_separator = "." if decimal_separator == "," else ","
        value = value.replace(thousands_separator, "")
        value = value.replace(decimal_separator, ".")
        return value

    if comma_positions:
        return _normalize_single_separator_decimal(value, ",")
    if dot_positions:
        return _normalize_single_separator_decimal(value, ".")
    return value


def _normalize_single_separator_decimal(value: str, separator: str) -> str:
    """Normalize a number with one separator family."""

    parts = value.split(separator)
    if len(parts) == 1:
        return value
    last = parts[-1]
    if len(parts) > 2:
        if len(last) in {1, 2}:
            return "".join(parts[:-1]) + "." + last
        return "".join(parts)
    before, after = parts
    if len(after) in {1, 2}:
        return before + "." + after
    if len(after) == 3 and 1 <= len(before.lstrip("+-")) <= 3:
        return before + after
    return before + "." + after


def _normalize_date_value(value: CustomsMetadataValue) -> str | None:
    """Return an ISO date key when a date can be parsed."""

    if isinstance(value, dict):
        parsed = value.get("parsed_date")
        if isinstance(parsed, str) and parsed.strip():
            return parsed.strip()
        raw = value.get("raw_date")
        if not isinstance(raw, str):
            return None
        parse_result = parse_trade_document_date(raw)
    else:
        parse_result = parse_trade_document_date(str(value))
    if parse_result.status == TradeDocumentDateStatus.PARSED:
        return parse_result.parsed_date.isoformat() if parse_result.parsed_date is not None else None
    return None


def _is_decimal_field(field_key: str) -> bool:
    """Return whether a field should use Decimal normalization."""

    return any(
        token in field_key
        for token in (
            "amount",
            "goods_value",
            ".value",
            "quantity",
            "package_count",
            "weight",
            "freight",
            "insurance",
        )
    )


def _is_date_field(field_key: str) -> bool:
    """Return whether a field should use date normalization."""

    return "date" in field_key


def _is_country_field(field_key: str) -> bool:
    """Return whether a field should use country-code normalization."""

    return "country" in field_key or field_key == "origin.claimed_origin"


def _is_currency_field(field_key: str) -> bool:
    """Return whether a field should use currency-code normalization."""

    return "currency" in field_key


def _is_invoice_identifier_field(field_key: str) -> bool:
    """Return whether a field should use identifier normalization."""

    return "invoice_number" in field_key


def _is_party_field(field_key: str) -> bool:
    """Return whether a field represents a party identity."""

    return field_key.startswith("party.")


def _is_amount_currency_field(field_key: str) -> bool:
    """Return whether a decimal field can carry a currency code."""

    return any(
        token in field_key
        for token in (
            "amount",
            "goods_value",
            ".value",
            "freight",
            "insurance",
        )
    )


def _is_quantity_unit_field(field_key: str) -> bool:
    """Return whether a decimal field can carry a quantity or weight unit."""

    return any(token in field_key for token in ("quantity", "package_count", "weight"))
