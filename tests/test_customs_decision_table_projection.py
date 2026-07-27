"""Regression coverage for the snapshot-bound Customs Decisions projection."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

from customs_assistant.batch.customs_decision_table import (
    CustomsDecisionCellState,
    CustomsDecisionTableProjection,
    build_customs_decision_table,
)
from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationCandidate,
    DeclarationClassificationDecision,
    DeclarationClassificationDecisionStatus,
    DeclarationClassificationWorkbench,
)
from customs_assistant.batch.declaration_origin import (
    DeclarationOriginPreferenceResult,
    DeclarationOriginPreferenceStatus,
)
from customs_assistant.batch.document_intelligence.snapshots import (
    DerivedArtifact,
    DerivedArtifactKind,
)
from customs_assistant.batch.domain_failures import DecisionDomain, DomainFailureOutcome
from customs_assistant.batch.line_set_integrity import (
    LineSetIntegrityReport,
    LineSetIntegrityStatus,
)
from customs_assistant.batch.models import ItemStatus
from customs_assistant.batch.origin_results import (
    CountryOfOriginResult,
    DutyTreatmentResult,
)

from .test_batch_approved_stage_resume import _approved_job


def _ready_job():
    """Return a minimal job whose active handoff and line set are current."""

    job, result = _approved_job("customs-decision-table")
    job.normalized_declaration_lines = result.normalized_lines
    job.approved_extraction_handoff = result.approved_snapshot_handoff
    job.line_set_integrity = result.line_set_integrity
    job.items = result.processed_items
    return job


def _mark_current_artifacts(job, *kinds: DerivedArtifactKind) -> None:
    """Bind synthetic domain outputs to the job's current approved snapshot."""

    assert job.packet_snapshot_ledger is not None
    assert job.approved_extraction_handoff is not None
    snapshot = job.packet_snapshot_ledger.current_snapshot
    dependency_sha256 = job.approved_extraction_handoff.line_set_sha256
    assert dependency_sha256 is not None
    job.derived_snapshot_artifacts = [
        DerivedArtifact(
            artifact_id=f"{snapshot.snapshot_id}:{kind.value}",
            kind=kind,
            input_snapshot_id=snapshot.snapshot_id,
            input_snapshot_sha256=snapshot.content_sha256,
            dependency_sha256=dependency_sha256,
            algorithm_version="test.v1",
        )
        for kind in kinds
    ]


def _resolved_job():
    """Return a single-line job with independently resolved domain contracts."""

    job = _ready_job()
    assert job.packet_snapshot_ledger is not None
    snapshot = job.packet_snapshot_ledger.current_snapshot
    line = job.normalized_declaration_lines[0]
    line_id = line.line_id
    job.items[0] = job.items[0].model_copy(
        update={
            "taric_code": "3901209000",
            "classification_candidate_confirmed": True,
            "classification_decision_id": "classification-1",
            "origin_country": "TR",
            "origin_decision_id": "origin-1",
            "valuation_decision_id": "valuation-1",
            "status": ItemStatus.SUCCESS,
        }
    )
    job.declaration_classification_workbenches = [
        DeclarationClassificationWorkbench(
            line_id=line_id,
            source_line_id=line.source_line_id,
            description=line.description,
            candidates=[
                DeclarationClassificationCandidate(
                    rank=1,
                    taric_code="3901209000",
                    source="deterministic_rule",
                    selected=True,
                )
            ],
            decision=DeclarationClassificationDecision(
                status=DeclarationClassificationDecisionStatus.APPROVED,
                selected_taric_code="3901209000",
            ),
            confidence="high",
            source_snapshot_id=snapshot.snapshot_id,
            source_snapshot_sha256=snapshot.content_sha256,
            can_advance_to_taric_enrichment=True,
        )
    ]
    job.declaration_origin_preferences = [
        DeclarationOriginPreferenceResult(
            line_id=line_id,
            taric_code="3901209000",
            status=DeclarationOriginPreferenceStatus.QUALIFIES,
            finality="final",
            country_of_origin_result=CountryOfOriginResult(
                line_id=line_id,
                country_code="DE",
                status="present",
                confidence="high",
            ),
            non_preferential_origin_country="DE",
            duty_treatment_result=DutyTreatmentResult(
                line_id=line_id,
                status="selected",
                duty_rate=Decimal("0"),
                duty_amount=Decimal("0"),
                duty_due_final=Decimal("0"),
                treatment_basis="EU-Turkey customs-union treatment",
                movement_free_circulation_document="A.TR",
            ),
        )
    ]
    job.declaration_valuation_worksheet = SimpleNamespace(
        lines=[
            SimpleNamespace(
                line_id=line_id,
                valuation_result=SimpleNamespace(
                    customs_value=Decimal("125.50"),
                    currency="EUR",
                    finality="final",
                    valuation_method="Transaction Value (Article 70)",
                    review_required=False,
                    missing_information=(),
                    calculation_blockers=(),
                    decision_id="valuation-1",
                ),
                duty=SimpleNamespace(
                    duty_rate=Decimal("0"),
                    duty_amount=Decimal("0"),
                    status="calculated",
                ),
                review_actions=(),
            )
        ],
        total_customs_value_declaration_currency=Decimal("125.50"),
        total_customs_value_eur=Decimal("125.50"),
        declaration_currency="EUR",
    )
    _mark_current_artifacts(
        job,
        DerivedArtifactKind.CLASSIFICATION,
        DerivedArtifactKind.ORIGIN,
        DerivedArtifactKind.VALUATION,
        DerivedArtifactKind.DUTY,
        DerivedArtifactKind.READINESS,
    )
    return job


def test_all_four_resolved_domains_are_projected_with_exact_snapshot_lineage() -> None:
    job = _resolved_job()
    projection = build_customs_decision_table(job)

    assert projection.status == "ready"
    row = projection.rows[0]
    assert row.taric.code == "3901209000"
    assert row.taric.state is CustomsDecisionCellState.CONFIRMED
    assert row.origin.country_code == "DE"
    assert row.origin.country_label == "Germany"
    assert row.origin.movement_evidence_status == "present"
    assert row.duty.rate_percent == Decimal("0")
    assert row.duty.amount == Decimal("0")
    assert row.duty.state is CustomsDecisionCellState.CONFIRMED
    assert row.customs_value.amount == Decimal("125.50")
    assert row.customs_value.state is CustomsDecisionCellState.CONFIRMED
    assert row.source_snapshot_id == projection.source_snapshot_id
    assert row.source_snapshot_sha256 == projection.source_snapshot_sha256


def test_classification_only_keeps_the_line_visible_with_typed_unresolved_cells() -> None:
    job = _ready_job()
    line = job.normalized_declaration_lines[0]
    assert job.packet_snapshot_ledger is not None
    snapshot = job.packet_snapshot_ledger.current_snapshot
    job.declaration_classification_workbenches = [
        DeclarationClassificationWorkbench(
            line_id=line.line_id,
            source_line_id=line.source_line_id,
            description=line.description,
            candidates=[
                DeclarationClassificationCandidate(
                    rank=1,
                    taric_code="3901209000",
                    source="deterministic_rule",
                    selected=True,
                )
            ],
            source_snapshot_id=snapshot.snapshot_id,
            source_snapshot_sha256=snapshot.content_sha256,
        )
    ]
    _mark_current_artifacts(job, DerivedArtifactKind.CLASSIFICATION)

    row = build_customs_decision_table(job).rows[0]

    assert row.taric.code == "3901209000"
    assert row.origin.state is CustomsDecisionCellState.NOT_CHECKED
    assert row.customs_value.amount is None
    assert row.customs_value.state is CustomsDecisionCellState.NOT_CHECKED
    assert row.duty.rate_percent is None
    assert row.duty.amount is None


def test_origin_failure_preserves_available_taric_value_and_duty() -> None:
    job = _resolved_job()
    assert job.packet_snapshot_ledger is not None
    snapshot = job.packet_snapshot_ledger.current_snapshot
    job.domain_failures = [
        DomainFailureOutcome(
            domain=DecisionDomain.ORIGIN,
            code="origin.provider_unavailable",
            retryable=True,
            safe_message="Origin review is unavailable.",
            stage="test.origin",
            source_snapshot_id=snapshot.snapshot_id,
            source_snapshot_sha256=snapshot.content_sha256,
            affected_line_ids=[job.normalized_declaration_lines[0].line_id],
        )
    ]

    row = build_customs_decision_table(job).rows[0]

    assert row.taric.code == "3901209000"
    assert row.origin.state is CustomsDecisionCellState.FAILED
    assert row.customs_value.amount == Decimal("125.50")
    assert row.duty.amount == Decimal("0")


def test_missing_freight_keeps_taric_and_origin_visible_without_false_zero_value() -> None:
    job = _resolved_job()
    valuation = job.declaration_valuation_worksheet.lines[0].valuation_result
    valuation.transaction_value = Decimal("125.50")
    valuation.customs_value = Decimal("0")
    valuation.finality = "requires_input"
    valuation.missing_information = ("valuation.freight_required",)

    row = build_customs_decision_table(job).rows[0]

    assert row.taric.code == "3901209000"
    assert row.origin.country_code == "DE"
    assert row.customs_value.amount == Decimal("125.50")
    assert row.customs_value.provisional is True
    assert row.customs_value.state is CustomsDecisionCellState.REQUIRES_INPUT
    assert "valuation.freight_required" in row.customs_value.reason_codes
    assert row.duty.amount == Decimal("0")


def test_official_atr_rate_remains_visible_while_applicability_needs_review() -> None:
    """A selected official customs-union measure must not become 'unavailable'."""

    job = _resolved_job()
    line_id = job.normalized_declaration_lines[0].line_id
    treatment = job.declaration_origin_preferences[0].duty_treatment_result
    treatment.status = "requires_review"
    treatment.duty_rate = None
    treatment.duty_amount = None
    treatment.duty_due_final = None
    treatment.review_required = True
    treatment.required_actions = ["customs_procedure"]
    job.declaration_valuation_worksheet.lines[0].duty.duty_rate = None
    job.declaration_valuation_worksheet.lines[0].duty.duty_amount = None
    job.declaration_taric_enrichments = [
        SimpleNamespace(
            line_id=line_id,
            status="not_checked",
            discovery_status="checked",
            applicability_status="needs_review",
            effective_duty_rate=0.0,
            selected_measure_type_id=106,
            selected_measure_description="Customs Union Duty",
            selected_measure_regulation_id="R123",
            measure_source="eu_taric_soap",
            failure_reason="Confirm the customs procedure.",
        )
    ]
    _mark_current_artifacts(
        job,
        DerivedArtifactKind.CLASSIFICATION,
        DerivedArtifactKind.ORIGIN,
        DerivedArtifactKind.TARIC_NTM,
        DerivedArtifactKind.VALUATION,
        DerivedArtifactKind.DUTY,
        DerivedArtifactKind.READINESS,
    )

    row = build_customs_decision_table(job).rows[0]

    assert row.duty.rate_percent == Decimal("0")
    assert row.duty.amount is None
    assert row.duty.state is CustomsDecisionCellState.NEEDS_REVIEW
    assert "customs_procedure" in row.duty.reason_codes


def test_official_rate_is_visible_before_a_final_duty_snapshot_exists() -> None:
    """Successful TARIC discovery remains reviewable before final sign-off."""

    job = _resolved_job()
    line_id = job.normalized_declaration_lines[0].line_id
    treatment = job.declaration_origin_preferences[0].duty_treatment_result
    treatment.status = "requires_review"
    treatment.duty_rate = None
    treatment.duty_amount = None
    treatment.duty_due_final = None
    treatment.review_required = True
    job.declaration_valuation_worksheet.lines[0].duty.duty_rate = None
    job.declaration_valuation_worksheet.lines[0].duty.duty_amount = None
    job.declaration_taric_enrichments = [
        SimpleNamespace(
            line_id=line_id,
            status="provisional_not_approved",
            discovery_status="checked",
            applicability_status="resolved",
            effective_duty_rate=0.0,
            selected_measure_type_id=106,
            selected_measure_description="Customs Union Duty",
            selected_measure_regulation_id="D0142/96",
            measure_source="eu_taric_soap",
        )
    ]
    _mark_current_artifacts(
        job,
        DerivedArtifactKind.CLASSIFICATION,
        DerivedArtifactKind.ORIGIN,
        DerivedArtifactKind.TARIC_NTM,
        DerivedArtifactKind.VALUATION,
        DerivedArtifactKind.READINESS,
    )

    row = build_customs_decision_table(job).rows[0]

    assert row.duty.rate_percent == Decimal("0")
    assert row.duty.amount is None
    assert row.duty.state is CustomsDecisionCellState.NEEDS_REVIEW
    assert row.duty.treatment_basis == "Customs Union Duty"
    assert row.duty.reason_codes == ["duty.final_confirmation_required"]


def test_taric_outage_keeps_classification_origin_and_value_visible() -> None:
    job = _resolved_job()
    assert job.packet_snapshot_ledger is not None
    snapshot = job.packet_snapshot_ledger.current_snapshot
    job.domain_failures = [
        DomainFailureOutcome(
            domain=DecisionDomain.TARIC_ENRICHMENT,
            code="taric_enrichment.provider_unavailable",
            retryable=True,
            safe_message="TARIC lookup is unavailable.",
            stage="test.taric",
            source_snapshot_id=snapshot.snapshot_id,
            source_snapshot_sha256=snapshot.content_sha256,
            affected_line_ids=[job.normalized_declaration_lines[0].line_id],
        )
    ]

    row = build_customs_decision_table(job).rows[0]

    assert row.taric.code == "3901209000"
    assert row.origin.country_code == "DE"
    assert row.customs_value.amount == Decimal("125.50")
    assert row.duty.state is CustomsDecisionCellState.FAILED
    assert row.duty.amount is None


def test_duty_worksheet_values_remain_visible_when_treatment_has_no_rate() -> None:
    job = _resolved_job()
    job.declaration_origin_preferences[0].duty_treatment_result.duty_rate = None
    job.declaration_origin_preferences[0].duty_treatment_result.duty_amount = None
    job.declaration_origin_preferences[0].duty_treatment_result.duty_due_final = None
    job.declaration_valuation_worksheet.lines[0].duty.duty_rate = Decimal("4.5")
    job.declaration_valuation_worksheet.lines[0].duty.duty_amount = Decimal("5.65")

    row = build_customs_decision_table(job).rows[0]

    assert row.duty.rate_percent == Decimal("4.5")
    assert row.duty.amount == Decimal("5.65")


def test_unresolved_preference_treatment_never_confirms_a_base_duty_as_final() -> None:
    job = _resolved_job()
    treatment = job.declaration_origin_preferences[0].duty_treatment_result
    treatment.preference_claimed = True
    treatment.preference_available = False
    treatment.preference_needs_review = True
    treatment.duty_due_final = None

    row = build_customs_decision_table(job).rows[0]

    assert row.duty.rate_percent == Decimal("0")
    assert row.duty.state is CustomsDecisionCellState.NEEDS_REVIEW
    assert row.duty.reason_codes == ["duty.treatment_review_required"]


def test_cn8_requires_taric_completion_without_fabricating_a_taric_code() -> None:
    job = _ready_job()
    job.items[0] = job.items[0].model_copy(update={"taric_code": "39012090"})
    _mark_current_artifacts(job, DerivedArtifactKind.CLASSIFICATION)

    row = build_customs_decision_table(job).rows[0]

    assert row.taric.code is None
    assert row.taric.cn_code == "39012090"
    assert row.taric.state is CustomsDecisionCellState.REQUIRES_INPUT
    assert row.taric.reason_codes == ["classification.taric_completion_required"]


def test_atr_evidence_never_overwrites_non_preferential_product_origin() -> None:
    row = build_customs_decision_table(_resolved_job()).rows[0]

    assert row.origin.country_code == "DE"
    assert row.origin.movement_evidence_status == "present"


def test_global_line_set_integrity_ambiguity_blocks_the_projection() -> None:
    job = _ready_job()
    job.line_set_integrity = LineSetIntegrityReport(status=LineSetIntegrityStatus.BLOCKED)

    projection = build_customs_decision_table(job)

    assert projection.status == "blocked"
    assert projection.rows == []
    assert projection.blocker_reason_codes == ["customs_decisions.line_set_integrity_blocked"]


def test_stale_handoff_is_rejected_before_any_cross_snapshot_row_is_rendered() -> None:
    job = _ready_job()
    assert job.approved_extraction_handoff is not None
    job.approved_extraction_handoff = job.approved_extraction_handoff.model_copy(
        update={"snapshot_id": "stale-snapshot", "snapshot_sha256": "a" * 64}
    )

    projection = build_customs_decision_table(job)

    assert projection.status == "blocked"
    assert projection.rows == []
    assert projection.blocker_reason_codes == ["customs_decisions.snapshot_handoff_stale"]


def test_stale_classification_result_is_marked_stale_not_combined_as_current() -> None:
    job = _resolved_job()
    stale = job.declaration_classification_workbenches[0].model_copy(
        update={"source_snapshot_id": "stale-snapshot", "source_snapshot_sha256": "a" * 64}
    )
    job.declaration_classification_workbenches = [stale]

    row = build_customs_decision_table(job).rows[0]

    assert row.taric.code is None
    assert row.taric.state is CustomsDecisionCellState.STALE


def test_stale_domain_artifacts_never_mix_old_origin_value_or_duty_with_current_taric() -> None:
    job = _resolved_job()
    job.derived_snapshot_artifacts = [
        artifact.model_copy(update={"stale": True, "stale_reason": "new_snapshot"})
        for artifact in job.derived_snapshot_artifacts
    ]

    row = build_customs_decision_table(job).rows[0]

    assert row.taric.code == "3901209000"
    assert row.origin.state is CustomsDecisionCellState.STALE
    assert row.customs_value.state is CustomsDecisionCellState.STALE
    assert row.duty.state is CustomsDecisionCellState.STALE
    assert row.declaration_status == "not_checked"


def test_group_local_classification_failure_does_not_remove_unaffected_rows() -> None:
    job = _resolved_job()
    first = job.normalized_declaration_lines[0]
    second = first.model_copy(
        update={"line_id": "decl-line-002", "source_line_id": "goods-row-002"}
    )
    assert job.approved_extraction_handoff is not None
    assert job.packet_snapshot_ledger is not None
    snapshot = job.packet_snapshot_ledger.current_snapshot
    job.approved_extraction_handoff = job.approved_extraction_handoff.model_copy(
        update={"normalized_lines": (first, second)}
    )
    job.normalized_declaration_lines = [first, second]
    job.domain_failures = [
        DomainFailureOutcome(
            domain=DecisionDomain.CLASSIFICATION,
            code="classification.provider_unavailable",
            retryable=True,
            safe_message="Classification is unavailable.",
            stage="test.classification",
            source_snapshot_id=snapshot.snapshot_id,
            source_snapshot_sha256=snapshot.content_sha256,
            affected_line_ids=[second.line_id],
        )
    ]

    rows = build_customs_decision_table(job).rows

    assert [row.line_id for row in rows] == [first.line_id, second.line_id]
    assert rows[0].taric.code == "3901209000"
    assert rows[1].taric.state is CustomsDecisionCellState.FAILED


def test_handoff_line_order_and_serialization_remain_deterministic_when_inputs_shuffle() -> None:
    job = _resolved_job()
    line = job.normalized_declaration_lines[0]
    second = line.model_copy(
        update={"line_id": "decl-line-002", "source_line_id": "goods-row-002"}
    )
    assert job.approved_extraction_handoff is not None
    job.approved_extraction_handoff = job.approved_extraction_handoff.model_copy(
        update={"normalized_lines": (line, second)}
    )
    job.normalized_declaration_lines = [second, line]
    job.items.append(
        job.items[0].model_copy(
            update={"line_number": 2, "line_id": second.line_id, "source_line_id": second.source_line_id}
        )
    )

    first = build_customs_decision_table(job)
    job.normalized_declaration_lines.reverse()
    job.items.reverse()
    second_projection = build_customs_decision_table(job)

    assert [row.line_id for row in first.rows] == [line.line_id, second.line_id]
    assert first.canonical_json() == second_projection.canonical_json()
    restored = CustomsDecisionTableProjection.model_validate_json(first.model_dump_json())
    assert restored.rows[0].customs_value.amount == Decimal("125.50")


def test_shipment_total_is_not_copied_into_each_line_when_allocation_is_pending() -> None:
    job = _resolved_job()
    line = job.normalized_declaration_lines[0]
    second = line.model_copy(
        update={"line_id": "decl-line-002", "source_line_id": "goods-row-002"}
    )
    assert job.approved_extraction_handoff is not None
    job.approved_extraction_handoff = job.approved_extraction_handoff.model_copy(
        update={"normalized_lines": (line, second)}
    )
    job.normalized_declaration_lines = [line, second]
    job.declaration_valuation_worksheet.total_customs_value_declaration_currency = Decimal("250.00")
    job.declaration_valuation_worksheet.total_customs_value_eur = Decimal("250.00")

    projection = build_customs_decision_table(job)

    assert [row.customs_value.amount for row in projection.rows] == [Decimal("125.50"), None]
    assert projection.summary.shipment_customs_value == Decimal("250.00")
    assert projection.summary.reason_codes == ["valuation.line_allocation_pending"]


def test_provisional_summary_uses_the_currency_of_the_displayed_line_value() -> None:
    """A provisional EUR base must not inherit an unrelated declaration currency."""

    job = _resolved_job()
    worksheet = job.declaration_valuation_worksheet
    worksheet.declaration_currency = "BGN"
    worksheet.total_customs_value_declaration_currency = Decimal("0")
    worksheet.total_customs_value_eur = Decimal("0")
    worksheet.lines[0].valuation_result = SimpleNamespace(
        customs_value=Decimal("0"),
        provisional_customs_value=Decimal("20250.00"),
        transaction_value=Decimal("20250.00"),
        currency="EUR",
        finality="requires_input",
        valuation_method="Transaction Value (Article 70)",
        review_required=True,
        missing_information=("freight_to_eu_border",),
        calculation_blockers=(),
        decision_id="valuation-1",
    )

    projection = build_customs_decision_table(job)

    assert projection.rows[0].customs_value.amount == Decimal("20250.00")
    assert projection.rows[0].customs_value.currency == "EUR"
    assert projection.summary.shipment_customs_value == Decimal("20250.00")
    assert projection.summary.currency == "EUR"
    assert projection.summary.provisional is True
