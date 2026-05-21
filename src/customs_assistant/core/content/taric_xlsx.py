"""Normalize EU TARIC XLSX export packages into structured measure records."""

from __future__ import annotations

import hashlib
import re
import zipfile
from collections import defaultdict
from contextlib import ExitStack
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from openpyxl import load_workbook
from pydantic import BaseModel, Field

from customs_assistant.core.content.taric_measures import (
    TaricMeasureImportReport,
    normalize_structured_taric_measure_payload,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

CellValue = str | int | float | bool | date | datetime | None
RowPayload = dict[str, CellValue]
MeasureKey = tuple[str, str, str, str, str, str, str]

COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "CERTIFICATE": ("CERTIFICATE", "CERTIFICATE_CODE"),
    "COND_MEAS_UNIT": ("COND_MEAS_UNIT", "MEAS_UNIT"),
    "COND_MEAS_UNIT_QUAL": ("COND_MEAS_UNIT_QUAL", "MEAS_UNIT_QUAL"),
    "COND_MON_UNIT": ("COND_MON_UNIT", "MON_UNIT"),
    "DESCR": ("DESCR", "DESCRIPTION", "DESCR_TEXT"),
    "DESCR_TEXT": ("DESCR_TEXT", "DESCRIPTION", "DESCR"),
    "GEOGR_AREA": ("GEOGR_AREA", "ORIGIN_CODE", "DEST_CODE", "ORIGIN", "DESTINATION"),
    "LANG_COD": ("LANG_COD", "LANGUAGE"),
    "MEAS_ACT_CODE": ("MEAS_ACT_CODE", "MEAS_ACTION"),
    "MEAS_COND_CODE": ("MEAS_COND_CODE", "MEAS_COND"),
    "MEAS_TYPE": ("MEAS_TYPE", "MEAS_TYPE_CODE", "MEAS_TYP_ID"),
    "MEAS_TYP_ID": ("MEAS_TYP_ID", "MEAS_TYPE_CODE", "MEAS_TYPE"),
    "ORDER_NUM": ("ORDER_NUM", "ORDER_NO", "ORD_NUMB"),
    "ORD_NUMB": ("ORD_NUMB", "ORDER_NO", "ORDER_NUM"),
    "ORIGIN": ("ORIGIN", "ORIGIN_CODE", "DEST_CODE", "GEOGR_AREA", "DESTINATION"),
    "REGULATION": ("REGULATION", "LEGAL_BASE"),
}


class TaricXlsxPackageSummary(BaseModel):
    """Summary of a TARIC XLSX export package.

    Args:
        source: Source ZIP, directory, or workbook path.
        source_checksum_sha256: SHA-256 checksum when the source is a file.
        workbook_count: Number of workbooks inspected.
        sheet_row_counts: Non-empty row counts by logical sheet kind.
        measure_count: Number of raw measure rows mapped.
        condition_count: Number of raw condition rows mapped.
        measure_footnote_count: Number of measure-footnote rows mapped.
        add_code_description_count: Number of English additional-code descriptions found.
        certificate_description_count: Number of English certificate descriptions found.
        footnote_description_count: Number of English footnote descriptions found.
    """

    source: str
    source_checksum_sha256: str | None = None
    workbook_count: int = 0
    sheet_row_counts: dict[str, int] = Field(default_factory=dict)
    measure_count: int = 0
    condition_count: int = 0
    measure_footnote_count: int = 0
    add_code_description_count: int = 0
    certificate_description_count: int = 0
    footnote_description_count: int = 0


class TaricXlsxNormalizationResult(BaseModel):
    """Canonical TARIC records plus XLSX package diagnostics.

    Args:
        records: Canonical records ready for ``official_measures.json``.
        report: Existing production quality report for those records.
        package_summary: Workbook and relationship-table diagnostics.
    """

    records: list[dict[str, object]] = Field(default_factory=list)
    report: TaricMeasureImportReport
    package_summary: TaricXlsxPackageSummary


def normalize_taric_xlsx_package(path: Path) -> TaricXlsxNormalizationResult:
    """Normalize a TARIC XLSX ZIP, directory, or workbook.

    Args:
        path: TARIC export ZIP, directory containing workbooks, or one workbook.

    Returns:
        Normalized TARIC records and quality diagnostics.

    Raises:
        FileNotFoundError: If ``path`` does not exist.
        ValueError: If no measure table can be found.
    """

    source_path = path.resolve()
    if not source_path.exists():
        raise FileNotFoundError(source_path)

    with ExitStack() as stack:
        workbook_paths = _resolve_workbook_paths(source_path, stack)
        tables = _load_package_tables(workbook_paths)

    measures = tables["measures"]
    if not measures:
        raise ValueError(f"No TARIC measure rows found in {source_path}")

    payload_records = _build_payload_records(
        measures=measures,
        conditions=tables["conditions"],
        measure_footnotes=tables["measure_footnotes"],
        additional_code_descriptions=_description_lookup(
            tables["additional_codes"],
            key_column="ADD_CODE",
            description_column="DESCR_TEXT",
        ),
        certificate_descriptions=_description_lookup(
            tables["certificates"],
            key_column="CERTIFICATE",
            description_column="DESCR",
        ),
        footnote_descriptions=_description_lookup(
            tables["footnotes"],
            key_column="FOOTNOTE",
            description_column="DESCR",
        ),
        source_path=source_path,
        source_checksum=_file_checksum(source_path) if source_path.is_file() else None,
    )
    normalized = normalize_structured_taric_measure_payload(
        {
            "source_family": "taric_official_measures",
            "source": str(source_path),
            "records": payload_records,
        },
        source=str(source_path),
    )
    summary = TaricXlsxPackageSummary(
        source=str(source_path),
        source_checksum_sha256=_file_checksum(source_path) if source_path.is_file() else None,
        workbook_count=len(workbook_paths),
        sheet_row_counts={kind: len(rows) for kind, rows in sorted(tables.items())},
        measure_count=len(measures),
        condition_count=len(tables["conditions"]),
        measure_footnote_count=len(tables["measure_footnotes"]),
        add_code_description_count=len(
            _description_lookup(
                tables["additional_codes"],
                key_column="ADD_CODE",
                description_column="DESCR_TEXT",
            )
        ),
        certificate_description_count=len(
            _description_lookup(
                tables["certificates"],
                key_column="CERTIFICATE",
                description_column="DESCR",
            )
        ),
        footnote_description_count=len(
            _description_lookup(
                tables["footnotes"],
                key_column="FOOTNOTE",
                description_column="DESCR",
            )
        ),
    )
    return TaricXlsxNormalizationResult(
        records=normalized.records,
        report=normalized.report,
        package_summary=summary,
    )


def _resolve_workbook_paths(source_path: Path, stack: ExitStack) -> list[Path]:
    if source_path.is_dir():
        return sorted(source_path.glob("*.xlsx"))
    if source_path.suffix.lower() == ".zip":
        temp_dir = Path(stack.enter_context(TemporaryDirectory(ignore_cleanup_errors=True)))
        with zipfile.ZipFile(source_path) as archive:
            archive.extractall(temp_dir)
        return sorted(temp_dir.rglob("*.xlsx"))
    if source_path.suffix.lower() == ".xlsx":
        return [source_path]
    raise ValueError(f"Unsupported TARIC export source: {source_path}")


def _load_package_tables(workbook_paths: Iterable[Path]) -> dict[str, list[RowPayload]]:
    tables: dict[str, list[RowPayload]] = defaultdict(list)
    for workbook_path in workbook_paths:
        workbook = load_workbook(workbook_path, read_only=True, data_only=True)
        try:
            for worksheet in workbook.worksheets:
                _reset_worksheet_dimensions(worksheet)
                rows = list(worksheet.iter_rows(values_only=True))
                if not rows:
                    continue
                headers = [_canonical_header(value) for value in rows[0]]
                kind = _table_kind(headers)
                if kind is None:
                    continue
                for row in rows[1:]:
                    payload = _row_payload(headers, row)
                    if any(value not in (None, "") for value in payload.values()):
                        payload["_SOURCE_WORKBOOK"] = str(workbook_path.name)
                        payload["_SOURCE_SHEET"] = worksheet.title
                        tables[kind].append(payload)
        finally:
            workbook.close()
    for kind in (
        "measures",
        "conditions",
        "measure_footnotes",
        "additional_codes",
        "certificates",
        "footnotes",
        "goods_nomenclature",
    ):
        tables.setdefault(kind, [])
    return dict(tables)


def _canonical_header(value: object) -> str:
    text = str(value or "").strip().upper()
    text = re.sub(r"[^A-Z0-9]+", "_", text)
    return text.strip("_")


def _table_kind(headers: list[str]) -> str | None:
    header_set = set(headers)
    if {"GOODS_CODE", "MEAS_TYP_ID", "DUTY", "GEOGR_AREA"} <= header_set:
        return "measures"
    if {"GOODS_CODE", "DUTY"} <= header_set and (
        "MEAS_TYPE_CODE" in header_set or "MEAS_TYP_ID" in header_set
    ) and (
        "ORIGIN_CODE" in header_set or "DEST_CODE" in header_set or "GEOGR_AREA" in header_set
    ):
        return "measures"
    if {"GOODS_CODE", "MEAS_COND_CODE", "MEAS_ACT_CODE"} <= header_set:
        return "conditions"
    if {"GOODS_CODE", "MEAS_COND", "MEAS_ACTION"} <= header_set:
        return "conditions"
    if {"GOODS_CODE", "MEAS_TYPE", "FOOTNOTE"} <= header_set:
        return "measure_footnotes"
    if {"GOODS_CODE", "MEAS_TYPE_CODE", "FOOTNOTE"} <= header_set:
        return "measure_footnotes"
    if {"ADD_CODE", "DESCR_TEXT"} <= header_set and "GOODS_CODE" not in header_set:
        return "additional_codes"
    if {"ADD_CODE", "DESCRIPTION", "LANGUAGE"} <= header_set and "GOODS_CODE" not in header_set:
        return "additional_codes"
    if {"CERTIFICATE", "DESCR"} <= header_set:
        return "certificates"
    if {"CERTIFICATE_CODE", "DESCRIPTION"} <= header_set:
        return "certificates"
    if {"FOOTNOTE", "DESCR"} <= header_set and "GOODS_CODE" not in header_set:
        return "footnotes"
    if {"FOOTNOTE", "DESCRIPTION"} <= header_set and "GOODS_CODE" not in header_set:
        return "footnotes"
    if {"GOODS_CODE", "HIER_POS", "DESCR_TEXT"} <= header_set:
        return "goods_nomenclature"
    if {"GOODS_CODE", "HIER_POS", "DESCRIPTION"} <= header_set:
        return "goods_nomenclature"
    return None


def _row_payload(headers: list[str], values: tuple[object, ...]) -> RowPayload:
    payload: RowPayload = {}
    for header, value in zip(headers, values, strict=False):
        if not header:
            continue
        payload[header] = _clean_cell(value)
    return payload


def _clean_cell(value: object) -> CellValue:
    if value is None:
        return None
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float, bool, date, datetime)):
        return value
    return str(value).strip()


def _reset_worksheet_dimensions(worksheet: object) -> None:
    reset_dimensions = getattr(worksheet, "reset_dimensions", None)
    if callable(reset_dimensions):
        reset_dimensions()


def _description_lookup(
    rows: list[RowPayload],
    *,
    key_column: str,
    description_column: str,
) -> dict[str, str]:
    lookup: dict[str, str] = {}
    for row in rows:
        if _text(row, "LANG_COD").upper() not in {"", "EN"}:
            continue
        key = _text(row, key_column).upper()
        description = _text(row, description_column)
        if key and description:
            lookup[key] = description
    return lookup


def _build_payload_records(
    *,
    measures: list[RowPayload],
    conditions: list[RowPayload],
    measure_footnotes: list[RowPayload],
    additional_code_descriptions: Mapping[str, str],
    certificate_descriptions: Mapping[str, str],
    footnote_descriptions: Mapping[str, str],
    source_path: Path,
    source_checksum: str | None,
) -> list[dict[str, object]]:
    conditions_by_key: dict[MeasureKey, list[RowPayload]] = defaultdict(list)
    for condition in conditions:
        conditions_by_key[_relationship_key(condition)].append(condition)

    footnotes_by_key: dict[MeasureKey, list[RowPayload]] = defaultdict(list)
    for footnote in measure_footnotes:
        footnotes_by_key[_relationship_key(footnote)].append(footnote)

    records: list[dict[str, object]] = []
    for index, measure in enumerate(measures):
        key = _measure_key(measure)
        additional_code = _text(measure, "ADD_CODE").upper()
        additional_code_type_id, additional_code_id = _split_additional_code(additional_code)
        footnotes = [
            _footnote_payload(row, footnote_descriptions)
            for row in footnotes_by_key.get(key, [])
        ]
        footnotes = [footnote for footnote in footnotes if footnote]
        record: dict[str, object] = {
            "measure_sid": _measure_sid(measure, index),
            "measure_type_id": _int_text(measure, "MEAS_TYP_ID"),
            "goods_nomenclature_code": _text(measure, "GOODS_CODE"),
            "geographical_area_id": _text(measure, "GEOGR_AREA"),
            "additional_code_type_id": additional_code_type_id,
            "additional_code": additional_code_id,
            "additional_taric_code": additional_code or None,
            "additional_code_description": additional_code_descriptions.get(additional_code),
            "valid_from": _date_text(measure.get("START_DATE")),
            "valid_to": _date_text(measure.get("END_DATE")),
            "duty_expression": _text(measure, "DUTY"),
            "regulation_id": _regulation_id(_text(measure, "REGULATION")),
            "regulations": [_regulation_payload(_text(measure, "REGULATION"))],
            "quota_order_number": _quota_order_number(_text(measure, "ORD_NUMB")),
            "description": _measure_description(measure, footnotes),
            "conditions": [
                _condition_payload(row, certificate_descriptions)
                for row in conditions_by_key.get(key, [])
            ],
            "source_metadata": {
                "source": "taric_xlsx_export",
                "source_file": str(source_path),
                "source_title": "EU TARIC XLSX export package",
                "checksum_sha256": source_checksum,
                "query": {
                    "source_workbook": _text(measure, "_SOURCE_WORKBOOK"),
                    "source_sheet": _text(measure, "_SOURCE_SHEET"),
                    "publication_action": _text(measure, "PUBLISH"),
                    "record_sequence_number": _text(measure, "REC_SEQ_NUM"),
                },
            },
        }
        if footnotes:
            record["footnotes"] = footnotes
        records.append(_drop_empty(record))
    return records


def _relationship_key(row: RowPayload) -> MeasureKey:
    return (
        _text(row, "GOODS_CODE"),
        _text(row, "ADD_CODE").upper(),
        _quota_order_number(_text(row, "ORDER_NUM", "ORD_NUMB")),
        _date_text(row.get("START_DATE")),
        _date_text(row.get("END_DATE")),
        _text(row, "ORIGIN_CODE", "DEST_CODE", "GEOGR_AREA", "ORIGIN"),
        _text(row, "MEAS_TYPE", "MEAS_TYP_ID"),
    )


def _measure_key(row: RowPayload) -> MeasureKey:
    return (
        _text(row, "GOODS_CODE"),
        _text(row, "ADD_CODE").upper(),
        _quota_order_number(_text(row, "ORD_NUMB", "ORDER_NUM")),
        _date_text(row.get("START_DATE")),
        _date_text(row.get("END_DATE")),
        _text(row, "GEOGR_AREA", "ORIGIN", "ORIGIN_CODE"),
        _text(row, "MEAS_TYP_ID", "MEAS_TYPE"),
    )


def _text(row: Mapping[str, object], *columns: str) -> str:
    for column in columns:
        for candidate in COLUMN_ALIASES.get(column, (column,)):
            value = row.get(candidate)
            if value in (None, ""):
                continue
            if isinstance(value, datetime):
                return value.date().isoformat()
            if isinstance(value, date):
                return value.isoformat()
            text = str(value).strip()
            if text:
                return text
    return ""


def _int_text(row: Mapping[str, object], column: str) -> int | None:
    text = _text(row, column)
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _date_text(value: object) -> str:
    if value in (None, ""):
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    if not text:
        return ""
    for fmt in (
        "%d/%m/%Y %H:%M",
        "%d/%m/%Y %H:%M:%S",
        "%d/%m/%Y",
        "%d-%m-%Y %H:%M",
        "%d-%m-%Y %H:%M:%S",
        "%d-%m-%Y",
        "%Y-%m-%d",
    ):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return text


def _split_additional_code(value: str) -> tuple[str | None, str | None]:
    code = value.strip().upper()
    if not code:
        return (None, None)
    if len(code) == 4 and code[0].isalpha():
        return (code[0], code[1:])
    return (None, code)


def _quota_order_number(value: str) -> str:
    text = value.strip()
    if not text:
        return ""
    if re.fullmatch(r"\d{6}", text):
        return f"{text[:2]}.{text[2:]}"
    return text


def _regulation_id(value: str) -> str | None:
    text = value.strip()
    if not text:
        return None
    match = re.search(r"\b([A-Z]\d{3,5}/\d{2,4})\b", text)
    if match:
        return match.group(1)
    return text


def _regulation_payload(value: str) -> dict[str, str]:
    regulation_id = _regulation_id(value)
    if regulation_id is None:
        return {}
    return {"role": "measure_generating", "regulation_id": regulation_id}


def _measure_description(measure: RowPayload, footnotes: list[dict[str, str]]) -> str | None:
    parts = []
    publish = _text(measure, "PUBLISH")
    if publish:
        parts.append(f"TARIC publication action: {publish}")
    for footnote in footnotes:
        footnote_id = footnote.get("footnote_id")
        description = footnote.get("description")
        if footnote_id and description:
            parts.append(f"Footnote {footnote_id}: {description}")
        elif footnote_id:
            parts.append(f"Footnote {footnote_id}")
    return "; ".join(parts) or None


def _condition_payload(
    row: RowPayload,
    certificate_descriptions: Mapping[str, str],
) -> dict[str, object]:
    certificate = _text(row, "CERTIFICATE").upper()
    document_type, document_code = _split_certificate(certificate)
    payload: dict[str, object] = {
        "condition_code": _text(row, "MEAS_COND_CODE"),
        "document_type_code": document_type,
        "document_code": document_code,
        "action_code": _text(row, "MEAS_ACT_CODE"),
        "description": certificate_descriptions.get(certificate),
        "requirement": _condition_requirement(row),
        "proof_required": bool(certificate),
    }
    if document_type == "L":
        payload["licence_required"] = True
    return _drop_empty(payload)


def _split_certificate(value: str) -> tuple[str | None, str | None]:
    certificate = value.strip().upper()
    if not certificate:
        return (None, None)
    if len(certificate) >= 2 and certificate[0].isalpha():
        return (certificate[0], certificate)
    return (None, certificate)


def _condition_requirement(row: RowPayload) -> str | None:
    parts = []
    condition_code = _text(row, "MEAS_COND_CODE")
    action_code = _text(row, "MEAS_ACT_CODE")
    if condition_code:
        parts.append(f"condition {condition_code}")
    if action_code:
        parts.append(f"action {action_code}")
    amount = _text(row, "COND_AMOUNT")
    unit = " ".join(
        token
        for token in (
            _text(row, "COND_MON_UNIT"),
            _text(row, "COND_MEAS_UNIT"),
            _text(row, "COND_MEAS_UNIT_QUAL"),
        )
        if token
    )
    if amount:
        parts.append(f"amount {amount} {unit}".strip())
    return "; ".join(parts) or None


def _footnote_payload(
    row: RowPayload,
    footnote_descriptions: Mapping[str, str],
) -> dict[str, str]:
    footnote_id = _text(row, "FOOTNOTE").upper()
    if not footnote_id:
        return {}
    payload = {
        "footnote_id": footnote_id,
        "description": footnote_descriptions.get(footnote_id, ""),
    }
    return {key: value for key, value in payload.items() if value}


def _measure_sid(measure: RowPayload, index: int) -> str:
    parts = [
        _text(measure, "GOODS_CODE"),
        _text(measure, "ADD_CODE").upper(),
        _quota_order_number(_text(measure, "ORD_NUMB")),
        _date_text(measure.get("START_DATE")),
        _date_text(measure.get("END_DATE")),
        _text(measure, "GEOGR_AREA"),
        _text(measure, "MEAS_TYP_ID"),
        _text(measure, "REC_SEQ_NUM") or str(index),
    ]
    raw = "|".join(parts)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return f"taric-xlsx-{digest}"


def _drop_empty(payload: dict[str, object]) -> dict[str, object]:
    cleaned: dict[str, object] = {}
    for key, value in payload.items():
        if value in (None, "", [], {}):
            continue
        cleaned[key] = value
    return cleaned


def _file_checksum(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
