"""Normalize full TARIC XLSX baseline exports into staging records."""

from __future__ import annotations

import hashlib
import json
import re
import zipfile
from collections import defaultdict
from contextlib import ExitStack
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Literal, TypeAlias

from openpyxl import load_workbook
from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from collections.abc import Iterable

BaselineCellValue: TypeAlias = str | int | float | bool | None
WorkbookSource: TypeAlias = tuple[Path, Path | None]

SOURCE_FAMILY = "taric_baseline_xlsx"

DATE_COLUMNS = {
    "dat_start",
    "dat_end",
    "decl_start_date",
    "descr_start_date",
    "description_start_date",
    "end_date",
    "mbship_end_date",
    "mbship_start_date",
    "publ_date",
    "start_date",
}


class TaricBaselineTableDefinition(BaseModel):
    """Known TARIC baseline table metadata.

    Args:
        table_id: Stable normalized table identifier.
        description: Human-readable table purpose.
        key_columns: Columns used to relate this table to other TARIC tables.
    """

    table_id: str
    description: str
    key_columns: list[str] = Field(default_factory=list)


class TaricBaselineRow(BaseModel):
    """One normalized source row from a TARIC baseline workbook.

    Args:
        table_id: Stable normalized table identifier.
        row_id: Stable row fingerprint within the staged package.
        source_workbook: Source workbook path relative to the loaded package.
        source_sheet: Worksheet name.
        source_row_number: One-based Excel row number.
        values: Canonical column names mapped to normalized scalar values.
    """

    table_id: str
    row_id: str
    source_workbook: str
    source_sheet: str
    source_row_number: int
    values: dict[str, BaselineCellValue] = Field(default_factory=dict)


class TaricBaselineTable(BaseModel):
    """Rows staged for one normalized TARIC baseline table.

    Args:
        table_id: Stable normalized table identifier.
        description: Human-readable table purpose.
        key_columns: Columns used to relate this table to other TARIC tables.
        headers: Canonical headers seen across source worksheets.
        source_headers: Original headers seen across source worksheets.
        row_count: Number of non-empty data rows staged or counted.
        rows: Normalized source rows for this table.
    """

    table_id: str
    description: str = ""
    key_columns: list[str] = Field(default_factory=list)
    headers: list[str] = Field(default_factory=list)
    source_headers: list[str] = Field(default_factory=list)
    row_count: int = 0
    rows: list[TaricBaselineRow] = Field(default_factory=list)


class TaricBaselineTableSummary(BaseModel):
    """Diagnostics for one staged TARIC baseline table.

    Args:
        table_id: Stable normalized table identifier.
        description: Human-readable table purpose.
        row_count: Number of non-empty data rows staged.
        source_workbook_count: Number of workbooks contributing rows or headers.
        source_workbooks: Workbook paths contributing rows or headers.
        headers: Canonical headers seen across source worksheets.
        key_columns: Columns used to relate this table to other TARIC tables.
    """

    table_id: str
    description: str = ""
    row_count: int = 0
    source_workbook_count: int = 0
    source_workbooks: list[str] = Field(default_factory=list)
    headers: list[str] = Field(default_factory=list)
    key_columns: list[str] = Field(default_factory=list)


class TaricBaselineWorkbookSummary(BaseModel):
    """Diagnostics for one source workbook.

    Args:
        source_workbook: Source workbook path relative to the loaded package.
        sheet_names: Worksheet names in the workbook.
        checksum_sha256: SHA-256 checksum for the workbook.
    """

    source_workbook: str
    sheet_names: list[str] = Field(default_factory=list)
    checksum_sha256: str | None = None


class TaricBaselineIssue(BaseModel):
    """Non-fatal staging issue for a workbook or worksheet.

    Args:
        severity: Issue severity.
        source_workbook: Source workbook path relative to the loaded package.
        source_sheet: Worksheet name, when known.
        reason: Human-readable explanation.
    """

    severity: Literal["warning", "error"] = "warning"
    source_workbook: str
    source_sheet: str | None = None
    reason: str


class TaricBaselineStagingState(BaseModel):
    """Full normalized TARIC baseline staging state.

    Args:
        source_family: Source family identifier for lineage.
        source: Source ZIP, directory, or workbook path.
        source_checksum_sha256: SHA-256 checksum when the source is a file.
        workbook_count: Number of workbooks inspected.
        table_count: Number of normalized tables staged.
        total_row_count: Number of non-empty data rows staged.
        workbooks: Source workbook diagnostics.
        tables: Normalized baseline tables with staged rows.
        table_summaries: Per-table diagnostics.
        issues: Non-fatal staging issues.
    """

    source_family: str = SOURCE_FAMILY
    source: str
    source_checksum_sha256: str | None = None
    workbook_count: int = 0
    table_count: int = 0
    total_row_count: int = 0
    workbooks: list[TaricBaselineWorkbookSummary] = Field(default_factory=list)
    tables: list[TaricBaselineTable] = Field(default_factory=list)
    table_summaries: list[TaricBaselineTableSummary] = Field(default_factory=list)
    issues: list[TaricBaselineIssue] = Field(default_factory=list)

    def table_by_id(self, table_id: str) -> TaricBaselineTable | None:
        """Return a staged table by identifier.

        Args:
            table_id: Stable normalized table identifier.

        Returns:
            The matching table, or ``None`` when it is absent.
        """

        return next((table for table in self.tables if table.table_id == table_id), None)

    def summary_by_table_id(self, table_id: str) -> TaricBaselineTableSummary | None:
        """Return a table summary by identifier.

        Args:
            table_id: Stable normalized table identifier.

        Returns:
            The matching summary, or ``None`` when it is absent.
        """

        return next((summary for summary in self.table_summaries if summary.table_id == table_id), None)

    def report_payload(self) -> dict[str, object]:
        """Return compact JSON diagnostics for this staging state.

        Returns:
            JSON-compatible report payload without staged row bodies.
        """

        return {
            "source_family": self.source_family,
            "source": self.source,
            "source_checksum_sha256": self.source_checksum_sha256,
            "workbook_count": self.workbook_count,
            "table_count": self.table_count,
            "total_row_count": self.total_row_count,
            "table_row_counts": {
                summary.table_id: summary.row_count for summary in self.table_summaries
            },
            "table_summaries": [
                summary.model_dump(mode="json") for summary in self.table_summaries
            ],
            "workbooks": [workbook.model_dump(mode="json") for workbook in self.workbooks],
            "issues": [issue.model_dump(mode="json") for issue in self.issues],
        }


TABLE_DEFINITIONS: dict[str, TaricBaselineTableDefinition] = {
    "additional_code_descriptions": TaricBaselineTableDefinition(
        table_id="additional_code_descriptions",
        description="TARIC additional-code descriptions, including ADD/CVD manufacturer labels.",
        key_columns=["add_code", "language"],
    ),
    "certificate_descriptions": TaricBaselineTableDefinition(
        table_id="certificate_descriptions",
        description="Box 44 certificate/document code descriptions.",
        key_columns=["certificate_code", "language"],
    ),
    "declarable_codes": TaricBaselineTableDefinition(
        table_id="declarable_codes",
        description="Declarability flags for goods nomenclature nodes.",
        key_columns=["goods_code"],
    ),
    "exchange_rates": TaricBaselineTableDefinition(
        table_id="exchange_rates",
        description="CCT exchange rates by monetary unit and validity period.",
        key_columns=["mon_unit_cod", "mon_unit_cod_1", "dat_start", "dat_end"],
    ),
    "export_measures": TaricBaselineTableDefinition(
        table_id="export_measures",
        description="Export duties, controls, and restrictions by goods code and destination.",
        key_columns=[
            "goods_code",
            "add_code",
            "order_no",
            "start_date",
            "end_date",
            "dest_code",
            "meas_type_code",
        ],
    ),
    "footnote_descriptions": TaricBaselineTableDefinition(
        table_id="footnote_descriptions",
        description="Human-readable TARIC footnote text.",
        key_columns=["footnote", "language"],
    ),
    "geographical_area_descriptions": TaricBaselineTableDefinition(
        table_id="geographical_area_descriptions",
        description="Geographical area and country descriptions.",
        key_columns=["or_dest", "language"],
    ),
    "geographical_area_memberships": TaricBaselineTableDefinition(
        table_id="geographical_area_memberships",
        description="Country membership rows for TARIC geographical groups.",
        key_columns=["country_group", "member_country"],
    ),
    "import_measures": TaricBaselineTableDefinition(
        table_id="import_measures",
        description="Import duties, controls, preferences, quotas, and restrictions by goods code and origin.",
        key_columns=[
            "goods_code",
            "add_code",
            "order_no",
            "start_date",
            "end_date",
            "origin_code",
            "meas_type_code",
        ],
    ),
    "legal_basis": TaricBaselineTableDefinition(
        table_id="legal_basis",
        description="Regulation and Official Journal publication metadata.",
        key_columns=["legal_base"],
    ),
    "measure_conditions": TaricBaselineTableDefinition(
        table_id="measure_conditions",
        description="Conditions, certificates, actions, and component amounts attached to measures.",
        key_columns=[
            "goods_code",
            "add_code",
            "order_no",
            "start_date",
            "end_date",
            "origin_code",
            "meas_type_code",
        ],
    ),
    "measure_exclusions": TaricBaselineTableDefinition(
        table_id="measure_exclusions",
        description="Countries excluded from broad geographical-area measures.",
        key_columns=[
            "goods_code",
            "add_code",
            "order_no",
            "start_date",
            "end_date",
            "origin_code",
            "meas_type_code",
            "excluded_country",
        ],
    ),
    "measure_footnotes": TaricBaselineTableDefinition(
        table_id="measure_footnotes",
        description="Footnote links attached to measures.",
        key_columns=[
            "goods_code",
            "add_code",
            "order_no",
            "start_date",
            "end_date",
            "origin_code",
            "meas_type_code",
        ],
    ),
    "nomenclature": TaricBaselineTableDefinition(
        table_id="nomenclature",
        description="English goods nomenclature descriptions and hierarchy positions.",
        key_columns=["goods_code", "language"],
    ),
    "nomenclature_footnotes": TaricBaselineTableDefinition(
        table_id="nomenclature_footnotes",
        description="Footnote links attached to nomenclature nodes.",
        key_columns=["goods_code", "footnote_code"],
    ),
}


def load_taric_baseline_package(path: Path, *, include_rows: bool = True) -> TaricBaselineStagingState:
    """Load a TARIC baseline XLSX package into normalized staging records.

    Args:
        path: TARIC baseline ZIP, directory containing workbooks, or one workbook.
        include_rows: Whether staged row payloads should be included in the result.

    Returns:
        Normalized staging state with table summaries and optional row payloads.

    Raises:
        FileNotFoundError: If ``path`` does not exist.
        ValueError: If ``path`` has an unsupported extension or no known table is found.
    """

    source_path = path.resolve()
    if not source_path.exists():
        raise FileNotFoundError(source_path)

    with ExitStack() as stack:
        workbook_sources = _resolve_workbook_sources(source_path, stack)
        state = _load_workbooks(
            source_path=source_path,
            workbook_sources=workbook_sources,
            include_rows=include_rows,
        )

    if state.table_count == 0:
        raise ValueError(f"No known TARIC baseline tables found in {source_path}")
    return state


def _load_workbooks(
    *,
    source_path: Path,
    workbook_sources: Iterable[WorkbookSource],
    include_rows: bool,
) -> TaricBaselineStagingState:
    tables_by_id: dict[str, TaricBaselineTable] = {}
    sources_by_table: dict[str, set[str]] = defaultdict(set)
    workbook_summaries: list[TaricBaselineWorkbookSummary] = []
    issues: list[TaricBaselineIssue] = []

    for workbook_path, source_root in workbook_sources:
        source_workbook = _source_workbook_label(workbook_path, source_root)
        workbook = load_workbook(workbook_path, read_only=True, data_only=True)
        try:
            workbook_summaries.append(
                TaricBaselineWorkbookSummary(
                    source_workbook=source_workbook,
                    sheet_names=[worksheet.title for worksheet in workbook.worksheets],
                    checksum_sha256=_file_checksum(workbook_path),
                )
            )
            for worksheet in workbook.worksheets:
                _reset_worksheet_dimensions(worksheet)
                staged_sheet = _stage_worksheet(
                    workbook_path=workbook_path,
                    source_workbook=source_workbook,
                    source_sheet=worksheet.title,
                    rows_iterable=worksheet.iter_rows(values_only=True),
                    include_rows=include_rows,
                )
                if staged_sheet.issue is not None:
                    issues.append(staged_sheet.issue)
                    continue
                if staged_sheet.table is None:
                    continue

                table = tables_by_id.setdefault(
                    staged_sheet.table.table_id,
                    _empty_table(staged_sheet.table.table_id),
                )
                table.headers = _merge_unique(table.headers, staged_sheet.table.headers)
                table.source_headers = _merge_unique(
                    table.source_headers,
                    staged_sheet.table.source_headers,
                )
                table.row_count += staged_sheet.table.row_count
                table.rows.extend(staged_sheet.table.rows)
                sources_by_table[table.table_id].add(source_workbook)
        finally:
            workbook.close()

    table_summaries = [
        TaricBaselineTableSummary(
            table_id=table.table_id,
            description=table.description,
            row_count=table.row_count,
            source_workbook_count=len(sources_by_table[table.table_id]),
            source_workbooks=sorted(sources_by_table[table.table_id]),
            headers=table.headers,
            key_columns=table.key_columns,
        )
        for table in sorted(tables_by_id.values(), key=lambda item: item.table_id)
    ]
    total_row_count = sum(summary.row_count for summary in table_summaries)
    return TaricBaselineStagingState(
        source=str(source_path),
        source_checksum_sha256=_file_checksum(source_path) if source_path.is_file() else None,
        workbook_count=len(workbook_summaries),
        table_count=len(tables_by_id),
        total_row_count=total_row_count,
        workbooks=workbook_summaries,
        tables=sorted(tables_by_id.values(), key=lambda item: item.table_id),
        table_summaries=table_summaries,
        issues=issues,
    )


class _StagedWorksheet(BaseModel):
    table: TaricBaselineTable | None = None
    issue: TaricBaselineIssue | None = None


def _stage_worksheet(
    *,
    workbook_path: Path,
    source_workbook: str,
    source_sheet: str,
    rows_iterable: Iterable[tuple[object, ...]],
    include_rows: bool,
) -> _StagedWorksheet:
    header_row_number: int | None = None
    raw_headers: list[str] = []
    headers: list[str] = []
    table_id: str | None = None
    staged_rows: list[TaricBaselineRow] = []
    data_row_count = 0

    for row_number, row in enumerate(rows_iterable, start=1):
        if header_row_number is None:
            if not _row_has_value(row):
                continue
            raw_headers = [_clean_header_text(value) for value in row]
            if _looks_like_sql_sheet(raw_headers):
                return _StagedWorksheet()
            headers = _dedupe_headers([_canonical_header(value) for value in raw_headers])
            table_id = _classify_table(headers, workbook_path.name, source_sheet)
            if table_id is None:
                return _StagedWorksheet(
                    issue=TaricBaselineIssue(
                        source_workbook=source_workbook,
                        source_sheet=source_sheet,
                        reason=f"Unrecognized TARIC baseline table headers: {raw_headers[:8]}",
                    )
                )
            header_row_number = row_number
            continue

        values = _row_values(headers, row)
        if not values:
            continue
        data_row_count += 1
        if include_rows:
            staged_rows.append(
                TaricBaselineRow(
                    table_id=table_id or "",
                    row_id=_row_id(
                        table_id=table_id or "",
                        source_workbook=source_workbook,
                        source_sheet=source_sheet,
                        source_row_number=row_number,
                        values=values,
                    ),
                    source_workbook=source_workbook,
                    source_sheet=source_sheet,
                    source_row_number=row_number,
                    values=values,
                )
            )

    if header_row_number is None or table_id is None:
        return _StagedWorksheet()

    table = _empty_table(table_id)
    table.headers = [header for header in headers if header]
    table.source_headers = [header for header in raw_headers if header]
    if include_rows:
        table.rows = staged_rows
    table.row_count = data_row_count
    return _StagedWorksheet(table=table)


def _empty_table(table_id: str) -> TaricBaselineTable:
    definition = TABLE_DEFINITIONS.get(
        table_id,
        TaricBaselineTableDefinition(table_id=table_id, description="Unclassified TARIC table."),
    )
    return TaricBaselineTable(
        table_id=definition.table_id,
        description=definition.description,
        key_columns=definition.key_columns,
    )


def _classify_table(headers: list[str], workbook_name: str, sheet_name: str) -> str | None:
    header_set = set(headers)
    source_name = _canonical_header(f"{workbook_name} {sheet_name}")
    if "additional_codes_descriptions" in source_name:
        return "additional_code_descriptions"
    if "box_44_codes_of_the_sad" in source_name:
        return "certificate_descriptions"
    if "cct_exchange_rates" in source_name or "cct_euro_exchange_rates" in source_name:
        return "exchange_rates"
    if "declarable_codes" in source_name:
        return "declarable_codes"
    if "duties_export" in source_name:
        return "export_measures"
    if "duties_import" in source_name:
        return "import_measures"
    if "footnotes_descriptions" in source_name:
        return "footnote_descriptions"
    if "geographical_areas_composition" in source_name:
        return "geographical_area_memberships"
    if "geographical_areas_description" in source_name:
        return "geographical_area_descriptions"
    if "legal_basis" in source_name or "legal_bases" in source_name:
        return "legal_basis"
    if "measure_conditions" in source_name:
        return "measure_conditions"
    if "measure_exclusions" in source_name:
        return "measure_exclusions"
    if "measure_footnotes" in source_name:
        return "measure_footnotes"
    if "nomenclature_footnotes" in source_name:
        return "nomenclature_footnotes"
    if "nomenclature_en" in source_name:
        return "nomenclature"
    if {"goods_code", "duty"} <= header_set and _has_any(header_set, "meas_type_code", "meas_typ_id"):
        if "dest_code" in header_set or "destination" in header_set or "duties_export" in source_name:
            return "export_measures"
        return "import_measures"
    if {"goods_code", "meas_cond", "sequence", "meas_action"} <= header_set:
        return "measure_conditions"
    if {"goods_code", "meas_cond_code", "meas_act_code"} <= header_set:
        return "measure_conditions"
    if {"goods_code", "footnote"} <= header_set and _has_any(header_set, "meas_type_code", "meas_type"):
        return "measure_footnotes"
    if {"goods_code", "excluded_country", "excluded_country_code"} <= header_set:
        return "measure_exclusions"
    if {"add_code", "description", "language"} <= header_set:
        return "additional_code_descriptions"
    if {"add_code", "descr_text"} <= header_set:
        return "additional_code_descriptions"
    if {"certificate_code", "description", "language"} <= header_set:
        return "certificate_descriptions"
    if {"certificate", "descr"} <= header_set:
        return "certificate_descriptions"
    if {"footnote", "description", "language"} <= header_set and "goods_code" not in header_set:
        return "footnote_descriptions"
    if {"footnote", "descr"} <= header_set and "goods_code" not in header_set:
        return "footnote_descriptions"
    if {"goods_code", "is_leaf", "decl_start_date"} <= header_set:
        return "declarable_codes"
    if {"goods_code", "hier_pos", "description"} <= header_set:
        return "nomenclature"
    if {"goods_code", "hier_pos", "descr_text"} <= header_set:
        return "nomenclature"
    if {"goods_code", "footnote_code"} <= header_set:
        return "nomenclature_footnotes"
    if {"country_group", "member_country", "mbship_start_date"} <= header_set:
        return "geographical_area_memberships"
    if {"or_dest", "description", "language"} <= header_set:
        return "geographical_area_descriptions"
    if {"legal_base", "off_journal", "page", "publ_date"} <= header_set:
        return "legal_basis"
    if {"mon_unit_cod", "mon_unit_cod_1", "dat_start", "dat_end", "exch_rate"} <= header_set:
        return "exchange_rates"
    return None


def _has_any(values: set[str], *candidates: str) -> bool:
    return any(candidate in values for candidate in candidates)


def _resolve_workbook_sources(source_path: Path, stack: ExitStack) -> list[WorkbookSource]:
    if source_path.is_dir():
        return sorted(
            (path, source_path)
            for path in source_path.rglob("*.xlsx")
            if not path.name.startswith("~$")
        )
    if source_path.suffix.lower() == ".zip":
        temp_dir = Path(stack.enter_context(TemporaryDirectory(ignore_cleanup_errors=True)))
        with zipfile.ZipFile(source_path) as archive:
            archive.extractall(temp_dir)
        return sorted(
            (path, temp_dir)
            for path in temp_dir.rglob("*.xlsx")
            if not path.name.startswith("~$")
        )
    if source_path.suffix.lower() == ".xlsx":
        return [(source_path, None)]
    raise ValueError(f"Unsupported TARIC baseline source: {source_path}")


def _source_workbook_label(workbook_path: Path, source_root: Path | None) -> str:
    if source_root is not None:
        try:
            return workbook_path.relative_to(source_root).as_posix()
        except ValueError:
            return workbook_path.name
    return workbook_path.name


def _row_has_value(row: tuple[object, ...]) -> bool:
    return any(value not in (None, "") for value in row)


def _reset_worksheet_dimensions(worksheet: object) -> None:
    reset_dimensions = getattr(worksheet, "reset_dimensions", None)
    if callable(reset_dimensions):
        reset_dimensions()


def _clean_header_text(value: object) -> str:
    return str(value or "").strip()


def _canonical_header(value: object) -> str:
    text = str(value or "").strip().lower()
    text = re.sub(r"[^a-z0-9]+", "_", text)
    return text.strip("_")


def _dedupe_headers(headers: list[str]) -> list[str]:
    counts: dict[str, int] = {}
    deduped: list[str] = []
    for header in headers:
        if not header:
            deduped.append("")
            continue
        counts[header] = counts.get(header, 0) + 1
        deduped.append(header if counts[header] == 1 else f"{header}_{counts[header]}")
    return deduped


def _looks_like_sql_sheet(headers: list[str]) -> bool:
    populated = [header.strip() for header in headers if header.strip()]
    return len(populated) == 1 and populated[0].lower().startswith("select ")


def _row_values(headers: list[str], row: tuple[object, ...]) -> dict[str, BaselineCellValue]:
    payload: dict[str, BaselineCellValue] = {}
    for header, value in zip(headers, row, strict=False):
        if not header:
            continue
        cleaned = _clean_cell(header, value)
        if cleaned is not None:
            payload[header] = cleaned
    return payload


def _clean_cell(header: str, value: object) -> BaselineCellValue:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else value
    text = str(value).strip()
    if not text:
        return None
    if _is_date_column(header):
        return _date_text(text)
    return re.sub(r"\s+", " ", text)


def _is_date_column(header: str) -> bool:
    return header in DATE_COLUMNS or header.endswith("_date")


def _date_text(value: str) -> str:
    text = value.strip()
    for fmt in (
        "%d-%m-%Y %H:%M:%S",
        "%d-%m-%Y %H:%M",
        "%d-%m-%Y",
        "%d/%m/%Y %H:%M:%S",
        "%d/%m/%Y %H:%M",
        "%d/%m/%Y",
        "%Y-%m-%d",
    ):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return text


def _row_id(
    *,
    table_id: str,
    source_workbook: str,
    source_sheet: str,
    source_row_number: int,
    values: dict[str, BaselineCellValue],
) -> str:
    raw = json.dumps(
        {
            "table_id": table_id,
            "source_workbook": source_workbook,
            "source_sheet": source_sheet,
            "source_row_number": source_row_number,
            "values": values,
        },
        sort_keys=True,
        ensure_ascii=True,
    )
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return f"taric-baseline-{digest}"


def _merge_unique(existing: list[str], new_values: list[str]) -> list[str]:
    merged = list(existing)
    seen = set(existing)
    for value in new_values:
        if value and value not in seen:
            merged.append(value)
            seen.add(value)
    return merged


def _file_checksum(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
