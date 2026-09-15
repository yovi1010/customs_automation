"""Shared country normalization helpers for customs workflows."""

from __future__ import annotations

import re
import unicodedata
from typing import Final

from pydantic import BaseModel, Field


class CountryReference(BaseModel):
    """Canonical country reference used across input-preparation layers.

    Args:
        code: ISO 3166-1 alpha-2 country code.
        name: Canonical English country name.
        aliases: Accepted user-facing aliases.

    Returns:
        Validated country reference.

    Raises:
        pydantic.ValidationError: If fields are invalid.
    """

    code: str = Field(min_length=2, max_length=2)
    name: str
    aliases: tuple[str, ...] = ()


_COUNTRIES: Final[tuple[CountryReference, ...]] = (
    CountryReference(code="AT", name="Austria", aliases=("Австрия",)),
    CountryReference(code="AL", name="Albania", aliases=("Албания",)),
    CountryReference(code="DZ", name="Algeria", aliases=("Алжир",)),
    CountryReference(code="AU", name="Australia", aliases=("Австралия",)),
    CountryReference(code="BA", name="Bosnia and Herzegovina", aliases=("Босна и Херцеговина",)),
    CountryReference(code="BD", name="Bangladesh", aliases=("Бангладеш",)),
    CountryReference(code="BE", name="Belgium", aliases=("Belcika", "Belçika", "Белгия")),
    CountryReference(code="BG", name="Bulgaria", aliases=("България",)),
    CountryReference(code="BR", name="Brazil", aliases=("Бразилия",)),
    CountryReference(code="CA", name="Canada", aliases=("Canadian", "Канада")),
    CountryReference(code="CH", name="Switzerland", aliases=("Swiss", "Швейцария")),
    CountryReference(code="CN", name="China", aliases=("People's Republic of China", "PRC", "Китай")),
    CountryReference(code="CZ", name="Czechia", aliases=("Czech Republic", "Чехия", "Чешка република")),
    CountryReference(
        code="DE",
        name="Germany",
        aliases=(
            "Deutschland",
            "Duitsland",
            "Allemagne",
            "Almanya",
            "Германия",
        ),
    ),
    CountryReference(code="DK", name="Denmark", aliases=("Дания",)),
    CountryReference(code="EE", name="Estonia", aliases=("Естония",)),
    CountryReference(code="EG", name="Egypt", aliases=("Египет",)),
    CountryReference(code="ES", name="Spain", aliases=("Испания",)),
    CountryReference(code="FI", name="Finland", aliases=("Финландия",)),
    CountryReference(code="FO", name="Faroe Islands", aliases=("Фарьорски острови",)),
    CountryReference(code="FR", name="France", aliases=("Франция",)),
    CountryReference(
        code="GB",
        name="United Kingdom",
        aliases=(
            "UK",
            "Britain",
            "Great Britain",
            "Обединено кралство",
            "Обединеното кралство",
            "Великобритания",
        ),
    ),
    CountryReference(code="GE", name="Georgia", aliases=("Грузия",)),
    CountryReference(code="GR", name="Greece", aliases=("Гърция",)),
    CountryReference(code="HK", name="Hong Kong", aliases=("Хонконг",)),
    CountryReference(code="HU", name="Hungary", aliases=("Унгария",)),
    CountryReference(code="ID", name="Indonesia", aliases=("Индонезия",)),
    CountryReference(code="IE", name="Ireland", aliases=("Ирландия",)),
    CountryReference(code="IL", name="Israel", aliases=("Израел",)),
    CountryReference(code="IN", name="India", aliases=("Индия",)),
    CountryReference(code="IS", name="Iceland", aliases=("Исландия",)),
    CountryReference(code="IT", name="Italy", aliases=("Италия",)),
    CountryReference(code="JO", name="Jordan", aliases=("Йордания",)),
    CountryReference(code="JP", name="Japan", aliases=("Japanese", "Япония")),
    CountryReference(
        code="KR",
        name="South Korea",
        aliases=("Korea", "Republic of Korea", "Korean", "Южна Корея", "Република Корея", "Корея"),
    ),
    CountryReference(code="LB", name="Lebanon", aliases=("Ливан",)),
    CountryReference(code="LI", name="Liechtenstein", aliases=("Лихтенщайн",)),
    CountryReference(code="LT", name="Lithuania", aliases=("Литва",)),
    CountryReference(code="LV", name="Latvia", aliases=("Латвия",)),
    CountryReference(code="MA", name="Morocco", aliases=("Мароко",)),
    CountryReference(code="MD", name="Moldova", aliases=("Молдова",)),
    CountryReference(code="ME", name="Montenegro", aliases=("Черна гора",)),  # noqa: RUF001
    CountryReference(code="MK", name="North Macedonia", aliases=("Северна Македония",)),
    CountryReference(code="MX", name="Mexico", aliases=("Mexican", "Мексико",)),
    CountryReference(code="MY", name="Malaysia", aliases=("Малайзия",)),
    CountryReference(code="NL", name="Netherlands", aliases=("The Netherlands", "Holland", "Нидерландия", "Холандия")),
    CountryReference(code="NO", name="Norway", aliases=("Norwegian", "Норвегия")),
    CountryReference(code="PL", name="Poland", aliases=("Полша",)),
    CountryReference(code="PS", name="Palestine", aliases=("Палестина",)),
    CountryReference(code="PT", name="Portugal", aliases=("Португалия",)),
    CountryReference(code="RO", name="Romania", aliases=("Румъния",)),
    CountryReference(code="RS", name="Serbia", aliases=("Сърбия",)),
    CountryReference(code="SE", name="Sweden", aliases=("Швеция",)),
    CountryReference(code="SG", name="Singapore", aliases=("Сингапур",)),
    CountryReference(code="TH", name="Thailand", aliases=("Тайланд",)),
    CountryReference(code="TN", name="Tunisia", aliases=("Тунис",)),
    CountryReference(code="TR", name="Turkey", aliases=("Turkiye", "Türkiye", "Турция")),
    CountryReference(code="TW", name="Taiwan", aliases=("Тайван",)),
    CountryReference(code="UA", name="Ukraine", aliases=("Украйна",)),
    CountryReference(
        code="US",
        name="United States",
        aliases=(
            "USA",
            "U.S.",
            "U.S.A.",
            "United States of America",
            "САЩ",
            "Съединени щати",
            "Съединените щати",
            "Америка",
        ),
    ),
    CountryReference(code="VN", name="Vietnam", aliases=("Viet Nam", "Виетнам")),
    CountryReference(code="ZA", name="South Africa", aliases=("Южна Африка",)),
    CountryReference(code="XK", name="Kosovo", aliases=("Косово",)),
)


_AMBIGUOUS_LOWERCASE_CODES: Final[frozenset[str]] = frozenset({"in", "is", "me", "no"})


def _country_key(value: str) -> str:
    """Return a normalized lookup key for country names and aliases."""

    normalized = unicodedata.normalize("NFKD", value.casefold())
    keyed_chars = [
        char if char.isalnum() else " "
        for char in normalized
        if not unicodedata.combining(char)
    ]
    return re.sub(r"\s+", " ", "".join(keyed_chars)).strip()


_COUNTRY_BY_CODE: Final[dict[str, CountryReference]] = {
    country.code: country for country in _COUNTRIES
}
_COUNTRY_BY_ALIAS: Final[dict[str, CountryReference]] = {
    alias_key: country
    for country in _COUNTRIES
    for alias_key in (
        _country_key(country.code),
        _country_key(country.name),
        *(_country_key(alias) for alias in country.aliases),
    )
    if not (
        country.code.casefold() in _AMBIGUOUS_LOWERCASE_CODES
        and alias_key == _country_key(country.code)
    )
}


def resolve_country_reference(value: str | None) -> CountryReference | None:
    """Resolve a country code, name, or supported alias to a canonical country.

    Args:
        value: User, OCR, or UI country text.

    Returns:
        Canonical country reference, or ``None`` if the value is blank or unknown.

    Raises:
        None.
    """

    raw_value = (value or "").strip()
    if not raw_value:
        return None

    eu_member = re.fullmatch(r"(?:EU|European Union)\s*\(([^()]+)\)", raw_value, re.IGNORECASE)
    if eu_member:
        member = resolve_country_reference(eu_member.group(1))
        return member if member and member.code in EU_MEMBER_COUNTRY_CODES else None

    upper_value = raw_value.upper()
    if upper_value in _COUNTRY_BY_CODE and (
        raw_value.isupper() or raw_value.casefold() not in _AMBIGUOUS_LOWERCASE_CODES
    ):
        return _COUNTRY_BY_CODE[upper_value]

    prefix_match = re.match(r"^\s*([A-Za-z]{2})\s*[-\u2013\u2014:]", raw_value)
    if prefix_match:
        country = _COUNTRY_BY_CODE.get(prefix_match.group(1).upper())
        if country is not None:
            return country

    return _COUNTRY_BY_ALIAS.get(_country_key(raw_value))


def normalize_country_code(value: str | None) -> str | None:
    """Return the ISO-2 country code for supported country text.

    Args:
        value: User, OCR, or UI country text.

    Returns:
        ISO 3166-1 alpha-2 code, or ``None`` when the value is unknown.

    Raises:
        None.
    """

    country = resolve_country_reference(value)
    return country.code if country is not None else None


def normalize_country_name(value: str | None) -> str | None:
    """Return the canonical English country name for supported country text.

    Args:
        value: User, OCR, or UI country text.

    Returns:
        Canonical country name, or ``None`` when the value is unknown.

    Raises:
        None.
    """

    country = resolve_country_reference(value)
    return country.name if country is not None else None


EU_MEMBER_COUNTRY_CODES: Final[frozenset[str]] = frozenset(
    {
        "AT",
        "BE",
        "BG",
        "HR",
        "CY",
        "CZ",
        "DK",
        "EE",
        "FI",
        "FR",
        "DE",
        "GR",
        "HU",
        "IE",
        "IT",
        "LV",
        "LT",
        "LU",
        "MT",
        "NL",
        "PL",
        "PT",
        "RO",
        "SK",
        "SI",
        "ES",
        "SE",
    }
)


def is_eu_member_country(value: str | None) -> bool:
    """Return whether the value normalizes to an EU member state.

    Args:
        value: ISO-2 code or accepted country alias.

    Returns:
        ``True`` when the country is an EU member; otherwise ``False``.
    """

    code = normalize_country_code(value)
    return code in EU_MEMBER_COUNTRY_CODES if code is not None else False
