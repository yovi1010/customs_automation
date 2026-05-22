"""Replay TARIC daily publication deltas onto a normalized baseline."""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypeAlias

from pydantic import BaseModel, Field

from customs_assistant.core.content.taric_baseline import (
    BaselineCellValue,
    TaricBaselineIssue,
    TaricBaselineJoinedCondition,
    TaricBaselineJoinedLegalBasis,
    TaricBaselineJoinedMeasure,
    TaricBaselineRow,
    TaricBaselineStagingState,
    TaricBaselineTable,
    TaricBaselineTableSummary,
    TaricBaselineWorkbookSummary,
    _build_joined_measures,
    _relationship_summary,
    load_taric_baseline_package,
)
from customs_assistant.core.content.taric_measures import (
    TaricMeasureImportReport,
    TaricMeasureNormalizationResult,
    normalize_structured_taric_measure_payload,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

ReplayRowKey: TypeAlias = tuple[str, ...]

SOURCE_FAMILY = "taric_current_state"

INSERT_ACTIONS = {"", "CREATE", "CREATED", "INSERT", "INSERTED", "UPSERT"}
UPDATE_ACTIONS = {
    "AMEND",
    "AMENDED",
    "CHANGE",
    "CHANGED",
    "CLOSE",
    "CLOSED",
    "END",
    "END_DATE",
    "ENDDATE",
    "TERMINATE",
    "TERMINATED",
    "UPDATE",
    "UPDATED",
}
DELETE_ACTIONS = {
    "ABROGATE",
    "ABROGATED",
    "CANCEL",
    "CANCELED",
    "CANCELLED",
    "DELETE",
    "DELETED",
    "REMOVE",
    "REMOVED",
}

REPLAY_KEY_COLUMNS: dict[str, tuple[str, ...]] = {
    "additional_code_descriptions": ("additional_code", "language"),
    "certificate_descriptions": ("certificate_code", "language"),
    "declarable_codes": ("goods_code",),
    "exchange_rates": ("mon_unit_cod", "mon_unit_cod_1", "dat_start"),
    "export_measures": (
        "goods_code",
        "additional_code",
        "order_number",
        "start_date",
        "geographical_area",
        "measure_type_code",
    ),
    "footnote_descriptions": ("footnote_code", "language"),
    "geographical_area_descriptions": ("geographical_area", "language"),
    "geographical_area_memberships": ("country_group", "member_country"),
    "import_measures": (
        "goods_code",
        "additional_code",
        "order_number",
        "start_date",
        "geographical_area",
        "measure_type_code",
    ),
    "legal_basis": ("legal_base",),
    "measure_conditions": (
        "goods_code",
        "additional_code",
        "order_number",
        "start_date",
        "geographical_area",
        "measure_type_code",
        "condition_code",
        "sequence",
        "certificate_code",
    ),
    "measure_exclusions": (
        "goods_code",
        "additional_code",
        "order_number",
        "start_date",
        "geographical_area",
        "measure_type_code",
        "excluded_country",
    ),
    "measure_footnotes": (
        "goods_code",
        "additional_code",
        "order_number",
        "start_date",
        "geographical_area",
        "measure_type_code",
        "footnote_code",
    ),
    "nomenclature": ("goods_code", "language"),
    "nomenclature_footnotes": ("goods_code", "footnote_code"),
}

ROW_VALUE_ALIASES: dict[str, tuple[str, ...]] = {
    "additional_code": ("additional_code", "add_code", "additional_taric_code"),
    "certificate_code": ("certificate_code", "certificate"),
    "condition_code": ("condition_code", "meas_cond", "meas_cond_code"),
    "end_date": ("end_date", "dat_end", "valid_to"),
    "excluded_country": ("excluded_country", "excluded_country_code"),
    "footnote_code": ("footnote_code", "footnote"),
    "geographical_area": (
        "geographical_area",
        "geogr_area",
        "geographical_area_id",
        "origin_code",
        "dest_code",
        "or_dest",
        "origin",
        "destination",
    ),
    "goods_code": (
        "goods_code",
        "goods_nomenclature_code",
        "goods_nomenclature_item_id",
        "item_id",
    ),
    "language": ("language", "lang_cod"),
    "measure_type_code": (
        "measure_type_code",
        "meas_type_code",
        "meas_typ_id",
        "meas_type",
        "measure_type",
    ),
    "order_number": ("order_number", "order_no", "order_num", "ord_numb"),
    "publication_action": ("publication_action", "publish"),
    "record_sequence_number": ("record_sequence_number", "rec_seq_num"),
    "sequence": ("sequence", "meas_cond_seq"),
    "start_date": ("start_date", "dat_start", "valid_from"),
}

MEASURE_RELATIONSHIP_TABLES = (
    "measure_conditions",
    "measure_exclusions",
    "measure_footnotes",
)


class TaricDeltaReplayIssue(BaseModel):
    """Non-fatal issue encountered while applying TARIC daily deltas.

    Args:
        severity: Issue severity.
        source: Baseline or delta source path that produced the issue.
        table_id: Normalized TARIC table identifier, when known.
        action: Publication action being replayed, when known.
        row_id: Staged row ID that produced the issue, when known.
        reason: Human-readable issue explanation.
    """

    severity: Literal["warning", "error"] = "warning"
    source: str | None = None
    table_id: str | None = None
    action: str | None = None
    row_id: str | None = None
    reason: str


class TaricDeltaReplaySourceSummary(BaseModel):
    """Replay diagnostics for one baseline or daily source package.

    Args:
        source: Source ZIP, directory, or workbook path.
        publication_datetime: Publication timestamp parsed from the filename.
        table_row_counts: Normalized row counts by table.
    """

    source: str
    publication_datetime: str | None = None
    table_row_counts: dict[str, int] = Field(default_factory=dict)


class TaricDailyDeltaReplayResult(BaseModel):
    """Current TARIC state after replaying daily publication deltas.

    Args:
        source_family: Stable source-family label for lineage.
        baseline: Baseline package summary.
        daily_sources: Daily delta package summaries in replay order.
        current_state: Normalized table state after replay.
        records: Canonical ``official_measures.json`` records.
        report: Existing TARIC measure quality report for ``records``.
        action_counts: Applied publication actions keyed by ``table.action``.
        issues: Non-fatal replay issues.
    """

    source_family: str = SOURCE_FAMILY
    baseline: TaricDeltaReplaySourceSummary
    daily_sources: list[TaricDeltaReplaySourceSummary] = Field(default_factory=list)
    current_state: TaricBaselineStagingState
    records: list[dict[str, object]] = Field(default_factory=list)
    report: TaricMeasureImportReport
    action_counts: dict[str, int] = Field(default_factory=dict)
    issues: list[TaricDeltaReplayIssue] = Field(default_factory=list)

    def report_payload(self) -> dict[str, object]:
        """Return compact replay diagnostics.

        Returns:
            JSON-compatible replay report without current-state row bodies.
        """

        return {
            "source_family": self.source_family,
            "baseline": self.baseline.model_dump(mode="json"),
            "daily_sources": [
                source.model_dump(mode="json") for source in self.daily_sources
            ],
            "current_table_row_counts": {
                summary.table_id: summary.row_count
                for summary in self.current_state.table_summaries
            },
            "relationship_summary": self.current_state.relationship_summary.model_dump(
                mode="json"
            ),
            "measure_report": self.report.model_dump(mode="json"),
            "action_counts": self.action_counts,
            "issues": [issue.model_dump(mode="json") for issue in self.issues],
        }


def replay_taric_daily_deltas(
    baseline_path: Path,
    daily_delta_paths: Iterable[Path],
) -> TaricDailyDeltaReplayResult:
    """Replay TARIC daily publication actions onto a baseline package.

    Args:
        baseline_path: Full TARIC baseline ZIP, directory, or workbook.
        daily_delta_paths: Daily publication ZIPs, directories, or workbooks.

    Returns:
        Current-state tables plus normalized official measure records.

    Raises:
        FileNotFoundError: If the baseline or a delta package does not exist.
        ValueError: If a package cannot be staged into known TARIC tables.
    """

    baseline_state = load_taric_baseline_package(baseline_path, include_rows=True)
    ordered_delta_paths = _sort_delta_paths(list(daily_delta_paths))
    delta_states = [
        load_taric_baseline_package(path, include_rows=True)
        for path in ordered_delta_paths
    ]

    table_templates: dict[str, TaricBaselineTable] = {}
    rows_by_table: dict[str, dict[ReplayRowKey, TaricBaselineRow]] = {}
    issues: list[TaricDeltaReplayIssue] = []
    action_counts: Counter[str] = Counter()

    _load_initial_state(
        baseline_state,
        table_templates=table_templates,
        rows_by_table=rows_by_table,
        issues=issues,
    )
    for delta_state in delta_states:
        _apply_delta_state(
            delta_state,
            table_templates=table_templates,
            rows_by_table=rows_by_table,
            action_counts=action_counts,
            issues=issues,
        )

    current_state = _build_current_state(
        baseline_state=baseline_state,
        delta_states=delta_states,
        table_templates=table_templates,
        rows_by_table=rows_by_table,
    )
    normalized = normalize_taric_current_state(current_state)
    return TaricDailyDeltaReplayResult(
        baseline=_source_summary(baseline_state),
        daily_sources=[_source_summary(state) for state in delta_states],
        current_state=current_state,
        records=normalized.records,
        report=normalized.report,
        action_counts=dict(sorted(action_counts.items())),
        issues=issues,
    )


def normalize_taric_current_state(
    state: TaricBaselineStagingState,
) -> TaricMeasureNormalizationResult:
    """Convert a replayed baseline state into official TARIC measure records.

    Args:
        state: Replayed current-state staging tables.

    Returns:
        Normalized records and the standard TARIC measure quality report.
    """

    payload = {
        "source_family": SOURCE_FAMILY,
        "source": state.source,
        "records": [
            _joined_measure_payload(measure, source=state.source, index=index)
            for index, measure in enumerate(state.joined_measures)
        ],
    }
    return normalize_structured_taric_measure_payload(payload, source=state.source)


def _load_initial_state(
    state: TaricBaselineStagingState,
    *,
    table_templates: dict[str, TaricBaselineTable],
    rows_by_table: dict[str, dict[ReplayRowKey, TaricBaselineRow]],
    issues: list[TaricDeltaReplayIssue],
) -> None:
    for issue in state.issues:
        issues.append(_staging_issue(state.source, issue))
    for table in state.tables:
        _merge_table_template(table_templates, table)
        table_rows = rows_by_table.setdefault(table.table_id, {})
        for row in table.rows:
            key = _row_key(table.table_id, row)
            if key is None:
                issues.append(
                    TaricDeltaReplayIssue(
                        source=state.source,
                        table_id=table.table_id,
                        row_id=row.row_id,
                        reason="baseline row has no stable replay key",
                    )
                )
                continue
            table_rows[key] = row


def _apply_delta_state(
    state: TaricBaselineStagingState,
    *,
    table_templates: dict[str, TaricBaselineTable],
    rows_by_table: dict[str, dict[ReplayRowKey, TaricBaselineRow]],
    action_counts: Counter[str],
    issues: list[TaricDeltaReplayIssue],
) -> None:
    for issue in state.issues:
        issues.append(_staging_issue(state.source, issue))
    for table in state.tables:
        _merge_table_template(table_templates, table)
        table_rows = rows_by_table.setdefault(table.table_id, {})
        for row in table.rows:
            action = _publication_action(row)
            action_counts[f"{table.table_id}.{action}"] += 1
            key = _row_key(table.table_id, row)
            if key is None:
                issues.append(
                    TaricDeltaReplayIssue(
                        source=state.source,
                        table_id=table.table_id,
                        action=action,
                        row_id=row.row_id,
                        reason="delta row has no stable replay key",
                    )
                )
                continue
            if action in DELETE_ACTIONS:
                _delete_row(
                    table.table_id,
                    key,
                    row,
                    rows_by_table=rows_by_table,
                    source=state.source,
                    action=action,
                    issues=issues,
                )
            elif action in UPDATE_ACTIONS:
                _update_row(
                    table.table_id,
                    key,
                    row,
                    table_rows=table_rows,
                    rows_by_table=rows_by_table,
                    source=state.source,
                    action=action,
                    issues=issues,
                )
            else:
                table_rows[key] = row


def _delete_row(
    table_id: str,
    key: ReplayRowKey,
    row: TaricBaselineRow,
    *,
    rows_by_table: dict[str, dict[ReplayRowKey, TaricBaselineRow]],
    source: str,
    action: str,
    issues: list[TaricDeltaReplayIssue],
) -> None:
    table_rows = rows_by_table.setdefault(table_id, {})
    removed = table_rows.pop(key, None)
    if removed is None:
        issues.append(
            TaricDeltaReplayIssue(
                source=source,
                table_id=table_id,
                action=action,
                row_id=row.row_id,
                reason="delete-like action did not match an existing current row",
            )
        )
    if table_id in {"import_measures", "export_measures"}:
        _delete_related_measure_rows(row, rows_by_table)


def _update_row(
    table_id: str,
    key: ReplayRowKey,
    row: TaricBaselineRow,
    *,
    table_rows: dict[ReplayRowKey, TaricBaselineRow],
    rows_by_table: dict[str, dict[ReplayRowKey, TaricBaselineRow]],
    source: str,
    action: str,
    issues: list[TaricDeltaReplayIssue],
) -> None:
    existing = table_rows.get(key)
    if existing is None:
        table_rows[key] = row
        issues.append(
            TaricDeltaReplayIssue(
                source=source,
                table_id=table_id,
                action=action,
                row_id=row.row_id,
                reason="update action was replayed as an insert because no current row matched",
            )
        )
        return

    merged = _merge_rows(existing, row)
    table_rows[key] = merged
    end_date = _row_text(row, "end_date")
    if table_id in {"import_measures", "export_measures"} and end_date:
        _cascade_measure_end_date(row, end_date, rows_by_table)


def _merge_rows(existing: TaricBaselineRow, delta: TaricBaselineRow) -> TaricBaselineRow:
    values = dict(existing.values)
    for key, value in delta.values.items():
        if value in (None, ""):
            continue
        values[key] = value
    return TaricBaselineRow(
        table_id=existing.table_id,
        row_id=delta.row_id,
        source_workbook=delta.source_workbook,
        source_sheet=delta.source_sheet,
        source_row_number=delta.source_row_number,
        values=values,
    )


def _cascade_measure_end_date(
    measure_row: TaricBaselineRow,
    end_date: str,
    rows_by_table: dict[str, dict[ReplayRowKey, TaricBaselineRow]],
) -> None:
    target = _measure_relationship_key(measure_row)
    for table_id in MEASURE_RELATIONSHIP_TABLES:
        table_rows = rows_by_table.get(table_id, {})
        for key, related_row in list(table_rows.items()):
            if _measure_relationship_key(related_row) != target:
                continue
            if _row_text(related_row, "end_date"):
                continue
            values = dict(related_row.values)
            values["end_date"] = end_date
            table_rows[key] = TaricBaselineRow(
                table_id=related_row.table_id,
                row_id=related_row.row_id,
                source_workbook=related_row.source_workbook,
                source_sheet=related_row.source_sheet,
                source_row_number=related_row.source_row_number,
                values=values,
            )


def _delete_related_measure_rows(
    measure_row: TaricBaselineRow,
    rows_by_table: dict[str, dict[ReplayRowKey, TaricBaselineRow]],
) -> None:
    target = _measure_relationship_key(measure_row)
    for table_id in MEASURE_RELATIONSHIP_TABLES:
        table_rows = rows_by_table.get(table_id, {})
        for key, related_row in list(table_rows.items()):
            if _measure_relationship_key(related_row) == target:
                table_rows.pop(key, None)


def _build_current_state(
    *,
    baseline_state: TaricBaselineStagingState,
    delta_states: list[TaricBaselineStagingState],
    table_templates: dict[str, TaricBaselineTable],
    rows_by_table: dict[str, dict[ReplayRowKey, TaricBaselineRow]],
) -> TaricBaselineStagingState:
    tables: list[TaricBaselineTable] = []
    for table_id in sorted(table_templates):
        template = table_templates[table_id]
        rows = list(rows_by_table.get(table_id, {}).values())
        tables.append(
            TaricBaselineTable(
                table_id=template.table_id,
                description=template.description,
                key_columns=template.key_columns,
                headers=template.headers,
                source_headers=template.source_headers,
                row_count=len(rows),
                rows=rows,
            )
        )

    joined_measures = _build_joined_measures(tables)
    source = _current_state_source_label(baseline_state, delta_states)
    workbooks = _merge_workbook_summaries(baseline_state, delta_states)
    return TaricBaselineStagingState(
        source_family=SOURCE_FAMILY,
        source=source,
        source_checksum_sha256=None,
        workbook_count=len(workbooks),
        table_count=len(tables),
        total_row_count=sum(table.row_count for table in tables),
        workbooks=workbooks,
        tables=tables,
        table_summaries=[_table_summary(table) for table in tables],
        joined_measures=joined_measures,
        relationship_summary=_relationship_summary(joined_measures),
        issues=[*baseline_state.issues, *(issue for state in delta_states for issue in state.issues)],
    )


def _joined_measure_payload(
    measure: TaricBaselineJoinedMeasure,
    *,
    source: str,
    index: int,
) -> dict[str, object]:
    additional_code_type_id, additional_code = _split_additional_code(
        measure.additional_code or ""
    )
    legal_basis = measure.legal_basis
    payload: dict[str, object] = {
        "measure_sid": measure.measure_id,
        "measure_type_id": _int_or_text(measure.measure_type_code),
        "goods_nomenclature_code": measure.goods_code,
        "goods_nomenclature_description": (
            measure.nomenclature.description if measure.nomenclature else None
        ),
        "goods_nomenclature_level": _goods_level(measure.goods_code),
        "goods_nomenclature_parent_code": _goods_parent_code(measure.goods_code),
        "goods_nomenclature_declarable": (
            measure.nomenclature.is_declarable if measure.nomenclature else None
        ),
        "geographical_area_id": measure.geographical_area_id,
        "geographical_area_description": measure.geographical_area_description,
        "geographical_area_members": measure.geographical_area_members,
        "excluded_countries": [
            exclusion.excluded_country_code for exclusion in measure.exclusions
        ],
        "additional_code_type_id": additional_code_type_id,
        "additional_code": additional_code,
        "additional_taric_code": measure.additional_code,
        "additional_code_description": measure.additional_code_description,
        "valid_from": measure.start_date,
        "valid_to": measure.end_date,
        "duty_expression": measure.duty_expression,
        "regulation_id": legal_basis.legal_base if legal_basis else None,
        "regulation_oj_ref": _oj_reference(legal_basis),
        "regulations": [_regulation_payload(legal_basis)] if legal_basis else [],
        "quota_order_number": measure.order_number,
        "conditions": [
            _condition_payload(condition) for condition in measure.conditions
        ],
        "footnotes": [
            footnote.model_dump(mode="json", exclude_none=True)
            for footnote in measure.footnotes
        ],
        "source_metadata": {
            "source_family": SOURCE_FAMILY,
            "source": "taric_delta_replay",
            "source_record_index": index,
            "source_file": source,
            "query": {
                "measure_table": measure.measure_table,
                "source_workbook": measure.source_workbook,
                "source_row_number": str(measure.source_row_number),
                "source_row_id": measure.source_row_id,
            },
        },
    }
    return _drop_empty(payload)


def _condition_payload(condition: TaricBaselineJoinedCondition) -> dict[str, object]:
    document_type_code, document_code = _split_certificate(condition.certificate_code or "")
    payload: dict[str, object] = {
        "condition_code": condition.condition_code,
        "document_type_code": document_type_code,
        "document_code": document_code,
        "action_code": condition.action_code,
        "description": condition.certificate_description,
        "requirement": _condition_requirement(condition),
        "licence_required": document_type_code == "L",
        "proof_required": document_code is not None and document_type_code != "L",
    }
    return _drop_empty(payload)


def _condition_requirement(condition: TaricBaselineJoinedCondition) -> str | None:
    parts = [
        f"condition {condition.condition_code}" if condition.condition_code else "",
        f"sequence {condition.sequence}" if condition.sequence else "",
        f"action {condition.action_code}" if condition.action_code else "",
    ]
    amount = " ".join(
        token
        for token in (
            condition.amount,
            condition.monetary_unit,
            condition.measurement_unit,
            condition.measurement_unit_qualifier,
        )
        if token
    )
    if amount:
        parts.append(f"amount {amount}")
    return "; ".join(part for part in parts if part) or None


def _regulation_payload(
    legal_basis: TaricBaselineJoinedLegalBasis | None,
) -> dict[str, object]:
    if legal_basis is None:
        return {}
    return _drop_empty(
        {
            "role": "measure_generating",
            "regulation_id": legal_basis.legal_base,
            "regulation_oj_ref": _oj_reference(legal_basis),
            "official_journal_page": legal_basis.page,
        }
    )


def _oj_reference(legal_basis: TaricBaselineJoinedLegalBasis | None) -> str | None:
    if legal_basis is None or not legal_basis.official_journal:
        return None
    reference = legal_basis.official_journal.strip()
    if not reference.upper().startswith("OJ "):
        reference = f"OJ {reference}"
    if legal_basis.page:
        reference = f"{reference}, p. {legal_basis.page}"
    return reference


def _merge_table_template(
    table_templates: dict[str, TaricBaselineTable],
    table: TaricBaselineTable,
) -> None:
    existing = table_templates.get(table.table_id)
    if existing is None:
        table_templates[table.table_id] = TaricBaselineTable(
            table_id=table.table_id,
            description=table.description,
            key_columns=table.key_columns,
            headers=list(table.headers),
            source_headers=list(table.source_headers),
        )
        return
    existing.headers = _merge_unique(existing.headers, table.headers)
    existing.source_headers = _merge_unique(existing.source_headers, table.source_headers)


def _row_key(table_id: str, row: TaricBaselineRow) -> ReplayRowKey | None:
    columns = REPLAY_KEY_COLUMNS.get(table_id)
    if columns is None:
        values = [
            _normalize_key_value(key, value)
            for key, value in sorted(row.values.items())
            if key not in {"publication_action", "publish", "rec_seq_num"}
        ]
    else:
        values = [_normalized_row_value(row, column) for column in columns]
    return tuple(values) if any(values) else None


def _measure_relationship_key(row: TaricBaselineRow) -> ReplayRowKey:
    return tuple(
        _normalized_row_value(row, column)
        for column in (
            "goods_code",
            "additional_code",
            "order_number",
            "start_date",
            "geographical_area",
            "measure_type_code",
        )
    )


def _normalized_row_value(row: TaricBaselineRow, column: str) -> str:
    return _normalize_key_value(column, _row_text(row, column))


def _normalize_key_value(column: str, value: BaselineCellValue | str) -> str:
    text = "" if value is None else str(value).strip()
    if not text:
        return ""
    if column == "goods_code":
        return re.sub(r"\D+", "", text)
    if column == "order_number":
        return _order_number(text)
    if column in {
        "additional_code",
        "certificate_code",
        "condition_code",
        "excluded_country",
        "footnote_code",
        "geographical_area",
        "language",
        "measure_type_code",
    }:
        return re.sub(r"\s+", "_", text.strip().upper())
    return re.sub(r"\s+", " ", text).strip().upper()


def _row_text(row: TaricBaselineRow, column: str) -> str:
    for candidate in ROW_VALUE_ALIASES.get(column, (column,)):
        value = row.values.get(candidate)
        if value in (None, ""):
            continue
        return str(value).strip()
    return ""


def _publication_action(row: TaricBaselineRow) -> str:
    action = _row_text(row, "publication_action")
    normalized = re.sub(r"[^A-Z0-9]+", "_", action.upper()).strip("_")
    if normalized in INSERT_ACTIONS | UPDATE_ACTIONS | DELETE_ACTIONS:
        return normalized
    return "UPSERT"


def _table_summary(table: TaricBaselineTable) -> TaricBaselineTableSummary:
    source_workbooks = sorted(
        {row.source_workbook for row in table.rows if row.source_workbook}
    )
    return TaricBaselineTableSummary(
        table_id=table.table_id,
        description=table.description,
        row_count=table.row_count,
        source_workbook_count=len(source_workbooks),
        source_workbooks=source_workbooks,
        headers=table.headers,
        key_columns=table.key_columns,
    )


def _source_summary(state: TaricBaselineStagingState) -> TaricDeltaReplaySourceSummary:
    publication_datetime = _publication_datetime(Path(state.source))
    return TaricDeltaReplaySourceSummary(
        source=state.source,
        publication_datetime=(
            publication_datetime.isoformat() if publication_datetime else None
        ),
        table_row_counts={
            summary.table_id: summary.row_count for summary in state.table_summaries
        },
    )


def _staging_issue(source: str, issue: TaricBaselineIssue) -> TaricDeltaReplayIssue:
    return TaricDeltaReplayIssue(
        severity=issue.severity,
        source=source,
        table_id=None,
        row_id=None,
        reason=(
            f"staging issue in {issue.source_workbook}"
            f"{'/' + issue.source_sheet if issue.source_sheet else ''}: {issue.reason}"
        ),
    )


def _sort_delta_paths(paths: list[Path]) -> list[Path]:
    indexed = list(enumerate(paths))
    return [
        path
        for _, path in sorted(
            indexed,
            key=lambda item: (
                _publication_datetime(item[1]) or datetime.max,
                item[0],
            ),
        )
    ]


def _publication_datetime(path: Path) -> datetime | None:
    match = re.search(r"TARIC[_ -](\d{8})[_ -](\d{4})", path.name, flags=re.IGNORECASE)
    if match is None:
        return None
    try:
        return datetime.strptime("".join(match.groups()), "%Y%m%d%H%M")
    except ValueError:
        return None


def _current_state_source_label(
    baseline_state: TaricBaselineStagingState,
    delta_states: list[TaricBaselineStagingState],
) -> str:
    if not delta_states:
        return baseline_state.source
    latest = _publication_datetime(Path(delta_states[-1].source))
    latest_label = latest.isoformat() if latest else Path(delta_states[-1].source).name
    return f"{baseline_state.source} replayed through {latest_label}"


def _merge_workbook_summaries(
    baseline_state: TaricBaselineStagingState,
    delta_states: list[TaricBaselineStagingState],
) -> list[TaricBaselineWorkbookSummary]:
    return [
        *baseline_state.workbooks,
        *(workbook for state in delta_states for workbook in state.workbooks),
    ]


def _split_additional_code(value: str) -> tuple[str | None, str | None]:
    code = value.strip().upper()
    if not code:
        return (None, None)
    if len(code) == 4 and code[0].isalpha():
        return (code[0], code[1:])
    return (None, code)


def _split_certificate(value: str) -> tuple[str | None, str | None]:
    certificate = value.strip().upper()
    if not certificate:
        return (None, None)
    if len(certificate) >= 2 and certificate[0].isalpha():
        return (certificate[0], certificate)
    return (None, certificate)


def _order_number(value: str) -> str:
    text = value.strip()
    if re.fullmatch(r"\d{6}", text):
        return f"{text[:2]}.{text[2:]}"
    return text


def _goods_level(code: str) -> str:
    normalized = re.sub(r"\D+", "", code)
    if len(normalized) >= 10:
        return "TARIC10"
    if len(normalized) >= 8:
        return "CN8"
    return f"HS{len(normalized)}" if normalized else "unknown"


def _goods_parent_code(code: str) -> str | None:
    normalized = re.sub(r"\D+", "", code)
    for length in (8, 6, 4, 2):
        if len(normalized) > length:
            return normalized[:length]
    return None


def _int_or_text(value: str | None) -> int | str | None:
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return value


def _drop_empty(payload: dict[str, object]) -> dict[str, object]:
    return {
        key: value
        for key, value in payload.items()
        if value not in (None, "", [], {})
    }


def _merge_unique(existing: list[str], new_values: list[str]) -> list[str]:
    merged = list(existing)
    seen = set(existing)
    for value in new_values:
        if value and value not in seen:
            merged.append(value)
            seen.add(value)
    return merged
