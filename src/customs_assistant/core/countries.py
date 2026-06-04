"""Shared country normalization helpers for customs workflows."""

from __future__ import annotations

import re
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
    CountryReference(code="AT", name="Austria"),
    CountryReference(code="BE", name="Belgium"),
    CountryReference(code="BG", name="Bulgaria"),
    CountryReference(code="CA", name="Canada", aliases=("Canadian",)),
    CountryReference(code="CH", name="Switzerland", aliases=("Swiss",)),
    CountryReference(code="CN", name="China", aliases=("People's Republic of China", "PRC")),
    CountryReference(code="CZ", name="Czechia", aliases=("Czech Republic",)),
    CountryReference(code="DE", name="Germany"),
    CountryReference(code="DK", name="Denmark"),
    CountryReference(code="EE", name="Estonia"),
    CountryReference(code="ES", name="Spain"),
    CountryReference(code="FI", name="Finland"),
    CountryReference(code="FR", name="France"),
    CountryReference(code="GB", name="United Kingdom", aliases=("UK", "Britain", "Great Britain")),
    CountryReference(code="GR", name="Greece"),
    CountryReference(code="HU", name="Hungary"),
    CountryReference(code="IE", name="Ireland"),
    CountryReference(code="IS", name="Iceland"),
    CountryReference(code="IT", name="Italy"),
    CountryReference(code="JP", name="Japan", aliases=("Japanese",)),
    CountryReference(code="KR", name="South Korea", aliases=("Korea", "Republic of Korea", "Korean")),
    CountryReference(code="LI", name="Liechtenstein"),
    CountryReference(code="LT", name="Lithuania"),
    CountryReference(code="LV", name="Latvia"),
    CountryReference(code="MX", name="Mexico"),
    CountryReference(code="NL", name="Netherlands", aliases=("The Netherlands", "Holland")),
    CountryReference(code="NO", name="Norway", aliases=("Norwegian",)),
    CountryReference(code="PL", name="Poland"),
    CountryReference(code="PT", name="Portugal"),
    CountryReference(code="RO", name="Romania"),
    CountryReference(code="SE", name="Sweden"),
    CountryReference(code="SG", name="Singapore"),
    CountryReference(code="TR", name="Turkey", aliases=("Turkiye",)),
    CountryReference(code="UA", name="Ukraine"),
    CountryReference(code="US", name="United States", aliases=("USA", "U.S.", "U.S.A.", "United States of America")),
    CountryReference(code="VN", name="Vietnam", aliases=("Viet Nam",)),
)


def _country_key(value: str) -> str:
    """Return a normalized lookup key for country names and aliases."""

    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", value.casefold())).strip()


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
    if not (country.code in {"IS", "NO"} and alias_key == _country_key(country.code))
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

    upper_value = raw_value.upper()
    if upper_value in _COUNTRY_BY_CODE and (
        raw_value.isupper() or raw_value.casefold() not in {"is", "no"}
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
