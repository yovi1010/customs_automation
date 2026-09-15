"""Fail-closed, source-cited repair projection for invoice-line extraction.

The functions in this module are deliberately pure.  They never call a model,
persist raw OCR text, or mutate the supplied extraction result.  A caller may
ask a provider for an :class:`ExtractionRepairResponse`, then use this module to
validate and project only narrowly scoped repairs before coverage is rerun.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from pydantic import ValidationError

from customs_assistant.batch.document_intelligence.extraction_candidate_fusion import (
    build_coverage_neutral_invoice_extraction,
    canonicalize_invoice_coverage_replay_candidates,
    filter_recomputable_invoice_coverage_gaps,
    fuse_invoice_line_candidates,
)
from customs_assistant.batch.document_intelligence.extraction_coverage import (
    canonicalize_invoice_coverage_evaluation_input,
    evaluate_invoice_line_coverage,
)
from customs_assistant.batch.document_intelligence.extraction_evidence import (
    EvidenceRegionKind,
    ExtractionEvidenceRegion,
)
from customs_assistant.batch.document_intelligence.models import (
    ExtractionCoverageIssue,
    ExtractionCoverageReport,
    ExtractionRepairAttemptDiagnostic,
    ExtractionRepairCandidatePayload,
    ExtractionRepairOperation,
    ExtractionRepairRejection,
    ExtractionRepairResponse,
    ExtractionRowInventoryItem,
    FieldValueOrigin,
    GoodsLineCandidate,
    InvoiceLineCandidateBatch,
    InvoiceLineCandidateSourceKind,
    InvoiceLineExtractionResult,
    TargetedExtractionRepairResult,
)
from customs_assistant.core.models import EvidenceProvenance
from customs_assistant.core.observations import (
    ExactCustomsNumber,
    ExtractionSourceRowIdentity,
    build_extraction_observation_id,
    build_extraction_source_row_id,
)

TARGETED_REPAIR_STRATEGY = "targeted_repair_schema_agent_v1"
_REPAIR_PROJECTION_GATE_CODES = frozenset({"candidate_confirmation_required"})
_ADD_REPAIR_ISSUE_CODES = frozenset(
    {
        "invoice_rows_missing",
        "source_row_candidate_missing",
        "source_row_exclusion_candidate_present",
        "source_row_unresolved",
    }
)
_SPLIT_REPAIR_ISSUE_CODES = frozenset(
    {
        "candidate_inventory_ownership_conflict",
        "candidate_material_conflict",
    }
)
_JOIN_REPAIR_ISSUE_CODES = frozenset(
    {
        "candidate_inventory_ownership_conflict",
        "candidate_material_conflict",
        "invoice_line_material_field_missing",
        "source_row_candidate_missing",
        "source_row_unresolved",
    }
)

# Only failures that can be changed by recovering or correcting invoice rows
# are eligible.  Classification, origin, valuation, and declaration decisions
# intentionally have no representation in the repair schema.
ELIGIBLE_EXTRACTION_REPAIR_ISSUE_CODES: frozenset[str] = frozenset(
    {
        "candidate_inventory_ownership_conflict",
        "candidate_material_conflict",
        "currency_reconciliation_failed",
        "exact_number_source_precision_unverified",
        "invoice_line_material_field_missing",
        "invoice_line_number_source_precision_unverified",
        "invoice_rows_missing",
        "invoice_total_unreconciled",
        "line_total_check_failed",
        "negative_invoice_row_not_allowed",
        "quantity_price_check_failed",
        "quantity_price_reconciliation_failed",
        "source_row_candidate_missing",
        "source_row_exclusion_candidate_present",
        "source_row_unresolved",
    }
)

_FIELD_SCOPE_BY_ISSUE: dict[str, frozenset[str]] = {
    "candidate_material_conflict": frozenset(
        {"description", "quantity", "unit", "unit_price", "line_value", "currency", "origin_country"}
    ),
    "currency_reconciliation_failed": frozenset({"currency"}),
    "exact_number_source_precision_unverified": frozenset({"quantity", "unit_price", "line_value"}),
    "invoice_line_material_field_missing": frozenset(
        {"description", "quantity", "unit", "unit_price", "line_value", "currency", "origin_country"}
    ),
    "invoice_line_number_source_precision_unverified": frozenset({"quantity", "unit_price", "line_value"}),
    "invoice_total_unreconciled": frozenset({"quantity", "unit_price", "line_value"}),
    "line_total_check_failed": frozenset({"quantity", "unit_price", "line_value"}),
    "negative_invoice_row_not_allowed": frozenset({"quantity", "line_value"}),
    "quantity_price_check_failed": frozenset({"quantity", "unit_price", "line_value"}),
    "quantity_price_reconciliation_failed": frozenset({"quantity", "unit_price", "line_value"}),
}


@dataclass(frozen=True, slots=True)
class TargetedRepairParseResult:
    """Strict parse outcome without retaining the provider's raw payload."""

    response: ExtractionRepairResponse | None
    issue_code: str | None = None


@dataclass(frozen=True, slots=True)
class _PositionedEvidence:
    """Validated source position for one cited evidence region."""

    region: ExtractionEvidenceRegion
    identity: ExtractionSourceRowIdentity


@dataclass(slots=True)
class _WorkingProposal:
    """Mutable, private copy of one input to the deterministic fusion pass."""

    input_candidate_id: str
    source_kind: InvoiceLineCandidateSourceKind
    strategy_name: str
    alias: str
    candidate: GoodsLineCandidate
    selected: bool
    output_candidate_ids: tuple[str, ...]


def select_eligible_repair_issues(
    coverage: ExtractionCoverageReport,
) -> tuple[ExtractionCoverageIssue, ...]:
    """Return source-cited extraction failures eligible for one repair pass."""

    return tuple(
        sorted(
            (
                issue
                for issue in coverage.issues
                if issue.code in ELIGIBLE_EXTRACTION_REPAIR_ISSUE_CODES
                and (issue.code != "currency_reconciliation_failed" or bool(issue.affected_candidate_ids))
                and bool(issue.source_observation_ids)
                and str(issue.severity) in {"review_required", "blocked"}
            ),
            key=lambda issue: issue.issue_id,
        )
    )


def parse_extraction_repair_response(
    raw: ExtractionRepairResponse | str | bytes | Mapping[str, object],
) -> TargetedRepairParseResult:
    """Strictly parse a provider response, returning only a PII-safe code on failure."""

    if isinstance(raw, ExtractionRepairResponse):
        response = raw
    else:
        try:
            if isinstance(raw, bytes):
                payload: object = json.loads(raw.decode("utf-8"), parse_float=Decimal)
            elif isinstance(raw, str):
                if not raw.strip():
                    return TargetedRepairParseResult(None, "repair_response_empty")
                payload = json.loads(raw, parse_float=Decimal)
            elif isinstance(raw, Mapping):
                payload = dict(raw)
            else:
                return TargetedRepairParseResult(None, "repair_response_type_invalid")
            if not isinstance(payload, Mapping):
                return TargetedRepairParseResult(None, "repair_response_shape_invalid")
            response = ExtractionRepairResponse.model_validate(payload)
        except (
            json.JSONDecodeError,
            UnicodeDecodeError,
            ValidationError,
            ValueError,
            TypeError,
        ):
            return TargetedRepairParseResult(None, "repair_response_parse_failed")
    if not response.operations:
        return TargetedRepairParseResult(None, "repair_response_empty")
    return TargetedRepairParseResult(response, None)


def extraction_repair_signature(response: ExtractionRepairResponse) -> str:
    """Return an order-independent digest of operation semantics, not their IDs."""

    operations: list[str] = []
    for operation in response.operations:
        payload = operation.model_dump(mode="json", exclude={"operation_id"})
        operations.append(json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")))
    canonical = json.dumps(
        {
            "schema_version": response.schema_version,
            "operations": sorted(operations),
        },
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def apply_targeted_extraction_repair(
    baseline: InvoiceLineExtractionResult,
    response: ExtractionRepairResponse | str | bytes | Mapping[str, object],
    *,
    evidence_regions: Sequence[ExtractionEvidenceRegion],
    eligible_issue_ids: Sequence[str] | None = None,
    prior_repair_signatures: Sequence[str] = (),
) -> TargetedExtractionRepairResult:
    """Validate and project one targeted repair without mutating ``baseline``.

    Every accepted value must be present in positioned cited evidence, every
    target must belong to a currently failed scope, and structural operations
    must preserve conservative source-row identity rules.
    """

    original = baseline.model_copy(deep=True)
    eligible = select_eligible_repair_issues(baseline.coverage)
    if eligible_issue_ids is not None:
        allowed_issue_ids = set(eligible_issue_ids)
        eligible = tuple(issue for issue in eligible if issue.issue_id in allowed_issue_ids)
    before_ids = tuple(sorted(issue.issue_id for issue in baseline.coverage.issues))
    before_codes = tuple(sorted({issue.code for issue in baseline.coverage.issues}))
    before_hash = baseline.coverage.input_sha256 or baseline.content_sha256
    raw_provider_call = not isinstance(response, ExtractionRepairResponse)

    if not eligible:
        rejection = ExtractionRepairRejection(reason_code="repair_not_eligible")
        return _unchanged_result(
            original,
            status="not_eligible",
            before_hash=before_hash,
            before_ids=before_ids,
            before_codes=before_codes,
            rejections=(rejection,),
            provider_call_count=int(raw_provider_call),
        )

    parsed = parse_extraction_repair_response(response)
    if parsed.response is None:
        rejection = ExtractionRepairRejection(reason_code=parsed.issue_code or "repair_response_parse_failed")
        return _unchanged_result(
            original,
            status="parse_failed",
            before_hash=before_hash,
            before_ids=before_ids,
            before_codes=before_codes,
            rejections=(rejection,),
            provider_call_count=int(raw_provider_call),
        )
    repair_response = parsed.response
    signature = extraction_repair_signature(repair_response)
    known_signatures = {
        *prior_repair_signatures,
        *(item.repair_signature for item in baseline.repair_attempts if item.repair_signature),
    }
    if signature in known_signatures:
        rejection = ExtractionRepairRejection(reason_code="repair_repeated_signature")
        return _unchanged_result(
            original,
            status="repeated_signature",
            before_hash=before_hash,
            before_ids=before_ids,
            before_codes=before_codes,
            repair_signature=signature,
            rejections=(rejection,),
            provider_call_count=int(raw_provider_call),
        )
    if baseline.repair_attempts:
        rejection = ExtractionRepairRejection(reason_code="repair_attempt_already_recorded")
        return _unchanged_result(
            original,
            status="rejected",
            before_hash=before_hash,
            before_ids=before_ids,
            before_codes=before_codes,
            repair_signature=signature,
            rejections=(rejection,),
            provider_call_count=int(raw_provider_call),
        )

    positioned_by_observation = _positioned_evidence_index(
        evidence_regions,
        document_id=baseline.document_id,
        segment_id=baseline.segment_id,
    )
    proposals = _baseline_proposals(baseline)
    baseline_candidate_ids = {candidate.candidate_id for candidate in baseline.candidates}
    known_candidate_ids = {
        *baseline_candidate_ids,
        *(candidate_id for item in baseline.fusion_inputs for candidate_id in item.output_candidate_ids),
    }
    candidate_by_id = {
        candidate_id: item.candidate
        for item in proposals
        for candidate_id in {
            item.candidate.candidate_id,
            *item.output_candidate_ids,
        }
        if candidate_id
    }
    row_by_candidate = {
        candidate_id: item.source_row_id for item in baseline.row_inventory for candidate_id in item.candidate_ids
    }
    source_document = next(
        (
            provenance.source_document
            for candidate in baseline.candidates
            for provenance in candidate.provenance
            if provenance.source_document
        ),
        "",
    )

    accepted: list[str] = []
    rejected: list[ExtractionRepairRejection] = []
    operation_semantics: set[str] = set()
    mutated_candidate_fields: set[tuple[str, str]] = set()
    structurally_mutated_candidates: set[str] = set()
    added_source_rows: set[str] = set()

    for operation in repair_response.operations:
        rejection_code = _validate_operation_scope(
            operation,
            eligible=eligible,
            positioned_by_observation=positioned_by_observation,
            known_candidate_ids=known_candidate_ids,
            candidate_by_id=candidate_by_id,
            row_by_candidate=row_by_candidate,
        )
        semantic = _operation_semantic_digest(operation)
        if rejection_code is None and semantic in operation_semantics:
            rejection_code = "repair_duplicate_operation"
        conflict_keys = _operation_conflict_keys(
            operation,
            positioned_by_observation=positioned_by_observation,
        )
        if rejection_code is None:
            if operation.operation == "add_candidate":
                if conflict_keys[2] & added_source_rows:
                    rejection_code = "repair_conflicting_operation"
            elif operation.operation in {"split_candidate", "join_row_fragments"}:
                if conflict_keys[1] & structurally_mutated_candidates or any(
                    candidate_id in conflict_keys[1] for candidate_id, _field in mutated_candidate_fields
                ):
                    rejection_code = "repair_conflicting_operation"
            elif conflict_keys[0] & mutated_candidate_fields or any(
                candidate_id in structurally_mutated_candidates for candidate_id, _field in conflict_keys[0]
            ):
                rejection_code = "repair_conflicting_operation"
        if rejection_code is None:
            rejection_code = _validate_operation_values(
                operation,
                positioned_by_observation=positioned_by_observation,
            )
        if rejection_code is None:
            try:
                _apply_operation_to_proposals(
                    proposals,
                    operation,
                    positioned_by_observation=positioned_by_observation,
                    document_id=baseline.document_id,
                    segment_id=baseline.segment_id,
                    source_document=source_document,
                )
            except (ArithmeticError, LookupError, TypeError, ValueError):
                rejection_code = "repair_operation_rejected"

        if rejection_code is not None:
            rejected.append(_operation_rejection(operation, rejection_code))
            continue
        operation_semantics.add(semantic)
        mutated_candidate_fields.update(conflict_keys[0])
        structurally_mutated_candidates.update(conflict_keys[1])
        added_source_rows.update(conflict_keys[2])
        accepted.append(operation.operation_id)

    if not accepted:
        return _unchanged_result(
            original,
            status="rejected",
            before_hash=before_hash,
            before_ids=before_ids,
            before_codes=before_codes,
            repair_signature=signature,
            rejections=tuple(rejected),
            provider_call_count=int(raw_provider_call),
        )

    try:
        batches = _proposal_batches(proposals)
        fusion = fuse_invoice_line_candidates(
            batches,
            document_id=baseline.document_id,
            segment_id=baseline.segment_id,
        )
        source_inventory = _projected_source_row_inventory(
            baseline.row_inventory,
            candidates=fusion.candidates,
            operations=repair_response.operations,
            accepted_operation_ids=set(accepted),
        )
        projection = build_coverage_neutral_invoice_extraction(
            baseline,
            fusion,
            document_id=baseline.document_id,
            segment_id=baseline.segment_id,
            source_row_inventory=source_inventory,
        )
        projection = _evaluate_repair_projection(
            baseline,
            projection,
            operations=repair_response.operations,
            accepted_operation_ids=set(accepted),
        )
    except (ArithmeticError, LookupError, TypeError, ValidationError, ValueError):
        projection_rejections = tuple(
            [
                *rejected,
                *(
                    ExtractionRepairRejection(
                        operation_id=_opaque_repair_reference(
                            "repair-op",
                            operation_id,
                        ),
                        reason_code="repair_projection_failed",
                    )
                    for operation_id in accepted
                ),
            ]
        )
        return _unchanged_result(
            original,
            status="rejected",
            before_hash=before_hash,
            before_ids=before_ids,
            before_codes=before_codes,
            repair_signature=signature,
            rejections=projection_rejections,
            provider_call_count=int(raw_provider_call),
        )

    projection_hash = projection.coverage.input_sha256
    after_ids = tuple(sorted(issue.issue_id for issue in projection.coverage.issues))
    after_codes = tuple(sorted({issue.code for issue in projection.coverage.issues}))
    improved = _repair_failed_checks_improved(
        before=baseline.coverage,
        after=projection.coverage,
    )
    if not improved:
        no_improvement = ExtractionRepairRejection(reason_code="repair_no_improvement")
        return _unchanged_result(
            original,
            status="no_improvement",
            before_hash=before_hash,
            before_ids=before_ids,
            before_codes=before_codes,
            repair_signature=signature,
            rejections=tuple([*rejected, no_improvement]),
            provider_call_count=int(raw_provider_call),
            after_hash=projection_hash,
            after_ids=after_ids,
            after_codes=after_codes,
        )

    accepted_references = tuple(_opaque_repair_reference("repair-op", operation_id) for operation_id in accepted)
    diagnostic = ExtractionRepairAttemptDiagnostic(
        status="projected",
        repair_signature=signature,
        before_input_sha256=before_hash,
        after_input_sha256=projection_hash,
        before_issue_ids=before_ids,
        before_issue_codes=before_codes,
        after_issue_ids=after_ids,
        after_issue_codes=after_codes,
        accepted_operation_ids=accepted_references,
        rejections=tuple(rejected),
        improved=True,
        provider_call_count=int(raw_provider_call),
    )
    projection = projection.model_copy(deep=True, update={"repair_attempts": [diagnostic]})
    return TargetedExtractionRepairResult(
        projection=projection,
        accepted_operation_ids=accepted_references,
        rejected_operations=tuple(rejected),
        diagnostic=diagnostic,
    )


def _unchanged_result(
    baseline: InvoiceLineExtractionResult,
    *,
    status: str,
    before_hash: str,
    before_ids: tuple[str, ...],
    before_codes: tuple[str, ...],
    repair_signature: str = "",
    rejections: tuple[ExtractionRepairRejection, ...] = (),
    provider_call_count: int = 0,
    after_hash: str | None = None,
    after_ids: tuple[str, ...] | None = None,
    after_codes: tuple[str, ...] | None = None,
) -> TargetedExtractionRepairResult:
    """Build a value-free rejection result around an untouched deep copy."""

    diagnostic = ExtractionRepairAttemptDiagnostic(
        status=status,  # type: ignore[arg-type]
        repair_signature=repair_signature,
        before_input_sha256=before_hash,
        after_input_sha256=after_hash or before_hash,
        before_issue_ids=before_ids,
        before_issue_codes=before_codes,
        after_issue_ids=after_ids if after_ids is not None else before_ids,
        after_issue_codes=(after_codes if after_codes is not None else before_codes),
        rejections=rejections,
        provider_call_count=provider_call_count,
    )
    return TargetedExtractionRepairResult(
        projection=baseline,
        rejected_operations=rejections,
        diagnostic=diagnostic,
    )


def _evaluate_repair_projection(
    baseline: InvoiceLineExtractionResult,
    projection: InvoiceLineExtractionResult,
    *,
    operations: Sequence[ExtractionRepairOperation],
    accepted_operation_ids: set[str],
) -> InvoiceLineExtractionResult:
    """Rerun the authoritative EXTRACT-006 evaluator on fused repair rows."""

    prior_input = baseline.coverage_evaluation_input
    if prior_input is None or not baseline.coverage.evaluator_version:
        raise ValueError("targeted repair requires replayable invoice coverage")
    explicit_not_found_keys = _projected_explicit_not_found_keys(
        prior_input.explicit_not_found_keys,
        candidates=projection.candidates,
        operations=operations,
        accepted_operation_ids=accepted_operation_ids,
    )
    evaluation_input = prior_input.model_copy(
        update={
            "candidates": tuple(
                canonicalize_invoice_coverage_replay_candidates(
                    projection.candidates,
                    prior_coverages=(baseline.coverage,),
                )
            ),
            "row_inventory": tuple(projection.row_inventory),
            "candidate_alternatives": tuple(projection.candidate_alternatives),
            "explicit_not_found_keys": explicit_not_found_keys,
            "prior_gap_codes": tuple(filter_recomputable_invoice_coverage_gaps(projection.unresolved_gaps)),
            "legacy_coverage": baseline.coverage,
            "legacy_coverage_invariants_passed": (baseline.coverage_invariants_passed),
        },
        deep=True,
    )
    evaluated = evaluate_invoice_line_coverage(evaluation_input)
    persisted_input = canonicalize_invoice_coverage_evaluation_input(
        evaluation_input,
        evaluated,
    )
    payload = projection.model_dump(mode="python", exclude={"content_sha256"})
    payload.update(
        {
            "input_observation_ids": list(evaluated.coverage.input_observation_ids),
            "status": evaluated.coverage.status,
            "coverage": evaluated.coverage,
            "coverage_inputs": baseline.coverage_inputs,
            "coverage_evaluation_input": persisted_input,
            "requested_keys": list(evaluated.requested_keys),
            "not_found_keys": list(evaluated.not_found_keys),
            "unresolved_keys": list(evaluated.unresolved_keys),
            "row_inventory": list(evaluated.row_inventory),
            "candidates": list(evaluated.candidates),
            "state": evaluated.coverage.line_state,
            "coverage_invariants_passed": (evaluated.coverage_invariants_passed),
            "unresolved_gaps": list(evaluated.coverage.unresolved_gap_codes),
        }
    )
    return InvoiceLineExtractionResult.model_validate(payload)


def _repair_failed_checks_improved(
    *,
    before: ExtractionCoverageReport,
    after: ExtractionCoverageReport,
) -> bool:
    """Require fewer eligible failures without introducing a new failure."""

    def serious_counts(report: ExtractionCoverageReport) -> Counter[str]:
        return Counter(issue.code for issue in report.issues if str(issue.severity) in {"review_required", "blocked"})

    def serious_scopes(
        report: ExtractionCoverageReport,
    ) -> set[tuple[str, tuple[str, ...], tuple[str, ...], tuple[str, ...]]]:
        return {
            (
                issue.code,
                tuple(sorted(issue.affected_candidate_ids)),
                tuple(sorted(issue.field_keys)),
                tuple(sorted(issue.source_row_ids)),
            )
            for issue in report.issues
            if str(issue.severity) in {"review_required", "blocked"} and issue.code not in _REPAIR_PROJECTION_GATE_CODES
        }

    before_counts = serious_counts(before)
    after_counts = serious_counts(after)
    removed_failed_check = any(
        before_counts[code] > after_counts[code] for code in ELIGIBLE_EXTRACTION_REPAIR_ISSUE_CODES
    )
    if serious_scopes(after) - serious_scopes(before):
        return False
    severity_weight = {"warning": 1, "review_required": 2, "blocked": 3}
    before_weight = sum(
        severity_weight.get(str(issue.severity), 0)
        for issue in before.issues
        if issue.code not in _REPAIR_PROJECTION_GATE_CODES
    )
    after_weight = sum(
        severity_weight.get(str(issue.severity), 0)
        for issue in after.issues
        if issue.code not in _REPAIR_PROJECTION_GATE_CODES
    )
    return removed_failed_check and after_weight < before_weight


def _projected_source_row_inventory(
    baseline: Sequence[ExtractionRowInventoryItem],
    *,
    candidates: Sequence[GoodsLineCandidate],
    operations: Sequence[ExtractionRepairOperation],
    accepted_operation_ids: set[str],
) -> list[ExtractionRowInventoryItem]:
    """Bind accepted structural repairs to their cited unresolved source rows."""

    structural_observations = {
        observation_id
        for operation in operations
        if operation.operation_id in accepted_operation_ids
        and operation.operation in {"add_candidate", "split_candidate", "join_row_fragments"}
        for observation_id in operation.source_observation_ids
    }
    if not structural_observations:
        return [item.model_copy(deep=True) for item in baseline]
    output: list[ExtractionRowInventoryItem] = []
    for item in baseline:
        cited = set(item.source_observation_ids) & structural_observations
        if not cited:
            output.append(item.model_copy(deep=True))
            continue
        matching_ids = tuple(
            dict.fromkeys(
                candidate.candidate_id
                for candidate in candidates
                if set(candidate.observation_ids) & set(item.source_observation_ids)
            )
        )
        if not matching_ids:
            output.append(item.model_copy(deep=True))
            continue
        matching_observation_ids = tuple(
            dict.fromkeys(
                observation_id
                for candidate in candidates
                if candidate.candidate_id in matching_ids
                for observation_id in candidate.observation_ids
            )
        )
        output.append(
            item.model_copy(
                deep=True,
                update={
                    "candidate_ids": matching_ids,
                    "conflicting_candidate_ids": (),
                    "source_observation_ids": matching_observation_ids,
                    "disposition": "accepted",
                    "reason_codes": tuple(dict.fromkeys((*item.reason_codes, "targeted_repair_projection"))),
                    "disposition_proof_origin": None,
                    "disposition_proof_version": "",
                },
            )
        )
    return output


def _positioned_evidence_index(
    regions: Sequence[ExtractionEvidenceRegion],
    *,
    document_id: str,
    segment_id: str | None,
) -> dict[str, tuple[_PositionedEvidence, ...]]:
    """Index only evidence whose observation and row IDs match its coordinates."""

    indexed: dict[str, list[_PositionedEvidence]] = {}
    for region in regions:
        identity = _identity_from_region(
            region,
            document_id=document_id,
            segment_id=segment_id,
        )
        if identity is None:
            continue
        expected_observation = build_extraction_observation_id(identity)
        if expected_observation not in region.observation_ids:
            continue
        positioned = _PositionedEvidence(region=region, identity=identity)
        for observation_id in region.observation_ids:
            indexed.setdefault(observation_id, []).append(positioned)
    return {
        key: tuple(sorted(value, key=lambda item: (item.region.sequence, item.region.fragment_index)))
        for key, value in indexed.items()
    }


def _identity_from_region(
    region: ExtractionEvidenceRegion,
    *,
    document_id: str,
    segment_id: str | None,
) -> ExtractionSourceRowIdentity | None:
    """Reconstruct a stable positioned identity and verify the persisted row ID."""

    if (
        region.kind is not EvidenceRegionKind.TABLE_ROW
        or region.source_row_id is None
        or region.table_id is None
        or region.row_index is None
    ):
        return None
    page_id = region.source_ids[0] if region.source_ids else None
    cell_start = 2 if len(region.source_ids) > 1 and region.source_ids[1] == region.table_id else 1
    cell_ids = tuple(region.source_ids[cell_start:])
    candidates = ((), cell_ids) if cell_ids else ((),)
    for candidate_cells in candidates:
        identity = ExtractionSourceRowIdentity(
            document_id=document_id,
            segment_id=segment_id,
            page_id=page_id,
            page_number=region.page_number,
            table_id=region.table_id,
            row_number=region.row_index + 1,
            cell_ids=candidate_cells,
        )
        if build_extraction_source_row_id(identity) == region.source_row_id:
            return identity
    return None


def _baseline_proposals(baseline: InvoiceLineExtractionResult) -> list[_WorkingProposal]:
    """Deep-copy persisted fusion inputs, or synthesize deterministic inputs."""

    if baseline.fusion_inputs:
        return [
            _WorkingProposal(
                input_candidate_id=item.input_candidate_id,
                source_kind=item.source_kind,
                strategy_name=item.strategy_name,
                alias=item.source_identity_alias_id or item.candidate.candidate_id,
                candidate=item.candidate.model_copy(deep=True),
                selected=item.disposition == "selected",
                output_candidate_ids=item.output_candidate_ids,
            )
            for item in baseline.fusion_inputs
        ]
    return [
        _WorkingProposal(
            input_candidate_id=f"baseline-{candidate.candidate_id}",
            source_kind="deterministic",
            strategy_name=candidate.strategy_name,
            alias=candidate.candidate_id,
            candidate=candidate.model_copy(deep=True),
            selected=True,
            output_candidate_ids=(candidate.candidate_id,),
        )
        for candidate in baseline.candidates
    ]


def _validate_operation_scope(
    operation: ExtractionRepairOperation,
    *,
    eligible: Sequence[ExtractionCoverageIssue],
    positioned_by_observation: Mapping[str, tuple[_PositionedEvidence, ...]],
    known_candidate_ids: set[str],
    candidate_by_id: Mapping[str, GoodsLineCandidate],
    row_by_candidate: Mapping[str, str],
) -> str | None:
    """Return a stable rejection code when an operation escapes failed scope."""

    target_ids = tuple(
        item
        for item in (
            operation.target_candidate_id,
            *operation.related_candidate_ids,
        )
        if item
    )
    if any(candidate_id not in known_candidate_ids for candidate_id in target_ids):
        return "unknown_candidate_id"
    if any(item not in positioned_by_observation for item in operation.source_observation_ids):
        return "unknown_source_observation_id"

    candidate_observations_by_id = {
        candidate_id: set(candidate_by_id[candidate_id].observation_ids) for candidate_id in target_ids
    }
    candidate_observations = (
        set().union(*candidate_observations_by_id.values()) if candidate_observations_by_id else set()
    )
    target_rows = {row_by_candidate.get(candidate_id, "") for candidate_id in target_ids}
    operation_observations = set(operation.source_observation_ids)
    operation_rows = {
        build_extraction_source_row_id(identity)
        for identity in _operation_identities(
            operation,
            positioned_by_observation,
        )
    }
    relevant = [
        issue
        for issue in eligible
        if (
            set(issue.affected_candidate_ids) & set(target_ids)
            or set(issue.source_row_ids) & target_rows
            or set(issue.source_observation_ids) & operation_observations
            or set(issue.source_observation_ids) & candidate_observations
        )
    ]
    structural_issue_codes = {
        "add_candidate": _ADD_REPAIR_ISSUE_CODES,
        "split_candidate": _SPLIT_REPAIR_ISSUE_CODES,
        "join_row_fragments": _JOIN_REPAIR_ISSUE_CODES,
    }.get(operation.operation)
    if structural_issue_codes is not None:
        relevant = [issue for issue in relevant if issue.code in structural_issue_codes]
    if not relevant:
        return "repair_out_of_scope"
    allowed_observations = {observation_id for issue in relevant for observation_id in issue.source_observation_ids}
    if not operation_observations <= allowed_observations:
        return "repair_out_of_scope"
    if operation.field_key is not None and not _field_is_in_scope(operation.field_key, relevant):
        return "repair_out_of_scope"

    for candidate_id in target_ids:
        candidate_row = row_by_candidate.get(candidate_id, "")
        observations = candidate_observations_by_id[candidate_id]
        if not any(
            candidate_id in issue.affected_candidate_ids
            or bool(candidate_row and candidate_row in issue.source_row_ids)
            or bool(observations & set(issue.source_observation_ids))
            for issue in relevant
        ):
            return "repair_target_out_of_scope"

    if operation.operation == "add_candidate":
        identities = _operation_identities(operation, positioned_by_observation)
        if len(identities) != 1:
            return "repair_add_requires_one_source_row"
    elif operation.operation == "split_candidate":
        payload_identities = [
            _payload_identities(payload, positioned_by_observation) for payload in operation.proposed_candidates
        ]
        if any(len(items) != 1 for items in payload_identities):
            return "repair_split_identity_invalid"
        source_rows = {build_extraction_source_row_id(next(iter(items))) for items in payload_identities}
        if len(source_rows) != len(payload_identities):
            return "repair_split_identity_invalid"
        target_row = row_by_candidate.get(operation.target_candidate_id or "", "")
        if not target_row or target_row not in source_rows:
            return "repair_split_target_identity_mismatch"
    elif operation.operation == "join_row_fragments" and not _safe_fragment_join(
        operation,
        positioned_by_observation,
    ):
        return "repair_join_identity_invalid"
    elif operation.operation == "join_row_fragments":
        if len(operation_rows) != 1 or any(
            row_by_candidate.get(candidate_id, "") not in operation_rows for candidate_id in target_ids
        ):
            return "repair_join_target_identity_mismatch"
    elif target_ids:
        target_row = row_by_candidate.get(target_ids[0], "")
        if not target_row or operation_rows != {target_row}:
            return "repair_target_citation_mismatch"
    return None


def _field_is_in_scope(
    field_key: str,
    issues: Sequence[ExtractionCoverageIssue],
) -> bool:
    """Return whether a named field is explicitly implicated by failed checks."""

    for issue in issues:
        if any(key == field_key or key.endswith(f".{field_key}") for key in issue.field_keys):
            return True
        if field_key in _FIELD_SCOPE_BY_ISSUE.get(issue.code, frozenset()):
            return True
    return False


def _validate_operation_values(
    operation: ExtractionRepairOperation,
    *,
    positioned_by_observation: Mapping[str, tuple[_PositionedEvidence, ...]],
) -> str | None:
    """Require each proposed value in its own positioned cited row evidence."""

    if operation.proposed_value is not None:
        texts = _cited_region_texts(
            operation.source_observation_ids,
            positioned_by_observation,
        )
        if not _value_occurs_in_text(
            operation.proposed_value,
            texts,
            numeric=operation.field_key in {"quantity", "unit_price", "line_value"},
        ):
            return "repair_value_uncited"
    for candidate in operation.proposed_candidates:
        texts = _cited_region_texts(
            candidate.source_observation_ids,
            positioned_by_observation,
        )
        values = {
            "description": candidate.description,
            "quantity": candidate.quantity,
            "unit": candidate.unit,
            "unit_price": candidate.unit_price,
            "line_value": candidate.line_value,
            "currency": candidate.currency,
            "origin_country": candidate.origin_country,
        }
        for field_key, value in values.items():
            if value is not None and not _value_occurs_in_text(
                value,
                texts,
                numeric=field_key in {"quantity", "unit_price", "line_value"},
            ):
                return "repair_value_uncited"
    return None


def _cited_region_texts(
    observation_ids: Sequence[str],
    positioned_by_observation: Mapping[str, tuple[_PositionedEvidence, ...]],
) -> tuple[str, ...]:
    """Return de-duplicated text for only the supplied positioned citations."""

    return tuple(
        dict.fromkeys(
            item.region.text
            for observation_id in observation_ids
            for item in positioned_by_observation.get(observation_id, ())
        )
    )


def _value_occurs_in_text(
    value: str,
    texts: Sequence[str],
    *,
    numeric: bool,
) -> bool:
    """Match one complete normalized token/phrase, never an embedded fragment."""

    needle = re.sub(r"\s+", " ", value).strip().casefold()
    if not needle:
        return False
    left_boundary = r"(?<![\w.,+\-\u2212(])" if numeric else r"(?<!\w)"
    right_boundary = r"(?![\w.,%)])" if numeric else r"(?!\w)"
    pattern = re.compile(
        left_boundary + re.escape(needle) + right_boundary,
        re.IGNORECASE,
    )
    return any(pattern.search(re.sub(r"\s+", " ", text).casefold()) is not None for text in texts)


def _operation_identities(
    operation: ExtractionRepairOperation,
    indexed: Mapping[str, tuple[_PositionedEvidence, ...]],
) -> set[ExtractionSourceRowIdentity]:
    return {
        item.identity for observation_id in operation.source_observation_ids for item in indexed.get(observation_id, ())
    }


def _operation_conflict_keys(
    operation: ExtractionRepairOperation,
    *,
    positioned_by_observation: Mapping[str, tuple[_PositionedEvidence, ...]],
) -> tuple[set[tuple[str, str]], set[str], set[str]]:
    """Return field, structural-target, and added-row mutation identities."""

    if operation.operation == "add_candidate":
        rows = {
            build_extraction_source_row_id(identity)
            for identity in _operation_identities(
                operation,
                positioned_by_observation,
            )
        }
        return set(), set(), rows
    target_ids = {
        candidate_id
        for candidate_id in (
            operation.target_candidate_id,
            *operation.related_candidate_ids,
        )
        if candidate_id
    }
    if operation.operation in {"split_candidate", "join_row_fragments"}:
        return set(), target_ids, set()
    return {(candidate_id, operation.field_key or operation.operation) for candidate_id in target_ids}, set(), set()


def _payload_identities(
    payload: ExtractionRepairCandidatePayload,
    indexed: Mapping[str, tuple[_PositionedEvidence, ...]],
) -> set[ExtractionSourceRowIdentity]:
    return {
        item.identity for observation_id in payload.source_observation_ids for item in indexed.get(observation_id, ())
    }


def _safe_fragment_join(
    operation: ExtractionRepairOperation,
    indexed: Mapping[str, tuple[_PositionedEvidence, ...]],
) -> bool:
    """Allow joins only for multiple positioned fragments of one physical row."""

    regions = {
        item.region.region_id: item.region
        for observation_id in operation.source_observation_ids
        for item in indexed.get(observation_id, ())
    }.values()
    region_list = list(regions)
    return (
        len(region_list) >= 2
        and len({region.source_row_id for region in region_list}) == 1
        and all(region.fragment_count > 1 for region in region_list)
        and {region.fragment_index for region in region_list} == set(range(1, region_list[0].fragment_count + 1))
    )


def _apply_operation_to_proposals(
    proposals: list[_WorkingProposal],
    operation: ExtractionRepairOperation,
    *,
    positioned_by_observation: Mapping[str, tuple[_PositionedEvidence, ...]],
    document_id: str,
    segment_id: str | None,
    source_document: str,
) -> None:
    """Apply one already validated operation to private fusion-input copies."""

    if operation.operation == "add_candidate":
        proposals.append(
            _repair_proposal(
                operation.operation_id,
                operation.proposed_candidates[0],
                positioned_by_observation=positioned_by_observation,
                document_id=document_id,
                segment_id=segment_id,
                source_document=source_document,
            )
        )
        return

    target_index = _selected_target_index(proposals, operation.target_candidate_id or "")
    if operation.operation in {"replace_candidate_value", "mark_not_found"}:
        candidate = proposals[target_index].candidate.model_copy(deep=True)
        _set_candidate_field(
            candidate,
            operation.field_key or "",
            None if operation.operation == "mark_not_found" else operation.proposed_value,
        )
        candidate.strategy_name = TARGETED_REPAIR_STRATEGY
        candidate.strategy_reason = "source_cited_targeted_repair"
        candidate.requires_confirmation = True
        proposals[target_index].candidate = candidate
        proposals[target_index].strategy_name = TARGETED_REPAIR_STRATEGY
        return

    remove_ids = {operation.target_candidate_id or "", *operation.related_candidate_ids}
    remove_indexes = {
        index for candidate_id in remove_ids for index in [_selected_target_index(proposals, candidate_id)]
    }
    retained = [item for index, item in enumerate(proposals) if index not in remove_indexes]
    for payload_index, payload in enumerate(operation.proposed_candidates, 1):
        retained.append(
            _repair_proposal(
                f"{operation.operation_id}-{payload_index}",
                payload,
                positioned_by_observation=positioned_by_observation,
                document_id=document_id,
                segment_id=segment_id,
                source_document=source_document,
            )
        )
    proposals[:] = retained


def _selected_target_index(proposals: Sequence[_WorkingProposal], target_id: str) -> int:
    indexes = [
        index
        for index, item in enumerate(proposals)
        if item.selected and (target_id == item.candidate.candidate_id or target_id in item.output_candidate_ids)
    ]
    if len(indexes) != 1:
        raise LookupError("repair target does not resolve to one selected fusion input")
    return indexes[0]


def _repair_proposal(
    input_id: str,
    payload: ExtractionRepairCandidatePayload,
    *,
    positioned_by_observation: Mapping[str, tuple[_PositionedEvidence, ...]],
    document_id: str,
    segment_id: str | None,
    source_document: str,
) -> _WorkingProposal:
    candidate = _candidate_from_payload(
        payload,
        positioned_by_observation=positioned_by_observation,
        document_id=document_id,
        segment_id=segment_id,
        source_document=source_document,
    )
    return _WorkingProposal(
        input_candidate_id=f"repair-{input_id}",
        source_kind="schema_agent",
        strategy_name=TARGETED_REPAIR_STRATEGY,
        alias="",
        candidate=candidate,
        selected=True,
        output_candidate_ids=(),
    )


def _candidate_from_payload(
    payload: ExtractionRepairCandidatePayload,
    *,
    positioned_by_observation: Mapping[str, tuple[_PositionedEvidence, ...]],
    document_id: str,
    segment_id: str | None,
    source_document: str,
) -> GoodsLineCandidate:
    positioned = [
        item for observation_id in payload.source_observation_ids for item in positioned_by_observation[observation_id]
    ]
    identity = positioned[0].identity
    currency = (payload.currency or "").upper()
    exact_quantity = _parse_exact(payload.quantity)
    exact_unit_price = _parse_exact(payload.unit_price, currency=currency or None)
    exact_value = _parse_exact(payload.line_value, currency=currency or None)
    provenance = EvidenceProvenance(
        source_document=source_document,
        source_document_id=document_id,
        source_segment_id=segment_id or "",
        source_type="targeted_repair_schema_agent",
        field_path="goods",
        page_id=identity.page_id or "",
        page_number=identity.page_number,
        table_id=identity.table_id,
        row_number=identity.row_number,
        cell_ids=list(identity.cell_ids),
        observation_ids=list(payload.source_observation_ids),
        confidence=payload.confidence,
    )
    return GoodsLineCandidate(
        description=payload.description,
        quantity=float(exact_quantity.value) if exact_quantity is not None else None,
        exact_quantity=exact_quantity,
        unit=payload.unit,
        unit_price_unit=payload.unit_price_unit,
        unit_price=float(exact_unit_price.value) if exact_unit_price is not None else None,
        exact_unit_price=exact_unit_price,
        value=float(exact_value.value) if exact_value is not None else None,
        exact_value=exact_value,
        currency=currency,
        origin_country=(payload.origin_country or None),
        confidence=payload.confidence,
        provenance=[provenance],
        observation_ids=list(payload.source_observation_ids),
        requires_confirmation=True,
        strategy_name=TARGETED_REPAIR_STRATEGY,
        strategy_reason="source_cited_targeted_repair",
    )


def _parse_exact(value: str | None, *, currency: str | None = None) -> ExactCustomsNumber | None:
    if value is None:
        return None
    exact = ExactCustomsNumber.parse(value, locale="en", currency=currency)
    if exact.value is None or exact.ambiguous or exact.requires_review:
        raise ValueError("repair number is not exact")
    return exact


def _set_candidate_field(
    candidate: GoodsLineCandidate,
    field_key: str,
    raw_value: str | None,
) -> None:
    """Set one allowlisted field while keeping exact and legacy views aligned."""

    if field_key == "description":
        if raw_value is None:
            raise ValueError("description cannot be marked not found")
        candidate.description = raw_value
    elif field_key == "quantity":
        exact = _parse_exact(raw_value)
        candidate.exact_quantity = exact
        candidate.quantity = float(exact.value) if exact is not None else None
    elif field_key == "unit":
        candidate.unit = raw_value
    elif field_key == "unit_price_unit":
        candidate.unit_price_unit = raw_value
    elif field_key == "unit_price":
        exact = _parse_exact(raw_value, currency=candidate.currency or None)
        candidate.exact_unit_price = exact
        candidate.unit_price = float(exact.value) if exact is not None else None
        candidate.unit_price_origin = FieldValueOrigin.PRINTED if exact is not None else FieldValueOrigin.MISSING
    elif field_key == "line_value":
        exact = _parse_exact(raw_value, currency=candidate.currency or None)
        candidate.exact_value = exact
        candidate.value = float(exact.value) if exact is not None else None
    elif field_key == "currency":
        candidate.currency = (raw_value or "").upper()
    elif field_key == "origin_country":
        candidate.origin_country = raw_value
    else:
        raise ValueError("unsupported repair field")


def _proposal_batches(proposals: Sequence[_WorkingProposal]) -> list[InvoiceLineCandidateBatch]:
    return [
        InvoiceLineCandidateBatch(
            source_kind=item.source_kind,
            strategy_name=item.strategy_name,
            candidates=[item.candidate.model_copy(deep=True)],
            candidate_identity_aliases=[item.alias] if item.alias else [],
        )
        for item in proposals
    ]


def _projected_explicit_not_found_keys(
    baseline_keys: Sequence[str],
    *,
    candidates: Sequence[GoodsLineCandidate],
    operations: Sequence[ExtractionRepairOperation],
    accepted_operation_ids: set[str],
) -> tuple[str, ...]:
    """Resolve explicit not-found commands into canonical evaluator input keys."""

    candidate_ids = {candidate.candidate_id for candidate in candidates}
    explicit_keys = [
        key
        for key in baseline_keys
        if any(key.startswith(f"line_items[{candidate_id}].") for candidate_id in candidate_ids)
    ]
    for operation in operations:
        if operation.operation_id not in accepted_operation_ids or operation.operation != "mark_not_found":
            continue
        target = operation.target_candidate_id or ""
        if target not in candidate_ids:
            cited = set(operation.source_observation_ids)
            matches = [candidate.candidate_id for candidate in candidates if cited & set(candidate.observation_ids)]
            if len(matches) != 1:
                raise ValueError("mark-not-found target does not resolve after fusion")
            target = matches[0]
        key = f"line_items[{target}].{operation.field_key}"
        if key not in explicit_keys:
            explicit_keys.append(key)
    return tuple(explicit_keys)


def _operation_semantic_digest(operation: ExtractionRepairOperation) -> str:
    payload = operation.model_dump(mode="json", exclude={"operation_id"})
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _operation_rejection(
    operation: ExtractionRepairOperation,
    reason_code: str,
) -> ExtractionRepairRejection:
    target_ids = tuple(
        dict.fromkeys(item for item in (operation.target_candidate_id, *operation.related_candidate_ids) if item)
    )
    return ExtractionRepairRejection(
        operation_id=_opaque_repair_reference(
            "repair-op",
            operation.operation_id,
        ),
        operation=operation.operation,
        reason_code=reason_code,
        target_candidate_ids=tuple(
            _opaque_repair_reference("repair-candidate", candidate_id) for candidate_id in target_ids
        ),
        source_observation_ids=tuple(
            _opaque_repair_reference("repair-observation", observation_id)
            for observation_id in operation.source_observation_ids
        ),
    )


def _opaque_repair_reference(namespace: str, value: str) -> str:
    """Return a safe stable reference without persisting provider-controlled IDs."""

    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]
    return f"{namespace}-{digest}"
