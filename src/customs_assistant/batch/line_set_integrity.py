"""Deterministic line-set stage snapshots and fail-closed integrity gates."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime  # noqa: TC003 - Pydantic resolves this at runtime.
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from itertools import pairwise
from typing import TYPE_CHECKING, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from customs_assistant.core.money import normalize_monetary_currency, parse_money_amount

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from customs_assistant.batch.declaration_lines import (
        DeclarationLineNormalizationResult,
        NormalizedDeclarationLine,
    )
    from customs_assistant.batch.document_intelligence.models import (
        DeclarationGoodsLine,
        DocumentBundle,
        GoodsLineCandidate,
    )
    from customs_assistant.batch.document_intelligence.review_commands import ReviewedGoodsRow
    from customs_assistant.batch.models import ProcessedLineItem


class LineSetStage(StrEnum):
    """Ordered line-bearing stages in the document-bundle workflow."""

    EXTRACTION = "extraction"
    REVIEW = "review"
    NORMALIZATION = "normalization"
    FINAL_OUTPUT = "final_output"


class LineSetChangeType(StrEnum):
    """Auditable explanations for a line identity/count change."""

    SPLIT = "split"
    MERGE = "merge"
    DUPLICATE = "duplicate"
    RECOVERY = "recovery"
    DROP = "drop"


class LineSetIntegrityStatus(StrEnum):
    """Outcome of the cross-stage line-set gate."""

    READY = "ready"
    BLOCKED = "blocked"
    NOT_CHECKED = "not_checked"


class _LineSetModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class LineSetEntry(_LineSetModel):
    """One line identity and its exact reconciliation measures."""

    sequence: int = Field(ge=1)
    source_line_id: str = Field(min_length=1)
    line_id: str = Field(min_length=1)
    description: str = ""
    quantity: Decimal | None = None
    quantity_unit: str = ""
    amount: Decimal | None = None
    currency: str = ""

    def canonical_payload(self) -> dict[str, object]:
        """Return the stable identity/measure payload used by every stage hash."""

        return {
            "sequence": self.sequence,
            "source_line_id": self.source_line_id,
            "description": " ".join(self.description.split()),
            "quantity": _decimal_text(self.quantity),
            "quantity_unit": self.quantity_unit.strip().upper(),
            "amount": _decimal_text(self.amount),
            "currency": self.currency.strip().upper(),
        }


class LineSetSnapshot(_LineSetModel):
    """Content-addressed line set at one workflow stage."""

    schema_version: str = "line_set_snapshot.v1"
    stage: LineSetStage
    entries: tuple[LineSetEntry, ...] = ()
    line_count: int = Field(ge=0)
    total_quantity: Decimal | None = None
    quantity_unit: str = ""
    total_amount: Decimal | None = None
    currency: str = ""
    line_set_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @classmethod
    def build(
        cls,
        *,
        stage: LineSetStage,
        entries: Sequence[LineSetEntry],
    ) -> Self:
        """Build a snapshot with deterministic totals and a canonical hash."""

        ordered = tuple(entries)
        quantity_unit, total_quantity = _common_total(
            ordered,
            value_name="quantity",
            unit_name="quantity_unit",
        )
        currency, total_amount = _common_total(
            ordered,
            value_name="amount",
            unit_name="currency",
        )
        return cls(
            stage=stage,
            entries=ordered,
            line_count=len(ordered),
            total_quantity=total_quantity,
            quantity_unit=quantity_unit,
            total_amount=total_amount,
            currency=currency,
            line_set_sha256=_line_set_sha256(ordered),
        )

    @model_validator(mode="after")
    def validate_content(self) -> Self:
        """Reject stale counts, totals, order, or content hashes."""

        quantity_unit, total_quantity = _common_total(
            self.entries,
            value_name="quantity",
            unit_name="quantity_unit",
        )
        currency, total_amount = _common_total(
            self.entries,
            value_name="amount",
            unit_name="currency",
        )
        expected = (
            len(self.entries),
            total_quantity,
            quantity_unit,
            total_amount,
            currency,
            _line_set_sha256(self.entries),
        )
        actual = (
            self.line_count,
            self.total_quantity,
            self.quantity_unit,
            self.total_amount,
            self.currency,
            self.line_set_sha256,
        )
        if actual != expected:
            raise ValueError("line-set snapshot metadata does not match its entries")
        return self


class LineSetChangeEvent(_LineSetModel):
    """Attributable explanation for a source-line identity transformation."""

    event_id: str = Field(min_length=1)
    change_type: LineSetChangeType
    from_stage: LineSetStage
    to_stage: LineSetStage
    source_line_ids: tuple[str, ...] = ()
    result_line_ids: tuple[str, ...] = ()
    actor_id: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    occurred_at: datetime

    @model_validator(mode="after")
    def validate_mapping(self) -> Self:
        """Require an explicit, structurally valid transformation mapping."""

        stage_order = {stage: index for index, stage in enumerate(LineSetStage)}
        if stage_order[self.from_stage] >= stage_order[self.to_stage]:
            raise ValueError("line-set change event must move to a later stage")
        if not self.actor_id.strip() or not self.reason.strip():
            raise ValueError("line-set change event requires actor and reason")
        if self.change_type is LineSetChangeType.SPLIT and not (
            len(self.source_line_ids) == 1 and len(self.result_line_ids) >= 2
        ):
            raise ValueError("split requires one source and at least two result lines")
        if self.change_type is LineSetChangeType.MERGE and not (
            len(self.source_line_ids) >= 2 and len(self.result_line_ids) == 1
        ):
            raise ValueError("merge requires at least two sources and one result line")
        if self.change_type is LineSetChangeType.DUPLICATE and not (
            len(self.source_line_ids) == 1 and self.result_line_ids
        ):
            raise ValueError("duplicate event requires one source and at least one result line")
        if self.change_type is LineSetChangeType.RECOVERY and not self.result_line_ids:
            raise ValueError("recovery event requires a result line")
        if self.change_type is LineSetChangeType.DROP and not (
            self.source_line_ids and not self.result_line_ids
        ):
            raise ValueError("drop event requires source lines and no result lines")
        return self


class LineSetIntegrityIssue(_LineSetModel):
    """Stable review blocker or not-checked reason from the line-set gate."""

    issue_id: str
    code: str
    severity: Literal["blocking", "review"]
    from_stage: LineSetStage | None = None
    to_stage: LineSetStage | None = None
    affected_source_line_ids: tuple[str, ...] = ()
    reason: str
    reviewer_action: str


class LineSetIntegrityReport(_LineSetModel):
    """Cross-stage line identity, count, quantity, value, and hash audit."""

    schema_version: str = "line_set_integrity.v1"
    status: LineSetIntegrityStatus
    snapshots: tuple[LineSetSnapshot, ...] = ()
    change_events: tuple[LineSetChangeEvent, ...] = ()
    issues: tuple[LineSetIntegrityIssue, ...] = ()
    invoice_total: Decimal | None = None
    invoice_currency: str = ""

    @property
    def blocking_issue_ids(self) -> tuple[str, ...]:
        """Return stable unresolved blocker IDs."""

        return tuple(issue.issue_id for issue in self.issues if issue.severity == "blocking")


class LineSetIntegrityBlockedError(RuntimeError):
    """Raised before decision providers when line-set integrity is blocked."""

    def __init__(self, report: LineSetIntegrityReport) -> None:
        super().__init__("Line-set integrity requires review before classification and duty processing.")
        self.report = report


def line_set_snapshot_from_goods_lines(
    lines: Sequence[DeclarationGoodsLine],
    *,
    stage: LineSetStage = LineSetStage.EXTRACTION,
) -> LineSetSnapshot:
    """Build an extraction-stage snapshot from declaration goods facts."""

    return LineSetSnapshot.build(
        stage=stage,
        entries=tuple(
            LineSetEntry(
                sequence=index,
                source_line_id=line.line_id,
                line_id=line.line_id,
                description=_fact_text(line.description),
                quantity=_fact_decimal(line.quantity),
                quantity_unit=_fact_text(line.unit),
                amount=_fact_money(line.value, currency=_fact_text(line.currency)),
                currency=_fact_currency(line.currency, line.value),
            )
            for index, line in enumerate(lines, start=1)
        ),
    )


def line_set_snapshot_from_goods_candidates(
    candidates: Sequence[GoodsLineCandidate],
    *,
    declaration_lines: Sequence[DeclarationGoodsLine] = (),
    stage: LineSetStage = LineSetStage.EXTRACTION,
) -> LineSetSnapshot:
    """Build an extraction snapshot before declaration-fact filtering.

    Candidate rows are matched back to generated declaration-line identities
    when possible. An unmatched candidate receives a stable extraction-only
    identity so its disappearance remains visible to the cross-stage gate.
    """

    from customs_assistant.batch.document_intelligence.extraction_candidate_fusion import (
        duplicate_parser_view_groups,
    )

    # Replay the same source-evidence identity rule for saved packets created
    # before fusion recognized these parser views. Raw candidates stay intact.
    redundant_indexes: set[int] = set()
    for indexes in duplicate_parser_view_groups(candidates):
        selected = min(indexes, key=lambda index: (
            -candidates[index].confidence, candidates[index].candidate_id,
        ))
        redundant_indexes.update(index for index in indexes if index != selected)
    candidates = tuple(candidate for index, candidate in enumerate(candidates) if index not in redundant_indexes)

    unmatched_line_indexes = set(range(len(declaration_lines)))
    entries: list[LineSetEntry] = []
    for sequence, candidate in enumerate(candidates, start=1):
        candidate_signature = _candidate_measure_signature(candidate)
        lineage_matches = [
            index for index in sorted(unmatched_line_indexes)
            if _candidate_has_lineage(candidate, declaration_lines[index])
        ]
        matched_index = (
            lineage_matches[0]
            if len(lineage_matches) == 1 and sum(
                _candidate_has_lineage(other, declaration_lines[lineage_matches[0]])
                for other in candidates
            ) == 1 else None
        )
        if matched_index is None:
            # A minified HTML table can put every row on one physical text
            # line. Recover legacy anchors only when commercial facts identify
            # exactly one row in both directions, never by list order.
            measure_matches = [
                index for index in (lineage_matches or sorted(unmatched_line_indexes))
                if _goods_line_measure_signature(declaration_lines[index]) == candidate_signature
            ]
            if len(measure_matches) == 1 and sum(
                _candidate_measure_signature(other) == candidate_signature for other in candidates
            ) == 1:
                matched_index = measure_matches[0]
        if (
            matched_index is None
            and len(candidates) == 1
            and len(declaration_lines) == 1
            and unmatched_line_indexes == {0}
        ):
            matched_index = 0
        if matched_index is not None:
            unmatched_line_indexes.remove(matched_index)
            source_line_id = declaration_lines[matched_index].line_id
        else:
            source_line_id = _extraction_candidate_id(candidate, sequence=sequence)
        currency = normalize_monetary_currency(candidate.currency) or ""
        entries.append(
            LineSetEntry(
                sequence=sequence,
                source_line_id=source_line_id,
                line_id=source_line_id,
                description=candidate.description,
                quantity=_exact_decimal(candidate.exact_quantity)
                or _decimal_value(candidate.quantity),
                quantity_unit=(candidate.unit or ""),
                amount=_exact_decimal(candidate.exact_value) or _decimal_value(candidate.value),
                currency=currency,
            )
        )
    return LineSetSnapshot.build(stage=stage, entries=tuple(entries))


def _candidate_has_lineage(candidate: GoodsLineCandidate, line: DeclarationGoodsLine) -> bool:
    """Match immutable IDs or a precise source location, never edited values."""
    if candidate.candidate_id and candidate.candidate_id in line.source_candidate_ids:
        return True
    if set(candidate.observation_ids) & set(line.observation_ids):
        return True
    for provenance in candidate.provenance:
        source = provenance.source_document_id or provenance.source_segment_id
        if not source:
            continue
        for fact in line.facts():
            for anchor in fact.anchors:
                if source != (anchor.source_document_id or anchor.source_segment_id):
                    continue
                if provenance.page_number != anchor.page_number:
                    continue
                if (
                    provenance.table_id and provenance.table_id == anchor.table_id
                    and provenance.row_number is not None and anchor.row_number is not None
                    and anchor.row_number != anchor.line_number
                ):
                    # Table rows remain distinct even when all HTML shares one
                    # physical line. Legacy anchors copied line_number into row_number.
                    if provenance.row_number == anchor.row_number:
                        return True
                    continue
                if provenance.line_number is not None and anchor.line_number is not None:
                    if provenance.line_number == anchor.line_number:
                        return True
                elif provenance.table_id and provenance.table_id == anchor.table_id:
                    if provenance.row_number is not None and provenance.row_number == anchor.row_number:
                        return True
    return False


def line_set_snapshot_from_reviewed_rows(
    rows: Sequence[ReviewedGoodsRow],
    *,
    stage: LineSetStage = LineSetStage.REVIEW,
) -> LineSetSnapshot:
    """Build a review-stage snapshot from immutable reviewed rows."""

    return LineSetSnapshot.build(
        stage=stage,
        entries=tuple(
            LineSetEntry(
                sequence=index,
                source_line_id=row.line_id,
                line_id=row.line_id,
                description=row.description,
                quantity=_exact_decimal(row.quantity),
                quantity_unit=(row.unit or ""),
                amount=_exact_decimal(row.line_value),
                currency=(row.currency or getattr(row.line_value, "currency", None) or ""),
            )
            for index, row in enumerate(rows, start=1)
        ),
    )


def line_set_snapshot_from_normalized_lines(
    lines: Sequence[NormalizedDeclarationLine],
    *,
    stage: LineSetStage = LineSetStage.NORMALIZATION,
) -> LineSetSnapshot:
    """Build a normalization-stage snapshot from declaration lines."""

    return LineSetSnapshot.build(
        stage=stage,
        entries=tuple(
            LineSetEntry(
                sequence=index,
                source_line_id=line.source_line_id,
                line_id=line.line_id,
                description=line.description,
                quantity=_exact_decimal(line.exact_quantity) or _decimal_value(line.quantity),
                quantity_unit=(line.unit or ""),
                amount=_exact_decimal(line.exact_value)
                or _money_text_decimal(line.value, currency=line.currency),
                currency=(normalize_monetary_currency(line.currency) or ""),
            )
            for index, line in enumerate(lines, start=1)
        ),
    )


def line_set_snapshot_from_processed_items(
    items: Sequence[ProcessedLineItem],
    *,
    stage: LineSetStage = LineSetStage.FINAL_OUTPUT,
) -> LineSetSnapshot:
    """Build a final/UI-output snapshot from processed line items."""

    return LineSetSnapshot.build(
        stage=stage,
        entries=tuple(
            LineSetEntry(
                sequence=index,
                source_line_id=(item.source_line_id or item.line_id or f"unmatched-final-{index}"),
                line_id=(item.line_id or f"final-line-{index}"),
                description=item.description,
                quantity=_decimal_value(item.quantity),
                quantity_unit=(item.unit or ""),
                amount=_decimal_value(item.invoice_value),
                currency=(normalize_monetary_currency(item.currency) or ""),
            )
            for index, item in enumerate(items, start=1)
        ),
    )


def build_line_set_integrity_report(
    snapshots: Sequence[LineSetSnapshot],
    *,
    change_events: Sequence[LineSetChangeEvent] = (),
    invoice_total: Decimal | None = None,
    invoice_currency: str = "",
    tolerance: Decimal = Decimal("0.01"),
) -> LineSetIntegrityReport:
    """Validate identities, transformations, measures, and invoice reconciliation."""

    ordered = tuple(snapshots)
    events = tuple(change_events)
    if not ordered or not ordered[0].entries:
        issue = LineSetIntegrityIssue(
            issue_id="line_set.source_not_checked",
            code="source_line_set_not_available",
            severity="review",
            reason="No authoritative extracted invoice line set was available for comparison.",
            reviewer_action="Review primary invoice extraction before relying on downstream line counts.",
        )
        return LineSetIntegrityReport(
            status=LineSetIntegrityStatus.NOT_CHECKED,
            snapshots=ordered,
            change_events=events,
            issues=(issue,),
            invoice_total=invoice_total,
            invoice_currency=invoice_currency,
        )

    issues: list[LineSetIntegrityIssue] = []
    for event in events:
        if event.change_type is LineSetChangeType.MERGE:
            issues.append(
                _issue(
                    code="declaration_line_merge_not_permitted",
                    from_stage=event.from_stage,
                    to_stage=event.to_stage,
                    affected=event.source_line_ids,
                    reason=(
                        "Commercial invoice rows must remain separate; product grouping may only "
                        "share a classification decision."
                    ),
                    action="Restore every source invoice row and remove the merge event.",
                )
            )
    for snapshot in ordered:
        duplicates = _duplicates(entry.source_line_id for entry in snapshot.entries)
        if duplicates:
            issues.append(
                _issue(
                    code="duplicate_source_line_ids",
                    from_stage=snapshot.stage,
                    to_stage=snapshot.stage,
                    affected=duplicates,
                    reason="A stage contains duplicate source-line identities.",
                    action="Resolve duplicate identities with an attributable duplicate or split event.",
                )
            )

    for before, after in pairwise(ordered):
        before_ids = {entry.source_line_id for entry in before.entries}
        after_ids = {entry.source_line_id for entry in after.entries}
        removed = before_ids - after_ids
        added = after_ids - before_ids
        if not removed and not added:
            continue
        transition_events = [
            event
            for event in events
            if event.from_stage is before.stage and event.to_stage is after.stage
        ]
        covered_removed = {
            line_id
            for event in transition_events
            if event.change_type
            in {LineSetChangeType.SPLIT, LineSetChangeType.MERGE, LineSetChangeType.DROP}
            for line_id in event.source_line_ids
        }
        covered_added = {
            line_id for event in transition_events for line_id in event.result_line_ids
        }
        unexplained_removed = tuple(sorted(removed - covered_removed))
        unexplained_added = tuple(sorted(added - covered_added))
        if unexplained_removed:
            issues.append(
                _issue(
                    code="unmatched_source_rows",
                    from_stage=before.stage,
                    to_stage=after.stage,
                    affected=unexplained_removed,
                    reason="Source invoice rows disappeared between line-bearing stages without an event.",
                    action="Record a split, merge, or duplicate event with actor and reason, or restore the rows.",
                )
            )
        if unexplained_added:
            issues.append(
                _issue(
                    code="unexplained_result_rows",
                    from_stage=before.stage,
                    to_stage=after.stage,
                    affected=unexplained_added,
                    reason="Rows appeared between line-bearing stages without an event.",
                    action="Record a split or recovery event with actor and reason, or remove the rows.",
                )
            )

    normalization = next(
        (snapshot for snapshot in ordered if snapshot.stage is LineSetStage.NORMALIZATION),
        None,
    )
    final = next(
        (snapshot for snapshot in ordered if snapshot.stage is LineSetStage.FINAL_OUTPUT),
        None,
    )
    if normalization is not None and final is not None:
        issues.extend(_measure_drift_issues(normalization, final, tolerance=tolerance))

    if invoice_total is not None and normalization is not None:
        if normalization.total_amount is None:
            issues.append(
                _issue(
                    code="invoice_total_not_reconcilable",
                    from_stage=LineSetStage.NORMALIZATION,
                    to_stage=LineSetStage.NORMALIZATION,
                    affected=tuple(entry.source_line_id for entry in normalization.entries),
                    reason="Not every normalized invoice row has an amount in one currency.",
                    action="Confirm every line amount and currency before classification or duty processing.",
                )
            )
        elif invoice_currency and normalization.currency and invoice_currency != normalization.currency:
            issues.append(
                _issue(
                    code="invoice_total_currency_mismatch",
                    from_stage=LineSetStage.NORMALIZATION,
                    to_stage=LineSetStage.NORMALIZATION,
                    affected=tuple(entry.source_line_id for entry in normalization.entries),
                    reason="Normalized line currency does not match the primary invoice total currency.",
                    action="Correct line or invoice currency evidence before classification.",
                )
            )
        elif abs(normalization.total_amount - invoice_total) > tolerance:
            issues.append(
                _issue(
                    code="invoice_total_mismatch",
                    from_stage=LineSetStage.NORMALIZATION,
                    to_stage=LineSetStage.NORMALIZATION,
                    affected=tuple(entry.source_line_id for entry in normalization.entries),
                    reason="Normalized line amounts do not reconcile to the primary invoice goods total.",
                    action="Recover missing rows or correct line amounts before classification or duty processing.",
                )
            )

    status = LineSetIntegrityStatus.BLOCKED if any(
        issue.severity == "blocking" for issue in issues
    ) else LineSetIntegrityStatus.READY
    return LineSetIntegrityReport(
        status=status,
        snapshots=ordered,
        change_events=events,
        issues=tuple(sorted(issues, key=lambda issue: issue.issue_id)),
        invoice_total=invoice_total,
        invoice_currency=invoice_currency,
    )


def reviewed_rows_for_normalization(
    normalization: DeclarationLineNormalizationResult,
    bundle: DocumentBundle,
    reviewed_rows: Sequence[ReviewedGoodsRow],
) -> tuple[ReviewedGoodsRow, ...]:
    """Keep authoritative invoice rows plus explicit reviewer-created rows."""

    source_ids = tuple(dict.fromkeys(normalization.source_line_ids_in_scope))
    all_extracted_ids = {line.line_id for line in bundle.declaration_facts.goods.lines}
    normalized_by_source = {line.source_line_id: line for line in normalization.lines}
    selected: list[ReviewedGoodsRow] = []
    for source_id in source_ids:
        candidates = [row for row in reviewed_rows if row.line_id == source_id]
        if not candidates:
            continue
        normalized = normalized_by_source.get(source_id)
        selected.append(
            max(
                enumerate(candidates),
                key=lambda pair: (_reviewed_row_score(pair[1], normalized), -pair[0]),
            )[1]
        )
    selected.extend(
        row
        for row in reviewed_rows
        if row.line_id not in all_extracted_ids and row.line_id not in source_ids
    )
    return tuple(selected)


def apply_reviewed_rows_to_normalized_lines(
    lines: Sequence[NormalizedDeclarationLine],
    reviewed_rows: Sequence[ReviewedGoodsRow],
    *,
    change_events: Sequence[LineSetChangeEvent] = (),
) -> list[NormalizedDeclarationLine]:
    """Overlay reviewed rows without silently discarding untouched source rows."""

    dropped_source_ids: set[str] = set()
    for event in change_events:
        if event.change_type is LineSetChangeType.DROP:
            dropped_source_ids.update(event.source_line_ids)
        elif event.change_type is LineSetChangeType.RECOVERY:
            dropped_source_ids.difference_update(event.result_line_ids)
    if not reviewed_rows and not dropped_source_ids:
        return list(lines)
    rows_by_source_id = {row.line_id: row for row in reviewed_rows}
    reviewed: list[NormalizedDeclarationLine] = []
    applied_row_ids: set[str] = set()
    ordered_rows: list[tuple[ReviewedGoodsRow | None, NormalizedDeclarationLine | None]] = []
    for existing in lines:
        if existing.source_line_id in dropped_source_ids:
            continue
        row = rows_by_source_id.get(existing.source_line_id)
        if row is None:
            ordered_rows.append((None, existing))
            continue
        ordered_rows.append((row, existing))
        applied_row_ids.add(row.line_id)
    ordered_rows.extend(
        (row, None)
        for row in reviewed_rows
        if row.line_id not in applied_row_ids and row.line_id not in dropped_source_ids
    )
    for row, existing in ordered_rows:
        if row is None:
            if existing is not None:
                reviewed.append(existing)
            continue
        updates: dict[str, object] = {}
        if existing is None or row.description != existing.description:
            updates["description"] = row.description
        if row.quantity and row.quantity.value is not None:
            updates["exact_quantity"] = row.quantity
            if existing is None or _decimal_value(existing.quantity) != row.quantity.value:
                updates["quantity"] = float(row.quantity.value)
        if row.unit_price is not None:
            updates["exact_unit_price"] = row.unit_price
        if row.unit_price_unit is not None:
            updates["unit_price_unit"] = row.unit_price_unit
        if row.unit is not None and (existing is None or row.unit != existing.unit):
            updates["unit"] = row.unit
        reviewed_currency = row.currency or getattr(row.line_value, "currency", None)
        if row.line_value and row.line_value.value is not None:
            canonical_line_value = row.line_value.model_copy(
                update={"currency": reviewed_currency or row.line_value.currency},
                deep=True,
            )
            updates["exact_value"] = canonical_line_value
            existing_amount = (
                None
                if existing is None
                else _money_text_decimal(existing.value, currency=existing.currency)
            )
            existing_currency = (
                normalize_monetary_currency(existing.currency)
                if existing is not None
                else None
            )
            if existing_amount != row.line_value.value or existing_currency != reviewed_currency:
                amount_text = row.line_value.canonical or _decimal_text(row.line_value.value) or ""
                amount_currency = reviewed_currency or ""
                updates["value"] = f"{amount_text} {amount_currency}".strip()
        if reviewed_currency and (
            existing is None
            or normalize_monetary_currency(existing.currency) != reviewed_currency
        ):
            updates["currency"] = reviewed_currency
        if row.origin_country is not None and (
            existing is None or row.origin_country != existing.origin_country
        ):
            updates["origin_country"] = row.origin_country
        for field_name in ("package_count", "net_mass", "gross_mass"):
            row_value = getattr(row, field_name)
            if field_name in row.cleared_fields:
                if existing is not None and getattr(existing, field_name) is not None:
                    updates[field_name] = None
            elif row_value is not None and (
                existing is None or row_value != getattr(existing, field_name)
            ):
                updates[field_name] = row_value
        if existing is not None:
            reviewed.append(existing.model_copy(update=updates, deep=True))
            continue
        updates.setdefault("description", row.description)
        updates.setdefault("currency", reviewed_currency or "")
        stable_id = hashlib.sha256(row.line_id.encode("utf-8")).hexdigest()[:12]
        from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine

        reviewed.append(
            NormalizedDeclarationLine(
                line_id=f"decl-line-recovered-{stable_id}",
                source_line_id=row.line_id,
                confidence=1.0,
                **updates,
            )
        )
    return reviewed


def pipeline_line_set_integrity_report(
    *,
    bundle: DocumentBundle,
    normalization: DeclarationLineNormalizationResult,
    reviewed_rows: Sequence[ReviewedGoodsRow] = (),
    change_events: Sequence[LineSetChangeEvent] = (),
    processed_items: Sequence[ProcessedLineItem] | None = None,
) -> LineSetIntegrityReport:
    """Build the canonical extraction/review/normalization/final pipeline audit."""

    extraction_candidates = _authoritative_extraction_candidates(bundle)
    extraction_lines = _authoritative_extraction_lines(bundle, normalization)
    extraction = (
        line_set_snapshot_from_goods_candidates(
            extraction_candidates,
            declaration_lines=extraction_lines,
        )
        if extraction_candidates
        else line_set_snapshot_from_goods_lines(extraction_lines)
    )
    if reviewed_rows:
        review = line_set_snapshot_from_reviewed_rows(reviewed_rows)
    else:
        review = LineSetSnapshot.build(
            stage=LineSetStage.REVIEW,
            entries=extraction.entries,
        )
    snapshots = [
        extraction,
        review,
        line_set_snapshot_from_normalized_lines(normalization.lines),
    ]
    if processed_items is not None:
        snapshots.append(line_set_snapshot_from_processed_items(processed_items))
    invoice_total, invoice_currency = _invoice_total(bundle)
    report = build_line_set_integrity_report(
        snapshots,
        change_events=change_events,
        invoice_total=invoice_total,
        invoice_currency=invoice_currency,
    )
    return _apply_extraction_state_gate(
        report,
        bundle,
        reviewed_rows=reviewed_rows,
    )


def _invoice_total(bundle: DocumentBundle) -> tuple[Decimal | None, str]:
    """Return the primary invoice goods total and explicit transaction currency."""

    fact = bundle.declaration_facts.invoice.goods_value or bundle.declaration_facts.invoice.total_amount
    currency_fact = bundle.declaration_facts.currencies.transaction_currency
    fallback_currency = _fact_text(currency_fact)
    parsed = parse_money_amount(
        _fact_text(fact),
        default_currency=normalize_monetary_currency(fallback_currency),
    )
    if parsed is None:
        return None, ""
    return parsed.amount, parsed.currency or ""


def _authoritative_extraction_lines(
    bundle: DocumentBundle,
    normalization: DeclarationLineNormalizationResult,
) -> tuple[DeclarationGoodsLine, ...]:
    """Select one source fact row for each normalized authoritative identity."""

    normalized_by_source = {line.source_line_id: line for line in normalization.lines}
    selected: list[DeclarationGoodsLine] = []
    for source_id in dict.fromkeys(normalization.source_line_ids_in_scope):
        candidates = [
            line for line in bundle.declaration_facts.goods.lines if line.line_id == source_id
        ]
        if not candidates:
            continue
        normalized = normalized_by_source.get(source_id)
        selected.append(
            max(
                enumerate(candidates),
                key=lambda pair: (_goods_line_score(pair[1], normalized), -pair[0]),
            )[1]
        )
    return tuple(selected)


def _authoritative_extraction_candidates(
    bundle: DocumentBundle,
) -> tuple[GoodsLineCandidate, ...]:
    """Return primary-invoice candidates before downstream fact filtering."""

    promoted_ids = {candidate_id for line in bundle.declaration_facts.goods.lines
                    for candidate_id in line.source_candidate_ids}
    # Coverage acceptance inventories a proposal; it does not promote it into
    # the commercial ledger. Keep proposals in the extraction artifact and
    # let the extraction-state gate request review, rather than alleging that
    # an unpromoted row disappeared during normalization.
    candidates = tuple(candidate for candidate in bundle.invoice_line_extraction.candidates
                       if candidate.strategy_name != "schema_agent_candidate_r4"
                       or candidate.candidate_id in promoted_ids)
    if not candidates:
        return ()
    coverage = bundle.invoice_line_extraction.coverage
    by_candidate_id = {
        candidate.candidate_id: candidate
        for candidate in candidates
        if candidate.candidate_id
    }
    duplicate_ids = set(coverage.duplicate_candidate_ids)
    accepted_ids = [
        candidate_id
        for candidate_id in coverage.accepted_candidate_ids
        if candidate_id not in duplicate_ids
    ]
    if accepted_ids:
        accepted = tuple(
            by_candidate_id[candidate_id]
            for candidate_id in accepted_ids
            if candidate_id in by_candidate_id
        )
        if accepted:
            return accepted
    if duplicate_ids:
        deduped = tuple(
            candidate
            for candidate in candidates
            if candidate.candidate_id not in duplicate_ids
        )
        if deduped:
            candidates = deduped
    scope_documents = set(bundle.primary_invoice_scope_documents(include_adjustments=False))
    if not scope_documents:
        return candidates
    scoped = tuple(
        candidate
        for candidate in candidates
        if any(
            provenance.source_document in scope_documents
            for provenance in candidate.provenance
        )
    )
    if scoped:
        return scoped
    if not any(candidate.provenance for candidate in candidates):
        return candidates
    return ()


def _apply_extraction_state_gate(
    report: LineSetIntegrityReport,
    bundle: DocumentBundle,
    *,
    reviewed_rows: Sequence[ReviewedGoodsRow] = (),
) -> LineSetIntegrityReport:
    """Block incomplete or unscoped invoice extraction before decisions."""

    extraction = bundle.invoice_line_extraction
    has_invoice_signals = bool(
        extraction.coverage.invoice_signal_count
        or extraction.coverage.source_table_count
        or extraction.coverage.source_row_signal_count
    )
    claimed_checked = bool(
        extraction.status.value != "not_checked"
        or extraction.coverage.status.value != "not_checked"
        or extraction.state.value != "blocked"
        or extraction.coverage_invariants_passed
        or extraction.coverage.evaluator_version
    )
    if (
        not extraction.candidates
        and not has_invoice_signals
        and not claimed_checked
    ):
        return report
    if _reviewed_rows_supersede_incomplete_extraction(report, reviewed_rows):
        return report
    problems: list[str] = []
    if (
        not extraction.coverage.accepted_candidate_ids
        and (has_invoice_signals or claimed_checked)
    ):
        problems.append("no accepted primary-invoice rows")
    if extraction.state.value != "complete":
        problems.append(f"state={extraction.state.value}")
    if not extraction.coverage_invariants_passed:
        problems.append("coverage invariants did not pass")
    if extraction.candidates and not _authoritative_extraction_candidates(bundle):
        problems.append("no extracted row belongs to the reviewed primary-invoice scope")
    if not problems:
        return report
    coverage_failures = tuple(
        issue
        for issue in extraction.coverage.issues
        if issue.severity in {"review_required", "blocked"}
    )
    affected_ids = tuple(
        dict.fromkeys(
            identifier
            for coverage_issue in coverage_failures
            for identifier in (
                *coverage_issue.source_row_ids,
                *coverage_issue.affected_candidate_ids,
            )
        )
    )
    failure_codes = tuple(
        dict.fromkeys(issue.code for issue in coverage_failures)
    )
    reviewer_actions = tuple(
        dict.fromkeys(issue.suggested_action for issue in coverage_failures)
    )
    issue = LineSetIntegrityIssue(
        issue_id="line_set.extraction.extraction.invoice_line_extraction_incomplete",
        code="invoice_line_extraction_incomplete",
        severity="blocking",
        from_stage=LineSetStage.EXTRACTION,
        to_stage=LineSetStage.EXTRACTION,
        affected_source_line_ids=affected_ids,
        reason=(
            "Primary-invoice extraction is incomplete: "
            + "; ".join(
                [
                    *problems,
                    *(
                        ["coverage failures=" + ",".join(failure_codes)]
                        if failure_codes
                        else []
                    ),
                ]
            )
            + "."
        ),
        reviewer_action=(
            " ".join(reviewer_actions)
            if reviewer_actions
            else "Recover and review every primary-invoice row before classification, TARIC, or valuation."
        ),
    )
    return report.model_copy(
        update={
            "status": LineSetIntegrityStatus.BLOCKED,
            "issues": tuple(sorted((*report.issues, issue), key=lambda item: item.issue_id)),
        },
        deep=True,
    )


def _reviewed_rows_supersede_incomplete_extraction(
    report: LineSetIntegrityReport,
    reviewed_rows: Sequence[ReviewedGoodsRow],
) -> bool:
    """Return whether source-bound review fully replaces incomplete extraction."""

    if not reviewed_rows or any(
        not row.description.strip()
        or not row.observation_ids
        or (row.quantity is None and row.line_value is None)
        for row in reviewed_rows
    ):
        return False
    snapshots = {snapshot.stage: snapshot for snapshot in report.snapshots}
    review = snapshots.get(LineSetStage.REVIEW)
    normalization = snapshots.get(LineSetStage.NORMALIZATION)
    if review is None or normalization is None or not review.entries:
        return False
    if review.line_set_sha256 != normalization.line_set_sha256:
        return False
    if report.invoice_total is not None and review.total_amount != report.invoice_total:
        return False
    expected_currency = normalize_monetary_currency(report.invoice_currency) or ""
    if expected_currency and review.currency != expected_currency:
        return False
    return True


def _reviewed_row_score(
    row: ReviewedGoodsRow,
    normalized: NormalizedDeclarationLine | None,
) -> int:
    score = sum(
        value is not None and value != ""
        for value in (row.description, row.quantity, row.unit, row.line_value, row.currency)
    )
    if normalized is None:
        return score
    if _normalized_text(row.description) == _normalized_text(normalized.description):
        score += 8
    if _exact_decimal(row.quantity) == _decimal_value(normalized.quantity):
        score += 4
    if _exact_decimal(row.line_value) == _money_text_decimal(
        normalized.value,
        currency=normalized.currency,
    ):
        score += 4
    return score


def _goods_line_score(
    line: DeclarationGoodsLine,
    normalized: NormalizedDeclarationLine | None,
) -> int:
    score = sum(
        bool(_fact_text(value))
        for value in (line.description, line.quantity, line.unit, line.value, line.currency)
    )
    if normalized is None:
        return score
    if _normalized_text(_fact_text(line.description)) == _normalized_text(normalized.description):
        score += 8
    if _fact_decimal(line.quantity) == _decimal_value(normalized.quantity):
        score += 4
    if _fact_money(line.value, currency=_fact_text(line.currency)) == _money_text_decimal(
        normalized.value,
        currency=normalized.currency,
    ):
        score += 4
    return score


def _normalized_text(value: object | None) -> str:
    return " ".join(str(value or "").casefold().split())


def _candidate_measure_signature(candidate: GoodsLineCandidate) -> tuple[object, ...]:
    """Return the exact commercial-row fields used to match generated facts."""

    return (
        _normalized_text(candidate.description),
        _exact_decimal(candidate.exact_quantity) or _decimal_value(candidate.quantity),
        (candidate.unit or "").strip().upper(),
        _exact_decimal(candidate.exact_value) or _decimal_value(candidate.value),
        normalize_monetary_currency(candidate.currency) or "",
    )


def _goods_line_measure_signature(line: DeclarationGoodsLine) -> tuple[object, ...]:
    """Return the generated fact-row fields corresponding to a candidate row."""

    return (
        _normalized_text(_fact_text(line.description)),
        _fact_decimal(line.quantity),
        _fact_text(line.unit).upper(),
        _fact_money(line.value, currency=_fact_text(line.currency)),
        _fact_currency(line.currency, line.value),
    )


def _extraction_candidate_id(candidate: GoodsLineCandidate, *, sequence: int) -> str:
    """Return a stable row/representation-aware identity for an unmatched row."""

    if candidate.candidate_id:
        return candidate.candidate_id
    provenance_payload = [
        {
            "document": provenance.source_document,
            "segment": provenance.source_segment_id,
            "table": provenance.table_id,
            "row": provenance.row_number,
            "line": provenance.line_number,
            "field": provenance.field_path,
            "observations": sorted(provenance.observation_ids),
        }
        for provenance in candidate.provenance
    ]
    payload = {
        "sequence": sequence,
        "signature": [str(value) for value in _candidate_measure_signature(candidate)],
        "strategy": candidate.strategy_name,
        "observations": sorted(candidate.observation_ids),
        "provenance": provenance_payload,
    }
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:12]
    return f"extracted-invoice-row-{digest}"


def _measure_drift_issues(
    normalization: LineSetSnapshot,
    final: LineSetSnapshot,
    *,
    tolerance: Decimal,
) -> list[LineSetIntegrityIssue]:
    """Return blockers for silent quantity/value changes after normalization."""

    issues: list[LineSetIntegrityIssue] = []
    normalized = {entry.source_line_id: entry for entry in normalization.entries}
    final_by_id = {entry.source_line_id: entry for entry in final.entries}
    for line_id in sorted(set(normalized) & set(final_by_id)):
        before = normalized[line_id]
        after = final_by_id[line_id]
        if before.quantity != after.quantity or before.quantity_unit.upper() != after.quantity_unit.upper():
            issues.append(
                _issue(
                    code="final_quantity_drift",
                    from_stage=LineSetStage.NORMALIZATION,
                    to_stage=LineSetStage.FINAL_OUTPUT,
                    affected=(line_id,),
                    reason="Final output quantity differs from the reviewed normalized line.",
                    action="Restore the normalized quantity or record and review the correction.",
                )
            )
        if (
            before.amount is None
            or after.amount is None
            or abs(before.amount - after.amount) > tolerance
            or before.currency.upper() != after.currency.upper()
        ):
            issues.append(
                _issue(
                    code="final_amount_drift",
                    from_stage=LineSetStage.NORMALIZATION,
                    to_stage=LineSetStage.FINAL_OUTPUT,
                    affected=(line_id,),
                    reason="Final output amount/currency differs from the reviewed normalized line.",
                    action="Restore the normalized value or record and review the correction.",
                )
            )
    return issues


def _issue(
    *,
    code: str,
    from_stage: LineSetStage,
    to_stage: LineSetStage,
    affected: Sequence[str],
    reason: str,
    action: str,
) -> LineSetIntegrityIssue:
    suffix = hashlib.sha256("|".join(sorted(affected)).encode("utf-8")).hexdigest()[:12]
    return LineSetIntegrityIssue(
        issue_id=f"line_set.{from_stage.value}.{to_stage.value}.{code}.{suffix}",
        code=code,
        severity="blocking",
        from_stage=from_stage,
        to_stage=to_stage,
        affected_source_line_ids=tuple(sorted(affected)),
        reason=reason,
        reviewer_action=action,
    )


def _common_total(
    entries: Sequence[LineSetEntry],
    *,
    value_name: Literal["quantity", "amount"],
    unit_name: Literal["quantity_unit", "currency"],
) -> tuple[str, Decimal | None]:
    if not entries:
        return "", Decimal("0")
    values = [getattr(entry, value_name) for entry in entries]
    units = {str(getattr(entry, unit_name) or "").strip().upper() for entry in entries}
    if any(value is None for value in values) or len(units) != 1 or "" in units:
        return "", None
    return next(iter(units)), sum((value for value in values if value is not None), Decimal("0"))


def _line_set_sha256(entries: Sequence[LineSetEntry]) -> str:
    payload = [entry.canonical_payload() for entry in entries]
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _fact_text(fact: object | None) -> str:
    value = getattr(fact, "value", None)
    return "" if value is None else str(value).strip()


def _fact_decimal(fact: object | None) -> Decimal | None:
    return _decimal_value(getattr(fact, "value", None))


def _fact_money(fact: object | None, *, currency: str) -> Decimal | None:
    return _money_text_decimal(_fact_text(fact), currency=currency)


def _fact_currency(currency_fact: object | None, amount_fact: object | None) -> str:
    direct = normalize_monetary_currency(_fact_text(currency_fact))
    if direct:
        return direct
    parsed = parse_money_amount(_fact_text(amount_fact))
    return parsed.currency if parsed and parsed.currency else ""


def _money_text_decimal(value: object | None, *, currency: str) -> Decimal | None:
    parsed = parse_money_amount(
        None if value is None else str(value),
        default_currency=normalize_monetary_currency(currency),
    )
    return parsed.amount if parsed is not None else None


def _exact_decimal(value: object | None) -> Decimal | None:
    exact = getattr(value, "value", None)
    return exact if isinstance(exact, Decimal) else None


def _decimal_value(value: object | None) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int | float):
        return Decimal(str(value))
    token = str(value).strip()
    match = re.search(r"[-+]?\d[\d\s,.]*", token)
    if match is None:
        return None
    compact = re.sub(r"\s+", "", match.group(0))
    if "," in compact and "." in compact:
        decimal_separator = "," if compact.rfind(",") > compact.rfind(".") else "."
        thousands_separator = "." if decimal_separator == "," else ","
        compact = compact.replace(thousands_separator, "").replace(decimal_separator, ".")
    elif "," in compact or "." in compact:
        separator = "," if "," in compact else "."
        parts = compact.split(separator)
        compact = (
            f"{parts[0]}.{parts[1]}"
            if separator == "." or (len(parts) == 2 and len(parts[1]) in {1, 2})
            else "".join(parts)
        )
    try:
        return Decimal(compact)
    except InvalidOperation:
        return None


def _decimal_text(value: Decimal | None) -> str | None:
    if value is None:
        return None
    normalized = value.normalize()
    if normalized == 0:
        return "0"
    return format(normalized, "f")


def _duplicates(values: Iterable[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    duplicates: set[str] = set()
    for value in values:
        if value in seen:
            duplicates.add(value)
        seen.add(value)
    return tuple(sorted(duplicates))


__all__ = [
    "LineSetChangeEvent",
    "LineSetChangeType",
    "LineSetEntry",
    "LineSetIntegrityBlockedError",
    "LineSetIntegrityIssue",
    "LineSetIntegrityReport",
    "LineSetIntegrityStatus",
    "LineSetSnapshot",
    "LineSetStage",
    "apply_reviewed_rows_to_normalized_lines",
    "build_line_set_integrity_report",
    "line_set_snapshot_from_goods_lines",
    "line_set_snapshot_from_normalized_lines",
    "line_set_snapshot_from_processed_items",
    "line_set_snapshot_from_reviewed_rows",
    "pipeline_line_set_integrity_report",
    "reviewed_rows_for_normalization",
]
