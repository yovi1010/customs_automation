"""Tests for SPR-060 declaration-ready export packages."""

from __future__ import annotations

import io
import json
import zipfile
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import cast

from openpyxl import load_workbook

from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationDecision,
    DeclarationClassificationDecisionStatus,
    DeclarationClassificationWorkbench,
)
from customs_assistant.batch.declaration_completeness import (
    build_declaration_completeness_resolution,
)
from customs_assistant.batch.declaration_export import (
    DeclarationFieldStatus,
    build_declaration_export_package,
)
from customs_assistant.batch.declaration_lines import (
    DeclarationDocumentReference,
    NormalizedDeclarationLine,
)
from customs_assistant.batch.declaration_origin import (
    DeclarationOriginPreferenceResult,
    DeclarationOriginPreferenceStatus,
)
from customs_assistant.batch.taric_enrichment import DeclarationTaricEnrichment
from customs_assistant.core.approval import (
    ApprovalActor,
    ApprovalDecision,
    ApprovalRecord,
    ApprovalState,
    ApprovalTargetType,
    ReviewerRole,
)
from customs_assistant.core.audit_evidence import (
    AuditEvidencePack,
    AuditEvidenceProvenance,
    AuditLineageReference,
    AuditReviewerDecision,
    AuditSourceExcerpt,
    AuditSubject,
    build_audit_evidence_pack,
)
from customs_assistant.core.models import Citation, OriginClaimEvidencePack, ReviewerOverride
from customs_assistant.core.regulatory_context import TaricRegulatoryContext
from customs_assistant.valuation.declaration_worksheet import DeclarationValuationReviewerOverride

DECIDED_AT = datetime(2026, 5, 22, 9, 30, tzinfo=UTC)


def _line(**updates: object) -> NormalizedDeclarationLine:
    values: dict[str, object] = {
        "line_id": "decl-line-001",
        "source_line_id": "src-line-1",
        "description": "Industrial power supply",
        "quantity": 4,
        "unit": "pcs",
        "net_mass": "12 kg",
        "gross_mass": "14 kg",
        "value": "1000.00",
        "currency": "EUR",
        "origin_country": "VN",
        "document_references": [
            DeclarationDocumentReference(
                source_document="invoice.pdf",
                field_path="goods[1].description",
                excerpt="Industrial power supply",
                page_number=1,
            )
        ],
    }
    values.update(updates)
    return NormalizedDeclarationLine.model_validate(values)


def _classification() -> DeclarationClassificationWorkbench:
    return DeclarationClassificationWorkbench(
        line_id="decl-line-001",
        source_line_id="src-line-1",
        description="Industrial power supply",
        legal_notes=["GIR 1", "GIR 6"],
        decision=DeclarationClassificationDecision(
            status=DeclarationClassificationDecisionStatus.APPROVED,
            selected_taric_code="8504409090",
            reviewer="classification-reviewer",
            notes="Reviewed against technical description.",
            decided_at=DECIDED_AT,
        ),
        can_advance_to_taric_enrichment=True,
    )


def _taric() -> DeclarationTaricEnrichment:
    return DeclarationTaricEnrichment(
        line_id="decl-line-001",
        taric_code="8504409090",
        origin_country="VN",
        regulatory_context=TaricRegulatoryContext.model_validate(
            {
                "effective_date": "2024-01-15",
                "origin_country": "VN",
                "destination_country": "BG",
                "customs_procedure": "4000",
                "preference": "evfta",
            }
        ),
        mfn_duty_rate=2.7,
        regulatory_summary="No blocking TARIC actions.",
    )


def _origin() -> DeclarationOriginPreferenceResult:
    return DeclarationOriginPreferenceResult(
        line_id="decl-line-001",
        taric_code="8504409090",
        source_country="VN",
        destination_market="EU",
        agreement_slug="evfta",
        agreement_name="EU-Vietnam FTA",
        status=DeclarationOriginPreferenceStatus.QUALIFIES,
        preference_eligible=True,
        proof_type="Statement on origin",
        accepted_proofs=["Statement on origin"],
        treaty_citations=[
            Citation(
                source_type="agreement",
                title="EVFTA Protocol 1",
                citation="Protocol 1 Article 15",
                url_or_path="https://example.test/evfta",
            )
        ],
        summary="Origin qualifies with proof.",
    )


def _valuation() -> object:
    line = SimpleNamespace(
        line_id="decl-line-001",
        valuation_result=SimpleNamespace(
            decision_id="val-article-70",
            customs_value=Decimal("1040.00"),
        ),
        duty=SimpleNamespace(
            duty_rate=Decimal("0.027"),
            duty_amount=Decimal("28.08"),
        ),
        source_references=["invoice.pdf p.1"],
        can_approve=True,
        review_actions=[],
    )
    return SimpleNamespace(lines=[line], can_approve=True)


def _incomplete_zero_valuation() -> object:
    line = SimpleNamespace(
        line_id="decl-line-001",
        valuation_result=SimpleNamespace(
            decision_id="val-requires-input",
            customs_value=Decimal("0.0"),
            finality="requires_input",
            missing_information=["freight_to_eu_border"],
            calculation_blockers=["freight_to_eu_border"],
            fallback_reason="Freight to the EU border must be confirmed.",
            review_required=True,
        ),
        duty=SimpleNamespace(
            duty_rate=None,
            duty_amount=None,
        ),
        source_references=["invoice.pdf p.1"],
        can_approve=False,
        review_actions=[
            SimpleNamespace(
                action_id="decl-line-001:cascade_blocker:1",
                label="Resolve valuation cascade blocker",
                reason="Freight to the EU border must be confirmed.",
                field_path="freight_to_eu_border",
                blocking=True,
            )
        ],
    )
    return SimpleNamespace(lines=[line], can_approve=False)


def _final_zero_valuation() -> object:
    line = SimpleNamespace(
        line_id="decl-line-001",
        valuation_result=SimpleNamespace(
            decision_id="val-final-zero",
            customs_value=Decimal("0.0"),
            finality="final",
            missing_information=[],
            calculation_blockers=[],
            review_required=False,
        ),
        duty=SimpleNamespace(duty_rate=Decimal("0"), duty_amount=Decimal("0")),
        source_references=["invoice.pdf p.1", "reviewer-confirmed-zero"],
        can_approve=True,
        review_actions=[],
    )
    return SimpleNamespace(lines=[line], can_approve=True)


def _approval_record() -> ApprovalRecord:
    decision = ApprovalDecision(
        decision_id="review-classification-1",
        target_id="decl-line-001",
        target_type=ApprovalTargetType.DECLARATION_LINE,
        state=ApprovalState.REVIEWED,
        actor=ApprovalActor(
            actor_id="reviewer:classification",
            role=ReviewerRole.CLASSIFICATION_REVIEWER,
        ),
        reason="Classification and source evidence reviewed.",
        decided_at=DECIDED_AT,
    )
    return ApprovalRecord(
        target_id="decl-line-001",
        target_type=ApprovalTargetType.DECLARATION_LINE,
        current_state=ApprovalState.REVIEWED,
        decisions=(decision,),
        required_review_roles=(ReviewerRole.CLASSIFICATION_REVIEWER,),
    )


def _audit_pack() -> AuditEvidencePack:
    source = AuditSourceExcerpt(
        excerpt_id="src-invoice-1",
        source_type="ocr",
        title="Commercial invoice line 1",
        citation="invoice.pdf p.1 line 8",
        excerpt="Industrial power supply, EUR 1000.00.",
        provenance=(
            AuditEvidenceProvenance(
                provenance_id="prov-invoice-1",
                source_type="ocr",
                source_reference="invoice.pdf",
                page_number=1,
                line_number=8,
                checksum_sha256="a" * 64,
                captured_at=DECIDED_AT,
            ),
        ),
    )
    reviewer_decision = AuditReviewerDecision.from_approval_decision(
        ApprovalDecision(
            decision_id="audit-review-1",
            target_id="decl-line-001",
            target_type=ApprovalTargetType.DECLARATION_LINE,
            state=ApprovalState.REVIEWED,
            actor=ApprovalActor(
                actor_id="reviewer:classification",
                role=ReviewerRole.CLASSIFICATION_REVIEWER,
            ),
            reason="Reviewed reusable evidence pack.",
            decided_at=DECIDED_AT,
        )
    )
    return build_audit_evidence_pack(
        subject=AuditSubject(
            subject_id="decl-line-001",
            subject_type="declaration_line",
            display_name="Industrial power supply",
            description="Industrial power supply",
            declaration_id="decl-001",
            line_id="decl-line-001",
            taric_code="8504409090",
            origin_country="VN",
        ),
        source_excerpts=(source,),
        reviewer_decisions=(reviewer_decision,),
        lineage=(
            AuditLineageReference(
                lineage_id="cls-8504409090",
                domain="classification",
                model_provider="openai",
                model_id="gpt-5-mini",
                prompt_sha="abc123def456",
                content_version="TARIC-2026-05",
                correlation_id="decl-001",
                decided_at=DECIDED_AT,
                source_excerpt_ids=("src-invoice-1",),
            ),
        ),
        generated_at=DECIDED_AT,
    )


def _complete_resolution(line: NormalizedDeclarationLine):
    return build_declaration_completeness_resolution(
        shipment_id="decl-001",
        lines=[line],
        classifications=[_classification()],
        taric_enrichments=[_taric()],
        origin_preferences=[_origin()],
        valuation_worksheet=cast("object", _valuation()),
        approval_records=[_approval_record()],
    )


def test_declaration_export_package_contains_csv_xlsx_json_and_zip() -> None:
    """Declaration exports include broker files, EUCDM maps, and audit dossier."""

    line = _line()
    package = build_declaration_export_package(
        declaration_id="decl-001",
        lines=[line],
        completeness_resolution=_complete_resolution(line),
        classifications=[_classification()],
        taric_enrichments=[_taric()],
        origin_preferences=[_origin()],
        valuation_worksheet=_valuation(),
        approval_records=[_approval_record()],
        audit_packs=[_audit_pack()],
    )

    assert package.manifest.can_file is True
    assert "8504409090" in package.csv_text
    assert "Statement on origin" in package.csv_text
    assert any(entry.eucdm_data_element == "6/14" for entry in package.field_map)
    assert any(entry.sad_box == "Box 33" for entry in package.field_map)
    assert any(entry.cds_data_element == "DE 6/14" for entry in package.field_map)
    assert package.sad_shape.shape_name == "sad"
    assert package.cds_shape.shape_name == "cds"
    assert package.evidence_dossier.content_versions[0].version == "TARIC-2026-05"
    assert any("Protocol 1" in citation.citation for citation in package.evidence_dossier.citations)
    assert {decision.decision_id for decision in package.evidence_dossier.reviewer_decisions} >= {
        "review-classification-1",
        "audit-review-1",
    }

    wb = load_workbook(io.BytesIO(package.excel_bytes))
    assert wb.sheetnames == ["Declaration Lines", "EUCDM Field Map", "Evidence Dossier"]
    wb.close()

    with zipfile.ZipFile(io.BytesIO(package.broker_package_bytes)) as archive:
        assert set(archive.namelist()) == {
            "manifest.json",
            "declaration.csv",
            "declaration.xlsx",
            "audit.json",
            "eucdm_field_map.json",
            "sad_ready.json",
            "cds_ready.json",
            "evidence_dossier.json",
        }
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["declaration_id"] == "decl-001"
        assert manifest["can_file"] is True


def test_declaration_export_suppresses_incomplete_zero_customs_value() -> None:
    """Incomplete valuation placeholders are blocked instead of exported as zero."""

    package = build_declaration_export_package(
        declaration_id="decl-001",
        lines=[_line()],
        valuation_worksheet=_incomplete_zero_valuation(),
    )

    customs_value_entry = next(entry for entry in package.field_map if entry.source_path == "valuation.approval")

    assert customs_value_entry.value is None
    assert customs_value_entry.status is DeclarationFieldStatus.BLOCKED
    assert package.manifest.can_file is False
    assert any(
        assumption.field_key == "valuation.customs_value"
        and assumption.line_id == "decl-line-001"
        and "Freight to the EU border" in assumption.reason
        for assumption in package.evidence_dossier.unresolved_assumptions
    )


def test_declaration_export_allows_final_zero_customs_value() -> None:
    """A reviewed final zero remains exportable when no valuation blocker exists."""

    package = build_declaration_export_package(
        declaration_id="decl-001",
        lines=[_line(value="0.00")],
        valuation_worksheet=_final_zero_valuation(),
    )

    customs_value_entry = next(entry for entry in package.field_map if entry.source_path == "valuation.approval")

    assert customs_value_entry.value == "0.0"
    assert customs_value_entry.status is DeclarationFieldStatus.READY
    assert not package.evidence_dossier.unresolved_assumptions


def test_declaration_export_dossier_carries_unresolved_assumptions() -> None:
    """Completeness blockers are preserved instead of hidden in broker exports."""

    line = _line(value=None)
    resolution = build_declaration_completeness_resolution(
        shipment_id="decl-001",
        lines=[line],
        classifications=[_classification()],
        taric_enrichments=[_taric()],
        origin_preferences=[_origin()],
        valuation_worksheet=cast("object", _valuation()),
    )

    package = build_declaration_export_package(
        declaration_id="decl-001",
        lines=[line],
        completeness_resolution=resolution,
        classifications=[_classification()],
        taric_enrichments=[_taric()],
        origin_preferences=[_origin()],
        valuation_worksheet=_valuation(),
    )

    assumption = package.evidence_dossier.unresolved_assumptions[0]
    value_entry = next(entry for entry in package.field_map if entry.source_path == "line.value")

    assert package.manifest.can_file is False
    assert assumption.field_key == "line.value"
    assert "Invoice value is required" in assumption.reason
    assert value_entry.status is DeclarationFieldStatus.BLOCKED
    assert "Invoice value is required" in package.csv_text


def test_declaration_export_blocks_direct_filing_on_origin_evidence_pack_gaps() -> None:
    """Origin evidence-pack blockers make the broker package non-fileable."""

    origin = _origin().model_copy(
        update={
            "status": DeclarationOriginPreferenceStatus.MISSING_EVIDENCE,
            "preference_eligible": None,
            "missing_evidence": ["statement_on_origin"],
            "origin_evidence_pack": OriginClaimEvidencePack(
                agreement_slug="gsp_standard",
                agreement_name="GSP Standard",
                readiness="review_required",
                missing_evidence=["statement_on_origin"],
                review_reasons=[
                    "REX registration must be paired with a statement on origin."
                ],
            ),
        }
    )

    package = build_declaration_export_package(
        declaration_id="decl-001",
        lines=[_line()],
        classifications=[_classification()],
        taric_enrichments=[_taric()],
        origin_preferences=[origin],
        valuation_worksheet=_valuation(),
    )

    assert package.manifest.can_file is False
    assert any(
        assumption.field_key == "origin.statement_on_origin"
        for assumption in package.evidence_dossier.unresolved_assumptions
    )


def test_declaration_export_surfaces_origin_and_valuation_overrides() -> None:
    """Reviewer overrides are visible in export evidence refs and dossier decisions."""

    line = _line()
    origin = _origin().model_copy(
        update={
            "override_applied": True,
            "applied_override": ReviewerOverride(
                override_id="origin-override-1",
                reviewer_identity="origin.reviewer@example.test",
                scope="direct_transport_non_manipulation_evidence",
                justification="Reviewed transport file confirms non-manipulation.",
                evidence_references=["bill-of-lading:12"],
                original_decision_id="origin-decision-1",
                recorded_at=DECIDED_AT,
            ),
        }
    )
    valuation_override = ReviewerOverride(
        override_id="valuation-override-1",
        reviewer_identity="valuation.reviewer@example.test",
        scope="ddp_pending_reverse_inputs",
        justification="Reviewed contract confirms DDP price excludes import VAT.",
        evidence_references=["contract:ddp-clause"],
        original_decision_id="valuation-decision-1",
        recorded_at=DECIDED_AT,
    )
    line_override = DeclarationValuationReviewerOverride(
        override_id="line-duty-override",
        scope="line",
        field_path="duty_amount_override",
        value=28.08,
        line_id="decl-line-001",
        reason="Specific duty amount reviewed by valuation lead.",
        reviewer="valuation.reviewer@example.test",
        decided_at=DECIDED_AT,
    )
    valuation = SimpleNamespace(
        lines=[
            SimpleNamespace(
                line_id="decl-line-001",
                valuation_result=SimpleNamespace(
                    decision_id="valuation-decision-1",
                    customs_value=Decimal("1040.00"),
                    applied_override=valuation_override,
                ),
                duty=SimpleNamespace(duty_rate=Decimal("0.027"), duty_amount=Decimal("28.08")),
                source_references=["invoice.pdf p.1"],
                reviewer_overrides=[line_override],
                can_approve=True,
                review_actions=[],
            )
        ],
        can_approve=True,
    )

    package = build_declaration_export_package(
        declaration_id="decl-001",
        lines=[line],
        origin_preferences=[origin],
        valuation_worksheet=valuation,
    )

    decision_ids = {decision.decision_id for decision in package.evidence_dossier.reviewer_decisions}
    customs_value_entry = next(entry for entry in package.field_map if entry.source_path == "valuation.approval")
    document_entry = next(entry for entry in package.field_map if entry.source_path == "line.document_references")

    assert decision_ids >= {
        "override:origin-override-1",
        "override:valuation-override-1",
        "valuation_override:line-duty-override",
    }
    assert "override:valuation-override-1" in customs_value_entry.evidence_refs
    assert "contract:ddp-clause" in customs_value_entry.evidence_refs
    assert "override:origin-override-1" in document_entry.evidence_refs
    assert "bill-of-lading:12" in document_entry.evidence_refs
