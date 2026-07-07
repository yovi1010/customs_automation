"""SPR-069 tests for country-origin and preference-result separation."""

from __future__ import annotations

import pytest

from customs_assistant.batch.decision_pipeline import _apply_declaration_origin_to_item
from customs_assistant.batch.declaration_origin import (
    DeclarationOriginLineContext,
    DeclarationOriginPreferenceStatus,
    determine_declaration_origin_preference,
)
from customs_assistant.batch.models import ProcessedLineItem
from customs_assistant.core.models import ConfidenceLevel, OriginEvidence

pytestmark = pytest.mark.asyncio


def _context(
    *,
    source_country: str | None,
    agreement_slug: str | None = None,
    proof_evidence: list[OriginEvidence] | None = None,
    movement_evidence: list[OriginEvidence] | None = None,
) -> DeclarationOriginLineContext:
    """Return minimal declaration origin context for result separation tests."""

    proof_items = proof_evidence or []
    return DeclarationOriginLineContext(
        line_id="spr-069-line",
        taric_code="3901209000",
        description="HDPE resin",
        source_country=source_country,
        destination_market="EU",
        agreement_slug=agreement_slug,
        proof_available=True if proof_items else None,
        proof_type=proof_items[0].value if proof_items else None,
        proof_evidence=proof_items,
        movement_evidence=movement_evidence or [],
    )


def _certificate() -> OriginEvidence:
    """Return certificate-of-origin evidence for Germany."""

    return OriginEvidence(
        evidence_type="other",
        status="needs_review",
        value="certificate_of_origin",
        country="DE",
        document_reference="certificat_origin.pdf#pages=1 field=origin.proof_type",
        notes="Certificate of origin document attached; reviewer validation required before filing.",
    )


def _atr() -> OriginEvidence:
    """Return A.TR movement/free-circulation evidence."""

    return OriginEvidence(
        evidence_type="atr",
        status="needs_review",
        value="A.TR",
        document_reference="A_TR.pdf#pages=1 field=origin.movement_certificate_type",
        notes="A.TR movement/free-circulation evidence; not product-origin proof.",
    )


async def test_certificate_country_survives_missing_agreement_selection() -> None:
    """Missing agreement blocks preference state, not product country origin."""

    result = await determine_declaration_origin_preference(
        _context(source_country="Germany", proof_evidence=[_certificate()])
    )

    assert result.status == DeclarationOriginPreferenceStatus.MISSING_EVIDENCE
    assert result.country_of_origin_result is not None
    assert result.country_of_origin_result.country_code == "DE"
    assert result.country_of_origin_result.status == "present"
    assert result.country_of_origin_result.confidence == ConfidenceLevel.HIGH
    assert result.non_preferential_origin_country == "DE"
    assert result.preferential_origin_country is None
    assert result.preferential_origin_statement is None
    assert result.preference_claimed is False
    assert result.preference_available is False
    assert result.preference_needs_review is False
    assert result.preference_origin_result is not None
    assert result.preference_origin_result.required_evidence == ["agreement_selection"]
    assert "mandatory line context" not in result.explanation
    assert "Select a preferential agreement" in result.explanation
    assert "does not prove preferential origin by itself" in result.explanation
    assert result.duty_treatment_result is not None
    assert result.duty_treatment_result.route == "ordinary_duty"
    assert result.duty_treatment_result.status == "not_selected"
    assert result.duty_treatment_result.preferential_origin_statement is None

    item = ProcessedLineItem(line_number=1, description="HDPE resin", origin_country="DE")
    _apply_declaration_origin_to_item(item, result)

    assert item.origin_country == "DE"
    assert item.origin_review_required is False
    assert item.requires_proof_review is False
    assert item.country_of_origin_result is not None
    assert item.country_of_origin_result.country_code == "DE"
    assert item.preference_origin_result is not None
    assert item.preference_origin_result.required_evidence == ["agreement_selection"]


async def test_invoice_origin_without_proof_keeps_country_with_lower_confidence() -> None:
    """Invoice-origin country remains visible while preference state stays separate."""

    result = await determine_declaration_origin_preference(
        _context(source_country="China")
    )

    assert result.country_of_origin_result is not None
    assert result.country_of_origin_result.country_code == "CN"
    assert result.country_of_origin_result.confidence == ConfidenceLevel.LOW
    assert result.non_preferential_origin_country == "CN"
    assert result.preference_claimed is False
    assert result.preference_available is False
    assert result.preference_origin_result is not None
    assert "agreement_selection" in result.preference_origin_result.required_evidence

    item = ProcessedLineItem(line_number=1, description="Invoice line", origin_country="CN")
    _apply_declaration_origin_to_item(item, result)

    assert item.origin_country == "CN"
    assert item.origin_confidence == ConfidenceLevel.LOW
    assert item.origin_review_required is False
    assert item.country_of_origin_result is not None
    assert item.country_of_origin_result.country_code == "CN"


async def test_atr_customs_union_route_does_not_become_product_origin_proof() -> None:
    """A.TR routes duty treatment review while certificate evidence keeps origin DE."""

    result = await determine_declaration_origin_preference(
        _context(
            source_country="DE",
            proof_evidence=[_certificate()],
            movement_evidence=[_atr()],
        )
    )

    assert result.country_of_origin_result is not None
    assert result.country_of_origin_result.country_code == "DE"
    assert result.non_preferential_origin_country == "DE"
    assert result.movement_free_circulation_document == "A.TR"
    assert result.preference_claimed is True
    assert result.preference_available is False
    assert result.preference_needs_review is True
    assert result.duty_treatment_result is not None
    assert result.duty_treatment_result.route == "customs_union"
    assert result.duty_treatment_result.status == "requires_review"
    assert result.duty_treatment_result.required_actions == ["manual_treatment_review"]
    assert result.duty_treatment_result.non_preferential_origin_country == "DE"
    assert result.duty_treatment_result.preferential_origin_statement is None
    assert result.duty_treatment_result.movement_free_circulation_document == "A.TR"
    assert result.proof_type == "certificate_of_origin"
    assert result.proof_type != "A.TR"

    item = ProcessedLineItem(line_number=1, description="HDPE resin", origin_country="DE")
    _apply_declaration_origin_to_item(item, result)

    assert item.origin_country == "DE"
    assert item.duty_treatment_result is not None
    assert item.duty_treatment_result.route == "customs_union"
    assert item.requires_proof_review is False
    assert item.proof_of_origin == "certificate_of_origin"
    assert item.origin_evidence_attachments
    assert item.origin_evidence_attachments[0].filename == "certificat_origin.pdf"
    assert item.origin_evidence_attachments[0].proof_type == "certificate_of_origin"
    assert item.origin_evidence_attachments[0].extracted_origin_country == "DE"
    assert item.origin_evidence_attachments[0].extraction_status == "extracted"
    assert any(
        attachment.filename == "A_TR.pdf" and attachment.proof_type == "A.TR"
        for attachment in item.origin_evidence_attachments
    )
    assert any(
        evidence == "A.TR movement/free-circulation evidence; not product-origin proof."
        for evidence in item.origin_evidence
    )


async def test_missing_origin_country_blocks_country_even_when_agreement_selected() -> None:
    """Agreement selection cannot make preference proceed without country origin."""

    result = await determine_declaration_origin_preference(
        _context(source_country=None, agreement_slug="uk_eu")
    )

    assert result.country_of_origin_result is not None
    assert result.country_of_origin_result.country_code is None
    assert result.country_of_origin_result.status == "missing"
    assert result.preference_claimed is True
    assert result.preference_available is False
    assert result.preference_needs_review is True
    assert result.duty_treatment_result is not None
    assert result.duty_treatment_result.route == "preferential_agreement"
    assert result.preference_origin_result is not None
    assert result.preference_origin_result.required_evidence == ["source_country"]

    item = ProcessedLineItem(line_number=1, description="HDPE resin", origin_country=None)
    _apply_declaration_origin_to_item(item, result)

    assert item.origin_country is None
    assert item.origin_review_required is True
    assert "source_country" in item.missing_information
