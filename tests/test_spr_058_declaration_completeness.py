"""Tests for SPR-058 declaration completeness resolver."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationDecision,
    DeclarationClassificationDecisionStatus,
    DeclarationClassificationWorkbench,
)
from customs_assistant.batch.declaration_completeness import (
    DeclarationCompletenessStatus,
    DeclarationCompletenessWaiver,
    build_declaration_completeness_resolution,
)
from customs_assistant.batch.declaration_lines import (
    DeclarationDocumentReference,
    DeclarationLineControl,
    DeclarationLineControlType,
    NormalizedDeclarationLine,
)
from customs_assistant.batch.declaration_origin import (
    DeclarationOriginPreferenceResult,
    DeclarationOriginPreferenceStatus,
    DeclarationOriginReviewAction,
)
from customs_assistant.batch.document_intelligence import DeclarationMissingSourceWarning
from customs_assistant.batch.taric_enrichment import (
    DeclarationTaricEnrichment,
    DeclarationTaricReviewAction,
)
from customs_assistant.core.approval import ApprovalRecord, ReviewerRole
from customs_assistant.core.regulatory_context import TaricRegulatoryContext

if TYPE_CHECKING:
    from customs_assistant.valuation.declaration_worksheet import DeclarationValuationWorksheet


def _line(**updates: object) -> NormalizedDeclarationLine:
    values: dict[str, object] = {
        "line_id": "decl-line-001",
        "source_line_id": "src-1",
        "description": "Widget assembly",
        "quantity": 10,
        "unit": "pcs",
        "value": "100.00",
        "currency": "EUR",
        "origin_country": "CA",
        "document_references": [
            DeclarationDocumentReference(
                source_document="invoice.pdf",
                field_path="goods[1].description",
                excerpt="Widget assembly",
                page_number=1,
            )
        ],
    }
    values.update(updates)
    return NormalizedDeclarationLine.model_validate(values)


def _classification(*, approved: bool = True) -> DeclarationClassificationWorkbench:
    return DeclarationClassificationWorkbench(
        line_id="decl-line-001",
        source_line_id="src-1",
        description="Widget assembly",
        decision=DeclarationClassificationDecision(
            status=(
                DeclarationClassificationDecisionStatus.APPROVED
                if approved
                else DeclarationClassificationDecisionStatus.PENDING
            ),
            selected_taric_code="8501101000" if approved else None,
        ),
        can_advance_to_taric_enrichment=approved,
    )


def _taric(*, blocked: bool = False) -> DeclarationTaricEnrichment:
    return DeclarationTaricEnrichment(
        line_id="decl-line-001",
        taric_code="8501101000",
        origin_country="CA",
        regulatory_context=TaricRegulatoryContext.model_validate(
            {
                "effective_date": "2024-01-15",
                "origin_country": "CA",
                "destination_country": "BG",
                "customs_procedure": "4000",
                "preference": "none",
            }
        ),
        mfn_duty_rate=0.0,
        regulatory_summary="No blocking TARIC actions.",
        review_actions=[
            DeclarationTaricReviewAction(
                action_id="additional_code:additional_taric_code:552",
                label="Confirm additional TARIC code",
                category="additional_code",
                blocking=True,
                reason="Additional code required.",
            )
        ]
        if blocked
        else [],
        blocking_action_count=1 if blocked else 0,
    )


def _origin(
    status: DeclarationOriginPreferenceStatus = DeclarationOriginPreferenceStatus.QUALIFIES,
) -> DeclarationOriginPreferenceResult:
    return DeclarationOriginPreferenceResult(
        line_id="decl-line-001",
        taric_code="8501101000",
        source_country="CA",
        destination_market="EU",
        agreement_slug="ceta",
        status=status,
        preference_eligible=status is DeclarationOriginPreferenceStatus.QUALIFIES,
        missing_evidence=["supplier declaration"] if status is DeclarationOriginPreferenceStatus.MISSING_EVIDENCE else [],
        review_actions=[
            DeclarationOriginReviewAction(
                action_id="origin-proof",
                label="Confirm supplier declaration",
                category="proof",
                blocking=True,
                reason="Supplier declaration is missing.",
            )
        ]
        if status is DeclarationOriginPreferenceStatus.MISSING_EVIDENCE
        else [],
        summary="Origin qualifies.",
    )


def _valuation(*, approved: bool = True) -> DeclarationValuationWorksheet:
    line = SimpleNamespace(
        line_id="decl-line-001",
        can_approve=approved,
        review_actions=[]
        if approved
        else [
            SimpleNamespace(
                action_id="valuation:manual-value",
                label="Confirm customs value",
                blocking=True,
                reason="Manual customs value evidence is missing.",
            )
        ],
    )
    return cast(
        "DeclarationValuationWorksheet",
        SimpleNamespace(lines=[line], can_approve=approved),
    )


def test_completeness_resolution_allows_approval_when_gates_are_complete() -> None:
    """Complete line, workflow, and evidence gates allow declaration approval."""

    resolution = build_declaration_completeness_resolution(
        shipment_id="decl-001",
        lines=[_line()],
        classifications=[_classification()],
        taric_enrichments=[_taric()],
        origin_preferences=[_origin()],
        valuation_worksheet=_valuation(),
    )

    assert resolution.can_approve is True
    assert resolution.blockers == []
    assert resolution.lines[0].can_approve is True
    assert "passed" in resolution.summary


def test_completeness_resolution_groups_blockers_by_responsible_role() -> None:
    """Missing facts and workflow gates produce targeted role-grouped blockers."""

    line = _line(
        quantity=None,
        value=None,
        origin_country=None,
        document_references=[],
        missing_source_warnings=[
            DeclarationMissingSourceWarning(
                field_key="country_of_origin",
                message="Origin country is contradicted across invoice and certificate.",
                severity="blocked",
            )
        ],
        controls=[
            DeclarationLineControl(
                control_type=DeclarationLineControlType.DUPLICATE_REVIEW,
                reason="Potential duplicate.",
                blocking=True,
            )
        ],
    )

    resolution = build_declaration_completeness_resolution(
        shipment_id="decl-001",
        lines=[line],
        classifications=[],
        taric_enrichments=[_taric(blocked=True)],
        origin_preferences=[_origin(DeclarationOriginPreferenceStatus.MISSING_EVIDENCE)],
        valuation_worksheet=_valuation(approved=False),
        approval_records=[
            ApprovalRecord(
                target_id="decl-line-001",
                required_review_roles=(ReviewerRole.CLASSIFICATION_REVIEWER,),
            )
        ],
    )

    grouped_roles = {group.role for group in resolution.role_groups}
    blocker_keys = {blocker.field_key for blocker in resolution.blockers}

    assert resolution.can_approve is False
    assert ReviewerRole.PREPARER in grouped_roles
    assert ReviewerRole.CLASSIFICATION_REVIEWER in grouped_roles
    assert ReviewerRole.REGULATORY_REVIEWER in grouped_roles
    assert ReviewerRole.ORIGIN_REVIEWER in grouped_roles
    assert ReviewerRole.VALUATION_REVIEWER in grouped_roles
    assert "line.value" in blocker_keys
    assert "line.warning.country_of_origin" in blocker_keys
    assert "classification.workbench" in blocker_keys
    assert "origin.evidence" in blocker_keys
    assert any(blocker.status is DeclarationCompletenessStatus.CONFLICTING for blocker in resolution.blockers)
    assert any("supplier declaration" in question.lower() for question in resolution.follow_up_questions)


def test_completeness_waiver_clears_explicit_missing_field() -> None:
    """Reviewer waivers clear selected blockers without hiding the waiver reason."""

    resolution = build_declaration_completeness_resolution(
        shipment_id="decl-001",
        lines=[_line(value=None)],
        classifications=[_classification()],
        taric_enrichments=[_taric()],
        origin_preferences=[_origin()],
        valuation_worksheet=_valuation(),
        waivers=[
            DeclarationCompletenessWaiver(
                waiver_id="waiver-line-value",
                field_key="line.value",
                line_id="decl-line-001",
                reason="Value supplied in a broker system outside this packet.",
                reviewer="Mira",
            )
        ],
    )

    waived = next(field for field in resolution.lines[0].fields if field.field_key == "line.value")

    assert resolution.can_approve is True
    assert waived.status is DeclarationCompletenessStatus.WAIVED
    assert waived.blocking is False
    assert waived.waiver is not None
    assert waived.waiver.reviewer == "Mira"
