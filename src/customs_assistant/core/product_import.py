"""Typed product catalog and ERP row import mapping contracts."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Literal, TypeAlias

from pydantic import BaseModel, Field, computed_field, field_validator


class ProductImportField(StrEnum):
    """Canonical product import fields supported by ERP and catalog mappings.

    Args:
        value: Canonical field name.

    Returns:
        Enumeration value for an importable product field.

    Raises:
        ValueError: If the value is not a supported field.
    """

    SKU = "sku"
    PART_NUMBER = "part_number"
    SUPPLIER = "supplier"
    DESCRIPTION = "description"
    MATERIAL = "material"
    INTENDED_USE = "intended_use"
    ORIGIN_COUNTRY = "origin_country"
    VALUE = "value"
    CURRENCY = "currency"
    WEIGHT = "weight"
    HISTORICAL_CLASSIFICATION = "historical_classification"


class ProductImportIssueSeverity(StrEnum):
    """Severity for product import mapping issues.

    Args:
        value: Machine-readable severity.

    Returns:
        Enumeration value for issue severity.

    Raises:
        ValueError: If the value is not a supported severity.
    """

    WARNING = "warning"
    ERROR = "error"


class HistoricalClassificationSystem(StrEnum):
    """Classification code family inferred from normalized code length.

    Args:
        value: Machine-readable classification code system.

    Returns:
        Classification system value.

    Raises:
        ValueError: If the value is not a supported code family.
    """

    HS = "hs"
    CN = "cn"
    TARIC = "taric"


class ProductImportIssue(BaseModel):
    """Row-level mapping issue for a product catalog import.

    Args:
        severity: Whether the issue blocks the row or only needs review.
        code: Stable machine-readable issue code.
        message: Reviewer-facing explanation.
        field: Canonical field involved, when applicable.
        source_key: Source row header involved, when applicable.

    Returns:
        Validated issue contract.

    Raises:
        pydantic.ValidationError: If required fields are invalid.
    """

    severity: ProductImportIssueSeverity
    code: str
    message: str
    field: ProductImportField | None = None
    source_key: str | None = None


class ProductImportMappedField(BaseModel):
    """Trace of a source header mapped into a canonical product field.

    Args:
        field: Canonical destination field.
        source_key: Header or key from the source row.

    Returns:
        Validated source-to-canonical field mapping.

    Raises:
        pydantic.ValidationError: If required fields are invalid.
    """

    field: ProductImportField
    source_key: str


class HistoricalClassificationImport(BaseModel):
    """Historical classification supplied by an ERP or product catalog row.

    Args:
        code: Normalized numeric HS, CN, or TARIC code.
        code_system: Code family inferred from the number of digits.

    Returns:
        Validated historical classification contract.

    Raises:
        pydantic.ValidationError: If the code is not 6, 8, or 10 digits.
    """

    code: str = Field(pattern=r"^\d{6}(\d{2})?(\d{2})?$")
    code_system: HistoricalClassificationSystem

    @field_validator("code", mode="before")
    @classmethod
    def _normalize_code(cls, value: object) -> str:
        text = _text_value(value)
        if text is None:
            return ""
        return _digits_only(text)


class ProductImportRecord(BaseModel):
    """Canonical product import row mapped from ERP or spreadsheet-like data.

    Args:
        sku: Product SKU or item master key.
        part_number: Manufacturer, supplier, or internal part number.
        supplier: Supplier or vendor name.
        description: Product or goods description.
        material: Product material, composition, or specification text.
        intended_use: Product application or end-use description.
        origin_country: Country of origin or usual origin.
        value: Unit, catalog, or customs-relevant value.
        currency: ISO currency code associated with value.
        weight: Unit, net, or gross weight value.
        historical_classification: Prior HS, CN, or TARIC classification.
        mapped_fields: Source headers mapped into canonical fields.

    Returns:
        Validated canonical product import record.

    Raises:
        pydantic.ValidationError: If typed field values are invalid.
    """

    sku: str | None = None
    part_number: str | None = None
    supplier: str | None = None
    description: str | None = None
    material: str | None = None
    intended_use: str | None = None
    origin_country: str | None = None
    value: Decimal | None = None
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    weight: Decimal | None = None
    historical_classification: HistoricalClassificationImport | None = None
    mapped_fields: list[ProductImportMappedField] = Field(default_factory=list)

    @field_validator(
        "sku",
        "part_number",
        "supplier",
        "description",
        "material",
        "intended_use",
        "origin_country",
        mode="before",
    )
    @classmethod
    def _normalize_optional_text(cls, value: object) -> str | None:
        return _text_value(value)

    @field_validator("currency", mode="before")
    @classmethod
    def _normalize_currency(cls, value: object) -> str | None:
        return _currency_value(value)

    @field_validator("value", "weight", mode="before")
    @classmethod
    def _normalize_decimal(cls, value: object) -> Decimal | None:
        return _decimal_value(value)

    @computed_field  # type: ignore[misc]
    @property
    def identity_key(self) -> str:
        """Return the strongest reusable product identity available.

        Returns:
            SKU, part number, or description in that preference order.
        """

        return self.sku or self.part_number or self.description or ""


class ProductImportRowMapping(BaseModel):
    """Mapping result for one dict-like ERP or product catalog row.

    Args:
        row_number: One-based source row number when known.
        source_name: Source worksheet, file, or adapter name.
        product: Canonical product record when the row is accepted.
        issues: Warnings and errors discovered while mapping the row.

    Returns:
        Validated row mapping result.

    Raises:
        pydantic.ValidationError: If required fields are invalid.
    """

    row_number: int | None = Field(default=None, ge=1)
    source_name: str | None = None
    product: ProductImportRecord | None = None
    issues: list[ProductImportIssue] = Field(default_factory=list)

    @computed_field  # type: ignore[misc]
    @property
    def accepted(self) -> bool:
        """Return whether the source row produced an importable product.

        Returns:
            True when the row has a product and no blocking errors.
        """

        return self.product is not None and not any(
            issue.severity == ProductImportIssueSeverity.ERROR for issue in self.issues
        )


class ProductImportMappingResult(BaseModel):
    """Batch mapping result for dict-like product catalog records.

    Args:
        source_name: Source worksheet, file, or adapter name.
        rows: Typed row mapping results in input order.

    Returns:
        Validated product import mapping batch result.

    Raises:
        pydantic.ValidationError: If row result values are invalid.
    """

    source_name: str | None = None
    rows: list[ProductImportRowMapping] = Field(default_factory=list)

    @computed_field  # type: ignore[misc]
    @property
    def accepted_count(self) -> int:
        """Return the number of accepted product rows.

        Returns:
            Count of rows with importable products.
        """

        return sum(1 for row in self.rows if row.accepted)

    @computed_field  # type: ignore[misc]
    @property
    def rejected_count(self) -> int:
        """Return the number of rejected product rows.

        Returns:
            Count of rows with blocking mapping errors.
        """

        return sum(1 for row in self.rows if not row.accepted)

    def accepted_products(self) -> list[ProductImportRecord]:
        """Return accepted product records in input order.

        Returns:
            Canonical product records for accepted rows.

        Raises:
            None.
        """

        return [row.product for row in self.rows if row.accepted and row.product is not None]


ProductImportHeaderMapping: TypeAlias = Mapping[str, ProductImportField | str]
ProductImportSourceRow: TypeAlias = Mapping[str, object]


def _normalize_header(value: str) -> str:
    normalized = re.sub(r"[^a-z0-9]+", " ", value.casefold())
    return " ".join(normalized.split())


_FIELD_ALIASES: dict[ProductImportField, tuple[str, ...]] = {
    ProductImportField.SKU: (
        "sku",
        "item sku",
        "product sku",
        "item number",
        "itemno",
        "item no",
        "item #",
        "item code",
        "itemcode",
        "product code",
        "productcode",
        "product id",
        "productid",
        "article number",
        "article no",
        "material number",
    ),
    ProductImportField.PART_NUMBER: (
        "part number",
        "partnumber",
        "part no",
        "partno",
        "part #",
        "part",
        "mpn",
        "manufacturer part number",
        "manufacturer part no",
        "mfrpartnumber",
        "mfr part number",
        "supplier part number",
        "vendor part number",
        "supplier item number",
        "vendor item number",
    ),
    ProductImportField.SUPPLIER: (
        "supplier",
        "supplier name",
        "suppliername",
        "vendor",
        "vendor name",
        "vendorname",
        "seller",
        "manufacturer",
    ),
    ProductImportField.DESCRIPTION: (
        "description",
        "product description",
        "productdesc",
        "item description",
        "itemdesc",
        "goods description",
        "long description",
        "commercial description",
        "name",
        "product name",
    ),
    ProductImportField.MATERIAL: (
        "material",
        "material composition",
        "composition",
        "material specs",
        "material specification",
        "fabric",
        "technical material",
    ),
    ProductImportField.INTENDED_USE: (
        "use",
        "usage",
        "intended use",
        "end use",
        "end-use",
        "application",
        "product use",
    ),
    ProductImportField.ORIGIN_COUNTRY: (
        "origin",
        "origin country",
        "country of origin",
        "countryoforigin",
        "coo",
        "made in",
        "country",
        "usual origin",
    ),
    ProductImportField.VALUE: (
        "value",
        "unit value",
        "customs value",
        "invoice value",
        "price",
        "unit price",
        "unitprice",
        "unit cost",
        "unitcost",
        "purchase price",
        "standard cost",
        "cost",
        "erp value",
    ),
    ProductImportField.CURRENCY: (
        "currency",
        "currency code",
        "curr",
        "iso currency",
        "price currency",
    ),
    ProductImportField.WEIGHT: (
        "weight",
        "unit weight",
        "unitweight",
        "net weight",
        "netweight",
        "gross weight",
        "grossweight",
        "item weight",
        "weight kg",
        "net weight kg",
        "gross weight kg",
        "kg",
    ),
    ProductImportField.HISTORICAL_CLASSIFICATION: (
        "historical classification",
        "historical hs code",
        "historical taric",
        "hs code",
        "hscode",
        "cn code",
        "taric code",
        "tariccode",
        "commodity code",
        "commoditycode",
        "customs code",
        "tariff code",
        "hts code",
        "classification",
    ),
}

_ALIAS_INDEX: dict[str, ProductImportField] = {
    _normalize_header(alias): field
    for field, aliases in _FIELD_ALIASES.items()
    for alias in aliases
}
_CURRENCY_SYMBOLS: dict[str, str] = {
    "$": "USD",
    "\u20ac": "EUR",
    "\u00a3": "GBP",
    "\u00a5": "JPY",
}
_KNOWN_CURRENCY_CODES: set[str] = {
    "AED",
    "AUD",
    "BGN",
    "CAD",
    "CHF",
    "CNY",
    "CZK",
    "DKK",
    "EUR",
    "GBP",
    "HKD",
    "HUF",
    "JPY",
    "NOK",
    "PLN",
    "RON",
    "SEK",
    "TRY",
    "USD",
}


def map_product_import_row(
    record: ProductImportSourceRow,
    *,
    row_number: int | None = None,
    source_name: str | None = None,
    header_mapping: ProductImportHeaderMapping | None = None,
) -> ProductImportRowMapping:
    """Map one dict-like ERP or catalog record into a typed product import row.

    Args:
        record: Dict-like source row keyed by column header.
        row_number: One-based row number supplied by a future CSV/XLSX adapter.
        source_name: Source worksheet, file, or adapter label.
        header_mapping: Optional explicit header-to-field overrides.

    Returns:
        Typed row mapping result with product data and row-level issues.

    Raises:
        pydantic.ValidationError: If the returned mapping contract is invalid.
    """

    mapped_values: dict[ProductImportField, object] = {}
    mapped_fields: list[ProductImportMappedField] = []
    issues: list[ProductImportIssue] = []
    normalized_header_mapping = _normalize_header_mapping(header_mapping or {})

    for source_key, raw_value in record.items():
        field = _field_for_source_key(source_key, normalized_header_mapping)
        if field is None or _text_value(raw_value) is None:
            continue
        if field in mapped_values:
            issues.append(
                ProductImportIssue(
                    severity=ProductImportIssueSeverity.WARNING,
                    code="duplicate_field_mapping",
                    message=f"Multiple source columns mapped to {field.value}; kept the first non-empty value.",
                    field=field,
                    source_key=source_key,
                )
            )
            continue
        mapped_values[field] = raw_value
        mapped_fields.append(
            ProductImportMappedField(
                field=field,
                source_key=source_key,
            )
        )

    historical_classification = _historical_classification(
        mapped_values.get(ProductImportField.HISTORICAL_CLASSIFICATION),
        issues,
        _source_key_for_field(mapped_fields, ProductImportField.HISTORICAL_CLASSIFICATION),
    )
    currency = _currency_value(mapped_values.get(ProductImportField.CURRENCY)) or _currency_from_text(
        mapped_values.get(ProductImportField.VALUE)
    )
    value = _decimal_value(mapped_values.get(ProductImportField.VALUE))
    weight = _decimal_value(mapped_values.get(ProductImportField.WEIGHT))
    _append_value_issues(
        issues=issues,
        mapped_values=mapped_values,
        mapped_fields=mapped_fields,
        value=value,
        currency=currency,
        weight=weight,
    )

    product = ProductImportRecord(
        sku=mapped_values.get(ProductImportField.SKU),
        part_number=mapped_values.get(ProductImportField.PART_NUMBER),
        supplier=mapped_values.get(ProductImportField.SUPPLIER),
        description=mapped_values.get(ProductImportField.DESCRIPTION),
        material=mapped_values.get(ProductImportField.MATERIAL),
        intended_use=mapped_values.get(ProductImportField.INTENDED_USE),
        origin_country=_origin_country_value(mapped_values.get(ProductImportField.ORIGIN_COUNTRY)),
        value=value,
        currency=currency,
        weight=weight,
        historical_classification=historical_classification,
        mapped_fields=mapped_fields,
    )
    if not _has_product_identity(product):
        issues.append(
            ProductImportIssue(
                severity=ProductImportIssueSeverity.ERROR,
                code="missing_product_identity",
                message="Row does not contain a SKU, part number, or description.",
            )
        )
        product = None
    elif product.description is None:
        issues.append(
            ProductImportIssue(
                severity=ProductImportIssueSeverity.WARNING,
                code="missing_description",
                message="Row has a product identifier but no description.",
                field=ProductImportField.DESCRIPTION,
            )
        )

    return ProductImportRowMapping(
        row_number=row_number,
        source_name=source_name,
        product=product,
        issues=issues,
    )


def map_product_import_rows(
    records: Sequence[ProductImportSourceRow],
    *,
    source_name: str | None = None,
    first_row_number: int = 1,
    header_mapping: ProductImportHeaderMapping | None = None,
) -> ProductImportMappingResult:
    """Map dict-like ERP or catalog records into typed product import rows.

    Args:
        records: Source rows from a future CSV/XLSX/ERP adapter.
        source_name: Source worksheet, file, or adapter label.
        first_row_number: One-based row number assigned to the first record.
        header_mapping: Optional explicit header-to-field overrides.

    Returns:
        Batch mapping result with accepted and rejected row counts.

    Raises:
        pydantic.ValidationError: If the returned mapping contract is invalid.
    """

    rows = [
        map_product_import_row(
            record,
            row_number=first_row_number + index,
            source_name=source_name,
            header_mapping=header_mapping,
        )
        for index, record in enumerate(records)
    ]
    return ProductImportMappingResult(source_name=source_name, rows=rows)


def _append_value_issues(
    *,
    issues: list[ProductImportIssue],
    mapped_values: dict[ProductImportField, object],
    mapped_fields: list[ProductImportMappedField],
    value: Decimal | None,
    currency: str | None,
    weight: Decimal | None,
) -> None:
    value_source_key = _source_key_for_field(mapped_fields, ProductImportField.VALUE)
    currency_source_key = _source_key_for_field(mapped_fields, ProductImportField.CURRENCY)
    weight_source_key = _source_key_for_field(mapped_fields, ProductImportField.WEIGHT)
    if ProductImportField.VALUE in mapped_values and value is None:
        issues.append(
            ProductImportIssue(
                severity=ProductImportIssueSeverity.WARNING,
                code="invalid_value",
                message="Value column could not be parsed as a decimal amount.",
                field=ProductImportField.VALUE,
                source_key=value_source_key,
            )
        )
    if value is not None and currency is None:
        issues.append(
            ProductImportIssue(
                severity=ProductImportIssueSeverity.WARNING,
                code="missing_currency",
                message="Value is present but no ISO currency could be mapped or inferred.",
                field=ProductImportField.CURRENCY,
                source_key=currency_source_key,
            )
        )
    if ProductImportField.CURRENCY in mapped_values and currency is None:
        issues.append(
            ProductImportIssue(
                severity=ProductImportIssueSeverity.WARNING,
                code="invalid_currency",
                message="Currency column could not be normalized to a 3-letter ISO code.",
                field=ProductImportField.CURRENCY,
                source_key=currency_source_key,
            )
        )
    if ProductImportField.WEIGHT in mapped_values and weight is None:
        issues.append(
            ProductImportIssue(
                severity=ProductImportIssueSeverity.WARNING,
                code="invalid_weight",
                message="Weight column could not be parsed as a decimal value.",
                field=ProductImportField.WEIGHT,
                source_key=weight_source_key,
            )
        )


def _historical_classification(
    value: object,
    issues: list[ProductImportIssue],
    source_key: str | None,
) -> HistoricalClassificationImport | None:
    text = _text_value(value)
    if text is None:
        return None
    code = _digits_only(text)
    code_length = len(code)
    if code_length not in {6, 8, 10}:
        issues.append(
            ProductImportIssue(
                severity=ProductImportIssueSeverity.WARNING,
                code="invalid_historical_classification",
                message="Historical classification must contain 6, 8, or 10 digits.",
                field=ProductImportField.HISTORICAL_CLASSIFICATION,
                source_key=source_key,
            )
        )
        return None
    return HistoricalClassificationImport(
        code=code,
        code_system=_classification_system(code_length),
    )


def _classification_system(code_length: int) -> HistoricalClassificationSystem:
    if code_length == 6:
        return HistoricalClassificationSystem.HS
    if code_length == 8:
        return HistoricalClassificationSystem.CN
    return HistoricalClassificationSystem.TARIC


def _has_product_identity(product: ProductImportRecord) -> bool:
    return bool(product.sku or product.part_number or product.description)


def _source_key_for_field(
    mapped_fields: list[ProductImportMappedField],
    field: ProductImportField,
) -> str | None:
    for mapped_field in mapped_fields:
        if mapped_field.field == field:
            return mapped_field.source_key
    return None


def _field_for_source_key(
    source_key: str,
    header_mapping: dict[str, ProductImportField],
) -> ProductImportField | None:
    normalized = _normalize_header(source_key)
    return header_mapping.get(normalized) or _ALIAS_INDEX.get(normalized)


def _normalize_header_mapping(
    header_mapping: ProductImportHeaderMapping,
) -> dict[str, ProductImportField]:
    return {
        _normalize_header(source_key): _coerce_import_field(field)
        for source_key, field in header_mapping.items()
    }


def _coerce_import_field(field: ProductImportField | str) -> ProductImportField:
    if isinstance(field, ProductImportField):
        return field
    return ProductImportField(field)


def _text_value(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        text = "true" if value else "false"
    else:
        text = str(value)
    text = " ".join(text.strip().split())
    if not text or text.casefold() in {"n/a", "na", "none", "null", "-"}:
        return None
    return text


def _origin_country_value(value: object) -> str | None:
    text = _text_value(value)
    if text is None:
        return None
    if len(text) == 2:
        return text.upper()
    return text


def _currency_value(value: object) -> str | None:
    text = _text_value(value)
    if text is None:
        return None
    if text in _CURRENCY_SYMBOLS:
        return _CURRENCY_SYMBOLS[text]
    upper_text = text.upper()
    if upper_text in _KNOWN_CURRENCY_CODES:
        return upper_text
    match = re.search(r"\b[A-Z]{3}\b", upper_text)
    if match and match.group(0) in _KNOWN_CURRENCY_CODES:
        return match.group(0)
    return None


def _currency_from_text(value: object) -> str | None:
    text = _text_value(value)
    if text is None:
        return None
    for symbol, code in _CURRENCY_SYMBOLS.items():
        if symbol in text:
            return code
    return _currency_value(text)


def _decimal_value(value: object) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(str(value))
    text = _text_value(value)
    if text is None:
        return None
    numeric = _numeric_text(text)
    if numeric is None:
        return None
    try:
        return Decimal(numeric)
    except InvalidOperation:
        return None


def _numeric_text(value: str) -> str | None:
    cleaned = value.strip()
    for symbol in _CURRENCY_SYMBOLS:
        cleaned = cleaned.replace(symbol, "")
    cleaned = re.sub(r"\b[A-Z]{3}\b", "", cleaned.upper())
    cleaned = re.sub(r"[^0-9,.\-]", "", cleaned)
    if not re.search(r"\d", cleaned):
        return None
    if "," in cleaned and "." in cleaned:
        decimal_separator = "," if cleaned.rfind(",") > cleaned.rfind(".") else "."
        grouping_separator = "." if decimal_separator == "," else ","
        cleaned = cleaned.replace(grouping_separator, "")
        if decimal_separator == ",":
            cleaned = cleaned.replace(",", ".")
        return cleaned
    if "," in cleaned:
        return _single_separator_numeric_text(cleaned, ",")
    if cleaned.count(".") > 1:
        parts = cleaned.split(".")
        return "".join(parts[:-1]) + "." + parts[-1]
    return cleaned


def _single_separator_numeric_text(value: str, separator: Literal[",", "."]) -> str:
    parts = value.split(separator)
    if len(parts) == 2 and len(parts[-1]) in {1, 2}:
        return ".".join(parts)
    return "".join(parts)


def _digits_only(value: str) -> str:
    return "".join(character for character in value if character.isdigit())
