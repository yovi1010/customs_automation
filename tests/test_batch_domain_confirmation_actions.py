"""Regression coverage for independent, snapshot-bound domain confirmations."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from fasthtml.core import to_xml

from app.pages.batch.fasthtml_routes import ItemDetailPanel
from customs_assistant.batch.declaration_packet_review_export import (
    build_declaration_packet_review_export,
)
from customs_assistant.batch.document_intelligence.review_summary import PacketReviewSummary
from customs_assistant.batch.domain_confirmation_models import (
    DomainConfirmationDomain,
    DomainConfirmationRequest,
)
from customs_assistant.batch.domain_confirmations import (
    build_domain_confirmation_panel_state,
    invalidate_domain_confirmations,
    record_domain_confirmation,
)
from customs_assistant.batch.models import (
    DomainReadiness,
    FilingReadiness,
    FilingReadinessStatus,
)

from .test_customs_decision_table_projection import _resolved_job

_NOW = datetime(2026, 7, 26, tzinfo=UTC)


def _job():
    """Return current synthetic outputs with independently controllable readiness."""

    job = _resolved_job()
    job.items[0].filing_readiness = _filing()
    return job


def _filing(
    *,
    classification: str = "final",
    origin: str = "final",
    valuation: str = "final",
) -> FilingReadiness:
    """Build domain readiness without coupling one domain to another."""

    domains = [
        _domain("classification", classification, "classification.confirmation"),
        _domain("origin", origin, "origin.finality"),
        _domain("valuation", valuation, "valuation.finality"),
        _domain("regulatory", "final", "regulatory.review"),
    ]
    blockers = [item for item in domains if item.blocks_filing]
    return FilingReadiness(
        status=(
            FilingReadinessStatus.FILING_READY
            if not blockers
            else FilingReadinessStatus.NOT_READY_FOR_FILING
        ),
        declaration_ready=not blockers,
        domains=domains,
        blockers=blockers,
        blocking_reasons=[reason for item in blockers for reason in item.blocking_reasons],
    )


def _domain(domain: str, finality: str, field_key: str) -> DomainReadiness:
    """Return one explicit readiness state for a synthetic line."""

    reason = {
        "origin": "Origin evidence needs review.",
        "valuation": "Freight details are required.",
        "classification": "Classification evidence needs review.",
    }.get(domain, "Review is required.")
    return DomainReadiness(
        domain=domain,
        finality=finality,  # type: ignore[arg-type]
        field_key=field_key,
        blocking_reasons=[] if finality == "final" else [reason],
    )


def _request(job, domain: DomainConfirmationDomain) -> DomainConfirmationRequest:
    """Return a request copied exactly from the authoritative action projection."""

    line_id = job.items[0].line_id
    assert line_id is not None
    action = next(
        item
        for item in build_domain_confirmation_panel_state(job, line_id=line_id).actions
        if item.domain is domain
    )
    assert action.source_snapshot_id is not None
    assert action.source_snapshot_sha256 is not None
    assert action.decision_id is not None
    return DomainConfirmationRequest(
        domain=domain,
        line_id=line_id,
        source_snapshot_id=action.source_snapshot_id,
        source_snapshot_sha256=action.source_snapshot_sha256,
        decision_id=action.decision_id,
    )


def _codes(action) -> set[str]:
    return {item.reason_code for item in action.blockers}


def test_classification_confirmation_ignores_origin_conflict_and_missing_freight() -> None:
    job = _job()
    job.items[0].classification_candidate_confirmed = False
    job.declaration_classification_workbenches[0].decision.status = "pending"
    job.items[0].filing_readiness = FilingReadiness(
        status=FilingReadinessStatus.NOT_READY_FOR_FILING,
        declaration_ready=False,
        domains=[
            DomainReadiness(
                domain="classification",
                finality="requires_review",
                field_key="classification.confirmation",
                blocking_reasons=[
                    "Classification candidate confirmation is required before declaration filing."
                ],
                required_evidence=["classification_candidate_confirmation"],
            ),
            _domain("origin", "requires_review", "origin.finality"),
            _domain("valuation", "requires_input", "valuation.finality"),
            _domain("regulatory", "final", "regulatory.review"),
        ],
    )

    result = record_domain_confirmation(
        job,
        request=_request(job, DomainConfirmationDomain.CLASSIFICATION),
        actor_id="reviewer-1",
        occurred_at=_NOW,
    )

    assert result.accepted is True
    assert result.confirmation is not None
    assert result.confirmation.domain is DomainConfirmationDomain.CLASSIFICATION
    assert job.items[0].classification_candidate_confirmed is True
    assert job.declaration_classification_workbenches[0].decision.status == "approved"
    assert job.declaration_classification_workbenches[0].decision.reviewer == "reviewer-1"


def test_intermediate_classification_code_is_blocked() -> None:
    job = _job()
    workbench = job.declaration_classification_workbenches[0]
    workbench.candidates[0].taric_code = "39012090"
    workbench.decision.selected_taric_code = "39012090"
    job.items[0].taric_code = "39012090"

    action = build_domain_confirmation_panel_state(job, line_id=job.items[0].line_id).actions[0]

    assert action.allowed is False
    assert "classification.taric_completion_required" in _codes(action)


def test_classification_requires_an_explicitly_selected_candidate() -> None:
    job = _job()
    workbench = job.declaration_classification_workbenches[0]
    workbench.candidates[0].selected = False
    workbench.decision.selected_taric_code = None

    action = build_domain_confirmation_panel_state(job, line_id=job.items[0].line_id).actions[0]

    assert action.allowed is False
    assert "classification.selected_candidate_missing" in _codes(action)


def test_reviewer_can_confirm_selected_taric_despite_missing_classifier_attributes() -> None:
    """A reviewer-entered 10-digit code overrides unresolved AI attributes."""

    job = _job()
    item = job.items[0]
    item.missing_classification_attributes = ["Material", "Intended use"]
    item.classification_candidate_confirmed = False
    job.declaration_classification_workbenches[0].missing_classification_attributes = [
        "Material",
        "Intended use",
    ]

    action = build_domain_confirmation_panel_state(job, line_id=item.line_id).actions[0]

    assert action.allowed is True
    assert any("Material" in reason for reason in action.review_reasons)


def test_stale_classification_result_is_blocked() -> None:
    job = _job()
    job.derived_snapshot_artifacts = [
        artifact.model_copy(update={"stale": True})
        if artifact.kind.value == "classification"
        else artifact
        for artifact in job.derived_snapshot_artifacts
    ]

    action = build_domain_confirmation_panel_state(job, line_id=job.items[0].line_id).actions[0]

    assert action.allowed is False
    assert "classification.snapshot_stale" in _codes(action)


def test_origin_confirmation_ignores_incomplete_valuation() -> None:
    job = _job()
    job.items[0].filing_readiness = _filing(valuation="requires_input")

    result = record_domain_confirmation(
        job,
        request=_request(job, DomainConfirmationDomain.ORIGIN),
        actor_id="reviewer-1",
        occurred_at=_NOW,
    )

    assert result.accepted is True


def test_reviewer_can_override_and_confirm_review_required_product_origin() -> None:
    """A current product-origin value remains reviewer-confirmable despite conflict state."""

    job = _job()
    item = job.items[0]
    item.origin_country = "BE"
    item.filing_readiness = _filing(origin="requires_review")
    origin = job.declaration_origin_preferences[0]
    origin.country_of_origin_result.status = "conflicting"
    origin.country_of_origin_result.country_code = "BE"
    origin.country_of_origin_result.conflicts = ["TR", "BE"]

    action = next(
        candidate
        for candidate in build_domain_confirmation_panel_state(
            job,
            line_id=item.line_id,
        ).actions
        if candidate.domain is DomainConfirmationDomain.ORIGIN
    )
    assert action.allowed is True
    assert "Origin evidence needs review." in action.review_reasons

    result = record_domain_confirmation(
        job,
        request=_request(job, DomainConfirmationDomain.ORIGIN),
        actor_id="reviewer-1",
        occurred_at=_NOW,
    )

    assert result.accepted is True
    assert item.origin_reviewer_confirmed is True


def test_origin_country_can_be_confirmed_before_preference_treatment_selection() -> None:
    """Product-origin approval is independent from A.TR/preference treatment."""

    job = _job()
    item = job.items[0]
    item.origin_country = "BE"
    origin = job.declaration_origin_preferences[0]
    origin.finality = "requires_input"
    origin.status = "missing_evidence"
    origin.missing_evidence = ["agreement_selection"]
    origin.required_evidence = ["agreement_selection"]
    origin.country_of_origin_result.country_code = "BE"

    action = next(
        candidate
        for candidate in build_domain_confirmation_panel_state(job, line_id=item.line_id).actions
        if candidate.domain is DomainConfirmationDomain.ORIGIN
    )

    assert action.allowed is True
    assert any(
        "customs treatment is reviewed separately" in reason.lower()
        for reason in action.review_reasons
    )


def test_reconciled_manual_customs_value_can_override_stale_freight_readiness() -> None:
    """A complete reviewer valuation must remain confirmable after stale producer output."""

    job = _job()
    item = job.items[0]
    item.customs_value = 21500.0
    item.currency = "EUR"
    item.valuation_method_used = "A"
    item.valuation_review_required_assumptions = []
    item.valuation_cascade_review = {
        "selected_method_code": "A",
        "selected_method": "Transaction value",
        "blocking_reasons": [],
        "additions": [],
        "deductions": [],
    }
    item.filing_readiness = _filing(valuation="requires_input")

    action = next(
        candidate
        for candidate in build_domain_confirmation_panel_state(job, line_id=item.line_id).actions
        if candidate.domain is DomainConfirmationDomain.VALUATION
    )

    assert action.allowed is True
    assert "Freight details are required." in action.review_reasons


def test_atr_movement_evidence_is_not_product_origin_proof() -> None:
    job = _job()
    origin = job.declaration_origin_preferences[0]
    origin.country_of_origin_result = None
    origin.non_preferential_origin_country = None
    job.items[0].origin_country = None

    action = build_domain_confirmation_panel_state(job, line_id=job.items[0].line_id).actions[1]

    assert action.allowed is False
    assert "origin.product_origin_missing" in _codes(action)


def test_valuation_confirmation_ignores_unresolved_origin() -> None:
    job = _job()
    job.items[0].filing_readiness = _filing(origin="requires_review")

    result = record_domain_confirmation(
        job,
        request=_request(job, DomainConfirmationDomain.VALUATION),
        actor_id="reviewer-1",
        occurred_at=_NOW,
    )

    assert result.accepted is True


def test_valuation_missing_freight_is_blocked() -> None:
    job = _job()
    result = job.declaration_valuation_worksheet.lines[0].valuation_result
    result.customs_value = None
    result.finality = "requires_input"
    result.missing_information = ("valuation.freight_required",)
    job.items[0].filing_readiness = _filing(valuation="requires_input")

    action = build_domain_confirmation_panel_state(job, line_id=job.items[0].line_id).actions[2]

    assert action.allowed is False
    assert "valuation.freight_required" in _codes(action)


def test_duty_pending_allows_classification_but_blocks_aggregate_approval() -> None:
    job = _job()
    job.declaration_completeness_resolution = SimpleNamespace(
        can_approve=False,
        blockers=[
            SimpleNamespace(
                field_key="duty.treatment_pending",
                reason="Duty treatment is pending.",
                line_id=job.items[0].line_id,
            )
        ],
    )

    panel = build_domain_confirmation_panel_state(job, line_id=job.items[0].line_id)

    assert panel.actions[0].allowed is True
    assert panel.declaration_approval.allowed is False
    assert panel.declaration_approval.blockers[0].reason_code == "duty.treatment_pending"


def test_missing_regulatory_signoff_does_not_invalidate_domain_confirmations() -> None:
    job = _job()
    confirmed = record_domain_confirmation(
        job,
        request=_request(job, DomainConfirmationDomain.CLASSIFICATION),
        actor_id="reviewer-1",
        occurred_at=_NOW,
    )
    assert confirmed.accepted is True
    job.declaration_completeness_resolution = SimpleNamespace(
        can_approve=False,
        blockers=[
            SimpleNamespace(
                field_key="regulatory.manual_signoff",
                reason="Manual signoff is required.",
                line_id=job.items[0].line_id,
            )
        ],
    )

    panel = build_domain_confirmation_panel_state(job, line_id=job.items[0].line_id)

    assert panel.actions[0].confirmed is True
    assert panel.declaration_approval.allowed is False


def test_material_line_edit_invalidates_existing_confirmation() -> None:
    job = _job()
    result = record_domain_confirmation(
        job,
        request=_request(job, DomainConfirmationDomain.CLASSIFICATION),
        actor_id="reviewer-1",
        occurred_at=_NOW,
    )
    assert result.confirmation is not None

    invalidated = invalidate_domain_confirmations(
        job,
        affected_line_ids={job.items[0].line_id},
        reason="material_line_edit",
        occurred_at=_NOW,
    )

    assert invalidated == 1
    assert job.domain_confirmations[0].invalidated_at == _NOW
    assert job.items[0].classification_candidate_confirmed is False
    assert build_domain_confirmation_panel_state(job, line_id=job.items[0].line_id).actions[0].confirmed is False


def test_snapshot_mismatch_rejects_confirmation() -> None:
    job = _job()
    request = _request(job, DomainConfirmationDomain.CLASSIFICATION).model_copy(
        update={"source_snapshot_sha256": "b" * 64}
    )

    result = record_domain_confirmation(job, request=request, actor_id="reviewer-1", occurred_at=_NOW)

    assert result.accepted is False
    assert result.blockers[0].reason_code == "domain_confirmation.snapshot_mismatch"


def test_duplicate_confirmation_request_is_idempotent() -> None:
    job = _job()
    request = _request(job, DomainConfirmationDomain.CLASSIFICATION)

    first = record_domain_confirmation(job, request=request, actor_id="reviewer-1", occurred_at=_NOW)
    second = record_domain_confirmation(job, request=request, actor_id="reviewer-1", occurred_at=_NOW)

    assert first.accepted is True
    assert second.accepted is True
    assert second.idempotent is True
    assert len(job.domain_confirmations) == 1


def test_packet_audit_export_preserves_separate_domain_confirmation_records() -> None:
    job = _job()
    result = record_domain_confirmation(
        job,
        request=_request(job, DomainConfirmationDomain.ORIGIN),
        actor_id="reviewer-1",
        occurred_at=_NOW,
    )
    assert result.confirmation is not None

    exported = build_declaration_packet_review_export(
        job_id=job.job_id,
        shipment_id=job.job_id,
        generated_at=_NOW,
        packet_summary=PacketReviewSummary(),
        domain_confirmations=job.domain_confirmations,
    )

    assert [item.domain for item in exported.domain_confirmations] == [DomainConfirmationDomain.ORIGIN]
    assert exported.domain_confirmations[0].decision_id == "origin-1"


def test_tab_controls_hide_duplicate_classification_domain_action() -> None:
    job = _job()
    job.items[0].filing_readiness = _filing(origin="requires_review", valuation="requires_input")
    state = build_domain_confirmation_panel_state(job, line_id=job.items[0].line_id)

    html = to_xml(
        ItemDetailPanel(
            job.job_id,
            0,
            job.items[0],
            domain_confirmation_state=state,
        )
    )

    assert "Confirm classification" not in html
    assert "Confirm origin" in html
    assert "Confirm valuation" not in html
    assert "Origin evidence needs review." in html
    assert "Approve for declaration" in html
