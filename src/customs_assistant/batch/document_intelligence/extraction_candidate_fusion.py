"""Deterministic, source-row-first fusion for invoice line proposals."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING

from customs_assistant.batch.document_intelligence.models import (
    DETERMINISTIC_ROW_DISPOSITION_PROOF_VERSION,
    ExtractionCoverageReport,
    ExtractionRowInventoryItem,
    ExtractionRunStatus,
    GoodsLineCandidate,
    InvoiceLineCandidateAlternative,
    InvoiceLineCandidateBatch,
    InvoiceLineCandidateFusionResult,
    InvoiceLineCandidateSourceKind,
    InvoiceLineExtractionResult,
    InvoiceLineExtractionState,
    InvoiceLineFusionInput,
    InvoiceLineMergeDiagnostic,
    InvoiceLineStrategyAttempt,
    stamp_goods_candidate_source_identity,
)
from customs_assistant.core.models import EvidenceProvenance
from customs_assistant.core.observations import (
    ExactCustomsNumber,
    ExtractionSourceRowIdentity,
    build_extraction_candidate_id,
    build_extraction_observation_id,
    build_extraction_source_row_id,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

FUSION_POLICY_VERSION = "invoice-candidate-fusion.v1"

_PROVEN_SOURCE_ROW_EXCLUSION_CODES = frozenset(
    {
        "blank_row",
        "column_header",
        "credit_row",
        "duplicate_parser_representation",
        "non_goods_packaging_note",
        "repeated_table_header",
        "separator_row",
        "subtotal_row",
        "table_header",
        "table_separator",
        "total_row",
    }
)


def exclude_proven_non_goods_candidates(
    strategy_batches: Sequence[InvoiceLineCandidateBatch],
    source_row_inventory: Sequence[ExtractionRowInventoryItem],
) -> list[InvoiceLineCandidateBatch]:
    """Remove candidate proposals anchored to rows proven as non-goods.

    The source inventory remains intact for audit and coverage. Only candidate
    proposals that cite an observation owned by a proven excluded row are
    filtered before fusion.
    """

    excluded_observations = {
        observation_id
        for row in source_row_inventory
        if row.disposition == "excluded"
        for observation_id in row.source_observation_ids
    }
    if not excluded_observations:
        return [batch.model_copy(deep=True) for batch in strategy_batches]
    filtered_batches: list[InvoiceLineCandidateBatch] = []
    for batch in strategy_batches:
        candidates = [
            candidate.model_copy(deep=True)
            for candidate in batch.candidates
            if not excluded_observations.intersection(
                [
                    *candidate.observation_ids,
                    *(
                        observation_id
                        for provenance in candidate.provenance
                        for observation_id in provenance.observation_ids
                    ),
                ]
            )
        ]
        filtered_batches.append(batch.model_copy(update={"candidates": candidates}))
    return filtered_batches

# These gaps describe the output of the deterministic coverage evaluator, not
# independent source evidence.  A replay must derive them again from the
# current candidates/inventory so a reviewer correction can clear a stale
# precision, confirmation, arithmetic, currency, or total failure.
EVALUATOR_RECOMPUTABLE_GAP_CODES = frozenset(
    {
        "candidate_confirmation_required",
        "candidate_inventory_ownership_conflict",
        "candidate_material_conflict",
        "candidate_source_anchor_missing",
        "candidate_verification_ambiguous",
        "candidate_verification_disputed",
        "candidate_verification_missing",
        "coverage_recompute_required",
        "currency_check_failed",
        "currency_reconciliation_failed",
        "duplicate_identity_unproven",
        "exact_number_source_precision_unverified",
        "invoice_declared_subtotal_currency_conflict",
        "invoice_declared_subtotal_currency_unsupported",
        "invoice_declared_subtotal_not_authoritative",
        "invoice_declared_total_currency_conflict",
        "invoice_declared_total_currency_unsupported",
        "invoice_declared_total_not_authoritative",
        "invoice_line_material_field_missing",
        "invoice_line_material_measure_missing",
        "invoice_line_number_source_precision_unverified",
        "invoice_rows_missing",
        "invoice_total_adjustment_currency_conflict",
        "invoice_total_adjustment_currency_unsupported",
        "invoice_total_adjustment_not_authoritative",
        "invoice_total_adjustment_sign_ambiguous",
        "invoice_total_freight_adjustment_not_permitted",
        "invoice_total_insurance_adjustment_not_permitted",
        "invoice_total_missing_for_reconciliation",
        "invoice_total_source_precision_unverified",
        "invoice_total_tax_adjustment_not_permitted",
        "invoice_total_unreconciled",
        "invoice_transaction_currency_unsupported",
        "legacy_invoice_coverage_not_recomputed",
        "line_total_check_failed",
        "negative_invoice_row_not_allowed",
        "prior_line_total_check_failed",
        "quantity_price_check_failed",
        "quantity_price_reconciliation_failed",
        "source_anchor_missing",
        "source_row_candidate_missing",
        "source_row_exclusion_candidate_present",
        "source_row_exclusion_unproven",
        "source_row_unresolved",
        "unit_price_calculated_requires_confirmation",
        "unit_price_inferred_requires_confirmation",
    }
)

_SOURCE_PRIORITY: dict[InvoiceLineCandidateSourceKind, int] = {
    "reviewer": 500,
    "layout": 400,
    "deterministic": 300,
    "schema_agent": 200,
    "unknown": 100,
}
_MATERIAL_FIELDS = (
    "description",
    "quantity",
    "unit",
    "unit_price",
    "value",
    "currency",
    "origin_country",
)


def filter_recomputable_invoice_coverage_gaps(
    gaps: Sequence[str],
) -> list[str]:
    """Return non-evaluator gaps in stable first-seen order.

    Inputs may contain historical display strings, so the same normalization
    used at the evaluator boundary is applied before ownership is checked.
    Strategy-attempt failures and the candidate-only review marker are also
    transient orchestration state rather than durable coverage evidence.
    """

    retained: list[str] = []
    for raw_gap in gaps:
        normalized = re.sub(r"[^a-z0-9]+", "_", raw_gap.casefold()).strip("_")
        if (
            not normalized
            or normalized in EVALUATOR_RECOMPUTABLE_GAP_CODES
            or normalized == "candidate_review_required"
            or normalized.startswith("strategy_failed_")
        ):
            continue
        retained.append(normalized)
    return list(dict.fromkeys(retained))


def canonicalize_invoice_coverage_replay_candidates(
    candidates: Sequence[GoodsLineCandidate],
    *,
    prior_coverages: Sequence[ExtractionCoverageReport] = (),
) -> list[GoodsLineCandidate]:
    """Remove only confirmation state previously synthesized by coverage.

    The evaluator sets ``requires_confirmation`` when it calculates or infers a
    unit price.  Feeding that output back as fresh input would otherwise add a
    new generic candidate-confirmation issue on the next pass.  Prior issue
    provenance lets the integration boundary distinguish that synthesized flag
    from an independently supplied candidate confirmation requirement.
    """

    derived_confirmation_ids = {
        candidate_id
        for coverage in prior_coverages
        for issue in coverage.issues
        if issue.code
        in {
            "unit_price_calculated_requires_confirmation",
            "unit_price_inferred_requires_confirmation",
        }
        for candidate_id in issue.affected_candidate_ids
    }
    independent_confirmation_ids = {
        candidate_id
        for coverage in prior_coverages
        for issue in coverage.issues
        if issue.code == "candidate_confirmation_required"
        for candidate_id in issue.affected_candidate_ids
    }
    canonical: list[GoodsLineCandidate] = []
    for candidate in candidates:
        copied = candidate.model_copy(deep=True)
        if (
            copied.candidate_id in derived_confirmation_ids
            and copied.candidate_id not in independent_confirmation_ids
            and copied.unit_price_origin.value in {"calculated", "inferred"}
        ):
            copied.requires_confirmation = False
        canonical.append(copied)
    return canonical


@dataclass
class _PreparedProposal:
    """Internal normalized proposal used by the pure fusion pass."""

    input_candidate_id: str
    source_kind: InvoiceLineCandidateSourceKind
    strategy_name: str
    source_priority: int
    source_row_id: str
    source_identity_alias_id: str
    group_key: str
    source_identity: ExtractionSourceRowIdentity | None
    candidate: GoodsLineCandidate


def fuse_invoice_line_candidates(
    strategy_batches: Sequence[InvoiceLineCandidateBatch],
    *,
    document_id: str,
    segment_id: str | None = None,
    source_text: str = "",
) -> InvoiceLineCandidateFusionResult:
    """Fuse source-tagged invoice proposals without deciding completeness.

    Physical source coordinates are the primary identity. Exact material values
    are used only to reconcile proposals for the same source row, or as a
    conservative secondary identity when every source coordinate is absent.
    Conflicts are retained as typed alternatives and never silently overwrite a
    higher-priority deterministic proposal.

    Args:
        strategy_batches: Candidate batches from deterministic, layout, model,
            or reviewer strategies.
        document_id: Authoritative document identity for this fusion scope.
        segment_id: Optional authoritative invoice segment identity.
        source_text: Complete OCR text for this scope, never a truncated prompt.

    Returns:
        Coverage-neutral selected rows, alternatives, and merge diagnostics.
    """

    prepared = _prepare_proposals(
        strategy_batches,
        document_id=document_id,
        segment_id=segment_id,
        source_text=source_text,
    )
    grouped: dict[str, list[_PreparedProposal]] = defaultdict(list)
    for proposal in prepared:
        grouped[proposal.group_key].append(proposal)

    selected_rows: list[tuple[str, GoodsLineCandidate, list[str], str]] = []
    alternatives: list[InvoiceLineCandidateAlternative] = []
    diagnostics: list[InvoiceLineMergeDiagnostic] = []
    input_records: dict[str, InvoiceLineFusionInput] = {
        proposal.input_candidate_id: InvoiceLineFusionInput(
            input_candidate_id=proposal.input_candidate_id,
            source_kind=proposal.source_kind,
            strategy_name=proposal.strategy_name,
            source_row_id=proposal.source_row_id,
            source_identity_alias_id=proposal.source_identity_alias_id,
            source_priority=proposal.source_priority,
            candidate=proposal.candidate.model_copy(deep=True),
        )
        for proposal in prepared
    }

    for group_key in sorted(grouped):
        proposals = sorted(grouped[group_key], key=_proposal_selection_key)
        selected_proposal = proposals[0]
        group_source_row_ids = tuple(
            sorted(
                {
                    proposal.source_row_id
                    for proposal in proposals
                    if proposal.source_row_id
                }
            )
        )
        selected = selected_proposal.candidate.model_copy(deep=True)
        selected.strategy_name = selected_proposal.strategy_name
        selected_input_ids = [selected_proposal.input_candidate_id]
        output_candidate_id = _apply_source_identity(
            selected,
            selected_proposal.source_identity,
            document_id=document_id,
            segment_id=segment_id,
        )
        if selected_proposal.source_identity is None:
            output_candidate_id = _stable_id(
                "candidate",
                {"fusion_group": group_key},
            )
            selected.candidate_id = output_candidate_id
        input_records[selected_proposal.input_candidate_id] = input_records[
            selected_proposal.input_candidate_id
        ].model_copy(
            update={
                "disposition": "selected",
                "output_candidate_ids": ((output_candidate_id,) if output_candidate_id else ()),
            }
        )
        group_alternative_links: list[tuple[int, int]] = []

        for proposal in proposals[1:]:
            conflicts = _material_conflicts(selected, proposal.candidate)
            diagnostic_inputs = tuple(sorted([*selected_input_ids, proposal.input_candidate_id]))
            if conflicts:
                selected.requires_confirmation = True
                alternative_candidate = proposal.candidate.model_copy(deep=True)
                alternative_candidate.strategy_name = proposal.strategy_name
                alternative_candidate.requires_confirmation = True
                alternative_output_id = _apply_source_identity(
                    alternative_candidate,
                    proposal.source_identity,
                    document_id=document_id,
                    segment_id=segment_id,
                )
                selected_output_id = output_candidate_id or alternative_output_id
                alternative_id = _stable_id(
                    "line-alternative",
                    {
                        "input_candidate_id": proposal.input_candidate_id,
                        "selected_candidate_id": selected_output_id,
                        "conflicting_fields": conflicts,
                    },
                )
                alternatives.append(
                    InvoiceLineCandidateAlternative(
                        alternative_id=alternative_id,
                        selected_candidate_id=selected_output_id,
                        input_candidate_id=proposal.input_candidate_id,
                        candidate=alternative_candidate,
                        conflicting_fields=tuple(conflicts),
                    )
                )
                input_records[proposal.input_candidate_id] = input_records[
                    proposal.input_candidate_id
                ].model_copy(
                    update={
                        "disposition": "alternative",
                        "output_candidate_ids": ((selected_output_id,) if selected_output_id else ()),
                    }
                )
                diagnostics.append(
                    InvoiceLineMergeDiagnostic(
                        action="unresolved_conflict",
                        strategy_name=proposal.strategy_name,
                        candidate_key=proposal.source_row_id or group_key,
                        reason="Conflicting material values were preserved as a review alternative.",
                        input_candidate_ids=diagnostic_inputs,
                        output_candidate_ids=((selected_output_id,) if selected_output_id else ()),
                        source_row_ids=group_source_row_ids,
                        conflict_fields=tuple(conflicts),
                        fusion_policy_version=FUSION_POLICY_VERSION,
                    )
                )
                group_alternative_links.append(
                    (len(alternatives) - 1, len(diagnostics) - 1)
                )
                continue

            filled_fields = _merge_complementary_candidate(selected, proposal.candidate)
            _merge_candidate_history(selected, proposal.candidate)
            selected_input_ids.append(proposal.input_candidate_id)
            disposition = "merged" if filled_fields else "duplicate"
            input_records[proposal.input_candidate_id] = input_records[
                proposal.input_candidate_id
            ].model_copy(
                update={
                    "disposition": disposition,
                    "output_candidate_ids": ((output_candidate_id,) if output_candidate_id else ()),
                }
            )
            diagnostics.append(
                InvoiceLineMergeDiagnostic(
                    action="merged" if filled_fields else "deduped",
                    strategy_name=proposal.strategy_name,
                    candidate_key=proposal.source_row_id or group_key,
                    reason=(
                        "Missing material fields were filled without overwriting an existing value."
                        if filled_fields
                        else "An equivalent proposal for the same source row was de-duplicated."
                    ),
                    input_candidate_ids=diagnostic_inputs,
                    output_candidate_ids=((output_candidate_id,) if output_candidate_id else ()),
                    source_row_ids=group_source_row_ids,
                    fusion_policy_version=FUSION_POLICY_VERSION,
                )
            )

        for alternative_index, diagnostic_index in group_alternative_links:
            alternative = alternatives[alternative_index]
            final_conflicts = tuple(
                _material_conflicts(selected, alternative.candidate)
            )
            final_alternative_id = _stable_id(
                "line-alternative",
                {
                    "input_candidate_id": alternative.input_candidate_id,
                    "selected_candidate_id": alternative.selected_candidate_id,
                    "conflicting_fields": final_conflicts,
                },
            )
            alternatives[alternative_index] = alternative.model_copy(
                update={
                    "alternative_id": final_alternative_id,
                    "conflicting_fields": final_conflicts,
                }
            )
            diagnostics[diagnostic_index] = diagnostics[
                diagnostic_index
            ].model_copy(
                update={
                    "input_candidate_ids": tuple(
                        sorted(
                            {
                                *selected_input_ids,
                                alternative.input_candidate_id,
                            }
                        )
                    ),
                    "conflict_fields": final_conflicts,
                }
            )

        replacement_alias = selected_proposal.source_identity_alias_id
        replaced_inputs = [
            proposal
            for proposal in proposals[1:]
            if replacement_alias
            and (
                proposal.source_identity_alias_id == replacement_alias
                or proposal.candidate.candidate_id == replacement_alias
            )
            and selected_proposal.source_priority > proposal.source_priority
        ]
        if (
            replacement_alias
            and output_candidate_id
            and replaced_inputs
            and any(
                item.source_row_id != selected_proposal.source_row_id
                for item in replaced_inputs
            )
        ):
            diagnostics.append(
                InvoiceLineMergeDiagnostic(
                    action="replaced",
                    strategy_name=selected_proposal.strategy_name,
                    description=selected.description,
                    candidate_key=output_candidate_id,
                    reason=(
                        "A higher-priority positioned representation replaced the "
                        "previously selected source-row representation."
                    ),
                    input_candidate_ids=tuple(
                        sorted(
                            {
                                selected_proposal.input_candidate_id,
                                *(item.input_candidate_id for item in replaced_inputs),
                            }
                        )
                    ),
                    output_candidate_ids=(output_candidate_id,),
                    source_row_ids=group_source_row_ids,
                    fusion_policy_version=FUSION_POLICY_VERSION,
                )
            )

        _canonicalize_candidate_history(selected)
        _apply_source_identity(
            selected,
            selected_proposal.source_identity,
            document_id=document_id,
            segment_id=segment_id,
        )
        selected_rows.append((group_key, selected, selected_input_ids, selected_proposal.source_row_id))

    selected_rows.sort(key=lambda item: _selected_row_sort_key(item[0], item[1]))
    candidates = [item[1] for item in selected_rows]
    diagnostics.extend(_distinct_source_split_diagnostics(selected_rows, input_records))
    diagnostics.sort(key=_diagnostic_sort_key)
    alternatives.sort(
        key=lambda item: (
            item.selected_candidate_id,
            item.alternative_id,
            item.input_candidate_id,
        )
    )
    fusion_inputs = sorted(
        (
            item.model_copy(
                update={
                    "source_identity_alias_id": (
                        item.output_candidate_ids[0]
                        if len(item.output_candidate_ids) == 1
                        else item.source_identity_alias_id
                    )
                }
            )
            for item in input_records.values()
        ),
        key=lambda item: (
            item.source_row_id,
            -item.source_priority,
            item.strategy_name,
            item.input_candidate_id,
        ),
    )
    failed_strategy_names = sorted(
        {
            batch.strategy_name
            for batch in strategy_batches
            if batch.status == "failed"
        }
    )
    gaps = [f"strategy_failed:{name}" for name in failed_strategy_names]
    if alternatives:
        gaps.append("candidate_material_conflict")
    gaps.append("coverage_recompute_required")
    return InvoiceLineCandidateFusionResult(
        fusion_policy_version=FUSION_POLICY_VERSION,
        candidates=candidates,
        fusion_inputs=fusion_inputs,
        candidate_alternatives=alternatives,
        merge_diagnostics=diagnostics,
        failed_strategy_names=failed_strategy_names,
        unresolved_gap_codes=list(dict.fromkeys(gaps)),
    )


def build_coverage_neutral_invoice_extraction(
    prior: InvoiceLineExtractionResult,
    fusion: InvoiceLineCandidateFusionResult,
    *,
    document_id: str,
    segment_id: str | None,
    input_artifact_ids: Sequence[str] = (),
    source_row_inventory: Sequence[ExtractionRowInventoryItem] = (),
) -> InvoiceLineExtractionResult:
    """Persist fused candidates while leaving coverage explicitly unevaluated.

    EXTRACT-005 owns candidate identity and conflict preservation only. This
    builder deliberately emits a review state and a failed completeness flag;
    EXTRACT-006 is the sole later authority for coverage recomputation.

    Args:
        prior: Previous deterministic invoice extraction contract.
        fusion: Coverage-neutral candidate fusion output.
        document_id: Authoritative document identity for selected rows.
        segment_id: Optional invoice segment identity.
        input_artifact_ids: Additional OCR/evidence artifacts used by fusion.

    Returns:
        Current invoice extraction contract blocked from completeness.
    """

    candidates = [candidate.model_copy(deep=True) for candidate in fusion.candidates]
    row_inventory: list[ExtractionRowInventoryItem] = []
    inferred_sequences: set[int] = set()
    candidate_id_map: dict[str, str] = {}
    for source_sequence, candidate in enumerate(candidates, 1):
        old_candidate_id = candidate.candidate_id
        if not candidate.provenance:
            candidate.provenance = [
                EvidenceProvenance(
                    source_document_id=document_id,
                    source_segment_id=segment_id or "",
                    source_type="fusion_row_sequence",
                    field_path="goods.description",
                    line_number=source_sequence,
                    source_region="fusion-inferred-row-sequence",
                    confidence=candidate.confidence,
                )
            ]
            inferred_sequences.add(source_sequence)
        elif not any(
            provenance.row_number is not None
            or provenance.line_number is not None
            or bool(provenance.cell_ids)
            for provenance in candidate.provenance
        ):
            candidate.provenance[0].line_number = source_sequence
            candidate.provenance[0].source_region = "fusion-inferred-row-sequence"
            inferred_sequences.add(source_sequence)
        for provenance in candidate.provenance:
            provenance.source_document_id = document_id
            if segment_id:
                provenance.source_segment_id = segment_id
        inventory_item = stamp_goods_candidate_source_identity(
            candidate,
            document_id=document_id,
            segment_id=segment_id,
            source_sequence=source_sequence,
            force_recompute=True,
        )
        if inventory_item is None:
            raise ValueError("fused invoice candidate lacks a stable source row")
        if source_sequence in inferred_sequences:
            inventory_item = inventory_item.model_copy(
                update={"reason_codes": ("source_row_anchor_inferred",)}
            )
        row_inventory.append(inventory_item)
        if old_candidate_id:
            candidate_id_map[old_candidate_id] = candidate.candidate_id

    if source_row_inventory:
        row_inventory = _preserve_source_row_inventory(
            generated=row_inventory,
            supplied=source_row_inventory,
            candidate_id_map=candidate_id_map,
        )

    fusion_inputs = [
        item.model_copy(
            deep=True,
            update={
                "output_candidate_ids": tuple(
                    candidate_id_map.get(candidate_id, candidate_id)
                    for candidate_id in item.output_candidate_ids
                )
            },
        )
        for item in fusion.fusion_inputs
    ]
    candidate_alternatives = [
        item.model_copy(
            deep=True,
            update={
                "selected_candidate_id": candidate_id_map.get(
                    item.selected_candidate_id,
                    item.selected_candidate_id,
                )
            },
        )
        for item in fusion.candidate_alternatives
    ]
    merge_diagnostics = [
        item.model_copy(
            deep=True,
            update={
                "output_candidate_ids": tuple(
                    candidate_id_map.get(candidate_id, candidate_id)
                    for candidate_id in item.output_candidate_ids
                )
            },
        )
        for item in fusion.merge_diagnostics
    ]

    requested_keys, not_found_keys = _candidate_field_accounting(candidates)
    unresolved_keys: list[str] = []
    if not candidates:
        requested_keys = ["line_items[*].description"]
        not_found_keys = []
        unresolved_keys = ["line_items[*].description"]
    elif inferred_sequences:
        unresolved_keys = [
            f"line_items[{candidate.candidate_id}].source_anchor"
            for sequence, candidate in enumerate(candidates, 1)
            if sequence in inferred_sequences
        ]
        requested_keys.extend(unresolved_keys)

    gaps = list(
        dict.fromkeys(
            [
                *prior.unresolved_gaps,
                *prior.coverage.unresolved_gap_codes,
                *fusion.unresolved_gap_codes,
                *(("candidate_source_anchor_missing",) if inferred_sequences else ()),
                *(
                    ("source_row_exclusion_candidate_present",)
                    if any(
                        item.disposition == "excluded" and item.candidate_ids
                        for item in row_inventory
                    )
                    else ()
                ),
            ]
        )
    )
    state = (
        InvoiceLineExtractionState.AMBIGUOUS_NEEDS_REVIEW
        if candidates and inferred_sequences
        else InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY
        if candidates
        else InvoiceLineExtractionState.BLOCKED
    )
    status = (
        ExtractionRunStatus.NEEDS_REVIEW
        if candidates
        else ExtractionRunStatus.BLOCKED
    )
    candidate_ids = [candidate.candidate_id for candidate in candidates]
    observation_ids = list(
        dict.fromkeys(
            [
                *(
                    observation_id
                    for item in row_inventory
                    for observation_id in item.source_observation_ids
                ),
                *(
                    observation_id
                    for candidate in candidates
                    for observation_id in candidate.observation_ids
                ),
            ]
        )
    )
    accepted_candidate_ids = [
        candidate_id
        for item in row_inventory
        if item.disposition == "accepted"
        for candidate_id in item.candidate_ids
    ]
    duplicate_candidate_ids = [
        candidate_id
        for item in row_inventory
        if item.disposition == "duplicate"
        for candidate_id in item.candidate_ids
    ]
    schema_inputs = [
        item for item in fusion_inputs if item.source_kind == "schema_agent"
    ]
    schema_rejected = sum(item.disposition == "duplicate" for item in schema_inputs)
    strategy_attempts = [
        attempt.model_copy(deep=True)
        for attempt in prior.strategy_attempts
        if attempt.strategy_name != "schema_agent_candidate_fusion"
    ]
    if schema_inputs:
        strategy_attempts.append(
            InvoiceLineStrategyAttempt(
                strategy_name="schema_agent_candidate_fusion",
                status=(
                    "accepted"
                    if len(schema_inputs) > schema_rejected
                    else "rejected"
                ),
                candidate_count=len(schema_inputs),
                accepted_count=len(schema_inputs) - schema_rejected,
                rejected_count=schema_rejected,
                reason="Schema-agent proposals were fused into the review candidate layer.",
            )
        )
    coverage = ExtractionCoverageReport(
        legacy_shadow=prior.coverage.legacy_shadow,
        status=status,
        line_state=state,
        invoice_signal_count=prior.coverage.invoice_signal_count,
        source_table_count=prior.coverage.source_table_count,
        source_row_signal_count=len(row_inventory),
        candidate_row_count=len(candidate_ids),
        accepted_row_count=len(accepted_candidate_ids),
        duplicate_candidate_count=len(duplicate_candidate_ids),
        material_field_missing=[] if candidates else ["line_items"],
        unresolved_gap_codes=gaps,
        quantity_price_checks_passed=None,
        line_total_check_passed=None,
        currency_check_passed=None,
        source_anchor_check_passed=bool(candidates) and not inferred_sequences,
        candidate_row_ids=candidate_ids,
        accepted_candidate_ids=accepted_candidate_ids,
        duplicate_candidate_ids=duplicate_candidate_ids,
        input_observation_ids=observation_ids,
    )
    return InvoiceLineExtractionResult(
        schema_version="invoice_line_extraction_result.v2",
        document_id=document_id,
        segment_id=segment_id,
        input_artifact_ids=list(
            dict.fromkeys([*prior.input_artifact_ids, *input_artifact_ids])
        ),
        input_observation_ids=observation_ids,
        extractor_profile_version=prior.extractor_profile_version,
        status=status,
        coverage=coverage,
        requested_keys=list(dict.fromkeys(requested_keys)),
        not_found_keys=list(dict.fromkeys(not_found_keys)),
        unresolved_keys=list(dict.fromkeys(unresolved_keys)),
        row_inventory=row_inventory,
        candidates=candidates,
        tables=[table.model_copy(deep=True) for table in prior.tables],
        warnings=[
            warning
            for warning in prior.warnings
            if candidates or warning != "no_invoice_lines_extracted"
        ],
        strategy_attempts=strategy_attempts,
        merge_diagnostics=merge_diagnostics,
        fusion_policy_version=fusion.fusion_policy_version,
        fusion_inputs=fusion_inputs,
        candidate_alternatives=candidate_alternatives,
        state=state,
        coverage_invariants_passed=False,
        unresolved_gaps=gaps,
        coverage_inputs=prior.coverage_inputs.model_copy(deep=True),
    )


def _preserve_source_row_inventory(
    *,
    generated: Sequence[ExtractionRowInventoryItem],
    supplied: Sequence[ExtractionRowInventoryItem],
    candidate_id_map: dict[str, str],
) -> list[ExtractionRowInventoryItem]:
    """Retain excluded/unresolved evidence rows around fused candidates."""

    generated_by_row = {item.source_row_id: item for item in generated}
    generated_by_candidate = {
        candidate_id: item
        for item in generated
        for candidate_id in item.candidate_ids
    }
    known_candidates = set(generated_by_candidate)
    result: list[ExtractionRowInventoryItem] = []
    owned_candidates: set[str] = set()
    used_rows: set[str] = set()
    used_sequences: set[int] = set()
    for supplied_item in sorted(
        supplied,
        key=lambda item: (item.source_sequence, item.source_row_id),
    ):
        mapped_ids = tuple(
            dict.fromkeys(
                candidate_id_map.get(candidate_id, candidate_id)
                for candidate_id in supplied_item.candidate_ids
                if candidate_id_map.get(candidate_id, candidate_id)
                in known_candidates
            )
        )
        matched = generated_by_row.get(supplied_item.source_row_id)
        if matched is None:
            matched = next(
                (
                    generated_by_candidate[candidate_id]
                    for candidate_id in mapped_ids
                    if candidate_id in generated_by_candidate
                ),
                None,
            )
        if matched is not None:
            mapped_ids = matched.candidate_ids
            source_row_id = matched.source_row_id
            observation_ids = tuple(
                dict.fromkeys(
                    [
                        *supplied_item.source_observation_ids,
                        *matched.source_observation_ids,
                    ]
                )
            )
            disposition, reason_codes = _preserved_source_row_disposition(
                supplied_item,
                generated_disposition=matched.disposition,
            )
        else:
            source_row_id = supplied_item.source_row_id
            observation_ids = supplied_item.source_observation_ids
            disposition, reason_codes = _preserved_source_row_disposition(
                supplied_item,
                generated_disposition=None,
            )
            if disposition is None:
                continue
        mapped_ids = tuple(
            candidate_id
            for candidate_id in mapped_ids
            if candidate_id not in owned_candidates
        )
        if not mapped_ids and disposition in {"accepted", "duplicate"}:
            # Candidate-bearing rows are regenerated from the active fusion.
            # An unmapped prior accepted row is stale representation lineage,
            # not new unresolved source evidence.
            continue
        if source_row_id in used_rows:
            continue
        sequence = supplied_item.source_sequence
        if sequence in used_sequences:
            sequence = max(used_sequences, default=0) + 1
        result.append(
            supplied_item.model_copy(
                update={
                    "source_row_id": source_row_id,
                    "source_sequence": sequence,
                    "candidate_ids": mapped_ids,
                    "source_observation_ids": observation_ids,
                    "disposition": disposition,
                    "reason_codes": tuple(dict.fromkeys(reason_codes)),
                    "disposition_proof_origin": (
                        supplied_item.disposition_proof_origin
                        if disposition == "excluded"
                        else None
                    ),
                    "disposition_proof_version": (
                        supplied_item.disposition_proof_version
                        if disposition == "excluded"
                        else ""
                    ),
                },
                deep=True,
            )
        )
        owned_candidates.update(mapped_ids)
        used_rows.add(source_row_id)
        used_sequences.add(sequence)
    for generated_item in generated:
        missing_ids = tuple(
            candidate_id
            for candidate_id in generated_item.candidate_ids
            if candidate_id not in owned_candidates
        )
        if not missing_ids:
            continue
        sequence = generated_item.source_sequence
        if sequence in used_sequences:
            sequence = max(used_sequences, default=0) + 1
        result.append(
            generated_item.model_copy(
                update={"source_sequence": sequence, "candidate_ids": missing_ids},
                deep=True,
            )
        )
        owned_candidates.update(missing_ids)
        used_sequences.add(sequence)
    return sorted(result, key=lambda item: (item.source_sequence, item.source_row_id))


def _preserved_source_row_disposition(
    supplied_item: ExtractionRowInventoryItem,
    *,
    generated_disposition: str | None,
) -> tuple[str | None, list[str]]:
    """Return a conservative disposition for supplied source-row evidence."""

    reasons = list(supplied_item.reason_codes)
    if supplied_item.disposition in {"accepted", "duplicate"}:
        if generated_disposition is None:
            return None, reasons
        return generated_disposition, reasons
    if supplied_item.disposition == "unresolved":
        return "unresolved", reasons
    if _source_row_exclusion_is_proven(supplied_item):
        return "excluded", reasons
    reasons.append("unrecognized_exclusion_reason")
    return "unresolved", reasons


def _source_row_exclusion_is_proven(
    item: ExtractionRowInventoryItem,
) -> bool:
    """Return whether deterministic reason codes justify excluding a row."""

    return bool(
        item.disposition_proof_origin == "deterministic_source_semantics"
        and item.disposition_proof_version
        == DETERMINISTIC_ROW_DISPOSITION_PROOF_VERSION
        and _PROVEN_SOURCE_ROW_EXCLUSION_CODES & set(item.reason_codes)
    )


def invoice_line_candidate_replay_key(candidate: GoodsLineCandidate) -> str:
    """Return a semantic key for suppressing exact strategy replays."""

    normalized = candidate.model_copy(deep=True)
    normalized.candidate_id = ""
    normalized.observation_ids = []
    normalized.strategy_name = ""
    normalized.strategy_reason = ""
    for provenance in normalized.provenance:
        provenance.observation_ids = []
    payload = json.dumps(
        normalized.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _candidate_field_accounting(
    candidates: Sequence[GoodsLineCandidate],
) -> tuple[list[str], list[str]]:
    """Return complete selected/not-found accounting for fused rows."""

    requested: list[str] = []
    not_found: list[str] = []
    for candidate in candidates:
        prefix = f"line_items[{candidate.candidate_id}]"
        values = (
            ("description", candidate.description),
            (
                "quantity",
                candidate.exact_quantity.value
                if candidate.exact_quantity is not None
                else candidate.quantity,
            ),
            ("unit", candidate.unit),
            (
                "unit_price",
                candidate.exact_unit_price.value
                if candidate.exact_unit_price is not None
                else candidate.unit_price,
            ),
            (
                "line_value",
                candidate.exact_value.value
                if candidate.exact_value is not None
                else candidate.value,
            ),
            ("currency", candidate.currency),
            ("origin_country", candidate.origin_country),
        )
        for field_name, value in values:
            key = f"{prefix}.{field_name}"
            requested.append(key)
            if value is None or (isinstance(value, str) and not value.strip()):
                not_found.append(key)
    return requested, not_found


def _prepare_proposals(
    strategy_batches: Sequence[InvoiceLineCandidateBatch],
    *,
    document_id: str,
    segment_id: str | None,
    source_text: str = "",
) -> list[_PreparedProposal]:
    """Flatten and deterministically identify all available proposals."""

    raw: list[
        tuple[
            InvoiceLineCandidateSourceKind,
            str,
            int,
            ExtractionSourceRowIdentity | None,
            str,
            str,
            GoodsLineCandidate,
            str,
        ]
    ] = []
    for batch in strategy_batches:
        if batch.status == "failed":
            continue
        priority = _strategy_priority(batch.source_kind, batch.strategy_name)
        for candidate_index, candidate in enumerate(batch.candidates):
            normalized = candidate.model_copy(deep=True)
            normalized.strategy_name = batch.strategy_name
            if batch.reason and not normalized.strategy_reason:
                normalized.strategy_reason = batch.reason
            _canonicalize_candidate_history(normalized)
            _reconcile_metric_ton_decimal_quantity(normalized)
            identity = _candidate_source_identity(
                normalized,
                document_id=document_id,
                segment_id=segment_id,
            )
            source_row_id = (
                build_extraction_source_row_id(identity)
                if identity is not None
                else ""
            )
            material_key = _material_fingerprint(normalized)
            source_identity_alias_id = (
                batch.candidate_identity_aliases[candidate_index]
                if batch.candidate_identity_aliases
                else ""
            )
            raw.append(
                (
                    batch.source_kind,
                    batch.strategy_name,
                    priority,
                    identity,
                    source_row_id,
                    material_key,
                    normalized,
                    source_identity_alias_id,
                )
            )

    raw.sort(
        key=lambda item: (
            item[4],
            item[5],
            -item[2],
            item[0],
            item[1],
            item[7],
            _candidate_json(item[6]),
        )
    )
    occurrence_counts: Counter[tuple[str, str, str, str]] = Counter()
    identified: list[
        tuple[
            str,
            InvoiceLineCandidateSourceKind,
            str,
            int,
            ExtractionSourceRowIdentity | None,
            str,
            str,
            GoodsLineCandidate,
            str,
        ]
    ] = []
    for (
        source_kind,
        strategy_name,
        priority,
        identity,
        source_row_id,
        material_key,
        candidate,
        source_identity_alias_id,
    ) in raw:
        occurrence_key = (
            source_row_id or material_key,
            source_kind,
            strategy_name,
            _candidate_json(candidate),
        )
        occurrence_counts[occurrence_key] += 1
        occurrence = occurrence_counts[occurrence_key]
        proposal_payload = _proposal_payload(
            source_kind=source_kind,
            strategy_name=strategy_name,
            source_row_id=source_row_id,
            material_key=material_key,
            candidate=candidate,
        )
        if not source_row_id:
            proposal_payload["unpositioned_scope"] = _unpositioned_candidate_scope(
                candidate,
                document_id=document_id,
                segment_id=segment_id,
            )
        proposal_payload["occurrence"] = occurrence
        input_candidate_id = _stable_id("fusion-input", proposal_payload)
        identified.append(
            (
                input_candidate_id,
                source_kind,
                strategy_name,
                priority,
                identity,
                source_row_id,
                material_key,
                candidate,
                source_identity_alias_id,
            )
        )

    parents = list(range(len(identified)))

    def find(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    def union(left: int, right: int) -> None:
        left_root = find(left)
        right_root = find(right)
        if left_root != right_root:
            parents[max(left_root, right_root)] = min(left_root, right_root)

    indexes_by_source: dict[str, list[int]] = defaultdict(list)
    for index, item in enumerate(identified):
        if item[5]:
            indexes_by_source[item[5]].append(index)
    for indexes in indexes_by_source.values():
        for index in indexes[1:]:
            union(indexes[0], index)

    target_indexes_by_candidate_id: dict[str, list[int]] = defaultdict(list)
    for index, item in enumerate(identified):
        if item[7].candidate_id:
            target_indexes_by_candidate_id[item[7].candidate_id].append(index)
    alias_indexes: dict[str, list[int]] = defaultdict(list)
    for index, item in enumerate(identified):
        if item[8]:
            alias_indexes[item[8]].append(index)
    for alias_id, indexes in alias_indexes.items():
        targets = target_indexes_by_candidate_id.get(alias_id, [])
        target_source_rows = {
            identified[index][5] for index in targets if identified[index][5]
        }
        if len(target_source_rows) > 1:
            continue
        aligned = sorted(set([*targets, *indexes]))
        if len(aligned) < 2:
            continue
        for index in aligned[1:]:
            left_root = find(aligned[0])
            right_root = find(index)
            left_members = [
                member
                for member in range(len(identified))
                if find(member) == left_root
            ]
            right_members = [
                member
                for member in range(len(identified))
                if find(member) == right_root
            ]
            if all(
                _candidate_alias_scopes_compatible(
                    identified[left][7],
                    identified[right][7],
                    document_id=document_id,
                    segment_id=segment_id,
                )
                for left in left_members
                for right in right_members
            ):
                union(aligned[0], index)

    for indexes in duplicate_parser_view_groups(
        [item[7] for item in identified],
        strategies=[item[2] for item in identified],
        source_text=source_text,
    ):
        for index in indexes[1:]:
            union(indexes[0], index)

    for left_index in range(len(identified)):
        for right_index in range(left_index + 1, len(identified)):
            if find(left_index) == find(right_index):
                continue
            left = identified[left_index]
            right = identified[right_index]
            if left[2] == right[2]:
                continue
            if _probable_reconciled_metric_ton_duplicate(
                left[7],
                right[7],
                document_id=document_id,
                segment_id=segment_id,
            ):
                union(left_index, right_index)

    # Exact values are only a secondary representation link. Pair proposals by
    # occurrence across distinct strategies; never collapse repeated rows
    # emitted by the same strategy merely because their descriptions match.
    indexes_by_material: dict[
        tuple[tuple[tuple[str, str, str, int, str], ...], str],
        dict[str, list[int]],
    ] = defaultdict(
        lambda: defaultdict(list)
    )
    for index, item in enumerate(identified):
        if not item[5]:
            indexes_by_material[
                (
                    _unpositioned_candidate_scope(
                        item[7],
                        document_id=document_id,
                        segment_id=segment_id,
                    ),
                    item[6],
                )
            ][item[2]].append(index)
    for strategy_indexes in indexes_by_material.values():
        if len(strategy_indexes) < 2:
            continue
        ordered_lists = [
            sorted(
                indexes,
                key=lambda index: (
                    identified[index][5],
                    _candidate_json(identified[index][7]),
                    identified[index][0],
                ),
            )
            for _strategy, indexes in sorted(strategy_indexes.items())
        ]
        for occurrence in range(max(len(indexes) for indexes in ordered_lists)):
            aligned = [
                indexes[occurrence]
                for indexes in ordered_lists
                if occurrence < len(indexes)
            ]
            for index in aligned[1:]:
                union(aligned[0], index)

    component_indexes: dict[int, list[int]] = defaultdict(list)
    for index in range(len(identified)):
        component_indexes[find(index)].append(index)
    group_keys: dict[int, str] = {}
    for root, indexes in component_indexes.items():
        source_row_ids = sorted(
            {identified[index][5] for index in indexes if identified[index][5]}
        )
        group_keys[root] = _stable_id(
            "fusion-group",
            {
                "source_row_ids": source_row_ids,
                "input_candidate_ids": (
                    []
                    if source_row_ids
                    else sorted(identified[index][0] for index in indexes)
                ),
            },
        )

    prepared: list[_PreparedProposal] = []
    for index, item in enumerate(identified):
        (
            input_candidate_id,
            source_kind,
            strategy_name,
            priority,
            identity,
            source_row_id,
            _material_key,
            candidate,
            source_identity_alias_id,
        ) = item
        prepared.append(
            _PreparedProposal(
                input_candidate_id=input_candidate_id,
                source_kind=source_kind,
                strategy_name=strategy_name,
                source_priority=priority,
                source_row_id=source_row_id,
                source_identity_alias_id=source_identity_alias_id,
                group_key=group_keys[find(index)],
                source_identity=identity,
                candidate=candidate,
            )
        )
    prepared.sort(
        key=lambda item: (
            item.group_key,
            -item.source_priority,
            item.strategy_name,
            item.input_candidate_id,
        )
    )
    return prepared


def _candidate_source_identity(
    candidate: GoodsLineCandidate,
    *,
    document_id: str,
    segment_id: str | None,
) -> ExtractionSourceRowIdentity | None:
    """Return the first stable physical row identity in candidate provenance."""

    for provenance in candidate.provenance:
        row_number = provenance.row_number if (provenance.row_number or 0) > 0 else None
        line_number = provenance.line_number if (provenance.line_number or 0) > 0 else None
        cell_ids = tuple(sorted(set(provenance.cell_ids)))
        if row_number is None and line_number is None and not cell_ids:
            continue
        page_number = provenance.page_number if (provenance.page_number or 0) > 0 else None
        applied_document_id = provenance.source_document_id or document_id
        if not applied_document_id:
            continue
        return ExtractionSourceRowIdentity(
            document_id=applied_document_id,
            segment_id=provenance.source_segment_id or segment_id or None,
            page_id=provenance.page_id or (f"page-{page_number}" if page_number else None),
            page_number=page_number,
            table_id=provenance.table_id,
            row_number=row_number,
            line_number=line_number,
            cell_ids=cell_ids,
        )
    return None


def _unpositioned_candidate_scope(
    candidate: GoodsLineCandidate,
    *,
    document_id: str,
    segment_id: str | None,
) -> tuple[tuple[str, str, str, int, str], ...]:
    """Return conservative non-row scope for secondary material pairing."""

    provenance_items = candidate.provenance or [EvidenceProvenance()]
    return tuple(
        sorted(
            {
                (
                    provenance.source_document_id
                    or provenance.source_document
                    or document_id,
                    provenance.source_segment_id or segment_id or "",
                    provenance.page_id
                    or (
                        f"page-{provenance.page_number}"
                        if provenance.page_number is not None
                        else ""
                    ),
                    provenance.page_number or 0,
                    provenance.table_id or "",
                )
                for provenance in provenance_items
            }
        )
    )


def _candidate_alias_scopes_compatible(
    left: GoodsLineCandidate,
    right: GoodsLineCandidate,
    *,
    document_id: str,
    segment_id: str | None,
) -> bool:
    """Reject aliases with contradictory known document or page scope."""

    left_provenance = left.provenance or [EvidenceProvenance()]
    right_provenance = right.provenance or [EvidenceProvenance()]

    def values(
        provenance_items: list[EvidenceProvenance],
        field: str,
    ) -> set[str | int]:
        return {
            value
            for provenance in provenance_items
            if (value := getattr(provenance, field)) not in {None, "", 0}
        }

    left_document_ids = values(left_provenance, "source_document_id")
    right_document_ids = values(right_provenance, "source_document_id")
    left_documents = values(left_provenance, "source_document")
    right_documents = values(right_provenance, "source_document")
    if (
        left_document_ids
        and right_document_ids
        and left_document_ids.isdisjoint(right_document_ids)
    ):
        return False
    if (
        left_documents
        and right_documents
        and left_documents.isdisjoint(right_documents)
    ):
        return False
    if (
        left_document_ids
        and not right_document_ids
        and right_documents
        and not left_documents
    ) or (
        right_document_ids
        and not left_document_ids
        and left_documents
        and not right_documents
    ):
        return False
    if not (
        left_document_ids
        or right_document_ids
        or left_documents
        or right_documents
    ) and not document_id:
        return False

    for field, fallback in (
        ("source_segment_id", segment_id or ""),
        ("page_id", ""),
        ("page_number", 0),
    ):
        left_values = values(left_provenance, field)
        right_values = values(right_provenance, field)
        if not left_values and fallback:
            left_values = {fallback}
        if not right_values and fallback:
            right_values = {fallback}
        if left_values and right_values and left_values.isdisjoint(right_values):
            return False
    return True


def _apply_source_identity(
    candidate: GoodsLineCandidate,
    identity: ExtractionSourceRowIdentity | None,
    *,
    document_id: str,
    segment_id: str | None,
) -> str:
    """Stamp one selected representation with canonical source-derived IDs."""

    if identity is None:
        return candidate.candidate_id
    candidate_id = build_extraction_candidate_id(identity, candidate_kind="source_row")
    observation_ids: list[str] = []
    positioned_provenance: list[tuple[bool, str, EvidenceProvenance]] = []
    for provenance in candidate.provenance:
        if document_id and not provenance.source_document_id:
            provenance.source_document_id = document_id
        if segment_id and not provenance.source_segment_id:
            provenance.source_segment_id = segment_id
        provenance_identity = _candidate_source_identity(
            GoodsLineCandidate(
                description=candidate.description,
                provenance=[provenance],
            ),
            document_id=document_id,
            segment_id=segment_id,
        )
        if provenance_identity is None:
            provenance.observation_ids = []
            positioned_provenance.append((False, _provenance_json(provenance), provenance))
            continue
        observation_id = build_extraction_observation_id(provenance_identity)
        provenance.observation_ids = [observation_id]
        observation_ids.append(observation_id)
        positioned_provenance.append(
            (
                provenance_identity == identity,
                _provenance_json(provenance),
                provenance,
            )
        )
    candidate.provenance = [
        item[2]
        for item in sorted(
            positioned_provenance,
            key=lambda item: (not item[0], item[1]),
        )
    ]
    primary_observation_id = build_extraction_observation_id(identity)
    if primary_observation_id not in observation_ids:
        observation_ids.insert(0, primary_observation_id)
        if candidate.provenance:
            candidate.provenance[0].observation_ids = [primary_observation_id]
    candidate.candidate_id = candidate_id
    candidate.observation_ids = list(dict.fromkeys(observation_ids))
    return candidate_id


def _proposal_selection_key(proposal: _PreparedProposal) -> tuple[object, ...]:
    """Return explicit, order-independent source precedence for one proposal."""

    return (
        -proposal.source_priority,
        -_candidate_completeness(proposal.candidate),
        proposal.strategy_name,
        proposal.input_candidate_id,
    )


def _strategy_priority(
    source_kind: InvoiceLineCandidateSourceKind,
    strategy_name: str,
) -> int:
    """Return explicit precedence without allowing a model to outrank source OCR."""

    base = _SOURCE_PRIORITY[source_kind]
    normalized = strategy_name.casefold()
    if source_kind == "deterministic":
        if "html" in normalized or "grid" in normalized:
            return base + 30
        if "split_form" in normalized:
            return base + 20
        if "fallback" in normalized or "rescue" in normalized:
            return base + 10
    return base


def _material_conflicts(
    selected: GoodsLineCandidate,
    proposal: GoodsLineCandidate,
) -> list[str]:
    """Return material fields that are present and disagree in both proposals."""

    selected_values = _material_values(selected)
    proposal_values = _material_values(proposal)
    return [
        field
        for field in _MATERIAL_FIELDS
        if selected_values[field] is not None
        and proposal_values[field] is not None
        and selected_values[field] != proposal_values[field]
    ]


_METRIC_TON_UNITS = frozenset({"mt", "t", "ton", "tons", "tonne", "tonnes"})
_METRIC_TON_RECONCILED_REASON = "metric_ton_decimal_quantity_reconciled"
_ARITHMETIC_TOLERANCE = Decimal("0.005")


def _reconcile_metric_ton_decimal_quantity(candidate: GoodsLineCandidate) -> None:
    """Repair a 1000x metric-ton quantity when row arithmetic proves it."""

    if _normalized_text(candidate.unit or "") not in _METRIC_TON_UNITS:
        return
    if candidate.unit_price_unit and candidate.unit_price_unit.casefold() != (candidate.unit or "").casefold():
        return
    quantity = _candidate_decimal(candidate.exact_quantity, candidate.quantity)
    unit_price = _candidate_decimal(candidate.exact_unit_price, candidate.unit_price)
    value = _candidate_decimal(candidate.exact_value, candidate.value)
    if quantity is None or unit_price is None or value is None or unit_price <= 0:
        return
    if _amounts_equal(quantity * unit_price, value):
        return
    corrected = quantity / Decimal("1000")
    if not _amounts_equal(corrected * unit_price, value):
        return
    candidate.quantity = float(corrected)
    corrected_exact = ExactCustomsNumber.parse(format(corrected, "f"), locale="en")
    if candidate.exact_quantity is not None:
        corrected_exact = corrected_exact.model_copy(
            update={
                "raw_token": candidate.exact_quantity.raw_token,
                "locale": candidate.exact_quantity.locale,
            }
        )
    candidate.exact_quantity = corrected_exact
    reasons = [
        reason
        for reason in (candidate.strategy_reason or "").split("; ")
        if reason
    ]
    if _METRIC_TON_RECONCILED_REASON not in reasons:
        reasons.append(_METRIC_TON_RECONCILED_REASON)
    candidate.strategy_reason = "; ".join(reasons)


def duplicate_parser_view_groups(
    candidates: Sequence[GoodsLineCandidate],
    *,
    strategies: Sequence[str] | None = None,
    source_text: str = "",
) -> tuple[tuple[int, ...], ...]:
    """Identify unique parser views sharing exact values and printed evidence.

    Parser-generated table and row coordinates can differ for the same printed
    row. Require identical document/segment/page and excerpt, and complete
    matching commercial values. Multiple proposals from one strategy require
    proof of a unique occurrence in the complete source text; without that,
    require distinct strategies and tables. Repeated rows remain separate.
    Returned indexes preserve the original candidates for audit.
    """
    groups: dict[tuple[object, ...], list[int]] = defaultdict(list)
    for index, candidate in enumerate(candidates):
        material = _material_values(candidate)
        if any(material.get(key) is None for key in ("description", "quantity", "unit", "value", "currency")):
            continue
        anchors = {
            (p.source_document_id, p.source_segment_id, p.page_number, p.excerpt.strip())
            for p in candidate.provenance
        }
        if len(anchors) != 1:
            continue
        anchor = next(iter(anchors))
        if not all(anchor):
            continue
        groups[(*anchor, _material_fingerprint(candidate))].append(index)
    result: list[tuple[int, ...]] = []
    for indexes in groups.values():
        names = [strategies[i] if strategies is not None else candidates[i].strategy_name for i in indexes]
        # Some schema runs point the same goods excerpt at multiple header
        # table rows. Collapse only with proof of ONE occurrence in the full
        # source and agreement between independent parsing strategies.
        excerpt = candidates[indexes[0]].provenance[0].excerpt
        source_key = _source_occurrence_key(source_text)
        excerpt_key = _source_occurrence_key(excerpt)
        if (len(indexes) > 1 and len(set(names)) > 1 and all(names)
                and len(excerpt_key) >= 32 and source_key.count(excerpt_key) == 1):
            result.append(tuple(indexes))
            continue
        # Identical text on distinct rows of the same table is still two goods
        # rows. This rule is only for differing parser coordinate systems.
        tables = [
            {p.table_id for p in candidates[i].provenance if p.table_id}
            for i in indexes
        ]
        if any(tables[left] & tables[right] for left in range(len(tables)) for right in range(left)):
            continue
        if len(indexes) > 1 and all(names) and len(set(names)) == len(names):
            result.append(tuple(indexes))
    return tuple(result)


def _source_occurrence_key(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    folded = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    folded = folded.replace("ı", "i").casefold()  # noqa: RUF001 - Turkish dotless i transliteration.
    return re.sub(r"[_\W]+", " ", folded, flags=re.UNICODE).strip()


def _probable_reconciled_metric_ton_duplicate(
    left: GoodsLineCandidate,
    right: GoodsLineCandidate,
    *,
    document_id: str,
    segment_id: str | None,
) -> bool:
    """Return whether a repaired schema row is a duplicate parser view."""

    if _METRIC_TON_RECONCILED_REASON not in {
        reason
        for candidate in (left, right)
        for reason in (candidate.strategy_reason or "").split("; ")
    }:
        return False
    if not _candidate_source_scopes_compatible(
        left,
        right,
        document_id=document_id,
        segment_id=segment_id,
    ):
        return False
    left_values = _material_values(left)
    right_values = _material_values(right)
    for field in ("description", "unit", "value", "currency"):
        if left_values[field] is None or right_values[field] is None:
            return False
        if left_values[field] != right_values[field]:
            return False
    return left_values["quantity"] is not None and left_values["quantity"] == right_values["quantity"]


def _candidate_source_scopes_compatible(
    left: GoodsLineCandidate,
    right: GoodsLineCandidate,
    *,
    document_id: str,
    segment_id: str | None,
) -> bool:
    """Compare document/page/table scope while ignoring row coordinates."""

    def values(candidate: GoodsLineCandidate, field: str) -> set[str | int]:
        return {
            value
            for provenance in (candidate.provenance or [EvidenceProvenance()])
            if (value := getattr(provenance, field)) not in {None, "", 0}
        }

    left_documents = values(left, "source_document_id") | values(left, "source_document")
    right_documents = values(right, "source_document_id") | values(right, "source_document")
    if not left_documents and document_id:
        left_documents = {document_id}
    if not right_documents and document_id:
        right_documents = {document_id}
    if left_documents and right_documents and left_documents.isdisjoint(right_documents):
        return False
    for field, fallback in (
        ("source_segment_id", segment_id or ""),
        ("page_id", ""),
        ("page_number", 0),
        ("table_id", ""),
    ):
        left_values = values(left, field)
        right_values = values(right, field)
        if not left_values and fallback:
            left_values = {fallback}
        if not right_values and fallback:
            right_values = {fallback}
        if left_values and right_values and left_values.isdisjoint(right_values):
            return False
    return True


def _candidate_decimal(
    exact: ExactCustomsNumber | None,
    legacy: float | None,
) -> Decimal | None:
    if exact is not None and exact.value is not None:
        return exact.value
    if legacy is None:
        return None
    return Decimal(str(legacy))


def _amounts_equal(left: Decimal, right: Decimal) -> bool:
    return abs(left - right) <= _ARITHMETIC_TOLERANCE


def _merge_complementary_candidate(
    target: GoodsLineCandidate,
    source: GoodsLineCandidate,
) -> list[str]:
    """Fill only fields absent from the selected higher-priority proposal."""

    filled: list[str] = []
    if not target.description.strip() and source.description.strip():
        target.description = source.description
        filled.append("description")
    for field, exact_field in (
        ("quantity", "exact_quantity"),
        ("unit_price", "exact_unit_price"),
        ("value", "exact_value"),
    ):
        target_value = getattr(target, field)
        target_exact = getattr(target, exact_field)
        source_value = getattr(source, field)
        source_exact = getattr(source, exact_field)
        if target_value is None and target_exact is None and (
            source_value is not None or source_exact is not None
        ):
            setattr(target, field, source_value)
            setattr(
                target,
                exact_field,
                source_exact.model_copy(deep=True) if source_exact is not None else None,
            )
            if field == "unit_price":
                target.unit_price_origin = source.unit_price_origin
            elif field == "value":
                target.line_value_origin = source.line_value_origin
            filled.append(field)
        elif target_exact is None and source_exact is not None:
            setattr(target, exact_field, source_exact.model_copy(deep=True))
            if field == "unit_price":
                target.unit_price_origin = source.unit_price_origin
            elif field == "value":
                target.line_value_origin = source.line_value_origin
    for field in ("unit", "unit_price_unit", "currency", "origin_country"):
        if not str(getattr(target, field) or "").strip() and str(
            getattr(source, field) or ""
        ).strip():
            setattr(target, field, getattr(source, field))
            filled.append(field)
    return filled


def _merge_candidate_history(
    target: GoodsLineCandidate,
    source: GoodsLineCandidate,
) -> None:
    """Merge non-material history after proposals agree on overlapping values."""

    provenance_by_key = {
        _provenance_json(item): item.model_copy(deep=True)
        for item in [*target.provenance, *source.provenance]
    }
    target.provenance = [provenance_by_key[key] for key in sorted(provenance_by_key)]
    target.observation_ids = sorted(
        {
            *target.observation_ids,
            *source.observation_ids,
            *(
                observation_id
                for provenance in target.provenance
                for observation_id in provenance.observation_ids
            ),
        }
    )
    target.missing_information = sorted(
        {*target.missing_information, *source.missing_information}
    )
    facts_by_key = {
        json.dumps(item.model_dump(mode="json"), sort_keys=True, separators=(",", ":")): item.model_copy(deep=True)
        for item in [*target.supporting_facts, *source.supporting_facts]
    }
    target.supporting_facts = [facts_by_key[key] for key in sorted(facts_by_key)]
    target.confidence = max(target.confidence, source.confidence)
    target.requires_confirmation = target.requires_confirmation or source.requires_confirmation


def _canonicalize_candidate_history(candidate: GoodsLineCandidate) -> None:
    """Canonicalize list fields so shuffled inputs serialize identically."""

    provenance_by_key = {
        _provenance_json(item): item.model_copy(deep=True)
        for item in candidate.provenance
    }
    candidate.provenance = [provenance_by_key[key] for key in sorted(provenance_by_key)]
    candidate.observation_ids = sorted(set(candidate.observation_ids))
    candidate.missing_information = sorted(set(candidate.missing_information))


def _material_values(candidate: GoodsLineCandidate) -> dict[str, object | None]:
    """Return exact comparison values for material invoice-line fields."""

    return {
        "description": _normalized_text(candidate.description) or None,
        "quantity": _exact_number_signature(candidate.exact_quantity, candidate.quantity),
        "unit": _normalized_text(candidate.unit or "") or None,
        "unit_price": _exact_number_signature(candidate.exact_unit_price, candidate.unit_price),
        "unit_price_unit": candidate.unit_price_unit,
        "value": _exact_number_signature(candidate.exact_value, candidate.value),
        "currency": effective_candidate_currency(candidate),
        "origin_country": (candidate.origin_country or "").strip().upper() or None,
    }


def _exact_number_signature(
    exact: ExactCustomsNumber | None,
    legacy: float | None,
) -> tuple[object, ...] | None:
    """Return the economic value used to identify material disagreements."""

    if exact is not None:
        return (exact.value.normalize(),)
    if legacy is None:
        return None
    return (Decimal(str(legacy)).normalize(),)


def effective_candidate_currency(
    candidate: GoodsLineCandidate,
) -> str | tuple[str, ...] | None:
    """Return explicit currency or consistent exact-number currency evidence."""

    explicit = candidate.currency.strip().upper()
    if explicit:
        return explicit
    exact_currencies = tuple(
        sorted(
            {
                exact.currency.strip().upper()
                for exact in (
                    candidate.exact_unit_price,
                    candidate.exact_value,
                )
                if exact is not None and exact.currency and exact.currency.strip()
            }
        )
    )
    if not exact_currencies:
        return None
    if len(exact_currencies) == 1:
        return exact_currencies[0]
    return exact_currencies


def _material_fingerprint(candidate: GoodsLineCandidate) -> str:
    """Return a deterministic secondary identity digest for unpositioned rows."""

    return hashlib.sha256(
        json.dumps(
            _material_values(candidate),
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        ).encode("utf-8")
    ).hexdigest()[:24]


def _candidate_completeness(candidate: GoodsLineCandidate) -> int:
    """Count populated material fields without treating zero as missing."""

    return sum(value is not None for value in _material_values(candidate).values())


def _apply_source_identity_to_history(
    candidate: GoodsLineCandidate,
    identity: ExtractionSourceRowIdentity | None,
    *,
    document_id: str,
    segment_id: str | None,
) -> str:
    """Compatibility wrapper retained for focused unit instrumentation."""

    return _apply_source_identity(
        candidate,
        identity,
        document_id=document_id,
        segment_id=segment_id,
    )


def _distinct_source_split_diagnostics(
    selected_rows: Sequence[tuple[str, GoodsLineCandidate, list[str], str]],
    inputs: dict[str, InvoiceLineFusionInput],
) -> list[InvoiceLineMergeDiagnostic]:
    """Record description matches intentionally split by physical source row."""

    by_description: dict[str, list[tuple[str, GoodsLineCandidate, list[str], str]]] = defaultdict(list)
    for row in selected_rows:
        description = _normalized_text(row[1].description)
        if description:
            by_description[description].append(row)
    diagnostics: list[InvoiceLineMergeDiagnostic] = []
    for description in sorted(by_description):
        rows = by_description[description]
        source_row_ids = sorted({row[3] for row in rows if row[3]})
        if len(source_row_ids) < 2:
            continue
        input_ids = tuple(sorted({input_id for row in rows for input_id in row[2]}))
        output_ids = tuple(sorted({row[1].candidate_id for row in rows if row[1].candidate_id}))
        strategy_names = sorted(
            {inputs[input_id].strategy_name for input_id in input_ids}
        )
        diagnostics.append(
            InvoiceLineMergeDiagnostic(
                action="split",
                strategy_name="+".join(strategy_names),
                candidate_key="|".join(source_row_ids),
                reason="Matching descriptions were preserved as distinct physical source rows.",
                input_candidate_ids=input_ids,
                output_candidate_ids=output_ids,
                source_row_ids=tuple(source_row_ids),
                fusion_policy_version=FUSION_POLICY_VERSION,
            )
        )
    return diagnostics


def _selected_row_sort_key(group_key: str, candidate: GoodsLineCandidate) -> tuple[str, str, str]:
    """Return deterministic source order for selected rows."""

    source_key = ""
    if candidate.provenance:
        provenance = candidate.provenance[0]
        source_key = "|".join(
            (
                f"{provenance.page_number or 0:08d}",
                provenance.table_id or "",
                f"{provenance.row_number or 0:08d}",
                f"{provenance.line_number or 0:08d}",
            )
        )
    return source_key, group_key, candidate.candidate_id


def _diagnostic_sort_key(diagnostic: InvoiceLineMergeDiagnostic) -> tuple[object, ...]:
    """Return stable serialized ordering for fusion diagnostics."""

    return (
        diagnostic.candidate_key,
        diagnostic.action,
        diagnostic.strategy_name,
        diagnostic.input_candidate_ids,
        diagnostic.output_candidate_ids,
    )


def _proposal_payload(
    *,
    source_kind: InvoiceLineCandidateSourceKind,
    strategy_name: str,
    source_row_id: str,
    material_key: str,
    candidate: GoodsLineCandidate,
) -> dict[str, object]:
    """Return privacy-safe hashed proposal identity inputs."""

    return {
        "source_kind": source_kind,
        "strategy_name": strategy_name,
        "source_row_id": source_row_id,
        "material_key": material_key,
        "candidate_sha256": hashlib.sha256(_candidate_json(candidate).encode("utf-8")).hexdigest(),
    }


def _stable_id(prefix: str, payload: object) -> str:
    """Return a stable opaque ID for a fusion decision object."""

    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()[:24]
    return f"{prefix}-{digest}"


def _candidate_json(candidate: GoodsLineCandidate) -> str:
    """Return canonical JSON for deterministic proposal ordering only."""

    return json.dumps(
        candidate.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
    )


def _provenance_json(provenance: EvidenceProvenance) -> str:
    """Return canonical JSON key for one source provenance object."""

    return json.dumps(
        provenance.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
    )


def _normalized_text(value: str) -> str:
    """Normalize exact text for secondary agreement, never fuzzy matching."""

    return re.sub(r"\s+", " ", value.casefold()).strip()


__all__ = [
    "FUSION_POLICY_VERSION",
    "build_coverage_neutral_invoice_extraction",
    "effective_candidate_currency",
    "exclude_proven_non_goods_candidates",
    "fuse_invoice_line_candidates",
]
