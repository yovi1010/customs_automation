"""AUDIT-BATCH-006 regressions for legal-evidence triage hard negatives."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest

from customs_assistant.batch.document_intelligence import (
    DocumentEvidenceUse,
    DocumentInput,
    DocumentReconciler,
    DocumentRole,
    DocumentTriageClassifier,
    DocumentTriageDecision,
    DocumentType,
    ExtractionProfile,
)
from customs_assistant.batch.document_intelligence.legal_evidence_policy import (
    is_legal_evidence_hard_negative,
)

SET5_RULES_OF_ORIGIN_GUIDANCE = """
CERTIFICATE OF ORIGIN INSTRUCTIONS
RULES TO BE OBSERVED WHEN COMPLETING A CERTIFICATE OF ORIGIN
Country of origin means the country where goods were obtained.
This page is guidance only and not a certificate for the shipment.
"""

SET5_ORIGIN_CERTIFICATE = """
CERTIFICATE OF ORIGIN
Issuing authority: Chamber of Commerce
The issuing authority certifies that the goods described below originate in Belgium.
Goods: Synthetic PVC resin
Country of Origin: Belgium
Certificate No: COO-SET5-SYNTHETIC
"""


@pytest.mark.parametrize(
    "text",
    [
        SET5_RULES_OF_ORIGIN_GUIDANCE,
        (
            "SPECIMEN CERTIFICATE OF ORIGIN\n"
            "Example form for training purposes only. This specimen does not certify any shipment."
        ),
        (
            "ORIGIN DECLARATION TEMPLATE\n"
            "Blank template for reference only; not a certificate or statement for actual goods."
        ),
    ],
)
@pytest.mark.asyncio
async def test_legal_evidence_hard_negative_cannot_be_promoted_by_llm(text: str) -> None:
    """Guidance, examples, and templates stay ignored despite a positive LLM opinion."""

    provider = AsyncMock()
    provider.generate = AsyncMock(
        return_value=json.dumps(
            {
                "document_type": "certificate_of_origin",
                "role": "supporting_origin",
                "confidence": 0.99,
                "evidence_snippets": ["CERTIFICATE OF ORIGIN"],
                "missing_signals": [],
                "recommended_extraction_profile": "origin",
                "needs_human_review": False,
                "rationale": "The page contains origin-certificate wording.",
            }
        )
    )
    classifier = DocumentTriageClassifier(provider=provider, confidence_threshold=1.0)

    decision = await classifier.classify_document(text, filename="origin_guidance.pdf")

    provider.generate.assert_awaited_once()
    assert decision.document_type is DocumentType.RULES_OR_GUIDANCE
    assert decision.role is DocumentRole.IGNORE
    assert decision.recommended_extraction_profile is ExtractionProfile.IGNORE
    assert decision.legal_function == "review_only_guidance"
    assert decision.usable_for == [DocumentEvidenceUse.REVIEW_ONLY]
    assert decision.triage_audit is not None
    assert "legal_evidence_hard_negative" in decision.triage_audit.final_decision_reason


def test_guidance_family_role_disagreement_cannot_gain_positive_role() -> None:
    """Agreement on guidance family cannot be overridden to a stronger legal role."""

    classifier = DocumentTriageClassifier()
    deterministic = DocumentTriageDecision(
        filename="guidance.pdf",
        document_type=DocumentType.RULES_OR_GUIDANCE,
        role=DocumentRole.IGNORE,
        confidence=0.91,
        recommended_extraction_profile=ExtractionProfile.IGNORE,
        needs_human_review=False,
    )
    llm_decision = deterministic.model_copy(
        update={
            "role": DocumentRole.SUPPORTING_ORIGIN,
            "confidence": 0.98,
            "recommended_extraction_profile": ExtractionProfile.ORIGIN,
            "source": "llm",
        }
    )

    decision = classifier._resolve_material_disagreement(
        SET5_RULES_OF_ORIGIN_GUIDANCE,
        deterministic=deterministic,
        llm_decision=llm_decision,
    )

    assert decision is not None
    assert decision.document_type is DocumentType.RULES_OR_GUIDANCE
    assert decision.role is DocumentRole.IGNORE
    assert decision.recommended_extraction_profile is ExtractionProfile.IGNORE
    assert decision.usable_for == [DocumentEvidenceUse.REVIEW_ONLY]
    assert decision.needs_human_review is True


def test_goods_sample_near_certificate_reference_is_not_a_hard_negative() -> None:
    """Ordinary goods descriptions do not trip the legal-form safeguard."""

    text = (
        "COMMERCIAL INVOICE\nProduct: synthetic resin sample, 5 kg. "
        "Certificate of analysis supplied separately.\nTotal goods value: EUR 25.00"
    )

    assert is_legal_evidence_hard_negative(text) is False


def test_irreconcilable_strong_legal_families_abstain_to_unknown() -> None:
    """Two strongly supported but incompatible legal families require review."""

    text = """
    COMMERCIAL INVOICE
    Invoice No: INV-SYNTHETIC-006
    Seller: Synthetic Exporter Ltd
    Buyer: Synthetic Importer Ltd
    Description Quantity Unit Price Total Price
    Synthetic resin 1000 kg 1.20 EUR 1200.00 EUR
    Total goods value: 1200.00 EUR

    CERTIFICATE OF ORIGIN
    Chamber of Commerce
    Issuing authority certifies the goods originate in Belgium.
    """
    classifier = DocumentTriageClassifier()

    decision = classifier._resolve_material_disagreement(
        text,
        deterministic=DocumentTriageDecision(
            filename="conflicting.pdf",
            document_type=DocumentType.COMMERCIAL_INVOICE,
            role=DocumentRole.PRIMARY_GOODS_INVOICE,
            confidence=0.94,
            recommended_extraction_profile=ExtractionProfile.INVOICE,
            needs_human_review=False,
        ),
        llm_decision=DocumentTriageDecision(
            filename="conflicting.pdf",
            document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
            role=DocumentRole.SUPPORTING_ORIGIN,
            confidence=0.96,
            recommended_extraction_profile=ExtractionProfile.ORIGIN,
            needs_human_review=False,
            source="llm",
        ),
    )

    assert decision is not None
    assert decision.document_type is DocumentType.UNKNOWN
    assert decision.role is DocumentRole.UNKNOWN
    assert decision.usable_for == [DocumentEvidenceUse.REVIEW_ONLY]
    assert decision.needs_human_review is True
    assert "legal_material_triage_disagreement" in decision.missing_signals


@pytest.mark.asyncio
async def test_set5_guidance_is_ignored_while_valid_certificate_is_positive() -> None:
    """SET_5-style guidance and a real origin certificate remain distinct."""

    classifier = DocumentTriageClassifier(llm_fallback_enabled=False)

    guidance = await classifier.classify_document(
        SET5_RULES_OF_ORIGIN_GUIDANCE,
        filename="rules_of_origin.pdf",
    )
    certificate = await classifier.classify_document(
        SET5_ORIGIN_CERTIFICATE,
        filename="origin_certificate.pdf",
    )

    assert guidance.document_type is DocumentType.RULES_OR_GUIDANCE
    assert guidance.role is DocumentRole.IGNORE
    assert guidance.usable_for == [DocumentEvidenceUse.REVIEW_ONLY]
    assert certificate.document_type is DocumentType.CERTIFICATE_OF_ORIGIN
    assert certificate.role is DocumentRole.SUPPORTING_ORIGIN
    assert DocumentEvidenceUse.ORIGIN in certificate.usable_for


def test_confirmed_override_cannot_promote_hard_negative_origin_guidance() -> None:
    """Post-triage reviewer metadata cannot make a hard negative decisive evidence."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="rules_of_origin.pdf",
                text=SET5_RULES_OF_ORIGIN_GUIDANCE,
                confirmed_document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
                confirmed_role=DocumentRole.SUPPORTING_ORIGIN,
                reviewer_confirmed=True,
            )
        ]
    )

    record = bundle.documents[0]
    assert record.document_type is DocumentType.RULES_OR_GUIDANCE
    assert record.role is DocumentRole.IGNORE
    assert record.legal_function == "review_only_guidance"
    assert record.usable_for == [DocumentEvidenceUse.REVIEW_ONLY]
    assert bundle.origin_evidence.claimed_origin is None
    assert bundle.origin_evidence.proof_type is None
    assert bundle.goods_candidates == []
    assert bundle.declaration_facts.goods.lines == []
    assert bundle.declaration_facts.countries.origin_country is None
    assert any("hard negative" in warning.casefold() for warning in record.warnings)


def test_valid_confirmed_origin_certificate_remains_positive_evidence() -> None:
    """The safeguard does not downgrade a shipment-specific origin certificate."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="origin_certificate.pdf",
                text=SET5_ORIGIN_CERTIFICATE,
                confirmed_document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
                confirmed_role=DocumentRole.SUPPORTING_ORIGIN,
                reviewer_confirmed=True,
            )
        ]
    )

    record = bundle.documents[0]
    assert record.document_type is DocumentType.CERTIFICATE_OF_ORIGIN
    assert record.role is DocumentRole.SUPPORTING_ORIGIN
    assert DocumentEvidenceUse.ORIGIN in record.usable_for
    assert bundle.origin_evidence.claimed_origin is not None
    assert bundle.origin_evidence.claimed_origin.value == "Belgium"
