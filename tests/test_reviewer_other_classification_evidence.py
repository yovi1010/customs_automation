"""Reviewer-Other documents stay corroborating classification evidence only."""

from __future__ import annotations

from customs_assistant.batch.declaration_classification import (
    build_classification_evidence_dossier,
)
from customs_assistant.batch.declaration_lines import (
    NormalizedDeclarationLine,
    build_classification_evidence_profile,
    document_code_may_support_classification,
)
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationSourceAnchor,
    DocumentEvidenceUse,
    DocumentInput,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    GoodsDeclarationFacts,
    InvoiceDeclarationFacts,
    SegmentEvidenceAuthority,
    SupportingFactReliability,
    document_evidence_uses,
    document_fact_reliability,
    document_field_evidence_uses,
)
from customs_assistant.batch.document_intelligence.reconciler.coordinator import (
    _other_label_for_reviewer_document,
)
from customs_assistant.batch.document_intelligence.review_schemas import get_review_schema
from customs_assistant.batch.document_intelligence.segment_authority import (
    segment_evidence_authority,
)


def _fact(
    key: str,
    value: str,
    *,
    source_document: str,
    document_type: DocumentType,
    category: DeclarationFactCategory = DeclarationFactCategory.GOODS,
) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=category,
        value=value,
        confidence=0.9,
        material=True,
        anchors=[
            DeclarationSourceAnchor(
                source_document=source_document,
                field_path=key,
                excerpt=f"{key}: {value}",
                source_document_type=document_type,
                source_role=DocumentRole.SUPPORTING_GOODS_DETAIL,
            )
        ],
    )


def test_reviewer_other_goods_and_hs_are_corroborating_classification() -> None:
    """Other keeps goods/HS as classification evidence and money fields review-only."""

    assert document_evidence_uses(DocumentType.OTHER) == [
        DocumentEvidenceUse.CLASSIFICATION,
        DocumentEvidenceUse.REVIEW_ONLY,
    ]
    assert DocumentEvidenceUse.ORIGIN not in document_evidence_uses(DocumentType.OTHER)
    assert DocumentEvidenceUse.VALUATION not in document_evidence_uses(DocumentType.OTHER)
    assert document_field_evidence_uses(DocumentType.OTHER, "goods.description") == [
        DocumentEvidenceUse.CLASSIFICATION,
        DocumentEvidenceUse.REVIEW_ONLY,
    ]
    assert document_field_evidence_uses(DocumentType.OTHER, "goods.hs_code") == [
        DocumentEvidenceUse.CLASSIFICATION,
        DocumentEvidenceUse.REVIEW_ONLY,
    ]
    assert document_field_evidence_uses(DocumentType.OTHER, "invoice.total_amount") == [
        DocumentEvidenceUse.REVIEW_ONLY
    ]
    assert document_field_evidence_uses(
        DocumentType.OTHER,
        "origin.claimed_origin",
        value="Turkey",
    ) == [DocumentEvidenceUse.REVIEW_ONLY]
    assert (
        document_fact_reliability(
            DocumentType.OTHER,
            "goods.description",
            role=DocumentRole.SUPPORTING_GOODS_DETAIL,
        )
        is SupportingFactReliability.CORROBORATING
    )
    assert (
        document_fact_reliability(
            DocumentType.OTHER,
            "invoice.total_amount",
            role=DocumentRole.SUPPORTING_GOODS_DETAIL,
        )
        is SupportingFactReliability.REVIEW_ONLY
    )


def test_reviewer_other_segment_authority_requires_confirmation() -> None:
    """Unconfirmed Other stays unknown; confirmed goods-detail Other is supporting."""

    unknown, _reason = segment_evidence_authority(
        "phosphoric acid 2809",
        document_type=DocumentType.OTHER,
        role=DocumentRole.SUPPORTING_GOODS_DETAIL,
    )
    assert unknown is SegmentEvidenceAuthority.UNKNOWN

    confirmed, _reason = segment_evidence_authority(
        "phosphoric acid 2809",
        document_type=DocumentType.OTHER,
        role=DocumentRole.SUPPORTING_GOODS_DETAIL,
        reviewer_confirmed=True,
    )
    assert confirmed is SegmentEvidenceAuthority.SUPPORTING_SOURCE


def test_reviewer_other_schema_extracts_technical_goods_fields() -> None:
    """Other review uses inspection-style goods fields, not invoice totals."""

    schema = get_review_schema(DocumentType.OTHER)
    field_keys = {field.key for field in schema.fields}
    assert schema.role is DocumentRole.SUPPORTING_GOODS_DETAIL
    assert "goods.description" in field_keys
    assert "goods.document_hs_code" in field_keys
    assert "goods.grade_or_application" in field_keys
    assert "invoice.total_amount" not in field_keys
    assert "invoice.invoice_number" not in field_keys


def test_reviewer_other_other_label_uses_filename_stem() -> None:
    """Confirmed Other keeps a short filename label when triage has no better type."""

    document = DocumentInput(filename="NOA-TOMRIZ PHO ACID 25MT.pdf", text="phosphoric acid")
    record = DocumentRecord(filename=document.filename, document_type=DocumentType.OTHER)
    assert _other_label_for_reviewer_document(document, record) == "NOA-TOMRIZ PHO ACID 25MT"


def test_reviewer_other_facts_reach_classification_dossier() -> None:
    """OCR goods/HS from reviewer Other enter classification with corroborating strength."""

    other_name = "NOA-TOMRIZ PHO ACID 25MT.pdf"
    goods_line = DeclarationGoodsLine(
        line_id="goods-001",
        description=_fact(
            "goods.description",
            "phosphoric acid",
            source_document=other_name,
            document_type=DocumentType.OTHER,
        ),
        hs_code=_fact(
            "goods.hs_code",
            "28092000",
            source_document=other_name,
            document_type=DocumentType.OTHER,
        ),
        source_document_type=DocumentType.OTHER,
    )
    fact_bundle = DeclarationFactBundle(
        goods=GoodsDeclarationFacts(lines=[goods_line]),
        invoice=InvoiceDeclarationFacts(
            total_amount=_fact(
                "invoice.total_amount",
                "9999.00 EUR",
                source_document=other_name,
                document_type=DocumentType.OTHER,
                category=DeclarationFactCategory.INVOICE,
            )
        ),
    )
    profile = build_classification_evidence_profile(
        line_id="decl-001",
        goods_line=goods_line,
        fact_bundle=fact_bundle,
        source_document_types={other_name: DocumentType.OTHER},
    )
    assert profile.other_document_notes
    assert other_name in profile.other_document_notes[0]
    assert "phosphoric acid" in profile.other_document_notes[0]
    assert all("9999" not in note for note in profile.other_document_notes)

    other_codes = [
        code
        for code in profile.document_hs_codes
        if code.document_type is DocumentType.OTHER
    ]
    assert other_codes
    assert "classification" in other_codes[0].usable_for
    assert other_codes[0].evidence_strength == "corroborating"
    assert document_code_may_support_classification(other_codes[0]) is True

    line = NormalizedDeclarationLine(
        line_id="decl-001",
        source_line_id="goods-001",
        description="phosphoric acid",
        hs_code="28092000",
        classification_evidence=profile,
    )
    dossier = build_classification_evidence_dossier(line)
    other_facts = [fact for fact in dossier.facts if fact.fact_type == "other_document"]
    assert other_facts
    assert "classification" in other_facts[0].usable_for
    assert other_facts[0].evidence_strength == "corroborating"
    assert "9999" not in dossier.rendered_context
