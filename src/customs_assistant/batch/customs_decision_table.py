"""Read-only, snapshot-bound Customs Decisions table projection."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationDecisionStatus,
)
from customs_assistant.batch.document_intelligence.snapshots import DerivedArtifactKind
from customs_assistant.batch.domain_failures import DecisionDomain, DomainFailureOutcome
from customs_assistant.batch.line_set_integrity import LineSetIntegrityStatus
from customs_assistant.batch.models import (  # noqa: TC001 - Pydantic resolves public contract annotations.
    BatchJob,
    ProcessedLineItem,
)
from customs_assistant.core.countries import resolve_country_reference
from customs_assistant.core.models import (  # noqa: TC001 - Pydantic resolves public contract annotations.
    ConfidenceLevel,
    DecisionFinality,
)


class CustomsDecisionCellState(StrEnum):
    """Explicit display state for one independently reviewable decision cell."""

    PROPOSED = "proposed"
    CONFIRMED = "confirmed"
    NEEDS_REVIEW = "needs_review"
    REQUIRES_INPUT = "requires_input"
    NOT_CHECKED = "not_checked"
    FAILED = "failed"
    BLOCKED = "blocked"
    STALE = "stale"


class _DecisionTableModel(BaseModel):
    """Strict base model for stable Customs Decisions projection contracts."""

    model_config = ConfigDict(extra="forbid")


class TaricDecisionCell(_DecisionTableModel):
    """Classification/TARIC output for one declaration line."""

    code: str | None = None
    cn_code: str | None = None
    state: CustomsDecisionCellState
    finality: DecisionFinality | None = None
    confidence: ConfidenceLevel | None = None
    reason_codes: list[str] = Field(default_factory=list)
    warning_codes: list[str] = Field(default_factory=list)
    decision_id: str | None = None


class OriginDecisionCell(_DecisionTableModel):
    """Non-preferential product-origin output for one declaration line."""

    country_code: str | None = None
    country_label: str | None = None
    state: CustomsDecisionCellState
    preference_status: str | None = None
    movement_evidence_status: str | None = None
    reason_codes: list[str] = Field(default_factory=list)
    decision_id: str | None = None


class DutyDecisionCell(_DecisionTableModel):
    """Duty rate and amount output kept separate from valuation."""

    rate_percent: Decimal | None = None
    amount: Decimal | None = None
    currency: str | None = None
    state: CustomsDecisionCellState
    treatment_basis: str | None = None
    reason_codes: list[str] = Field(default_factory=list)
    decision_id: str | None = None


class CustomsValueDecisionCell(_DecisionTableModel):
    """Line-level customs-value output without shipment-total duplication."""

    amount: Decimal | None = None
    currency: str | None = None
    state: CustomsDecisionCellState
    method: str | None = None
    provisional: bool = False
    reason_codes: list[str] = Field(default_factory=list)
    decision_id: str | None = None


class CustomsDecisionTableRow(_DecisionTableModel):
    """One stable Customs Decisions row for a safe declaration line."""

    line_id: str
    group_id: str | None = None
    description: str
    quantity: Decimal | None = None
    unit: str | None = None
    source_document_refs: list[str] = Field(default_factory=list)
    taric: TaricDecisionCell
    origin: OriginDecisionCell
    duty: DutyDecisionCell
    customs_value: CustomsValueDecisionCell
    declaration_status: str
    blocker_reason_codes: list[str] = Field(default_factory=list)
    warning_reason_codes: list[str] = Field(default_factory=list)
    source_snapshot_id: str
    source_snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class CustomsDecisionTableSummary(_DecisionTableModel):
    """Shipment-level value summary used when line allocations are incomplete."""

    shipment_customs_value: Decimal | None = None
    currency: str | None = None
    allocated_customs_value: Decimal | None = None
    line_allocations_reconciled: bool | None = None
    provisional: bool = False
    reason_codes: list[str] = Field(default_factory=list)


class CustomsDecisionTableProjection(_DecisionTableModel):
    """Deterministic Customs Decisions table and its safe display gate."""

    schema_version: Literal["customs_decision_table.v1"] = "customs_decision_table.v1"
    status: Literal["ready", "blocked", "not_checked"]
    rows: list[CustomsDecisionTableRow] = Field(default_factory=list)
    source_snapshot_id: str | None = None
    source_snapshot_sha256: str | None = Field(
        default=None,
        pattern=r"^[0-9a-f]{64}$",
    )
    blocker_reason_codes: list[str] = Field(default_factory=list)
    summary: CustomsDecisionTableSummary = Field(default_factory=CustomsDecisionTableSummary)

    def canonical_json(self) -> str:
        """Return stable JSON suitable for snapshot and regression comparisons."""

        return json.dumps(
            self.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
        )


def build_customs_decision_table(job: BatchJob) -> CustomsDecisionTableProjection:
    """Project current snapshot-bound batch outputs into Customs Decisions rows.

    The builder is deterministic and side-effect free. It intentionally consumes
    only persisted workflow contracts; it does not call providers, calculate
    legal outcomes, or alter the job.
    """

    lineage = _current_lineage(job)
    if lineage is None:
        return _lineage_unavailable_projection(job)
    snapshot_id, snapshot_sha256 = lineage
    gate_code = _projection_gate_code(job, snapshot_id, snapshot_sha256)
    if gate_code is not None:
        return CustomsDecisionTableProjection(
            status="blocked",
            source_snapshot_id=snapshot_id,
            source_snapshot_sha256=snapshot_sha256,
            blocker_reason_codes=[gate_code],
        )

    lines = _current_lines(job, snapshot_id, snapshot_sha256)
    if lines is None:
        return CustomsDecisionTableProjection(
            status="blocked",
            source_snapshot_id=snapshot_id,
            source_snapshot_sha256=snapshot_sha256,
            blocker_reason_codes=["customs_decisions.line_snapshot_stale"],
        )
    if not lines:
        return CustomsDecisionTableProjection(
            status="not_checked",
            source_snapshot_id=snapshot_id,
            source_snapshot_sha256=snapshot_sha256,
            blocker_reason_codes=["customs_decisions.no_safe_normalized_lines"],
        )

    current_artifacts, stale_artifacts = _artifact_lineage(
        job,
        snapshot_id=snapshot_id,
        snapshot_sha256=snapshot_sha256,
    )

    workbenches = {
        item.line_id: item
        for item in job.declaration_classification_workbenches or job.classification_workbenches
    }
    origin_results = {item.line_id: item for item in job.declaration_origin_preferences}
    taric_results = {item.line_id: item for item in job.declaration_taric_enrichments}
    valuation_lines = {
        item.line_id: item
        for item in (job.declaration_valuation_worksheet.lines if job.declaration_valuation_worksheet else [])
    }
    items_by_line = _items_by_line(job.items, lines)
    groups_by_line = {
        line_id: group.group_id
        for group in job.declaration_line_groups
        for line_id in group.line_ids
    }

    rows: list[CustomsDecisionTableRow] = []
    for line in lines:
        item = items_by_line.get(line.line_id)
        workbench = workbenches.get(line.line_id)
        origin = origin_results.get(line.line_id)
        taric_enrichment = taric_results.get(line.line_id)
        valuation_line = valuation_lines.get(line.line_id)
        failures = _line_failures(
            job.domain_failures,
            line_id=line.line_id,
            group_id=groups_by_line.get(line.line_id),
            snapshot_id=snapshot_id,
            snapshot_sha256=snapshot_sha256,
        )
        value = _build_value_cell(
            item=item,
            valuation_line=valuation_line,
            failures=failures,
            valuation_current=DerivedArtifactKind.VALUATION in current_artifacts,
            valuation_stale=DerivedArtifactKind.VALUATION in stale_artifacts,
        )
        duty = _build_duty_cell(
            item=item,
            origin=origin,
            taric_enrichment=taric_enrichment,
            valuation_line=valuation_line,
            value=value,
            failures=failures,
            duty_current=DerivedArtifactKind.DUTY in current_artifacts,
            duty_stale=DerivedArtifactKind.DUTY in stale_artifacts,
            origin_current=DerivedArtifactKind.ORIGIN in current_artifacts,
            taric_current=DerivedArtifactKind.TARIC_NTM in current_artifacts,
        )
        taric = _build_taric_cell(
            line=line,
            item=item,
            workbench=workbench,
            failures=failures,
            snapshot_id=snapshot_id,
            snapshot_sha256=snapshot_sha256,
            classification_current=DerivedArtifactKind.CLASSIFICATION in current_artifacts,
            classification_stale=DerivedArtifactKind.CLASSIFICATION in stale_artifacts,
        )
        origin_cell = _build_origin_cell(
            item=item,
            origin=origin,
            failures=failures,
            origin_current=DerivedArtifactKind.ORIGIN in current_artifacts,
            origin_stale=DerivedArtifactKind.ORIGIN in stale_artifacts,
        )
        blocker_codes, warning_codes = _row_reason_codes(
            item=item,
            taric=taric,
            origin=origin_cell,
            duty=duty,
            value=value,
        )
        rows.append(
            CustomsDecisionTableRow(
                line_id=line.line_id,
                group_id=groups_by_line.get(line.line_id),
                description=line.description,
                quantity=_decimal_or_none(line.quantity),
                unit=line.unit,
                source_document_refs=_source_document_refs(line),
                taric=taric,
                origin=origin_cell,
                duty=duty,
                customs_value=value,
                declaration_status=_declaration_status(
                    item,
                    readiness_current=DerivedArtifactKind.READINESS in current_artifacts,
                ),
                blocker_reason_codes=blocker_codes,
                warning_reason_codes=warning_codes,
                source_snapshot_id=snapshot_id,
                source_snapshot_sha256=snapshot_sha256,
            )
        )

    return CustomsDecisionTableProjection(
        status="ready",
        rows=rows,
        source_snapshot_id=snapshot_id,
        source_snapshot_sha256=snapshot_sha256,
        summary=_build_summary(
            job,
            rows,
            valuation_current=DerivedArtifactKind.VALUATION in current_artifacts,
        ),
    )


def _current_lineage(job: BatchJob) -> tuple[str, str] | None:
    ledger = job.packet_snapshot_ledger
    handoff = job.approved_extraction_handoff
    if ledger is None or not ledger.snapshots or handoff is None:
        return None
    snapshot = ledger.current_snapshot
    if (
        handoff.status != "ready"
        or handoff.snapshot_id != snapshot.snapshot_id
        or handoff.snapshot_sha256 != snapshot.content_sha256
    ):
        return None
    return snapshot.snapshot_id, snapshot.content_sha256


def _projection_gate_code(job: BatchJob, snapshot_id: str, snapshot_sha256: str) -> str | None:
    handoff = job.approved_extraction_handoff
    if handoff is None:
        return "customs_decisions.approved_handoff_missing"
    if handoff.status != "ready":
        return "customs_decisions.approved_handoff_not_ready"
    if handoff.snapshot_id != snapshot_id or handoff.snapshot_sha256 != snapshot_sha256:
        return "customs_decisions.snapshot_handoff_stale"
    integrity = job.line_set_integrity
    if integrity is None:
        return "customs_decisions.line_set_integrity_not_checked"
    if integrity.status is not LineSetIntegrityStatus.READY:
        return "customs_decisions.line_set_integrity_blocked"
    return None


def _current_lines(
    job: BatchJob,
    snapshot_id: str,
    snapshot_sha256: str,
) -> list[object] | None:
    handoff = job.approved_extraction_handoff
    if handoff is None:
        return None
    current_by_id = {line.line_id: line for line in job.normalized_declaration_lines}
    handoff_line_ids = {line.line_id for line in handoff.normalized_lines}
    source_lines = (
        [current_by_id.get(line.line_id, line) for line in handoff.normalized_lines]
        if handoff.normalized_lines
        else list(job.normalized_declaration_lines)
    )
    if job.normalized_declaration_lines and set(current_by_id) != handoff_line_ids:
        return None
    if len({line.line_id for line in source_lines}) != len(source_lines):
        return None
    for line in source_lines:
        if (
            line.approved_snapshot_id != snapshot_id
            or line.approved_snapshot_sha256 != snapshot_sha256
        ):
            return None
    return source_lines


def _artifact_lineage(
    job: BatchJob,
    *,
    snapshot_id: str,
    snapshot_sha256: str,
) -> tuple[set[DerivedArtifactKind], set[DerivedArtifactKind]]:
    """Partition persisted domain artifacts into current and stale sets."""

    handoff = job.approved_extraction_handoff
    dependency_sha256 = handoff.line_set_sha256 if handoff is not None else None
    current: set[DerivedArtifactKind] = set()
    stale: set[DerivedArtifactKind] = set()
    for artifact in job.derived_snapshot_artifacts:
        if artifact.is_current(
            snapshot_id=snapshot_id,
            snapshot_sha256=snapshot_sha256,
            dependency_sha256=dependency_sha256,
        ):
            current.add(artifact.kind)
        else:
            stale.add(artifact.kind)
    return current, stale


def _items_by_line(
    items: list[ProcessedLineItem],
    lines: list[object],
) -> dict[str, ProcessedLineItem]:
    by_line: dict[str, ProcessedLineItem] = {}
    fallback_by_number = {item.line_number: item for item in items}
    for index, line in enumerate(lines, start=1):
        line_id = str(getattr(line, "line_id", ""))
        item = next((candidate for candidate in items if candidate.line_id == line_id), None)
        if item is None:
            item = fallback_by_number.get(index)
        if item is not None:
            by_line[line_id] = item
    return by_line


def _line_failures(
    failures: list[DomainFailureOutcome],
    *,
    line_id: str,
    group_id: str | None,
    snapshot_id: str,
    snapshot_sha256: str,
) -> dict[DecisionDomain, list[DomainFailureOutcome]]:
    matched: dict[DecisionDomain, list[DomainFailureOutcome]] = {}
    for failure in failures:
        if (
            failure.source_snapshot_id != snapshot_id
            or failure.source_snapshot_sha256 != snapshot_sha256
        ):
            continue
        is_global = not failure.affected_line_ids and failure.group_id is None
        applies = (
            is_global
            or line_id in failure.affected_line_ids
            or (group_id is not None and failure.group_id == group_id)
        )
        if applies:
            matched.setdefault(failure.domain, []).append(failure)
    return matched


def _build_taric_cell(
    *,
    line: object,
    item: ProcessedLineItem | None,
    workbench: object | None,
    failures: dict[DecisionDomain, list[DomainFailureOutcome]],
    snapshot_id: str,
    snapshot_sha256: str,
    classification_current: bool,
    classification_stale: bool,
) -> TaricDecisionCell:
    failure_codes = _failure_codes(failures, DecisionDomain.CLASSIFICATION)
    if failure_codes:
        return TaricDecisionCell(state=CustomsDecisionCellState.FAILED, reason_codes=failure_codes)
    if workbench is not None and (
        getattr(workbench, "source_snapshot_id", None) != snapshot_id
        or getattr(workbench, "source_snapshot_sha256", None) != snapshot_sha256
    ):
        return TaricDecisionCell(
            state=CustomsDecisionCellState.STALE,
            reason_codes=["classification.snapshot_stale"],
        )
    failure_code = getattr(workbench, "classification_failure_code", None)
    if failure_code:
        return TaricDecisionCell(
            state=CustomsDecisionCellState.FAILED,
            reason_codes=[str(failure_code)],
            confidence=getattr(workbench, "confidence", None),
        )
    item_code = getattr(item, "taric_code", None) if classification_current else None
    if workbench is None and item is not None and item.taric_code and not classification_current:
        return TaricDecisionCell(
            state=CustomsDecisionCellState.STALE,
            reason_codes=[
                "classification.snapshot_stale"
                if classification_stale
                else "classification.snapshot_unverified"
            ],
        )
    code = _digits(
        getattr(getattr(workbench, "decision", None), "selected_taric_code", None)
        or _workbench_selected_candidate_code(workbench)
        or item_code
        or getattr(line, "hs_code", None)
    )
    decision = getattr(workbench, "decision", None)
    confidence = getattr(workbench, "confidence", None) or getattr(item, "classification_confidence", None)
    decision_id = getattr(item, "classification_decision_id", None)
    if code == "0000000000":
        code = ""
    if len(code) == 10:
        confirmed = bool(
            getattr(item, "classification_candidate_confirmed", False)
            or getattr(decision, "status", None) is DeclarationClassificationDecisionStatus.APPROVED
        )
        return TaricDecisionCell(
            code=code,
            state=(CustomsDecisionCellState.CONFIRMED if confirmed else CustomsDecisionCellState.PROPOSED),
            finality="final" if confirmed else "provisional",
            confidence=confidence,
            decision_id=decision_id,
        )
    if len(code) == 8:
        return TaricDecisionCell(
            cn_code=code,
            state=CustomsDecisionCellState.REQUIRES_INPUT,
            confidence=confidence,
            reason_codes=["classification.taric_completion_required"],
            decision_id=decision_id,
        )
    reasons = _stable_codes(getattr(workbench, "missing_classification_attributes", ()))
    if not reasons:
        reasons = ["classification.taric_code_missing"]
    return TaricDecisionCell(
        state=(CustomsDecisionCellState.NEEDS_REVIEW if workbench is not None else CustomsDecisionCellState.NOT_CHECKED),
        confidence=confidence,
        reason_codes=reasons,
        decision_id=decision_id,
    )


def _build_origin_cell(
    *,
    item: ProcessedLineItem | None,
    origin: object | None,
    failures: dict[DecisionDomain, list[DomainFailureOutcome]],
    origin_current: bool,
    origin_stale: bool,
) -> OriginDecisionCell:
    failure_codes = _failure_codes(failures, DecisionDomain.ORIGIN)
    if failure_codes:
        return OriginDecisionCell(state=CustomsDecisionCellState.FAILED, reason_codes=failure_codes)
    has_origin_output = origin is not None or bool(item is not None and item.origin_country)
    if has_origin_output and not origin_current:
        return OriginDecisionCell(
            state=CustomsDecisionCellState.STALE,
            reason_codes=[
                "origin.snapshot_stale" if origin_stale else "origin.snapshot_unverified"
            ],
        )
    country_result = (
        getattr(origin, "country_of_origin_result", None)
        or getattr(item, "country_of_origin_result", None)
    )
    reviewer_origin = bool(
        item is not None
        and (
            getattr(item, "origin_reviewer_confirmed", False)
            or getattr(item, "origin_override_records", ())
        )
    )
    country_value = (
        (getattr(item, "origin_country", None) if reviewer_origin else None)
        or getattr(country_result, "country_code", None)
        or getattr(origin, "non_preferential_origin_country", None)
        or getattr(item, "origin_country", None)
    )
    country = resolve_country_reference(str(country_value or ""))
    treatment = (
        getattr(origin, "duty_treatment_result", None)
        or getattr(item, "duty_treatment_result", None)
    )
    movement_status = (
        "present"
        if getattr(treatment, "movement_free_circulation_document", None)
        else None
    )
    finality = getattr(origin, "finality", None)
    country_status = getattr(country_result, "status", None)
    if reviewer_origin and getattr(item, "origin_reviewer_confirmed", False):
        state = CustomsDecisionCellState.CONFIRMED
    elif country_status == "conflicting" and not reviewer_origin:
        state = CustomsDecisionCellState.NEEDS_REVIEW
    elif country is not None:
        state = _state_from_finality(finality, default=CustomsDecisionCellState.PROPOSED)
    elif origin is not None:
        state = _state_from_finality(finality, default=CustomsDecisionCellState.REQUIRES_INPUT)
    elif item is not None and item.origin_country:
        state = CustomsDecisionCellState.PROPOSED
    else:
        state = CustomsDecisionCellState.NOT_CHECKED
    reasons = _stable_codes(
        (
            *getattr(origin, "missing_evidence", ()),
            *getattr(origin, "required_evidence", ()),
            *getattr(getattr(origin, "preference_origin_result", None), "missing_evidence", ()),
        )
    )
    if country_status == "conflicting" and not reviewer_origin:
        reasons = _stable_codes([*reasons, "origin.country_conflicting"])
    if state in {CustomsDecisionCellState.REQUIRES_INPUT, CustomsDecisionCellState.NOT_CHECKED} and not reasons:
        reasons = ["origin.product_origin_missing"]
    return OriginDecisionCell(
        country_code=country.code if country is not None else None,
        country_label=country.name if country is not None else None,
        state=state,
        preference_status=getattr(origin, "status", None),
        movement_evidence_status=movement_status,
        reason_codes=reasons,
        decision_id=getattr(item, "origin_decision_id", None),
    )


def _workbench_selected_candidate_code(workbench: object | None) -> str | None:
    """Return the selected workbench candidate without inventing a code."""

    candidates = tuple(getattr(workbench, "candidates", ()))
    selected = next((item for item in candidates if getattr(item, "selected", False)), None)
    candidate = selected or (candidates[0] if candidates else None)
    return getattr(candidate, "taric_code", None) if candidate is not None else None


def _build_value_cell(
    *,
    item: ProcessedLineItem | None,
    valuation_line: object | None,
    failures: dict[DecisionDomain, list[DomainFailureOutcome]],
    valuation_current: bool,
    valuation_stale: bool,
) -> CustomsValueDecisionCell:
    failure_codes = _failure_codes(failures, DecisionDomain.VALUATION)
    if failure_codes:
        return CustomsValueDecisionCell(state=CustomsDecisionCellState.FAILED, reason_codes=failure_codes)
    has_valuation_output = valuation_line is not None or bool(
        item is not None and item.customs_value is not None
    )
    if has_valuation_output and not valuation_current:
        return CustomsValueDecisionCell(
            state=CustomsDecisionCellState.STALE,
            reason_codes=[
                "valuation.snapshot_stale"
                if valuation_stale
                else "valuation.snapshot_unverified"
            ],
        )
    result = getattr(valuation_line, "valuation_result", None)
    reviewer_valuation = bool(
        item is not None
        and (
            getattr(item, "valuation_reviewer_confirmed", False)
            or getattr(item, "valuation_override_records", ())
        )
    )
    amount = _decimal_or_none(
        getattr(item, "customs_value", None)
        if reviewer_valuation
        else (
            getattr(result, "customs_value", None)
            if result is not None
            else getattr(item, "customs_value", None)
        )
    )
    currency = (
        getattr(result, "currency", None)
        or getattr(item, "currency", None)
        or None
    )
    finality = (
        "final"
        if item is not None and getattr(item, "valuation_reviewer_confirmed", False)
        else getattr(result, "finality", None)
    )
    transaction_value = _decimal_or_none(getattr(result, "transaction_value", None))
    provisional_value = _decimal_or_none(
        getattr(result, "provisional_customs_value", None)
    )
    pending_value = str(getattr(finality, "value", finality) or "") in {
        "requires_input",
        "requires_review",
    }
    if amount == 0 and pending_value:
        review_base = provisional_value or transaction_value
        if review_base is not None and review_base > 0:
            amount = review_base
    review_required = bool(
        not (item is not None and getattr(item, "valuation_reviewer_confirmed", False))
        and (
            getattr(result, "review_required", False)
            or getattr(valuation_line, "review_actions", ())
            or getattr(item, "valuation_review_required_assumptions", ())
        )
    )
    reasons = _stable_codes(
        (
            *getattr(result, "missing_information", ()),
            *getattr(result, "calculation_blockers", ()),
            *(getattr(action, "action_id", "") for action in getattr(valuation_line, "review_actions", ())),
            *(getattr(item, "valuation_review_required_assumptions", ()) if item is not None else ()),
        )
    )
    provisional = bool(
        not (item is not None and getattr(item, "valuation_reviewer_confirmed", False))
        and (
            getattr(result, "finality", None) == "provisional"
            or getattr(item, "provisional_valuation", None) is not None
            or (
                pending_value
                and amount is not None
                and amount in {provisional_value, transaction_value}
            )
        )
    )
    if amount is None:
        state = (
            CustomsDecisionCellState.REQUIRES_INPUT
            if valuation_current
            else CustomsDecisionCellState.NOT_CHECKED
        )
        reasons = reasons or ["valuation.customs_value_missing"]
    elif str(getattr(finality, "value", finality) or "") == "requires_input":
        state = CustomsDecisionCellState.REQUIRES_INPUT
    elif review_required:
        state = CustomsDecisionCellState.NEEDS_REVIEW
    else:
        state = _state_from_finality(finality, default=CustomsDecisionCellState.PROPOSED)
    return CustomsValueDecisionCell(
        amount=amount,
        currency=str(currency).upper() if currency else None,
        state=state,
        method=(
            getattr(item, "valuation_method_used", None)
            if reviewer_valuation
            else getattr(result, "valuation_method", None)
        )
        or getattr(item, "valuation_method_used", None),
        provisional=provisional,
        reason_codes=reasons,
        decision_id=getattr(item, "valuation_decision_id", None) or getattr(result, "decision_id", None),
    )


def _build_duty_cell(
    *,
    item: ProcessedLineItem | None,
    origin: object | None,
    taric_enrichment: object | None,
    valuation_line: object | None,
    value: CustomsValueDecisionCell,
    failures: dict[DecisionDomain, list[DomainFailureOutcome]],
    duty_current: bool,
    duty_stale: bool,
    origin_current: bool,
    taric_current: bool,
) -> DutyDecisionCell:
    failure_codes = _failure_codes(failures, DecisionDomain.TARIC_ENRICHMENT)
    if failure_codes:
        return DutyDecisionCell(state=CustomsDecisionCellState.FAILED, reason_codes=failure_codes)
    treatment = (
        getattr(origin, "duty_treatment_result", None)
        or getattr(item, "duty_treatment_result", None)
    )
    duty = getattr(valuation_line, "duty", None)
    has_duty_output = bool(
        treatment is not None
        or duty is not None
        or taric_enrichment is not None
        or (item is not None and (item.duty_rate is not None or item.duty_amount is not None))
    )
    official_provisional_rate = _decimal_or_none(
        _official_provisional_taric_rate(taric_enrichment)
    )
    if has_duty_output and not duty_current:
        if (
            not duty_stale
            and taric_current
            and origin_current
            and official_provisional_rate is not None
        ):
            return DutyDecisionCell(
                rate_percent=official_provisional_rate,
                currency=value.currency,
                state=CustomsDecisionCellState.NEEDS_REVIEW,
                treatment_basis=getattr(
                    taric_enrichment,
                    "selected_measure_description",
                    None,
                ),
                reason_codes=["duty.final_confirmation_required"],
                decision_id=getattr(item, "valuation_decision_id", None),
            )
        return DutyDecisionCell(
            state=CustomsDecisionCellState.STALE,
            reason_codes=[
                "duty.snapshot_stale" if duty_stale else "duty.snapshot_unverified"
            ],
        )
    if treatment is not None and not origin_current:
        return DutyDecisionCell(
            state=CustomsDecisionCellState.STALE,
            reason_codes=["origin.snapshot_unverified"],
        )
    if taric_enrichment is not None and not taric_current:
        return DutyDecisionCell(
            state=CustomsDecisionCellState.STALE,
            reason_codes=["taric_enrichment.snapshot_unverified"],
        )
    if getattr(item, "duty_review_reason", None):
        return DutyDecisionCell(
            state=CustomsDecisionCellState.FAILED if getattr(item, "duty_lookup_failed", False) else CustomsDecisionCellState.REQUIRES_INPUT,
            reason_codes=["taric_enrichment.lookup_failed" if getattr(item, "duty_lookup_failed", False) else "taric.applicability_review_required"],
        )
    rate = _decimal_or_none(
        _first_not_none(
            getattr(treatment, "duty_rate", None),
            getattr(duty, "duty_rate", None),
            getattr(item, "duty_rate", None),
            official_provisional_rate,
        )
    )
    amount = _decimal_or_none(
        _first_not_none(
            getattr(treatment, "duty_amount", None),
            getattr(duty, "duty_amount", None),
            getattr(item, "duty_amount", None),
        )
    )
    basis = (
        getattr(treatment, "treatment_basis", None)
        or getattr(item, "duty_treatment_basis", None)
        or None
    )
    treatment_resolved = bool(
        treatment is not None
        and getattr(treatment, "status", None) == "selected"
        and not getattr(treatment, "review_required", False)
        and not getattr(treatment, "preference_needs_review", False)
        and (
            not getattr(treatment, "preference_claimed", False)
            or getattr(treatment, "preference_available", False)
        )
        and getattr(treatment, "duty_due_final", None) is not None
    )
    if treatment_resolved:
        amount = _decimal_or_none(getattr(treatment, "duty_due_final", None))
    worksheet_calculated = getattr(duty, "status", None) == "calculated"
    if value.amount is None:
        amount = None
    reasons = _stable_codes(
        (
            *(getattr(treatment, "required_actions", ()) if treatment is not None else ()),
            *(getattr(action, "action_id", "") for action in getattr(valuation_line, "review_actions", ())),
        )
    )
    if rate is None:
        if taric_enrichment is not None and getattr(taric_enrichment, "status", None) == "lookup_failed":
            return DutyDecisionCell(
                state=CustomsDecisionCellState.FAILED,
                reason_codes=["taric_enrichment.lookup_failed"],
            )
        state = CustomsDecisionCellState.REQUIRES_INPUT if taric_enrichment is not None or treatment is not None else CustomsDecisionCellState.NOT_CHECKED
        return DutyDecisionCell(
            state=state,
            reason_codes=reasons or ["duty.rate_not_checked"],
            decision_id=getattr(item, "valuation_decision_id", None),
        )
    if amount is None:
        if _official_provisional_taric_rate(taric_enrichment) is not None:
            return DutyDecisionCell(
                rate_percent=rate,
                currency=value.currency,
                state=CustomsDecisionCellState.NEEDS_REVIEW,
                treatment_basis=(
                    basis
                    or getattr(taric_enrichment, "selected_measure_description", None)
                ),
                reason_codes=reasons or ["taric.applicability_review_required"],
                decision_id=getattr(item, "valuation_decision_id", None),
            )
        return DutyDecisionCell(
            rate_percent=rate,
            currency=value.currency,
            state=CustomsDecisionCellState.REQUIRES_INPUT,
            treatment_basis=basis,
            reason_codes=reasons or ["duty.customs_value_required"],
            decision_id=getattr(item, "valuation_decision_id", None),
        )
    if treatment_resolved and basis:
        state = CustomsDecisionCellState.CONFIRMED
    elif treatment is not None:
        state = CustomsDecisionCellState.NEEDS_REVIEW
        reasons = reasons or ["duty.treatment_review_required"]
    elif worksheet_calculated and basis:
        state = CustomsDecisionCellState.PROPOSED
    else:
        state = CustomsDecisionCellState.NEEDS_REVIEW
        reasons = reasons or ["duty.treatment_basis_required"]
    return DutyDecisionCell(
        rate_percent=rate,
        amount=amount,
        currency=value.currency,
        state=state,
        treatment_basis=basis,
        reason_codes=reasons,
        decision_id=getattr(item, "valuation_decision_id", None),
    )


def _official_provisional_taric_rate(
    enrichment: object | None,
) -> Decimal | float | int | str | None:
    """Return a source-backed rate while its filing applicability awaits review."""

    if enrichment is None:
        return None
    if getattr(enrichment, "discovery_status", None) != "checked":
        return None
    if (
        getattr(enrichment, "selected_measure_type_id", None) is None
        and not getattr(enrichment, "selected_measure_description", None)
    ):
        return None
    return getattr(enrichment, "effective_duty_rate", None)


def _row_reason_codes(
    *,
    item: ProcessedLineItem | None,
    taric: TaricDecisionCell,
    origin: OriginDecisionCell,
    duty: DutyDecisionCell,
    value: CustomsValueDecisionCell,
) -> tuple[list[str], list[str]]:
    blockers: list[str] = []
    warnings: list[str] = []
    for cell in (taric, origin, duty, value):
        if cell.state in {
            CustomsDecisionCellState.BLOCKED,
            CustomsDecisionCellState.FAILED,
            CustomsDecisionCellState.NEEDS_REVIEW,
            CustomsDecisionCellState.REQUIRES_INPUT,
            CustomsDecisionCellState.STALE,
        }:
            blockers.extend(cell.reason_codes)
    if item is not None:
        warnings.extend(_stable_codes(item.regulatory_warnings))
    return _stable_codes(blockers), _stable_codes(warnings)


def _build_summary(
    job: BatchJob,
    rows: list[CustomsDecisionTableRow],
    *,
    valuation_current: bool,
) -> CustomsDecisionTableSummary:
    worksheet = job.declaration_valuation_worksheet
    if worksheet is None or not valuation_current:
        return CustomsDecisionTableSummary()
    shipment_total = _decimal_or_none(
        worksheet.total_customs_value_declaration_currency
        or worksheet.total_customs_value_eur
    )
    currency = worksheet.declaration_currency or "EUR"
    allocated = sum(
        (row.customs_value.amount for row in rows if row.customs_value.amount is not None),
        Decimal("0"),
    )
    all_allocated = len(rows) == sum(
        1 for row in rows if row.customs_value.amount is not None
    )
    reconciled = all_allocated and shipment_total is not None and allocated == shipment_total
    reasons = []
    provisional = any(row.customs_value.provisional for row in rows)
    if provisional and (shipment_total is None or shipment_total == 0):
        shipment_total = allocated if all_allocated else None
        displayed_currencies = {
            row.customs_value.currency
            for row in rows
            if row.customs_value.amount is not None and row.customs_value.currency
        }
        currency = (
            next(iter(displayed_currencies))
            if len(displayed_currencies) == 1
            else None
        )
    if provisional:
        reasons.append("valuation.required_additions_pending")
    if shipment_total is not None and not all_allocated:
        reasons.append("valuation.line_allocation_pending")
    elif shipment_total is not None and not reconciled:
        reasons.append("valuation.line_allocation_not_reconciled")
    return CustomsDecisionTableSummary(
        shipment_customs_value=shipment_total,
        currency=currency,
        allocated_customs_value=allocated if all_allocated else None,
        line_allocations_reconciled=reconciled if shipment_total is not None else None,
        provisional=provisional,
        reason_codes=reasons,
    )


def _source_document_refs(line: object) -> list[str]:
    refs: list[str] = []
    for reference in getattr(line, "document_references", ()):
        value = getattr(reference, "source_document_id", "") or getattr(reference, "source_document", "")
        if value and value not in refs:
            refs.append(value)
    return refs


def _declaration_status(item: ProcessedLineItem | None, *, readiness_current: bool) -> str:
    if item is None or not readiness_current:
        return "not_checked"
    if item.filing_readiness is not None:
        return item.filing_readiness.status.value
    return item.status.value


def _state_from_finality(
    finality: DecisionFinality | None,
    *,
    default: CustomsDecisionCellState,
) -> CustomsDecisionCellState:
    mapping = {
        "final": CustomsDecisionCellState.CONFIRMED,
        "provisional": CustomsDecisionCellState.PROPOSED,
        "requires_review": CustomsDecisionCellState.NEEDS_REVIEW,
        "requires_input": CustomsDecisionCellState.REQUIRES_INPUT,
        "blocked": CustomsDecisionCellState.BLOCKED,
    }
    return mapping.get(finality, default)


def _failure_codes(
    failures: dict[DecisionDomain, list[DomainFailureOutcome]],
    domain: DecisionDomain,
) -> list[str]:
    return _stable_codes(item.code for item in failures.get(domain, ()))


def _stable_codes(values: object) -> list[str]:
    results: list[str] = []
    sequence = values if isinstance(values, Iterable) and not isinstance(values, str) else (values,)
    for value in sequence:
        text = str(value or "").strip()
        if text and text not in results:
            results.append(text)
    return sorted(results)


def _digits(value: object) -> str:
    return re.sub(r"\D", "", str(value or ""))


def _first_not_none(*values: object) -> object | None:
    """Return the first supplied value while preserving legitimate zero values."""

    return next((value for value in values if value is not None), None)


def _decimal_or_none(value: object) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return result if result.is_finite() else None


def _not_checked_projection(code: str) -> CustomsDecisionTableProjection:
    return CustomsDecisionTableProjection(status="not_checked", blocker_reason_codes=[code])


def _lineage_unavailable_projection(job: BatchJob) -> CustomsDecisionTableProjection:
    """Return an explicit gate when current snapshot lineage cannot be trusted."""

    ledger = job.packet_snapshot_ledger
    handoff = job.approved_extraction_handoff
    if ledger is None or not ledger.snapshots or handoff is None:
        return _not_checked_projection("customs_decisions.snapshot_not_checked")
    snapshot = ledger.current_snapshot
    if handoff.snapshot_id != snapshot.snapshot_id or handoff.snapshot_sha256 != snapshot.content_sha256:
        return CustomsDecisionTableProjection(
            status="blocked",
            source_snapshot_id=snapshot.snapshot_id,
            source_snapshot_sha256=snapshot.content_sha256,
            blocker_reason_codes=["customs_decisions.snapshot_handoff_stale"],
        )
    return CustomsDecisionTableProjection(
        status="blocked",
        source_snapshot_id=snapshot.snapshot_id,
        source_snapshot_sha256=snapshot.content_sha256,
        blocker_reason_codes=["customs_decisions.approved_handoff_not_ready"],
    )
