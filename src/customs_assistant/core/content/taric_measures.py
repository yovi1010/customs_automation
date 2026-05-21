"""Structured TARIC regulatory-measure fixture importer."""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypeAlias

from defusedxml import ElementTree as SafeElementTree
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, ValidationError, model_validator

from customs_assistant.core.taric_risk_matrix import (
    RESTRICTION_MEASURE_TYPES,
    TaricMeasureRiskMatrixDecision,
    TaricMeasureRiskMatrixInput,
    evaluate_taric_measure_risk,
)

if TYPE_CHECKING:
    from xml.etree.ElementTree import Element

MeasureMetadataValue: TypeAlias = str | int | float | bool | None | list[object] | dict[str, object]
JsonMapping: TypeAlias = Mapping[str, object]
JsonPath: TypeAlias = str | tuple[str, ...]

PROHIBITION_MEASURE_TYPES = RESTRICTION_MEASURE_TYPES

STRUCTURED_TARIC_MEASURE_FILES = (
    Path("taric_measures") / "official_measures.json",
    Path("taric_measures") / "official_measures.xml",
    Path("taric_cache") / "official_measures.json",
    Path("taric_cache") / "official_measures.xml",
    Path("taric_cache") / "structured_measures.json",
    Path("taric_cache") / "structured_measures.xml",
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


def _as_mapping(value: object) -> JsonMapping | None:
    if isinstance(value, Mapping):
        return value
    return None


def _as_sequence(value: object) -> Sequence[object]:
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return value
    return ()


def _get_path(data: JsonMapping, path: JsonPath) -> object:
    current: object = data
    parts = (path,) if isinstance(path, str) else path
    for part in parts:
        current_mapping = _as_mapping(current)
        if current_mapping is None or part not in current_mapping:
            return None
        current = current_mapping[part]
    return current


def _first_value(data: JsonMapping, paths: Sequence[JsonPath]) -> object:
    for path in paths:
        value = _get_path(data, path)
        if value not in (None, ""):
            return value
    return None


def _first_mapping(data: JsonMapping, paths: Sequence[JsonPath]) -> JsonMapping | None:
    value = _first_value(data, paths)
    return _as_mapping(value)


def _text_value(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, (str, int, float)):
        text = str(value).strip()
        return text or None
    return None


def _int_value(value: object) -> int | None:
    text = _text_value(value)
    if text is None:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _first_text(data: JsonMapping, paths: Sequence[JsonPath]) -> str | None:
    for path in paths:
        text = _text_value(_get_path(data, path))
        if text is not None:
            return text
    return None


def _first_bool(data: JsonMapping, paths: Sequence[JsonPath]) -> bool | None:
    value = _first_value(data, paths)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    text = _text_value(value)
    if text is None:
        return None
    lowered = text.lower()
    if lowered in {"1", "true", "yes", "y"}:
        return True
    if lowered in {"0", "false", "no", "n"}:
        return False
    return None


def _xml_local_name(tag: str) -> str:
    if tag.startswith("{"):
        return tag.rsplit("}", maxsplit=1)[-1]
    return tag.rsplit(":", maxsplit=1)[-1]


def _canonical_xml_key(tag: str) -> str:
    local_name = _xml_local_name(tag).strip()
    if not local_name:
        return local_name
    if "." not in local_name and "-" not in local_name and "_" not in local_name and " " not in local_name:
        return local_name[:1].lower() + local_name[1:]

    parts = [part for part in re.split(r"[\s._-]+", local_name) if part]
    if not parts:
        return local_name
    normalized_parts = [part[:1].lower() + part[1:] for part in parts]
    camel = normalized_parts[0] + "".join(part[:1].upper() + part[1:] for part in normalized_parts[1:])
    if camel == "measureCondition":
        return "measureConditions"
    if camel == "measureConditionComponent":
        return "measureConditionComponents"
    return camel


def _xml_element_to_object(element: Element) -> object:
    children = list(element)
    text = (element.text or "").strip()
    payload: dict[str, object] = {
        _canonical_xml_key(name): value.strip()
        for name, value in element.attrib.items()
        if value.strip()
    }
    if not children:
        if payload:
            if text:
                payload["text"] = text
            return payload
        return text

    for child in children:
        child_key = _canonical_xml_key(child.tag)
        child_value = _xml_element_to_object(child)
        existing = payload.get(child_key)
        if existing is None:
            payload[child_key] = child_value
        elif isinstance(existing, list):
            existing.append(child_value)
        else:
            payload[child_key] = [existing, child_value]

    if text:
        payload.setdefault("text", text)
    return payload


def _parse_xml_payload(text: str) -> object:
    root = SafeElementTree.fromstring(text)
    root_key = _canonical_xml_key(root.tag)
    root_payload = _xml_element_to_object(root)
    if isinstance(root_payload, Mapping):
        return {root_key: dict(root_payload)}
    return {root_key: root_payload}


def _set_first_text(target: dict[str, object], key: str, data: JsonMapping, paths: Sequence[JsonPath]) -> None:
    if target.get(key) not in (None, ""):
        return
    value = _first_text(data, paths)
    if value is not None:
        target[key] = value


def _set_first_bool(target: dict[str, object], key: str, data: JsonMapping, paths: Sequence[JsonPath]) -> None:
    if target.get(key) not in (None, ""):
        return
    value = _first_bool(data, paths)
    if value is not None:
        target[key] = value


def _append_payloads_from_value(payloads: list[object], value: object, wrapper_keys: Sequence[str]) -> None:
    value_mapping = _as_mapping(value)
    if value_mapping is not None:
        flattened = False
        parent_context = {
            key: item
            for key, item in value_mapping.items()
            if key not in wrapper_keys
        }
        for wrapper_key in wrapper_keys:
            nested = value_mapping.get(wrapper_key)
            if nested is None:
                continue
            nested_sequence = _as_sequence(nested)
            if nested_sequence:
                for item in nested_sequence:
                    _append_payloads_from_value(
                        payloads,
                        _merge_parent_context(parent_context, item),
                        wrapper_keys,
                    )
            else:
                _append_payloads_from_value(
                    payloads,
                    _merge_parent_context(parent_context, nested),
                    wrapper_keys,
                )
            flattened = True
        if not flattened:
            payloads.append(value_mapping)
        return

    payloads.extend(_as_sequence(value))


def _merge_parent_context(parent_context: JsonMapping, value: object) -> object:
    value_mapping = _as_mapping(value)
    if value_mapping is None or not parent_context:
        return value
    merged = dict(parent_context)
    merged.update(value_mapping)
    return merged


def _stringify_duty_expression(value: object) -> str | None:
    direct = _text_value(value)
    if direct is not None:
        return direct

    value_mapping = _as_mapping(value)
    if value_mapping is not None:
        text = _first_text(
            value_mapping,
            (
                "formatted",
                "expression",
                "duty_expression",
                "dutyExpression",
                "dutyRate",
                "rate",
                "amount",
            ),
        )
        if text is not None:
            unit = _first_text(value_mapping, ("unit", "unitCode", "measurementUnitCode"))
            return f"{text} {unit}".strip() if unit and unit not in text else text

    parts = [
        part
        for item in _as_sequence(value)
        if (part := _stringify_duty_expression(item)) is not None
    ]
    return " + ".join(parts) if parts else None


def _format_oj_reference(data: JsonMapping) -> str | None:
    direct = _first_text(
        data,
        (
            "regulation_oj_ref",
            "regulationOjRef",
            "measureOjRef",
            ("officialJournal", "reference"),
            ("oj", "reference"),
        ),
    )
    if direct:
        return direct

    oj = _first_mapping(data, (("officialJournal",), ("official_journal",), ("oj",)))
    if oj is None:
        return None
    series = _first_text(oj, ("series", "type", "ojSeries"))
    number = _first_text(oj, ("number", "ojNumber", "officialJournalNumber"))
    page = _first_text(oj, ("page", "ojPage", "officialJournalPage"))
    year = _first_text(oj, ("year", "publicationYear"))
    if not (series or number):
        return None
    number_text = f"{year}/{number}" if year and number and year not in number else number
    page_text = f", p. {page}" if page else ""
    return f"OJ {series or ''} {number_text or ''}{page_text}".strip()


def _looks_like_licence(text: str | None) -> bool:
    if text is None:
        return False
    lowered = text.lower()
    return "licence" in lowered or "license" in lowered


def _looks_like_proof(text: str | None) -> bool:
    if text is None:
        return False
    lowered = text.lower()
    return "proof" in lowered or "certificate" in lowered or "presentation of" in lowered


def _collect_condition_payloads(data: JsonMapping) -> list[object]:
    payloads: list[object] = []
    wrapper_keys = (
        "measureCondition",
        "measureConditions",
        "condition",
        "conditions",
        "measureConditionComponent",
        "measureConditionComponents",
    )
    for key in (
        "conditions",
        "condition",
        "documents",
        "certificates",
        "requiredDocuments",
        "required_documents",
        "measure_conditions",
        "measureConditions",
        "measureCondition",
        "measureConditionComponents",
    ):
        value = data.get(key)
        if value is not None:
            _append_payloads_from_value(payloads, value, wrapper_keys)

    return payloads


def _regulation_role_from_key(key: str) -> str:
    normalized = re.sub(r"(?<!^)([A-Z])", r"_\1", key).replace("-", "_").lower()
    return re.sub(r"_+", "_", normalized)


def _collect_regulation_payloads(data: JsonMapping) -> list[dict[str, object]]:
    payloads: list[dict[str, object]] = []
    wrapper_keys = ("regulation", "regulations", "measureRegulation", "measureRegulations")
    for key in (
        "measureGeneratingRegulation",
        "measure_generating_regulation",
        "regulation",
        "baseRegulation",
        "justificationRegulation",
        "modificationRegulation",
        "completeAbrogationRegulation",
        "regulations",
        "measureRegulations",
    ):
        value = data.get(key)
        if value is None:
            continue
        collected: list[object] = []
        _append_payloads_from_value(collected, value, wrapper_keys)
        for item in collected:
            item_mapping = _as_mapping(item)
            if item_mapping is None:
                continue
            payload = dict(item_mapping)
            payload.setdefault("role", _regulation_role_from_key(key))
            payloads.append(payload)
    return payloads


def _source_query_values(data: JsonMapping) -> dict[str, str]:
    query_paths: dict[str, tuple[JsonPath, ...]] = {
        "taric_code": ("taric_code", "taricCode", "Taric", "goods_nomenclature_code"),
        "simulation_date": ("simulation_date", "simulationDate", "SimDate", "DatePicker"),
        "language": ("language", "Lang", "lang"),
        "area": ("area", "Area", "geographical_area_id"),
        "measure_type": ("measure_type", "measureType", "MeasType"),
        "additional_code": ("additional_code", "additionalCode", "AdditionalCode"),
        "order_number": ("order_number", "orderNumber", "OrderNum"),
        "regulation": ("regulation", "Regulation", "regulation_id"),
        "start_publication": ("start_publication", "startPublication", "StartPub"),
        "end_publication": ("end_publication", "endPublication", "EndPub"),
        "measure_start_date": ("measure_start_date", "measureStartDate", "measStartDat"),
        "measure_end_date": ("measure_end_date", "measureEndDate", "measEndDat"),
        "publication_action": ("publication_action", "publicationAction", "publish", "PUBLISH"),
        "record_sequence_number": ("record_sequence_number", "recordSequenceNumber", "REC_SEQ_NUM"),
        "source_workbook": ("source_workbook", "sourceWorkbook"),
        "source_sheet": ("source_sheet", "sourceSheet"),
    }
    query: dict[str, str] = {}
    for key, paths in query_paths.items():
        value = _first_text(data, paths)
        if value is not None:
            query[key] = value
    return query


def _extract_source_metadata_values(data: JsonMapping) -> dict[str, object]:
    metadata: dict[str, object] = {}

    for nested_key in ("source_metadata", "sourceMetadata", "provenance"):
        nested = _as_mapping(data.get(nested_key))
        if nested is not None:
            metadata.update(_extract_source_metadata_values(nested))

    source_payload = _as_mapping(data.get("source"))
    if source_payload is not None:
        metadata.update(_extract_source_metadata_values(source_payload))

    field_paths: dict[str, tuple[JsonPath, ...]] = {
        "source_family": ("source_family", "sourceFamily"),
        "source": ("source", "source_label", "sourceLabel", "label"),
        "source_file": ("source_file", "sourceFile", "path", "file", "filename"),
        "source_url": ("source_url", "sourceUrl", "url", "uri"),
        "source_title": ("source_title", "sourceTitle", "title"),
        "language": ("language", "Lang", "lang"),
        "fetched_at": ("fetched_at", "fetchedAt", "retrieved_at", "retrievedAt", "captured_at", "capturedAt"),
        "checksum_sha256": ("checksum_sha256", "checksumSha256", "sha256", "checksum"),
        "content_type": ("content_type", "contentType"),
    }
    for key, paths in field_paths.items():
        value = _first_text(data, paths)
        if value is not None:
            metadata[key] = value
    for key, paths in {
        "http_status_code": ("http_status_code", "httpStatusCode", "status_code", "statusCode"),
        "byte_count": ("byte_count", "byteCount", "bytes"),
    }.items():
        value = _int_value(_first_value(data, paths))
        if value is not None:
            metadata[key] = value

    relationships_payload = _as_mapping(data.get("relationships"))
    if relationships_payload is not None:
        metadata["relationships"] = {
            str(key): value
            for key, value in relationships_payload.items()
            if isinstance(value, str | int | float | bool) or value is None
        }

    query: dict[str, str] = {}
    existing_query = _as_mapping(data.get("query"))
    if existing_query is not None:
        query.update(_source_query_values(existing_query))
    request_payload = _as_mapping(data.get("request"))
    if request_payload is not None:
        query.update(_source_query_values(request_payload))
    filters_payload = _as_mapping(data.get("filters"))
    if filters_payload is not None:
        query.update(_source_query_values(filters_payload))
    query.update(_source_query_values(data))
    if query:
        existing = metadata.get("query")
        if isinstance(existing, dict):
            query = {**{str(key): str(value) for key, value in existing.items()}, **query}
        metadata["query"] = query

    return metadata


class TaricMeasureSourceMetadata(BaseModel):
    """Source and fetch provenance for normalized TARIC measure records.

    Args:
        source_family: Source family identifier for content lineage.
        source: Human-readable source label supplied by the input payload.
        source_record_index: Zero-based record index in the source payload.
        source_file: Local file path or captured bronze artifact path.
        source_url: Official source URL, when available.
        source_title: Human-readable source title.
        language: Source language code.
        fetched_at: Timestamp when the source was captured.
        checksum_sha256: SHA-256 checksum of the captured source.
        query: Fetch or extraction query parameters used to produce the source.
        relationships: Diagnostics for XLSX relationship joins that produced this record.
    """

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    source_family: str = Field(
        default="taric_official_measures",
        validation_alias=AliasChoices("source_family", "sourceFamily"),
    )
    source: str | None = Field(
        default=None,
        validation_alias=AliasChoices("source", "source_label", "sourceLabel", "label"),
    )
    source_record_index: int | None = Field(
        default=None,
        validation_alias=AliasChoices("source_record_index", "sourceRecordIndex", "record_index"),
    )
    source_file: str | None = Field(
        default=None,
        validation_alias=AliasChoices("source_file", "sourceFile", "path", "file", "filename"),
    )
    source_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("source_url", "sourceUrl", "url", "uri"),
    )
    source_title: str | None = Field(
        default=None,
        validation_alias=AliasChoices("source_title", "sourceTitle", "title"),
    )
    language: str | None = Field(default=None, validation_alias=AliasChoices("language", "Lang", "lang"))
    fetched_at: str | None = Field(
        default=None,
        validation_alias=AliasChoices("fetched_at", "fetchedAt", "retrieved_at", "retrievedAt"),
    )
    checksum_sha256: str | None = Field(
        default=None,
        validation_alias=AliasChoices("checksum_sha256", "checksumSha256", "sha256", "checksum"),
    )
    http_status_code: int | None = Field(
        default=None,
        validation_alias=AliasChoices("http_status_code", "httpStatusCode", "status_code", "statusCode"),
    )
    content_type: str | None = Field(
        default=None,
        validation_alias=AliasChoices("content_type", "contentType"),
    )
    byte_count: int | None = Field(
        default=None,
        validation_alias=AliasChoices("byte_count", "byteCount", "bytes"),
    )
    query: dict[str, str] = Field(default_factory=dict)
    relationships: dict[str, object] = Field(default_factory=dict)


class TaricMeasureRegulationFixture(BaseModel):
    """Regulation and Official Journal metadata attached to a TARIC measure.

    Args:
        role: Regulation role, for example measure-generating or base regulation.
        regulation_id: TARIC or CELEX-style regulation identifier.
        regulation_url: Official regulation URL, when supplied.
        regulation_oj_ref: Formatted Official Journal reference.
        official_journal_series: OJ series code.
        official_journal_number: OJ number.
        official_journal_page: OJ page.
        official_journal_year: OJ publication year.
    """

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    role: str | None = Field(default=None, validation_alias=AliasChoices("role", "regulation_role", "regulationRole"))
    regulation_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("regulation_id", "regulationId", "id", "roleId"),
    )
    regulation_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("regulation_url", "regulationUrl", "url", "sourceUrl"),
    )
    regulation_oj_ref: str | None = Field(
        default=None,
        validation_alias=AliasChoices("regulation_oj_ref", "regulationOjRef", "measureOjRef"),
    )
    official_journal_series: str | None = Field(
        default=None,
        validation_alias=AliasChoices("official_journal_series", "officialJournalSeries", "series", "ojSeries"),
    )
    official_journal_number: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "official_journal_number",
            "officialJournalNumber",
            "number",
            "ojNumber",
        ),
    )
    official_journal_page: str | None = Field(
        default=None,
        validation_alias=AliasChoices("official_journal_page", "officialJournalPage", "page", "ojPage"),
    )
    official_journal_year: str | None = Field(
        default=None,
        validation_alias=AliasChoices("official_journal_year", "officialJournalYear", "year", "publicationYear"),
    )

    @model_validator(mode="before")
    @classmethod
    def _normalize_official_regulation(cls, data: object) -> object:
        """Normalize nested official-journal regulation shapes."""

        source = _as_mapping(data)
        if source is None:
            return data
        normalized: dict[str, object] = dict(source)
        _set_first_text(
            normalized,
            "regulation_id",
            source,
            ("regulation_id", "regulationId", "id", "roleId", "measureGeneratingRegulationId"),
        )
        _set_first_text(normalized, "regulation_url", source, ("regulation_url", "regulationUrl", "url", "sourceUrl"))
        oj = _first_mapping(source, (("officialJournal",), ("official_journal",), ("oj",)))
        if oj is not None:
            _set_first_text(normalized, "official_journal_series", oj, ("series", "type", "ojSeries"))
            _set_first_text(normalized, "official_journal_number", oj, ("number", "ojNumber", "officialJournalNumber"))
            _set_first_text(normalized, "official_journal_page", oj, ("page", "ojPage", "officialJournalPage"))
            _set_first_text(normalized, "official_journal_year", oj, ("year", "publicationYear"))
        if normalized.get("regulation_oj_ref") in (None, ""):
            oj_ref = _format_oj_reference(normalized)
            if oj_ref is not None:
                normalized["regulation_oj_ref"] = oj_ref
        return normalized


class TaricMeasureConditionFixture(BaseModel):
    """Document, certificate, or licence condition for a TARIC measure.

    Args:
        document_type_code: TARIC document type code, when supplied.
        document_code: TARIC document or certificate code.
        action_code: TARIC condition action code.
        action_description: Human-readable action description.
        condition_code: TARIC condition code, when supplied.
        description: Human-readable condition or document description.
        licence_required: Whether this condition requires an import/export licence.
        proof_required: Whether this condition requires proof/certificate evidence.
    """

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    document_type_code: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "document_type_code",
            "documentTypeCode",
            "certificate_type_code",
            "certificateTypeCode",
            "certificateType",
            "documentType",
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
        validation_alias=AliasChoices("action_code", "actionCode", "condition_action_code", "conditionActionCode"),
    )
    action_description: str | None = Field(
        default=None,
        validation_alias=AliasChoices("action_description", "actionDescription", "condition_action_description"),
    )
    condition_code: str | None = Field(
        default=None,
        validation_alias=AliasChoices("condition_code", "conditionCode"),
    )
    description: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "description",
            "document_description",
            "documentDescription",
            "certificate_description",
            "certificateDescription",
        ),
    )
    requirement: str | None = Field(
        default=None,
        validation_alias=AliasChoices("requirement", "requirement_text", "requirementText"),
    )
    licence_required: bool = Field(
        default=False,
        validation_alias=AliasChoices("licence_required", "license_required", "licenceRequired"),
    )
    proof_required: bool = Field(
        default=False,
        validation_alias=AliasChoices("proof_required", "proofRequired", "certificate_required", "certificateRequired"),
    )

    @model_validator(mode="before")
    @classmethod
    def _normalize_official_condition(cls, data: object) -> object:
        """Normalize nested official document/certificate condition shapes."""

        source = _as_mapping(data)
        if source is None:
            return data

        normalized: dict[str, object] = dict(source)
        for wrapper_key in ("measureCondition", "condition"):
            wrapped = _as_mapping(source.get(wrapper_key))
            if wrapped is None:
                continue
            normalized = dict(wrapped)
            normalized.update({key: value for key, value in source.items() if key != wrapper_key})
            source = normalized
            break

        document = _first_mapping(
            source,
            (
                ("document",),
                ("certificate",),
                ("requiredDocument",),
                ("required_document",),
                ("proof",),
                ("licence",),
                ("license",),
            ),
        )
        if document is None:
            for component in _as_sequence(source.get("measureConditionComponents")):
                component_mapping = _as_mapping(component)
                if component_mapping is None:
                    continue
                document = _first_mapping(
                    component_mapping,
                    (
                        ("document",),
                        ("certificate",),
                        ("requiredDocument",),
                        ("required_document",),
                        ("proof",),
                        ("licence",),
                        ("license",),
                    ),
                )
                if document is not None:
                    break

        action = _first_mapping(
            source,
            (
                ("action",),
                ("conditionAction",),
                ("condition_action",),
            ),
        )

        if document is not None:
            _set_first_text(
                normalized,
                "document_type_code",
                document,
                (
                    "document_type_code",
                    "documentTypeCode",
                    "certificate_type_code",
                    "certificateTypeCode",
                    "typeCode",
                    "certificateType",
                    "documentType",
                    "type",
                ),
            )
            _set_first_text(
                normalized,
                "document_code",
                document,
                (
                    "document_code",
                    "documentCode",
                    "certificate_code",
                    "certificateCode",
                    "certificateId",
                    "documentId",
                    "code",
                    "id",
                ),
            )
            _set_first_text(
                normalized,
                "description",
                document,
                (
                    "description",
                    "text",
                    "documentDescription",
                    "certificateDescription",
                    "name",
                ),
            )

        _set_first_text(
            normalized,
            "condition_code",
            source,
            (
                "condition_code",
                "conditionCode",
                ("condition", "code"),
            ),
        )
        _set_first_text(
            normalized,
            "requirement",
            source,
            (
                "requirement",
                "requirementText",
                "requirement_text",
                "condition",
                "text",
            ),
        )
        if action is not None:
            _set_first_text(normalized, "action_code", action, ("code", "actionCode", "conditionActionCode"))
            _set_first_text(
                normalized,
                "action_description",
                action,
                ("description", "text", "actionDescription"),
            )

        combined_text = " ".join(
            text
            for text in (
                _text_value(normalized.get("description")),
                _text_value(normalized.get("requirement")),
                _text_value(normalized.get("document_type_code")),
            )
            if text
        )
        if "licence_required" not in normalized and "license_required" not in normalized:
            normalized["licence_required"] = _looks_like_licence(combined_text) or (
                _text_value(normalized.get("document_type_code")) or ""
            ).upper() == "L"
        if "proof_required" not in normalized:
            normalized["proof_required"] = _looks_like_proof(combined_text)
        return normalized


class TaricMeasureFootnoteFixture(BaseModel):
    """Footnote metadata attached to a TARIC measure.

    Args:
        footnote_id: TARIC footnote identifier.
        description: Human-readable footnote text.
        language: Footnote language code, when supplied.
        valid_from: Footnote validity start date, when supplied.
        valid_to: Footnote validity end date, when supplied.
    """

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    footnote_id: str = Field(
        validation_alias=AliasChoices("footnote_id", "footnoteId", "id", "code", "footnote"),
    )
    description: str | None = Field(
        default=None,
        validation_alias=AliasChoices("description", "text", "descr", "DESCR"),
    )
    language: str | None = Field(
        default=None,
        validation_alias=AliasChoices("language", "lang", "LANG_COD"),
    )
    valid_from: str | None = Field(
        default=None,
        validation_alias=AliasChoices("valid_from", "validity_start_date", "startDate"),
    )
    valid_to: str | None = Field(
        default=None,
        validation_alias=AliasChoices("valid_to", "validity_end_date", "endDate"),
    )


class StructuredTaricMeasureRecord(BaseModel):
    """Official-style TARIC measure record used by offline fixtures.

    Args:
        measure_sid: Stable TARIC measure identifier, when present.
        measure_type_id: TARIC measure type ID.
        measure_type: Human-readable measure type label.
        goods_nomenclature_code: CN or TARIC goods nomenclature code.
        goods_nomenclature_description: Official goods nomenclature description.
        goods_nomenclature_level: Nomenclature level such as CN8 or TARIC10.
        goods_nomenclature_parent_code: Parent goods nomenclature code.
        goods_nomenclature_declarable: Whether the goods code is declarable.
        geographical_area_id: Country or area code to which the measure applies.
        geographical_area_description: Human-readable country or area name.
        geographical_area_members: Country members of a regional/geographical area.
        excluded_countries: Countries excluded from a broad geographical-area measure.
        additional_code_type_id: TARIC additional-code type.
        additional_code: TARIC additional code, often required for ADD/CVD.
        additional_code_sid: TARIC additional-code internal SID, when present.
        additional_taric_code: Declaration-ready TARIC additional code.
        additional_code_description: Additional-code or manufacturer description.
        manufacturer_name: Manufacturer/exporter covered by an ADD/CVD additional code.
        manufacturer_code: Manufacturer/exporter code, when supplied separately.
        add_cvd_exposure: Whether this record is an ADD/CVD exposure.
        quota_exposure: Whether this record is a quota exposure.
        risk_category: Declaration-facing risk category for this measure.
        manufacturer_required: Whether manufacturer/additional-code review is required.
        proof_required: Whether proof/certificate evidence is required.
        valid_from: Measure validity start date.
        valid_to: Measure validity end date.
        duty_expression: Raw duty expression text.
        regulation_id: TARIC regulation identifier.
        regulation_oj_ref: Official Journal reference.
        regulation_url: Source URL for the regulation, when known.
        regulations: Regulation/OJ metadata records attached to the measure.
        description: Source measure description.
        quota_order_number: TARIC quota order number.
        quota_balance: Current or available quota balance.
        quota_unit: Quota balance unit.
        quota_critical_state: TARIC quota critical state/status text.
        document_type_code: Primary document type code.
        document_code: Primary document/certificate code.
        document_description: Human-readable document or licence text.
        licence_required: Whether the measure requires a licence document.
        conditions: Additional measure condition records.
        footnotes: Footnote metadata attached to the measure.
        source_metadata: Source and fetch provenance for this record.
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
            "goodsNomenclatureItemId",
            "goodsCode",
        ),
    )
    goods_nomenclature_description: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "goods_nomenclature_description",
            "goodsNomenclatureDescription",
            "goods_description",
            "goodsDescription",
        ),
    )
    goods_nomenclature_level: str | None = Field(
        default=None,
        validation_alias=AliasChoices("goods_nomenclature_level", "goodsNomenclatureLevel"),
    )
    goods_nomenclature_parent_code: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "goods_nomenclature_parent_code",
            "goodsNomenclatureParentCode",
        ),
    )
    goods_nomenclature_declarable: bool | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "goods_nomenclature_declarable",
            "goodsNomenclatureDeclarable",
            "declarable",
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
    geographical_area_members: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices(
            "geographical_area_members",
            "geographicalAreaMembers",
            "area_members",
            "members",
        ),
    )
    excluded_countries: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices(
            "excluded_countries",
            "excludedCountries",
            "excluded_geographical_areas",
            "excludedGeographicalAreas",
        ),
    )
    additional_code_type_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("additional_code_type_id", "additionalCodeTypeId"),
    )
    additional_code: str | None = Field(
        default=None,
        validation_alias=AliasChoices("additional_code", "additionalCode", "additional_code_id", "additionalCodeId"),
    )
    additional_code_sid: str | None = Field(
        default=None,
        validation_alias=AliasChoices("additional_code_sid", "additionalCodeSid", "additionalSid"),
    )
    additional_taric_code: str | None = Field(
        default=None,
        validation_alias=AliasChoices("additional_taric_code", "additionalTaricCode"),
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
    manufacturer_code: str | None = Field(
        default=None,
        validation_alias=AliasChoices("manufacturer_code", "manufacturerCode", "exporter_code", "exporterCode"),
    )
    add_cvd_exposure: bool = Field(
        default=False,
        validation_alias=AliasChoices("add_cvd_exposure", "addCvdExposure"),
    )
    quota_exposure: bool = Field(
        default=False,
        validation_alias=AliasChoices("quota_exposure", "quotaExposure"),
    )
    risk_category: str | None = Field(
        default=None,
        validation_alias=AliasChoices("risk_category", "riskCategory"),
    )
    manufacturer_required: bool = Field(
        default=False,
        validation_alias=AliasChoices("manufacturer_required", "manufacturerRequired"),
    )
    proof_required: bool = Field(
        default=False,
        validation_alias=AliasChoices("proof_required", "proofRequired"),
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
    regulations: list[TaricMeasureRegulationFixture] = Field(default_factory=list)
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
    quota_critical_state: str | None = Field(
        default=None,
        validation_alias=AliasChoices("quota_critical_state", "quotaCriticalState", "criticalState"),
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
            "certificateId",
            "documentId",
        ),
    )
    document_description: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "document_description",
            "documentDescription",
            "certificate_description",
            "certificateDescription",
        ),
    )
    licence_required: bool = Field(
        default=False,
        validation_alias=AliasChoices("licence_required", "license_required", "licenceRequired"),
    )
    conditions: list[TaricMeasureConditionFixture] = Field(
        default_factory=list,
        validation_alias=AliasChoices("conditions", "documents", "measure_conditions", "measureConditions"),
    )
    footnotes: list[TaricMeasureFootnoteFixture] = Field(default_factory=list)
    source_metadata: TaricMeasureSourceMetadata | None = Field(
        default=None,
        validation_alias=AliasChoices("source_metadata", "sourceMetadata"),
    )

    @model_validator(mode="before")
    @classmethod
    def _normalize_official_record(cls, data: object) -> object:
        """Normalize nested official TARIC measure export shapes."""

        source = _as_mapping(data)
        if source is None:
            return data

        nested_measure = _first_mapping(source, (("measure",), ("measureRecord",), ("measure_record",)))
        normalized: dict[str, object]
        if nested_measure is None:
            normalized = dict(source)
        else:
            normalized = dict(nested_measure)
            normalized.update(
                {
                    key: value
                    for key, value in source.items()
                    if key not in {"measure", "measureRecord", "measure_record"}
                }
            )

        measure_type = _first_mapping(normalized, (("measureType",), ("measure_type",)))
        geographical_area = _first_mapping(normalized, (("geographicalArea",), ("geographical_area",)))
        additional_code = _first_mapping(normalized, (("additionalCode",), ("additional_code",)))
        additional_code_type = _first_mapping(
            normalized,
            (("additionalCodeType",), ("additional_code_type",), ("additionalCode", "type")),
        )
        quota = _first_mapping(normalized, (("quota",), ("quotaOrderNumber",), ("quotaDefinition",)))
        regulations = _collect_regulation_payloads(normalized)
        regulation = regulations[0] if regulations else None
        goods = _first_mapping(normalized, (("goodsNomenclature",), ("goods_nomenclature",)))
        validity = _first_mapping(normalized, (("validity",), ("validityPeriod",), ("validity_period",)))
        duty = _first_value(normalized, ("dutyExpression", "duty_expression", "dutyRate", "duty_rate"))
        document = _first_mapping(
            normalized,
            (
                ("document",),
                ("certificate",),
                ("requiredDocument",),
                ("required_document",),
            ),
        )

        _set_first_text(normalized, "measure_sid", normalized, ("measure_sid", "measureSid", "sid", "measureSidId"))
        if measure_type is not None:
            _set_first_text(
                normalized,
                "measure_type_id",
                measure_type,
                ("id", "measureTypeId", "measure_type_id", "typeId"),
            )
            _set_first_text(
                normalized,
                "measure_type",
                measure_type,
                ("description", "measureTypeDescription", "label", "name"),
            )
        if goods is not None:
            _set_first_text(
                normalized,
                "goods_nomenclature_code",
                goods,
                (
                    "goods_nomenclature_code",
                    "goodsNomenclatureCode",
                    "goodsNomenclatureItemId",
                    "itemId",
                    "code",
                ),
            )
        if geographical_area is not None:
            _set_first_text(
                normalized,
                "geographical_area_id",
                geographical_area,
                ("id", "areaId", "geographicalAreaId", "code"),
            )
            _set_first_text(
                normalized,
                "geographical_area_description",
                geographical_area,
                ("description", "name", "areaDescription", "geographicalAreaDescription"),
            )
            area_members = _country_codes_from_payload(
                _first_value(
                    geographical_area,
                    ("members", "countries", "geographicalAreas", "children"),
                )
            )
            if area_members and not normalized.get("geographical_area_members"):
                normalized["geographical_area_members"] = area_members

        excluded_countries = _country_codes_from_payload(
            _first_value(
                normalized,
                (
                    "excluded_countries",
                    "excludedCountries",
                    "excluded_geographical_areas",
                    "excludedGeographicalAreas",
                    "excludedAreas",
                ),
            )
        )
        if excluded_countries:
            normalized["excluded_countries"] = excluded_countries
        if additional_code_type is not None:
            _set_first_text(
                normalized,
                "additional_code_type_id",
                additional_code_type,
                ("id", "typeId", "code", "additionalCodeTypeId", "additional_code_type_id"),
            )
        _set_first_text(
            normalized,
            "additional_code_type_id",
            normalized,
            ("additional_code_type_id", "additionalCodeTypeId", "additionalCodeType", "typeId"),
        )
        if additional_code is not None:
            _set_first_text(
                normalized,
                "additional_code_type_id",
                additional_code,
                ("typeId", "type", "additionalCodeTypeId", "additional_code_type_id"),
            )
            _set_first_text(
                normalized,
                "additional_code",
                additional_code,
                ("code", "id", "additionalCode", "additionalCodeId", "additional_code_id"),
            )
            _set_first_text(
                normalized,
                "additional_code_sid",
                additional_code,
                ("sid", "additionalCodeSid", "additionalSid"),
            )
            _set_first_text(
                normalized,
                "additional_code_description",
                additional_code,
                ("description", "name", "additionalCodeDescription", "text"),
            )
            _set_first_text(
                normalized,
                "manufacturer_name",
                additional_code,
                (
                    "manufacturerName",
                    "manufacturer_name",
                    "exporterName",
                    "exporter_name",
                    ("manufacturer", "name"),
                    ("exporter", "name"),
                ),
            )
            _set_first_text(
                normalized,
                "manufacturer_code",
                additional_code,
                (
                    "manufacturerCode",
                    "manufacturer_code",
                    "exporterCode",
                    "exporter_code",
                    ("manufacturer", "code"),
                    ("exporter", "code"),
                ),
            )
        else:
            _set_first_text(
                normalized,
                "additional_code",
                normalized,
                ("additionalCode", "additional_code", "additionalCodeId", "additional_code_id"),
            )
        if quota is not None:
            _set_first_text(
                normalized,
                "quota_order_number",
                quota,
                ("orderNumber", "quotaOrderNumber", "order_number", "number", "id"),
            )
            _set_first_text(
                normalized,
                "quota_balance",
                quota,
                (
                    "balance",
                    "quotaBalance",
                    "availableBalance",
                    "openingBalance",
                    "amount",
                    ("balance", "amount"),
                    ("availableBalance", "amount"),
                    ("openingBalance", "amount"),
                ),
            )
            _set_first_text(
                normalized,
                "quota_unit",
                quota,
                (
                    "unit",
                    "quotaUnit",
                    "unitCode",
                    "measurementUnitCode",
                    "measurementUnit",
                    "monetaryUnitCode",
                    ("balance", "unit"),
                    ("balance", "unitCode"),
                    ("balance", "measurementUnitCode"),
                    ("availableBalance", "unitCode"),
                    ("availableBalance", "measurementUnitCode"),
                    ("openingBalance", "unitCode"),
                ),
            )
            _set_first_text(
                normalized,
                "quota_critical_state",
                quota,
                (
                    "criticalState",
                    "quotaCriticalState",
                    "status",
                    "state",
                    ("critical", "state"),
                ),
            )
        if regulation is not None:
            _set_first_text(
                normalized,
                "regulation_id",
                regulation,
                ("id", "regulationId", "roleId", "measureGeneratingRegulationId"),
            )
            _set_first_text(normalized, "regulation_url", regulation, ("url", "regulationUrl", "sourceUrl"))
            oj_ref = _format_oj_reference(regulation)
            if oj_ref and normalized.get("regulation_oj_ref") in (None, ""):
                normalized["regulation_oj_ref"] = oj_ref
        if regulations:
            normalized["regulations"] = regulations
        if document is not None:
            _set_first_text(
                normalized,
                "document_type_code",
                document,
                (
                    "document_type_code",
                    "documentTypeCode",
                    "certificate_type_code",
                    "certificateTypeCode",
                    "typeCode",
                    "certificateType",
                    "documentType",
                    "type",
                ),
            )
            _set_first_text(
                normalized,
                "document_code",
                document,
                (
                    "document_code",
                    "documentCode",
                    "certificate_code",
                    "certificateCode",
                    "certificateId",
                    "documentId",
                    "code",
                    "id",
                ),
            )
            _set_first_text(
                normalized,
                "document_description",
                document,
                (
                    "description",
                    "text",
                    "documentDescription",
                    "certificateDescription",
                    "name",
                ),
            )
        if validity is not None:
            _set_first_text(
                normalized,
                "valid_from",
                validity,
                ("startDate", "validityStartDate", "valid_from", "from"),
            )
            _set_first_text(
                normalized,
                "valid_to",
                validity,
                ("endDate", "validityEndDate", "valid_to", "to"),
            )

        _set_first_text(
            normalized,
            "valid_from",
            normalized,
            ("valid_from", "validity_start_date", "validityStartDate", "startDate"),
        )
        _set_first_text(
            normalized,
            "valid_to",
            normalized,
            ("valid_to", "validity_end_date", "validityEndDate", "endDate"),
        )
        if normalized.get("duty_expression") in (None, ""):
            duty_expression = _stringify_duty_expression(duty)
            if duty_expression is not None:
                normalized["duty_expression"] = duty_expression
        _set_first_text(
            normalized,
            "description",
            normalized,
            ("description", "measure_description", "measureDescription", "text"),
        )
        _set_first_bool(
            normalized,
            "licence_required",
            normalized,
            ("licence_required", "license_required", "licenceRequired", "licenseRequired"),
        )

        nested_conditions = _collect_condition_payloads(normalized)
        if nested_conditions and "conditions" not in normalized:
            normalized["conditions"] = nested_conditions
        return normalized


class TaricMeasureImportIssue(BaseModel):
    """Validation issue for a raw TARIC measure record.

    Args:
        record_index: Zero-based record index in the source payload.
        reason: Human-readable validation failure.
    """

    record_index: int
    reason: str


class TaricMeasureImportReport(BaseModel):
    """Quality report for normalized official TARIC measures.

    Args:
        source: Source filename or label, when provided.
        total_records: Raw records found in the payload.
        valid_records: Records that validated against the canonical model.
        invalid_records: Records skipped due to validation errors.
        measure_type_counts: Count of valid records by TARIC measure type ID.
        goods_code_count: Number of unique goods codes in valid records.
        origin_count: Number of unique country/geographical-area scopes.
        add_cvd_count: Valid ADD/CVD records.
        quota_count: Valid tariff-quota records.
        licence_required_count: Records requiring licence evidence.
        proof_required_count: Records requiring proof/certificate evidence.
        manufacturer_required_count: Records requiring manufacturer/additional-code review.
        additional_code_count: Records carrying a normalized additional code.
        add_cvd_additional_code_count: ADD/CVD records carrying a normalized additional code.
        add_cvd_manufacturer_count: ADD/CVD records carrying manufacturer/exporter metadata.
        document_metadata_count: Records carrying document/certificate metadata.
        quota_order_number_count: Quota records carrying an order number.
        quota_balance_count: Quota records carrying balance metadata.
        quota_unit_count: Quota records carrying unit metadata.
        condition_count: Total normalized condition rows.
        document_condition_count: Condition rows carrying a document/certificate code.
        quota_metadata_count: Quota records carrying order, balance, or unit metadata.
        geographical_group_member_count: Total normalized country members in group scopes.
        geographical_exclusion_count: Total normalized excluded countries.
        source_metadata_count: Records carrying source/fetch provenance.
        missing_regulation_count: Records without regulation ID.
        missing_oj_reference_count: Records without OJ reference.
        missing_validity_start_count: Records without validity start date.
        missing_duty_expression_count: Records without duty-expression text.
        declaration_review_required_count: Records that require reviewer evidence/signoff.
        blocked_measure_count: Records that should block automatic approval.
        coverage_gaps: Actionable production coverage gaps detected from the counts.
        issues: Invalid record details.
    """

    source: str | None = None
    total_records: int = 0
    valid_records: int = 0
    invalid_records: int = 0
    measure_type_counts: dict[str, int] = Field(default_factory=dict)
    goods_code_count: int = 0
    origin_count: int = 0
    add_cvd_count: int = 0
    quota_count: int = 0
    licence_required_count: int = 0
    proof_required_count: int = 0
    manufacturer_required_count: int = 0
    additional_code_count: int = 0
    add_cvd_additional_code_count: int = 0
    add_cvd_manufacturer_count: int = 0
    document_metadata_count: int = 0
    quota_order_number_count: int = 0
    quota_balance_count: int = 0
    quota_unit_count: int = 0
    condition_count: int = 0
    document_condition_count: int = 0
    quota_metadata_count: int = 0
    geographical_group_member_count: int = 0
    geographical_exclusion_count: int = 0
    source_metadata_count: int = 0
    missing_regulation_count: int = 0
    missing_oj_reference_count: int = 0
    missing_validity_start_count: int = 0
    missing_duty_expression_count: int = 0
    declaration_review_required_count: int = 0
    blocked_measure_count: int = 0
    coverage_gaps: list[str] = Field(default_factory=list)
    issues: list[TaricMeasureImportIssue] = Field(default_factory=list)


class TaricMeasureNormalizationResult(BaseModel):
    """Normalized official TARIC measures plus quality report.

    Args:
        records: Canonical records ready for ``official_measures.json``.
        report: Quality report for the normalized records.
    """

    records: list[dict[str, object]] = Field(default_factory=list)
    report: TaricMeasureImportReport


def _source_metadata_from_payload(
    payload: object,
    source: str | None,
) -> TaricMeasureSourceMetadata | None:
    values: dict[str, object] = {}
    payload_mapping = _as_mapping(payload)
    if payload_mapping is not None:
        values.update(_extract_source_metadata_values(payload_mapping))
    if source:
        values.setdefault("source", source)
        values.setdefault("source_file", source)
    if not values:
        return None
    return TaricMeasureSourceMetadata.model_validate(values)


def _record_source_metadata(
    item: JsonMapping,
    *,
    base: TaricMeasureSourceMetadata | None,
    source: str | None,
    index: int,
) -> TaricMeasureSourceMetadata | None:
    values: dict[str, object] = base.model_dump(mode="json", exclude_none=True) if base else {}
    base_query = values.get("query") if isinstance(values.get("query"), dict) else {}

    record_values = _extract_source_metadata_values(item)
    nested_measure = _first_mapping(item, (("measure",), ("measureRecord",), ("measure_record",)))
    if nested_measure is not None:
        record_values.update(_extract_source_metadata_values(nested_measure))

    record_query = record_values.pop("query", {})
    if isinstance(record_query, dict):
        values["query"] = {
            **{str(key): str(value) for key, value in base_query.items()},
            **{str(key): str(value) for key, value in record_query.items()},
        }
    elif base_query:
        values["query"] = {str(key): str(value) for key, value in base_query.items()}

    values.update(record_values)
    if source:
        values.setdefault("source", source)
        values.setdefault("source_file", source)
    values["source_record_index"] = index

    if len(values) == 1:
        return None
    return TaricMeasureSourceMetadata.model_validate(values)


def discover_structured_taric_measure_files(data_dir: Path) -> list[Path]:
    """Return structured TARIC measure fixture files under a data directory.

    Args:
        data_dir: Root content data directory.

    Returns:
        Existing structured TARIC fixture paths.
    """

    return [data_dir / relative for relative in STRUCTURED_TARIC_MEASURE_FILES if (data_dir / relative).exists()]


def _extract_record_payloads(payload: object) -> list[object]:
    record_keys = (
        "records",
        "measures",
        "measure",
        "measureRecords",
        "measureRecord",
        "items",
        "data",
    )
    if isinstance(payload, dict):
        for key in record_keys:
            records_payload = payload.get(key)
            if isinstance(records_payload, list):
                return records_payload
            if isinstance(records_payload, Mapping) and key in {"measure", "measureRecord"}:
                return [records_payload]
        if _looks_like_measure_payload(payload):
            return [payload]
        for value in payload.values():
            records = _extract_record_payloads(value)
            if records:
                return records
        return []
    else:
        records_payload = payload

    if not isinstance(records_payload, list):
        return []
    return records_payload


def _looks_like_measure_payload(payload: JsonMapping) -> bool:
    measure_keys = {
        "measureType",
        "measure_type",
        "measureTypeId",
        "measure_type_id",
    }
    goods_keys = {
        "goodsNomenclature",
        "goods_nomenclature",
        "goodsNomenclatureCode",
        "goodsNomenclatureItemId",
        "goods_nomenclature_code",
        "goods_nomenclature_item_id",
        "goodsCode",
    }
    return any(key in payload for key in measure_keys) and any(key in payload for key in goods_keys)


def load_structured_taric_measure_payload(path: Path) -> object:
    """Load structured TARIC measure payloads from JSON or XML files.

    Args:
        path: Raw official-style JSON or XML measure export.

    Returns:
        Parsed JSON-like object ready for normalization.
    """

    text = path.read_text(encoding="utf-8")
    stripped = text.lstrip()
    if path.suffix.lower() == ".xml" or stripped.startswith("<"):
        return _parse_xml_payload(text)
    return json.loads(text)


def load_structured_taric_measure_records(path: Path) -> list[StructuredTaricMeasureRecord]:
    """Load structured TARIC measure records from a JSON or XML fixture.

    Args:
        path: File containing either a list of records or a ``records`` array.

    Returns:
        Validated structured TARIC measure records.
    """

    payload = load_structured_taric_measure_payload(path)

    records: list[StructuredTaricMeasureRecord] = []
    for item in _extract_record_payloads(payload):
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


def _country_codes_from_payload(value: object) -> list[str]:
    codes: list[str] = []

    def collect(item: object) -> None:
        text = _text_value(item)
        if text is not None:
            normalized = normalize_country_code(text)
            if normalized is not None:
                codes.append(normalized)
            return

        item_mapping = _as_mapping(item)
        if item_mapping is None:
            for child in _as_sequence(item):
                collect(child)
            return

        code = _first_text(
            item_mapping,
            (
                "id",
                "code",
                "countryCode",
                "country_code",
                "geographicalAreaId",
                "geographical_area_id",
            ),
        )
        if code is not None:
            normalized = normalize_country_code(code)
            if normalized is not None:
                codes.append(normalized)

        for key in (
            "members",
            "countries",
            "areas",
            "country",
            "geographicalArea",
            "children",
            "geographicalAreas",
            "excludedGeographicalAreas",
        ):
            child_payload = item_mapping.get(key)
            child_mapping = _as_mapping(child_payload)
            if child_mapping is not None:
                collect(child_mapping)
                continue
            for child in _as_sequence(child_payload):
                collect(child)

    collect(value)
    return list(dict.fromkeys(codes))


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

    if is_quota_measure(record):
        return "quota"
    return "restriction"


def measure_risk_matrix_decision(
    record: StructuredTaricMeasureRecord,
) -> TaricMeasureRiskMatrixDecision:
    """Return the shared declaration risk-matrix decision for a TARIC measure.

    Args:
        record: Structured TARIC measure record.

    Returns:
        Risk category, severity, review controls, and required review fields.

    Raises:
        pydantic.ValidationError: If the risk matrix decision cannot be validated.
    """

    return evaluate_taric_measure_risk(
        TaricMeasureRiskMatrixInput(
            measure_type_id=record.measure_type_id,
            label=measure_label(record),
            description=record.description,
            additional_code=normalize_additional_code(record),
            manufacturer_required=record.manufacturer_required,
            manufacturer_name=record.manufacturer_name,
            manufacturer_code=record.manufacturer_code,
            quota_order_number=record.quota_order_number,
            document_type_code=primary_document_type_code(record),
            document_code=primary_document_code(record),
            document_description=primary_document_description(record),
            licence_required=record.licence_required or any(condition.licence_required for condition in record.conditions),
            proof_required=record.proof_required or any(condition.proof_required for condition in record.conditions),
        )
    )


def is_add_cvd_measure(record: StructuredTaricMeasureRecord) -> bool:
    """Return whether a measure is anti-dumping or countervailing.

    Args:
        record: Structured TARIC measure record.

    Returns:
        ``True`` for known ADD/CVD type IDs or labels containing trade-defence terms.
    """

    return measure_risk_matrix_decision(record).add_cvd_exposure


def is_quota_measure(record: StructuredTaricMeasureRecord) -> bool:
    """Return whether a measure is a quota exposure.

    Args:
        record: Structured TARIC measure record.

    Returns:
        ``True`` for known quota type IDs, quota order numbers, or quota labels.
    """

    return measure_risk_matrix_decision(record).quota_exposure


def measure_risk_category(record: StructuredTaricMeasureRecord) -> str:
    """Return the declaration-facing risk category for a TARIC measure.

    Args:
        record: Structured TARIC measure record.

    Returns:
        Stable risk category used by review UI and exports.
    """

    return measure_risk_matrix_decision(record).risk_category


def normalize_additional_code(record: StructuredTaricMeasureRecord) -> str | None:
    """Return the declaration-ready TARIC additional code.

    Args:
        record: Structured TARIC measure record.

    Returns:
        Normalized additional code, combining type and code when fixtures split them.
    """

    if record.additional_taric_code:
        normalized = re.sub(r"\s+", "", record.additional_taric_code.strip().upper())
        return normalized or None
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

    return measure_risk_matrix_decision(record).manufacturer_required


def licence_required(record: StructuredTaricMeasureRecord) -> bool:
    """Return whether licence documentation is required.

    Args:
        record: Structured TARIC measure record.

    Returns:
        ``True`` when the record or one of its conditions marks a licence.
    """

    return measure_risk_matrix_decision(record).licence_required


def proof_required(record: StructuredTaricMeasureRecord) -> bool:
    """Return whether proof or certificate evidence is required.

    Args:
        record: Structured TARIC measure record.

    Returns:
        ``True`` when one of the measure conditions signals proof evidence.
    """

    return measure_risk_matrix_decision(record).proof_required


def declaration_review_fields(record: StructuredTaricMeasureRecord) -> list[str]:
    """Return declaration review fields required by this TARIC measure.

    Args:
        record: Structured TARIC measure record.

    Returns:
        Stable review-field keys used by batch UI and exports.
    """

    return list(measure_risk_matrix_decision(record).review_fields)


def declaration_review_required(record: StructuredTaricMeasureRecord) -> bool:
    """Return whether a measure needs reviewer evidence or signoff.

    Args:
        record: Structured TARIC measure record.

    Returns:
        ``True`` when declaration-facing review fields are required.
    """

    return bool(declaration_review_fields(record))


def blocked_measure(record: StructuredTaricMeasureRecord) -> bool:
    """Return whether the measure should block automatic approval.

    Args:
        record: Structured TARIC measure record.

    Returns:
        ``True`` for prohibition/restriction measure types.
    """

    return measure_risk_matrix_decision(record).blocked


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


def condition_metadata(record: StructuredTaricMeasureRecord) -> list[dict[str, MeasureMetadataValue]]:
    """Return normalized condition metadata for JSON storage.

    Args:
        record: Structured TARIC measure record.

    Returns:
        List of document/proof/licence condition payloads.
    """

    payloads: list[dict[str, MeasureMetadataValue]] = []
    for condition in record.conditions:
        payload: dict[str, MeasureMetadataValue] = {
            "condition_code": condition.condition_code,
            "document_type_code": condition.document_type_code.strip().upper()
            if condition.document_type_code
            else None,
            "document_code": condition.document_code.strip().upper() if condition.document_code else None,
            "action_code": condition.action_code,
            "action_description": condition.action_description,
            "description": condition.description,
            "requirement": condition.requirement,
            "licence_required": condition.licence_required,
            "proof_required": condition.proof_required,
        }
        payloads.append({key: value for key, value in payload.items() if value not in (None, "")})
    return payloads


def regulation_metadata(record: StructuredTaricMeasureRecord) -> list[dict[str, MeasureMetadataValue]]:
    """Return normalized regulation and OJ metadata for JSON storage.

    Args:
        record: Structured TARIC measure record.

    Returns:
        Regulation/OJ metadata payloads with empty values removed.
    """

    payloads: list[dict[str, MeasureMetadataValue]] = []
    for regulation in record.regulations:
        payload = regulation.model_dump(mode="json", exclude_none=True)
        payloads.append({key: value for key, value in payload.items() if value not in (None, "")})
    return payloads


def _source_metadata_payload(
    source_metadata: TaricMeasureSourceMetadata | None,
) -> dict[str, MeasureMetadataValue] | None:
    if source_metadata is None:
        return None
    payload = source_metadata.model_dump(mode="json", exclude_none=True)
    if payload.get("query") == {}:
        payload.pop("query")
    return {key: value for key, value in payload.items() if value not in (None, "", {})}


def _country_applicability(record: StructuredTaricMeasureRecord) -> dict[str, MeasureMetadataValue]:
    members = [
        country
        for country in (normalize_country_code(country) for country in record.geographical_area_members)
        if country is not None
    ]
    excluded = [
        country
        for country in (normalize_country_code(country) for country in record.excluded_countries)
        if country is not None
    ]
    normalized_area = normalize_country_code(record.geographical_area_id)
    return {
        "geographical_area_id": record.geographical_area_id,
        "normalized_geographical_area_id": normalized_area,
        "geographical_area_description": record.geographical_area_description,
        "members": members,
        "excluded_countries": excluded,
        "applies_to_all_countries": normalized_area is None and not members,
    }


def normalized_measure_record_payload(
    record: StructuredTaricMeasureRecord,
    source_metadata: TaricMeasureSourceMetadata | None,
) -> dict[str, object]:
    """Build the canonical JSON payload for ``official_measures.json``.

    Args:
        record: Validated TARIC measure record.
        source_metadata: Source/fetch provenance for this source record.

    Returns:
        JSON-compatible normalized measure payload.
    """

    payload = record.model_dump(mode="json", exclude_none=True)
    country_applicability = _country_applicability(record)
    risk_decision = measure_risk_matrix_decision(record)
    payload["goods_nomenclature_code"] = normalize_measure_code(record.goods_nomenclature_code)
    payload["geographical_area_members"] = country_applicability["members"]
    payload["excluded_countries"] = country_applicability["excluded_countries"]
    payload["country_applicability"] = {
        key: value
        for key, value in country_applicability.items()
        if value not in (None, "", [])
    }
    additional_code = normalize_additional_code(record)
    if additional_code:
        payload["additional_taric_code"] = additional_code
    payload["add_cvd_exposure"] = risk_decision.add_cvd_exposure
    payload["quota_exposure"] = risk_decision.quota_exposure
    payload["risk_category"] = risk_decision.risk_category
    payload["risk_severity"] = risk_decision.severity
    payload["risk_controls"] = risk_decision.controls
    payload["risk_rationale"] = risk_decision.rationale
    payload["manufacturer_required"] = risk_decision.manufacturer_required
    payload["additional_code_required"] = risk_decision.additional_code_required
    payload["quota_claim_required"] = risk_decision.quota_claim_required
    payload["licence_required"] = risk_decision.licence_required
    payload["proof_required"] = risk_decision.proof_required
    payload["manual_signoff_required"] = risk_decision.manual_signoff_required
    payload["declaration_review_required"] = bool(risk_decision.review_fields)
    payload["blocked_measure"] = risk_decision.blocked
    review_fields = list(risk_decision.review_fields)
    if review_fields:
        payload["review_fields"] = review_fields

    document_type_code = primary_document_type_code(record)
    document_code = primary_document_code(record)
    document_description = primary_document_description(record)
    if document_type_code:
        payload["document_type_code"] = document_type_code
    if document_code:
        payload["document_code"] = document_code
    if document_description:
        payload["document_description"] = document_description

    conditions = condition_metadata(record)
    if conditions:
        payload["conditions"] = conditions

    source_payload = _source_metadata_payload(source_metadata or record.source_metadata)
    if source_payload:
        payload["source_metadata"] = source_payload
    return payload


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
    conditions = condition_metadata(record)
    regulations = regulation_metadata(record)
    footnotes = [
        footnote.model_dump(mode="json", exclude_none=True)
        for footnote in record.footnotes
    ]
    source_metadata = _source_metadata_payload(record.source_metadata)
    country_applicability = _country_applicability(record)
    risk_decision = measure_risk_matrix_decision(record)
    additional_code = normalize_additional_code(record)
    metadata: dict[str, MeasureMetadataValue] = {
        "source_family": "taric_official_measures",
        "source_document_id": source_document_id,
        "source_metadata": source_metadata,
        "source_url": source_metadata.get("source_url") if source_metadata else None,
        "source_file": source_metadata.get("source_file") if source_metadata else None,
        "measure_sid": record.measure_sid,
        "measure_type_id": record.measure_type_id,
        "measure_type": measure_label(record),
        "risk_category": risk_decision.risk_category,
        "risk_severity": risk_decision.severity,
        "risk_controls": risk_decision.controls or None,
        "risk_rationale": risk_decision.rationale,
        "add_cvd_exposure": risk_decision.add_cvd_exposure,
        "quota_exposure": risk_decision.quota_exposure,
        "description": record.description,
        "goods_nomenclature_description": record.goods_nomenclature_description,
        "goods_nomenclature_level": record.goods_nomenclature_level,
        "goods_nomenclature_parent_code": record.goods_nomenclature_parent_code,
        "goods_nomenclature_declarable": record.goods_nomenclature_declarable,
        "geographical_area_id": normalize_country_code(record.geographical_area_id),
        "geographical_area_description": record.geographical_area_description,
        "geographical_area_members": [
            country
            for country in (normalize_country_code(country) for country in record.geographical_area_members)
            if country is not None
        ]
        or None,
        "excluded_countries": [
            country
            for country in (normalize_country_code(country) for country in record.excluded_countries)
            if country is not None
        ]
        or None,
        "country_applicability": country_applicability,
        "additional_code_type_id": record.additional_code_type_id,
        "additional_code": additional_code,
        "additional_code_sid": record.additional_code_sid,
        "additional_taric_code": additional_code,
        "additional_code_description": record.additional_code_description,
        "manufacturer_name": record.manufacturer_name,
        "manufacturer_code": record.manufacturer_code,
        "manufacturer_required": risk_decision.manufacturer_required,
        "additional_code_required": risk_decision.additional_code_required,
        "regulation_id": record.regulation_id,
        "regulation_oj_ref": record.regulation_oj_ref,
        "regulation_url": record.regulation_url,
        "regulations": regulations or None,
        "quota_order_number": record.quota_order_number,
        "quota_balance": record.quota_balance,
        "quota_unit": record.quota_unit,
        "quota_critical_state": record.quota_critical_state,
        "document_type_code": primary_document_type_code(record),
        "document_code": primary_document_code(record),
        "document_description": primary_document_description(record),
        "licence_required": risk_decision.licence_required,
        "proof_required": risk_decision.proof_required,
        "quota_claim_required": risk_decision.quota_claim_required,
        "manual_signoff_required": risk_decision.manual_signoff_required,
        "declaration_review_required": bool(risk_decision.review_fields),
        "blocked_measure": risk_decision.blocked,
        "review_fields": list(risk_decision.review_fields) or None,
        "conditions": conditions or None,
        "condition_document_codes": ", ".join(condition_codes) if condition_codes else None,
        "condition_count": len(record.conditions),
        "footnotes": footnotes or None,
        "footnote_ids": ", ".join(
            footnote.footnote_id for footnote in record.footnotes if footnote.footnote_id
        )
        or None,
    }
    return metadata


def _production_coverage_gaps(report: TaricMeasureImportReport) -> list[str]:
    gaps: list[str] = []
    if report.valid_records == 0:
        gaps.append("no_valid_taric_measure_records")
        return gaps
    if report.invalid_records:
        gaps.append(f"{report.invalid_records}_invalid_taric_measure_records")
    if report.add_cvd_count and report.add_cvd_additional_code_count < report.add_cvd_count:
        missing = report.add_cvd_count - report.add_cvd_additional_code_count
        gaps.append(f"{missing}_add_cvd_records_missing_additional_code")
    if report.add_cvd_count and report.add_cvd_manufacturer_count < report.add_cvd_count:
        missing = report.add_cvd_count - report.add_cvd_manufacturer_count
        gaps.append(f"{missing}_add_cvd_records_missing_manufacturer_metadata")
    if report.quota_count and report.quota_order_number_count < report.quota_count:
        missing = report.quota_count - report.quota_order_number_count
        gaps.append(f"{missing}_quota_records_missing_order_number")
    if report.quota_count and report.quota_unit_count < report.quota_count:
        missing = report.quota_count - report.quota_unit_count
        gaps.append(f"{missing}_quota_records_missing_unit")
    if report.licence_required_count and report.document_metadata_count < report.licence_required_count:
        missing = report.licence_required_count - report.document_metadata_count
        gaps.append(f"{missing}_licence_records_missing_document_metadata")
    if report.missing_regulation_count:
        gaps.append(f"{report.missing_regulation_count}_records_missing_regulation_id")
    if report.missing_oj_reference_count:
        gaps.append(f"{report.missing_oj_reference_count}_records_missing_oj_reference")
    if report.missing_validity_start_count:
        gaps.append(f"{report.missing_validity_start_count}_records_missing_validity_start")
    if report.missing_duty_expression_count:
        gaps.append(f"{report.missing_duty_expression_count}_records_missing_duty_expression")
    if report.source_metadata_count < report.valid_records:
        missing = report.valid_records - report.source_metadata_count
        gaps.append(f"{missing}_records_missing_source_metadata")
    return gaps


def normalize_structured_taric_measure_payload(
    payload: object,
    source: str | None = None,
) -> TaricMeasureNormalizationResult:
    """Normalize raw official-style TARIC measure JSON.

    Args:
        payload: Raw JSON payload. Accepted shapes are a top-level list or a
            mapping containing ``records``, ``measures``, ``items``, or ``data``.
        source: Optional source label for diagnostics.

    Returns:
        Normalized records and quality report.
    """

    raw_records = _extract_record_payloads(payload)
    base_source_metadata = _source_metadata_from_payload(payload, source)
    records: list[dict[str, object]] = []
    issues: list[TaricMeasureImportIssue] = []
    measure_type_counts: Counter[str] = Counter()
    goods_codes: set[str] = set()
    origins: set[str] = set()
    add_cvd_count = 0
    quota_count = 0
    licence_required_count = 0
    proof_required_count = 0
    manufacturer_required_count = 0
    additional_code_count = 0
    add_cvd_additional_code_count = 0
    add_cvd_manufacturer_count = 0
    document_metadata_count = 0
    quota_order_number_count = 0
    quota_balance_count = 0
    quota_unit_count = 0
    condition_count = 0
    document_condition_count = 0
    quota_metadata_count = 0
    geographical_group_member_count = 0
    geographical_exclusion_count = 0
    source_metadata_count = 0
    missing_regulation_count = 0
    missing_oj_reference_count = 0
    missing_validity_start_count = 0
    missing_duty_expression_count = 0
    declaration_review_required_count = 0
    blocked_measure_count = 0

    for index, item in enumerate(raw_records):
        if not isinstance(item, Mapping):
            issues.append(
                TaricMeasureImportIssue(
                    record_index=index,
                    reason="Record is not a JSON object",
                )
            )
            continue
        try:
            record = StructuredTaricMeasureRecord.model_validate(item)
        except ValidationError as exc:
            issues.append(
                TaricMeasureImportIssue(
                    record_index=index,
                    reason=str(exc).splitlines()[0],
                )
            )
            continue

        source_metadata = _record_source_metadata(
            item,
            base=base_source_metadata,
            source=source,
            index=index,
        )
        records.append(normalized_measure_record_payload(record, source_metadata))
        measure_type_counts[str(record.measure_type_id)] += 1
        goods_codes.add(normalize_measure_code(record.goods_nomenclature_code))
        if origin := normalize_country_code(record.geographical_area_id):
            origins.add(origin)
        is_add_cvd = is_add_cvd_measure(record)
        is_quota = is_quota_measure(record)
        additional_code = normalize_additional_code(record)
        if is_add_cvd:
            add_cvd_count += 1
            if additional_code:
                add_cvd_additional_code_count += 1
            if record.manufacturer_name or record.manufacturer_code or record.additional_code_description:
                add_cvd_manufacturer_count += 1
        if is_quota:
            quota_count += 1
            if record.quota_order_number:
                quota_order_number_count += 1
            if record.quota_balance:
                quota_balance_count += 1
            if record.quota_unit:
                quota_unit_count += 1
        if licence_required(record):
            licence_required_count += 1
        if proof_required(record):
            proof_required_count += 1
        if manufacturer_required(record):
            manufacturer_required_count += 1
        if additional_code:
            additional_code_count += 1
        if primary_document_code(record) or primary_document_type_code(record):
            document_metadata_count += 1
        conditions = condition_metadata(record)
        condition_count += len(conditions)
        document_condition_count += sum(
            1
            for condition in conditions
            if condition.get("document_code") or condition.get("document_type_code")
        )
        if record.quota_order_number or record.quota_balance or record.quota_unit:
            quota_metadata_count += 1
        geographical_group_member_count += len(record.geographical_area_members)
        geographical_exclusion_count += len(record.excluded_countries)
        if source_metadata or record.source_metadata:
            source_metadata_count += 1
        if not record.regulation_id:
            missing_regulation_count += 1
        if not record.regulation_oj_ref:
            missing_oj_reference_count += 1
        if not record.valid_from:
            missing_validity_start_count += 1
        if not record.duty_expression:
            missing_duty_expression_count += 1
        if declaration_review_required(record):
            declaration_review_required_count += 1
        if blocked_measure(record):
            blocked_measure_count += 1

    report = TaricMeasureImportReport(
        source=source,
        total_records=len(raw_records),
        valid_records=len(records),
        invalid_records=len(issues),
        measure_type_counts=dict(sorted(measure_type_counts.items())),
        goods_code_count=len({code for code in goods_codes if code}),
        origin_count=len(origins),
        add_cvd_count=add_cvd_count,
        quota_count=quota_count,
        licence_required_count=licence_required_count,
        proof_required_count=proof_required_count,
        manufacturer_required_count=manufacturer_required_count,
        additional_code_count=additional_code_count,
        add_cvd_additional_code_count=add_cvd_additional_code_count,
        add_cvd_manufacturer_count=add_cvd_manufacturer_count,
        document_metadata_count=document_metadata_count,
        quota_order_number_count=quota_order_number_count,
        quota_balance_count=quota_balance_count,
        quota_unit_count=quota_unit_count,
        condition_count=condition_count,
        document_condition_count=document_condition_count,
        quota_metadata_count=quota_metadata_count,
        geographical_group_member_count=geographical_group_member_count,
        geographical_exclusion_count=geographical_exclusion_count,
        source_metadata_count=source_metadata_count,
        missing_regulation_count=missing_regulation_count,
        missing_oj_reference_count=missing_oj_reference_count,
        missing_validity_start_count=missing_validity_start_count,
        missing_duty_expression_count=missing_duty_expression_count,
        declaration_review_required_count=declaration_review_required_count,
        blocked_measure_count=blocked_measure_count,
        issues=issues,
    )
    report.coverage_gaps = _production_coverage_gaps(report)
    return TaricMeasureNormalizationResult(records=records, report=report)


def normalize_structured_taric_measure_file(path: Path) -> TaricMeasureNormalizationResult:
    """Normalize a structured TARIC measure JSON or XML file.

    Args:
        path: Official-style TARIC measure export.

    Returns:
        Normalized records and a quality report for the file.
    """

    payload = load_structured_taric_measure_payload(path)
    return normalize_structured_taric_measure_payload(payload, source=str(path))
