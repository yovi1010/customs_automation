"""Structured TARIC regulatory-measure fixture importer."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Literal, TypeAlias

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

MeasureMetadataValue: TypeAlias = str | int | float | bool | None

ADD_CVD_MEASURE_TYPES = {552, 554}
QUOTA_MEASURE_TYPES = {122, 123}
PROHIBITION_MEASURE_TYPES = {277, 410, 430, 477}

STRUCTURED_TARIC_MEASURE_FILES = (
    Path("taric_measures") / "official_measures.json",
    Path("taric_cache") / "official_measures.json",
    Path("taric_cache") / "structured_measures.json",
)

MEASURE_TYPE_LABELS: dict[int, str] = {
    552: "Anti-dumping duty",
    554: "Countervailing duty",
    122: "Tariff-rate quota",
    123: "Tariff-rate quota",
    277: "Prohibition/restriction",
    410: "Prohibition/restriction",
    430: "Prohibition/restriction",
    477: "Prohibition/restriction",
}


class TaricMeasureConditionFixture(BaseModel):
    """Document, certificate, or licence condition for a TARIC measure.

    Args:
        document_type_code: TARIC document type code, when supplied.
        document_code: TARIC document or certificate code.
        action_code: TARIC condition action code.
        description: Human-readable condition or document description.
        licence_required: Whether this condition requires an import/export licence.
    """

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    document_type_code: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "document_type_code",
            "documentTypeCode",
            "certificate_type_code",
            "certificateTypeCode",
        ),
    )
    document_code: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "document_code",
            "documentCode",
            "certificate_code",
            "certificateCode",
        ),
    )
    action_code: str | None = Field(
        default=None,
        validation_alias=AliasChoices("action_code", "actionCode"),
    )
    description: str | None = Field(
        default=None,
        validation_alias=AliasChoices("description", "document_description", "documentDescription"),
    )
    licence_required: bool = Field(
        default=False,
        validation_alias=AliasChoices("licence_required", "license_required", "licenceRequired"),
    )


class StructuredTaricMeasureRecord(BaseModel):
    """Official-style TARIC measure record used by offline fixtures.

    Args:
        measure_sid: Stable TARIC measure identifier, when present.
        measure_type_id: TARIC measure type ID.
        measure_type: Human-readable measure type label.
        goods_nomenclature_code: CN or TARIC goods nomenclature code.
        geographical_area_id: Country or area code to which the measure applies.
        geographical_area_description: Human-readable country or area name.
        additional_code_type_id: TARIC additional-code type.
        additional_code: TARIC additional code, often required for ADD/CVD.
        additional_code_description: Additional-code or manufacturer description.
        manufacturer_name: Manufacturer/exporter covered by an ADD/CVD additional code.
        valid_from: Measure validity start date.
        valid_to: Measure validity end date.
        duty_expression: Raw duty expression text.
        regulation_id: TARIC regulation identifier.
        regulation_oj_ref: Official Journal reference.
        regulation_url: Source URL for the regulation, when known.
        description: Source measure description.
        quota_order_number: TARIC quota order number.
        document_type_code: Primary document type code.
        document_code: Primary document/certificate code.
        document_description: Human-readable document or licence text.
        licence_required: Whether the measure requires a licence document.
        conditions: Additional measure condition records.
    """

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    measure_sid: str | None = Field(
        default=None,
        validation_alias=AliasChoices("measure_sid", "measureSid", "sid"),
    )
    measure_type_id: int = Field(
        validation_alias=AliasChoices("measure_type_id", "measureTypeId"),
    )
    measure_type: str | None = Field(
        default=None,
        validation_alias=AliasChoices("measure_type", "measureType", "measure_type_description"),
    )
    goods_nomenclature_code: str = Field(
        validation_alias=AliasChoices(
            "goods_nomenclature_code",
            "goodsNomenclatureCode",
            "goods_nomenclature_item_id",
            "goodsCode",
        ),
    )
    geographical_area_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "geographical_area_id",
            "geographicalAreaId",
            "origin_country",
            "countryCode",
        ),
    )
    geographical_area_description: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "geographical_area_description",
            "geographicalAreaDescription",
            "country_description",
        ),
    )
    additional_code_type_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("additional_code_type_id", "additionalCodeTypeId"),
    )
    additional_code: str | None = Field(
        default=None,
        validation_alias=AliasChoices("additional_code", "additionalCode", "additional_code_id"),
    )
    additional_code_description: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "additional_code_description",
            "additionalCodeDescription",
            "additional_code_text",
        ),
    )
    manufacturer_name: str | None = Field(
        default=None,
        validation_alias=AliasChoices("manufacturer_name", "manufacturerName", "exporter_name"),
    )
    valid_from: str | None = Field(
        default=None,
        validation_alias=AliasChoices("valid_from", "validity_start_date", "validityStartDate"),
    )
    valid_to: str | None = Field(
        default=None,
        validation_alias=AliasChoices("valid_to", "validity_end_date", "validityEndDate"),
    )
    duty_expression: str | None = Field(
        default=None,
        validation_alias=AliasChoices("duty_expression", "dutyExpression", "dutyRate", "duty_rate"),
    )
    regulation_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "regulation_id",
            "regulationId",
            "measure_generating_regulation_id",
            "measureGeneratingRegulationId",
        ),
    )
    regulation_oj_ref: str | None = Field(
        default=None,
        validation_alias=AliasChoices("regulation_oj_ref", "regulationOjRef", "measureOjRef"),
    )
    regulation_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("regulation_url", "regulationUrl"),
    )
    description: str | None = Field(
        default=None,
        validation_alias=AliasChoices("description", "measure_description", "measureDescription"),
    )
    quota_order_number: str | None = Field(
        default=None,
        validation_alias=AliasChoices("quota_order_number", "quotaOrderNumber", "order_number"),
    )
    quota_balance: str | None = Field(
        default=None,
        validation_alias=AliasChoices("quota_balance", "quotaBalance"),
    )
    quota_unit: str | None = Field(
        default=None,
        validation_alias=AliasChoices("quota_unit", "quotaUnit"),
    )
    document_type_code: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "document_type_code",
            "documentTypeCode",
            "certificate_type_code",
            "certificateTypeCode",
        ),
    )
    document_code: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "document_code",
            "documentCode",
            "certificate_code",
            "certificateCode",
        ),
    )
    document_description: str | None = Field(
        default=None,
        validation_alias=AliasChoices("document_description", "documentDescription"),
    )
    licence_required: bool = Field(
        default=False,
        validation_alias=AliasChoices("licence_required", "license_required", "licenceRequired"),
    )
    conditions: list[TaricMeasureConditionFixture] = Field(
        default_factory=list,
        validation_alias=AliasChoices("conditions", "documents", "measure_conditions", "measureConditions"),
    )


def discover_structured_taric_measure_files(data_dir: Path) -> list[Path]:
    """Return structured TARIC measure fixture files under a data directory.

    Args:
        data_dir: Root content data directory.

    Returns:
        Existing structured TARIC fixture paths.
    """

    return [data_dir / relative for relative in STRUCTURED_TARIC_MEASURE_FILES if (data_dir / relative).exists()]


def load_structured_taric_measure_records(path: Path) -> list[StructuredTaricMeasureRecord]:
    """Load structured TARIC measure records from a JSON fixture.

    Args:
        path: JSON file containing either a list of records or a ``records`` array.

    Returns:
        Validated structured TARIC measure records.
    """

    payload: object = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload, dict):
        records_payload = payload.get("records", [])
    else:
        records_payload = payload

    if not isinstance(records_payload, list):
        return []

    records: list[StructuredTaricMeasureRecord] = []
    for item in records_payload:
        if isinstance(item, dict):
            records.append(StructuredTaricMeasureRecord.model_validate(item))
    return records


def normalize_measure_code(code: str) -> str:
    """Normalize a TARIC, CN, or HS code to digits only.

    Args:
        code: Source code value.

    Returns:
        Digits-only code value.
    """

    return re.sub(r"\D", "", code or "")


def normalize_country_code(country: str | None) -> str | None:
    """Normalize a country or area code.

    Args:
        country: Country or geographical-area code.

    Returns:
        Uppercase code, or ``None`` for broad all-country scopes.
    """

    if country is None:
        return None
    normalized = country.strip().upper().replace(" ", "_")
    if normalized in {"", "ALL", "ERGA_OMNES", "ERGAOMNES", "1011"}:
        return None
    return normalized


def measure_label(record: StructuredTaricMeasureRecord) -> str:
    """Return a stable display label for a structured TARIC measure.

    Args:
        record: Structured TARIC measure record.

    Returns:
        Human-readable measure label.
    """

    return record.measure_type or MEASURE_TYPE_LABELS.get(
        record.measure_type_id,
        f"Measure type {record.measure_type_id}",
    )


def measure_metadata_kind(record: StructuredTaricMeasureRecord) -> Literal["quota", "restriction"]:
    """Classify where the measure metadata is stored in the runtime table.

    Args:
        record: Structured TARIC measure record.

    Returns:
        ``quota`` for tariff quotas, otherwise ``restriction``.
    """

    if record.measure_type_id in QUOTA_MEASURE_TYPES or record.quota_order_number:
        return "quota"
    return "restriction"


def normalize_additional_code(record: StructuredTaricMeasureRecord) -> str | None:
    """Return the declaration-ready TARIC additional code.

    Args:
        record: Structured TARIC measure record.

    Returns:
        Normalized additional code, combining type and code when fixtures split them.
    """

    if not record.additional_code:
        return None
    code = record.additional_code.strip().upper()
    type_id = (record.additional_code_type_id or "").strip().upper()
    if type_id and len(code) == 3 and not code.startswith(type_id):
        return f"{type_id}{code}"
    return code


def manufacturer_required(record: StructuredTaricMeasureRecord) -> bool:
    """Return whether manufacturer/exporter details are required.

    Args:
        record: Structured TARIC measure record.

    Returns:
        ``True`` for ADD/CVD measures or manufacturer-specific additional codes.
    """

    return bool(
        record.measure_type_id in ADD_CVD_MEASURE_TYPES
        or record.manufacturer_name
        or record.additional_code_description
    )


def licence_required(record: StructuredTaricMeasureRecord) -> bool:
    """Return whether licence documentation is required.

    Args:
        record: Structured TARIC measure record.

    Returns:
        ``True`` when the record or one of its conditions marks a licence.
    """

    return bool(record.licence_required or any(condition.licence_required for condition in record.conditions))


def primary_document_code(record: StructuredTaricMeasureRecord) -> str | None:
    """Return the primary document or certificate code for a measure.

    Args:
        record: Structured TARIC measure record.

    Returns:
        Primary document code, if supplied.
    """

    if record.document_code:
        return record.document_code.strip().upper()
    for condition in record.conditions:
        if condition.document_code:
            return condition.document_code.strip().upper()
    return None


def primary_document_type_code(record: StructuredTaricMeasureRecord) -> str | None:
    """Return the primary document type code for a measure.

    Args:
        record: Structured TARIC measure record.

    Returns:
        Primary document type code, if supplied.
    """

    if record.document_type_code:
        return record.document_type_code.strip().upper()
    for condition in record.conditions:
        if condition.document_type_code:
            return condition.document_type_code.strip().upper()
    return None


def primary_document_description(record: StructuredTaricMeasureRecord) -> str | None:
    """Return the primary document description for a measure.

    Args:
        record: Structured TARIC measure record.

    Returns:
        Primary document description, if supplied.
    """

    if record.document_description:
        return record.document_description
    for condition in record.conditions:
        if condition.description:
            return condition.description
    return None


def build_measure_metadata(
    record: StructuredTaricMeasureRecord,
    source_document_id: int | None,
) -> dict[str, MeasureMetadataValue]:
    """Build scalar metadata stored in the SQLite runtime bundle.

    Args:
        record: Structured TARIC measure record.
        source_document_id: Source document row ID.

    Returns:
        Metadata payload suitable for JSON storage in SQLite.
    """

    condition_codes = sorted(
        {
            condition.document_code.strip().upper()
            for condition in record.conditions
            if condition.document_code
        }
    )
    metadata: dict[str, MeasureMetadataValue] = {
        "source_family": "taric_official_measures",
        "source_document_id": source_document_id,
        "measure_sid": record.measure_sid,
        "measure_type_id": record.measure_type_id,
        "measure_type": measure_label(record),
        "description": record.description,
        "geographical_area_id": normalize_country_code(record.geographical_area_id),
        "geographical_area_description": record.geographical_area_description,
        "additional_code_type_id": record.additional_code_type_id,
        "additional_code": normalize_additional_code(record),
        "additional_code_description": record.additional_code_description,
        "manufacturer_name": record.manufacturer_name,
        "manufacturer_required": manufacturer_required(record),
        "regulation_id": record.regulation_id,
        "regulation_oj_ref": record.regulation_oj_ref,
        "regulation_url": record.regulation_url,
        "quota_order_number": record.quota_order_number,
        "quota_balance": record.quota_balance,
        "quota_unit": record.quota_unit,
        "document_type_code": primary_document_type_code(record),
        "document_code": primary_document_code(record),
        "document_description": primary_document_description(record),
        "licence_required": licence_required(record),
        "condition_document_codes": ", ".join(condition_codes) if condition_codes else None,
        "condition_count": len(record.conditions),
    }
    return metadata
