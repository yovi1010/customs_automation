# ruff: noqa: RUF001
"""Deterministic multilingual invoice table column-role resolution."""

from __future__ import annotations

import re
import unicodedata
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Iterable

from customs_assistant.batch.document_intelligence.signal_dictionaries import (
    REQUIRED_LANGUAGE_CODES,
    line_item_aliases,
)

TableColumnRole = Literal[
    "index",
    "description",
    "description_component",
    "hs_code",
    "origin",
    "quantity",
    "unit",
    "net_weight",
    "gross_weight",
    "unit_price",
    "tax_value",
    "gross_line_value",
    "line_value",
    "identifier",
]

_CHAR_FOLD = str.maketrans(
    {
        "ı": "i",
        "İ": "i",
        "ç": "c",
        "Ç": "c",
        "ğ": "g",
        "Ğ": "g",
        "ö": "o",
        "Ö": "o",
        "ş": "s",
        "Ş": "s",
        "ü": "u",
        "Ü": "u",
    }
)
_INDEX_ALIASES = frozenset(
    {
        "#",
        "n",
        "no",
        "nr",
        "line",
        "line no",
        "line number",
        "item no",
        "item number",
        "pos",
        "position",
        "номер",
    }
)
_DESCRIPTION_ALIASES = frozenset(
    {
        "description",
        "description of goods",
        "goods description",
        "goods",
        "product",
        "item",
        "commodity",
        "name",
        "details",
        "designation",
        "title",
        "описание",
        "наименование",
        "стока",
        "продукт",
        "warenbezeichnung",
        "aciklama",
        "açıklama",
        "mal tanimi",
        "mal tanımı",
        "mallarin tanimi",
        "malların tanımı",
        "malin tanimi",
        "malın tanımı",
        "mal hizmet aciklamasi",
        "mal hizmet açıklaması",
        "malzeme hizmet aciklamasi",
        "malzeme hizmet açıklaması",
    }
)
_DESCRIPTION_COMPONENT_ALIASES = frozenset(
    {
        "make",
        "brand",
        "model",
        "year",
        "sku",
        "isbn",
        "part",
        "part no",
        "article",
        "catalog",
        "марка",
        "модел",
        "година",
    }
)
_HS_CODE_ALIASES = frozenset(
    {
        "hs",
        "hs code",
        "cn",
        "cn code",
        "taric",
        "taric code",
        "commodity code",
        "customs code",
        "gtip",
        "gtip ihracat",
        "gümrük tarife istatistik pozisyonu",
        "gumruk tarife istatistik pozisyonu",
    }
)
_ORIGIN_ALIASES = frozenset(
    {
        "origin",
        "country of origin",
        "origin country",
        "произход",
        "страна на произход",
        "ursprung",
        "ursprungsland",
        "mense",
        "menşe",
    }
)
_QUANTITY_ALIASES = frozenset(
    {
        "qty",
        "quantity",
        "количество",
        "кол во",
        "кол-во",
        "брой",
        "menge",
        "anzahl",
        "miktar",
    }
)
_UNIT_ALIASES = frozenset(
    {
        "unit",
        "uom",
        "measure",
        "unit of measure",
        "единица",
        "ме",
        "einheit",
        "birim",
    }
)
_NET_WEIGHT_ALIASES = frozenset(
    {
        "net weight",
        "net weight kg",
        "net weight kgs",
        "net kg",
        "net kgs",
        "net wt",
        "net wt kg",
        "net",
        "нето тегло",
        "нето",
        "nettogewicht",
        "poids net",
        "net agirlik",
        "net ağırlık",
        "net agirlik kg",
        "net ağırlık kg",
        "net agirlik net weight",
        "net agirlik net weight kg",
        "net ağırlık net weight",
        "net ağırlık net weight kg",
    }
)
_GROSS_WEIGHT_ALIASES = frozenset(
    {
        "gross weight",
        "gross weight kg",
        "gross weight kgs",
        "gross kg",
        "gross kgs",
        "gross wt",
        "gross wt kg",
        "gross",
        "бруто тегло",
        "бруто",
        "bruttogewicht",
        "poids brut",
        "brut agirlik",
        "brüt ağırlık",
        "brut agirlik kg",
        "brüt ağırlık kg",
        "brut agirlik gross weight",
        "brut agirlik gross weight kg",
        "brüt ağırlık gross weight",
        "brüt ağırlık gross weight kg",
    }
)
_UNIT_PRICE_ALIASES = frozenset(
    {
        "unit price",
        "unitprice",
        "unit cost",
        "price",
        "цена",
        "единична цена",
        "цена за единица",
        "einzelpreis",
        "stückpreis",
        "stueckpreis",
        "birim fiyat",
    }
)
_LINE_VALUE_ALIASES = frozenset(
    {
        "amount",
        "total",
        "line total",
        "line value",
        "value",
        "сума",
        "стойност",
        "betrag",
        "wert",
        "tutar",
        "mal hizmet tutari",
        "mal hizmet tutarı",
        "malzeme hizmet tutari",
        "malzeme hizmet tutarı",
    }
)
_TAX_VALUE_ALIASES = frozenset(
    {"стойност ддс", "ддс стойност", "vat amount", "tax amount"}
)
_GROSS_LINE_VALUE_ALIASES = frozenset(
    {"обща стойност", "gross amount", "gross value"}
)
_IDENTIFIER_ALIASES = frozenset(
    {
        "vin",
        "imei",
        "serial",
        "serial no",
        "serial number",
        "hizmet kodu",
        "mal hizmet kodu",
        "malzeme hizmet kodu",
        "malzeme kodu",
    }
)


def resolve_table_column_role(
    header: str,
    language_codes: Iterable[str] | None = None,
) -> TableColumnRole | None:
    """Return the semantic role for an invoice/goods table column header.

    Args:
        header: Visible table header text or provider column key.
        language_codes: Optional document language hints. The resolver also
            applies the required shared language packs so layout extraction can
            work when language detection has not run.

    Returns:
        A stable column role name, or ``None`` when the header is not a known
        goods/invoice table column.

    Raises:
        None.
    """

    stripped = header.strip()
    if stripped == "#":
        return "index"
    normalized = normalize_table_column_header(header)
    if not normalized:
        return None
    tokens = frozenset(normalized.split())
    languages = _effective_language_codes(language_codes)

    if _matches_alias(normalized, _INDEX_ALIASES, allow_prefix=False):
        return "index"
    if _matches_alias(normalized, _HS_CODE_ALIASES) or tokens.intersection(
        {"hs", "cn", "taric"}
    ):
        return "hs_code"
    if _matches_alias(normalized, _ORIGIN_ALIASES):
        return "origin"
    if _matches_alias(normalized, _IDENTIFIER_ALIASES):
        return "identifier"
    if _matches_alias(normalized, _DESCRIPTION_COMPONENT_ALIASES):
        return "description_component"
    if _matches_alias(normalized, _normalized_aliases(_NET_WEIGHT_ALIASES), allow_prefix=False):
        return "net_weight"
    if _matches_alias(normalized, _normalized_aliases(_GROSS_WEIGHT_ALIASES), allow_prefix=False):
        return "gross_weight"
    if _matches_alias(
        normalized,
        _normalized_aliases(_TAX_VALUE_ALIASES),
        allow_prefix=False,
    ):
        return "tax_value"
    if _matches_alias(
        normalized,
        _normalized_aliases(_GROSS_LINE_VALUE_ALIASES),
        allow_prefix=False,
    ):
        return "gross_line_value"

    unit_price_aliases = _aliases_for("unit_price", languages) | _normalized_aliases(
        _UNIT_PRICE_ALIASES
    )
    if _matches_alias(normalized, unit_price_aliases):
        return "unit_price"

    line_value_aliases = _aliases_for("total_price", languages) | _normalized_aliases(
        _LINE_VALUE_ALIASES
    )
    if _matches_alias(normalized, line_value_aliases):
        return "line_value"

    quantity_aliases = _aliases_for("quantity", languages) | _normalized_aliases(
        _QUANTITY_ALIASES
    )
    if _matches_alias(normalized, quantity_aliases):
        return "quantity"

    if _matches_alias(normalized, _normalized_aliases(_UNIT_ALIASES)):
        return "unit"

    description_aliases = _aliases_for("description", languages) | _normalized_aliases(
        _DESCRIPTION_ALIASES
    )
    if _matches_alias(normalized, description_aliases):
        return "description"

    return None


def normalize_table_column_header(header: str) -> str:
    """Return a matching key for multilingual table headers.

    Args:
        header: Visible table header text.

    Returns:
        Unicode-aware lowercase text with diacritics folded and punctuation
        collapsed to single spaces.

    Raises:
        None.
    """

    folded = unicodedata.normalize("NFKD", header.casefold()).translate(_CHAR_FOLD)
    without_marks = "".join(char for char in folded if not unicodedata.combining(char))
    without_box = re.sub(r"^\s*\d{1,2}\)\s*", "", without_marks)
    return re.sub(r"[_\W]+", " ", without_box, flags=re.UNICODE).strip()


def _effective_language_codes(language_codes: Iterable[str] | None) -> tuple[str, ...]:
    """Return language hints plus required packs without duplicates."""

    codes: list[str] = []
    for code in [*(language_codes or ()), *REQUIRED_LANGUAGE_CODES]:
        normalized = str(code).strip().casefold()
        if normalized and normalized not in codes:
            codes.append(normalized)
    return tuple(codes)


def _aliases_for(
    header_name: Literal["description", "quantity", "unit_price", "total_price"],
    language_codes: tuple[str, ...],
) -> frozenset[str]:
    """Return normalized line-item aliases from shared language packs."""

    return _normalized_aliases(line_item_aliases(language_codes, header_name))


def _normalized_aliases(aliases: Iterable[str]) -> frozenset[str]:
    """Return aliases normalized with the same logic as headers."""

    return frozenset(
        normalized
        for alias in aliases
        if (normalized := normalize_table_column_header(alias))
    )


def _matches_alias(
    normalized: str,
    aliases: Iterable[str],
    *,
    allow_prefix: bool = True,
) -> bool:
    """Return whether a normalized header matches an alias exactly or by prefix."""

    for alias in sorted(aliases, key=len, reverse=True):
        normalized_alias = normalize_table_column_header(alias)
        if not normalized_alias:
            continue
        if normalized == normalized_alias:
            return True
        if (
            allow_prefix
            and len(normalized_alias) >= 3
            and normalized.startswith(f"{normalized_alias} ")
        ):
            return True
    return False
