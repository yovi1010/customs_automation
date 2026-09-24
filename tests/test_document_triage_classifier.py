# ruff: noqa: RUF001

import asyncio
import json
import logging
from unittest.mock import AsyncMock

import pytest

from customs_assistant.batch.document_intelligence import (
    DocumentEvidenceUse,
    DocumentRole,
    DocumentTriageClassifier,
    DocumentTriageDecision,
    DocumentTriageGroup,
    DocumentTriageResult,
    DocumentType,
    ExtractionProfile,
    TriageDecisionAudit,
    TriageSignalExplanation,
)
from customs_assistant.batch.document_intelligence.review_schemas import get_review_schema
from customs_assistant.batch.document_intelligence.segments import (
    build_document_page_segments,
    document_inputs_from_page_segments,
)
from customs_assistant.core.config import CustomsConfig, get_config, reset_config, set_config

COMMERCIAL_INVOICE_TEXT = """
Commercial Invoice
Invoice No: INV-1001
Product Fresh oranges
Quantity 100 cartons
Unit price 12.00 EUR
Goods value 1.200,00 EUR
"""


BILL_OF_LADING_TEXT = """
Ocean Bill of Lading
B/L No: OCEAN-123
Vessel: Aurora
Port of Loading: Shanghai
Port of Discharge: Rotterdam
Container No: MSKU1234567
"""


BILL_OF_LADING_ANCHOR_PAGE = """
OCEAN BILL OF LADING
B/L No: BL-SAN-001
Vessel: Example Star
Port of Loading: Port Alpha
Port of Discharge: Port Beta
Container No: TEST1234567
"""


BILL_OF_LADING_WEAK_CONTEXT_PAGE = """
TERMS AND CONDITIONS
Freight payable as per agreement
Carrier liability terms apply
Non-negotiable copy page
"""


STANDALONE_FREIGHT_INVOICE_TEXT = """
FREIGHT INVOICE
Invoice No: FR-200
Amount Due: 1200.00 EUR
VAT 0.00
Transport services for shipment
"""


PACKING_LIST_TEXT = """
Packing List
Invoice reference INV-1001
100 cartons
Gross Weight: 1,050 kg
Net Weight: 980 kg
"""


BG_COMMERCIAL_INVOICE_TEXT = """
Фактура
Номер на фактура: BG-1001
Дата на фактура: 12.05.2026
Продавач: София Експорт ООД
Купувач: Дунав Импорт ЕООД
Описание: Пресни портокали
Количество: 100 кашона
Единична цена: 12.00 EUR
Обща сума: 1200.00 EUR
"""


BG_CMR_TEXT = """
Международна товарителница CMR
Превозвач: Балкан Транс
От: София
До: Виена
Камион: CB1234AB
Описание: Машинни части
"""


@pytest.mark.parametrize(
    ("text", "expected_type"),
    (
        (
            "T.C. GÜMRÜK BEYANNAМESİ\nTESCİL NO 20270100EX000001\nİHRACATÇI",
            DocumentType.CUSTOMS_DECLARATION,
        ),
        (
            "TRANSİT REFAKAT BELGESİ\nT1 MRN 27TR000001000001",
            DocumentType.TRANSIT_DECLARATION,
        ),
        (
            "TRANSİT KALEM LİSTESİ\nKalem No 1\nBrüt ağırlık 1000 kg",
            DocumentType.TRANSIT_ITEM_LIST,
        ),
        (
            "МИТНИЧЕСКА ДЕКЛАРАЦИЯ\nMRN 26BG005807H000001",
            DocumentType.CUSTOMS_DECLARATION,
        ),
    ),
)
def test_multilingual_customs_headings_survive_ocr_character_variants(
    text: str,
    expected_type: DocumentType,
) -> None:
    """Turkish OCR folding must preserve existing Bulgarian classification."""

    decision = DocumentTriageClassifier()._deterministic_decision(
        text,
        filename="synthetic.pdf",
        source_type="application/pdf",
        page_number=1,
    )

    assert decision.document_type == expected_type


ATR_TEXT_WITH_SECOND_OPINION_NOISE = """
A.TR Movement Certificate
Dolasim Belgesi
Exporter: Sanitized Exporter Ltd.
Consignee: Sanitized Importer Ltd.
Certificate No: ATR-2026-CA02
Goods description: Synthetic customs fixture goods
"""


CERTIFICATE_OF_ANALYSIS_WITH_ORIGIN_TEXT = """
CERTIFICATE OF ANALYSIS
Product: Synthetic PVC resin grade CA02
Batch No: B-2026-001
Country of origin: Belgium
Origin declaration wording: goods manufactured in Belgium.
Test result: K value 67, moisture 0.1 percent
"""


ADVERSARIAL_CERTIFICATE_OF_ANALYSIS_TEXT = """
CERTIFICATE OF ANALYSIS
Commercial invoice reference: CI-SET7-2023
Product: Expandable polystyrene grade BF395M
Batch No: MX-BF395M-0423
Description Quantity Unit Price Total Price
Sample tested 1 lot 0.00 USD 0.00 USD
TEST PARAMETER SPECIFICATION RESULT
Residual monomer max 0.10 percent 0.04 percent
Moisture max 0.20 percent 0.08 percent
Total value: 0.00 USD
"""


RULES_OF_ORIGIN_GUIDANCE_TEXT = """
Rules of Origin Guidance
Instructions for completion of origin forms
This page explains how to complete a certificate of origin and origin declaration.
It is not a certificate and does not certify the origin of any goods.
"""


COMMERCIAL_INVOICE_WITH_TRANSPORT_TEXT = """
Commercial Invoice
Invoice No: CI-CA02-001
Seller: Sanitized Seller Ltd.
Buyer: Sanitized Buyer Ltd.
Description Quantity Unit Price Total Price
Synthetic resin 1000 kg 1.20 EUR 1200.00 EUR
Total goods value: 1200.00 EUR
Transport reference: B/L No TESTBL123456 and container no TEST1234567
Port of loading: Alpha Port
Port of discharge: Beta Port
"""


def _triage_decision(
    *,
    document_type: DocumentType = DocumentType.COMMERCIAL_INVOICE,
    confidence: float = 0.92,
    needs_human_review: bool = False,
    escalation_reason: str = "",
) -> DocumentTriageDecision:
    """Build a compact deterministic triage decision for fallback-gate tests."""

    return DocumentTriageDecision(
        filename="fixture.pdf",
        document_type=document_type,
        role=DocumentRole.PRIMARY_GOODS_INVOICE,
        confidence=confidence,
        evidence_snippets=["Commercial Invoice"],
        recommended_extraction_profile=ExtractionProfile.INVOICE,
        needs_human_review=needs_human_review,
        signal_explanation=TriageSignalExplanation(escalation_reason=escalation_reason),
    )


def test_should_use_llm_escalates_low_confidence_known_type_without_reason() -> None:
    """Low-confidence known deterministic types should still get LLM fallback."""

    classifier = DocumentTriageClassifier(confidence_threshold=0.93)

    assert (
        classifier._should_use_llm(
            "Commercial Invoice",
            _triage_decision(confidence=0.92),
        )
        is True
    )


def test_should_use_llm_skips_high_confidence_known_type_without_reason() -> None:
    """High-confidence clean deterministic types should not spend an LLM call."""

    classifier = DocumentTriageClassifier(confidence_threshold=0.93)

    assert (
        classifier._should_use_llm(
            "Commercial Invoice",
            _triage_decision(confidence=0.94),
        )
        is False
    )


@pytest.mark.parametrize(
    "document_type",
    [DocumentType.UNKNOWN, DocumentType.OTHER],
)
def test_should_use_llm_keeps_unknown_and_other_escalation(document_type: DocumentType) -> None:
    """UNKNOWN and OTHER deterministic outcomes remain LLM fallback candidates."""

    classifier = DocumentTriageClassifier(confidence_threshold=0.93)

    assert (
        classifier._should_use_llm(
            "Unclear customs document",
            _triage_decision(document_type=document_type, confidence=0.94),
        )
        is True
    )


def test_should_use_llm_escalates_review_flagged_decision() -> None:
    """Human-review deterministic flags should allow the LLM second opinion."""

    classifier = DocumentTriageClassifier(confidence_threshold=0.93)

    assert (
        classifier._should_use_llm(
            "Commercial Invoice",
            _triage_decision(confidence=0.94, needs_human_review=True),
        )
        is True
    )


@pytest.mark.asyncio
async def test_triage_uses_deterministic_result_for_clear_invoice() -> None:
    """Clear commercial invoice signals should not spend an LLM call."""

    provider = AsyncMock()
    provider.generate = AsyncMock()
    classifier = DocumentTriageClassifier(provider=provider)

    decision = await classifier.classify_document(
        COMMERCIAL_INVOICE_TEXT,
        filename="invoice.pdf",
        page_number=1,
    )

    assert decision.document_type == DocumentType.COMMERCIAL_INVOICE
    assert decision.role == DocumentRole.PRIMARY_GOODS_INVOICE
    assert decision.recommended_extraction_profile == ExtractionProfile.INVOICE
    assert decision.needs_human_review is False
    provider.generate.assert_not_awaited()


@pytest.mark.asyncio
async def test_ca02_atr_disagreement_preserves_specific_type_with_review() -> None:
    """A.TR deterministic evidence must not be erased by an LLM disagreement."""

    provider = AsyncMock()
    provider.generate = AsyncMock(
        return_value=json.dumps(
            {
                "document_type": "unknown",
                "role": "unknown",
                "confidence": 0.99,
                "evidence_snippets": ["Certificate No: ATR-2026-CA02"],
                "missing_signals": [],
                "recommended_extraction_profile": "generic",
                "needs_human_review": False,
                "rationale": "Second opinion did not identify the form family.",
            }
        )
    )
    classifier = DocumentTriageClassifier(provider=provider, confidence_threshold=0.99)

    decision = await classifier.classify_document(
        ATR_TEXT_WITH_SECOND_OPINION_NOISE,
        filename="atr_disagreement.pdf",
        page_number=1,
    )

    assert decision.document_type == DocumentType.ATR_MOVEMENT_CERTIFICATE
    assert decision.role == DocumentRole.SUPPORTING_ORIGIN
    assert decision.needs_human_review is True
    assert "family" in decision.triage_disagreement_scope
    assert "legal_material_triage_disagreement" in decision.missing_signals
    assert decision.triage_audit is not None
    assert decision.triage_audit.final_decision_reason == "legal_material_disagreement_needs_review"


@pytest.mark.asyncio
async def test_ca02_certificate_of_analysis_with_origin_words_stays_quality_document() -> None:
    """COA title/structure beats incidental origin declaration wording."""

    decision = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_document(
        CERTIFICATE_OF_ANALYSIS_WITH_ORIGIN_TEXT,
        filename="certificate_of_analysis.pdf",
        page_number=1,
    )

    assert decision.document_type == DocumentType.CERTIFICATE_OF_ANALYSIS
    assert decision.role == DocumentRole.SUPPORTING_GOODS_DETAIL
    assert decision.recommended_extraction_profile == ExtractionProfile.TECHNICAL
    assert decision.document_type != DocumentType.COMMERCIAL_INVOICE
    assert decision.document_type != DocumentType.PROOF_OF_ORIGIN
    assert DocumentEvidenceUse.ORIGIN not in decision.usable_for


@pytest.mark.asyncio
async def test_coa_authority_survives_llm_invoice_disagreement() -> None:
    """Strong COA title and test structure cannot become a primary goods invoice."""

    provider = AsyncMock()
    provider.generate = AsyncMock(
        return_value=json.dumps(
            {
                "document_type": "commercial_invoice",
                "role": "primary_goods_invoice",
                "confidence": 0.999,
                "evidence_snippets": ["Description Quantity Unit Price Total Price"],
                "missing_signals": [],
                "recommended_extraction_profile": "invoice",
                "needs_human_review": False,
                "rationale": "The generic table resembles an invoice.",
            }
        )
    )
    classifier = DocumentTriageClassifier(
        provider=provider,
        confidence_threshold=0.9999,
    )

    decision = await classifier.classify_document(
        ADVERSARIAL_CERTIFICATE_OF_ANALYSIS_TEXT,
        filename="set7_grade_bf395m_coa.pdf",
        page_number=1,
    )

    assert decision.document_type == DocumentType.CERTIFICATE_OF_ANALYSIS
    assert decision.role == DocumentRole.SUPPORTING_GOODS_DETAIL
    assert decision.recommended_extraction_profile == ExtractionProfile.TECHNICAL
    assert decision.needs_human_review is True
    assert "family" in decision.triage_disagreement_scope
    assert decision.triage_audit is not None
    assert decision.triage_audit.final.document_type == DocumentType.CERTIFICATE_OF_ANALYSIS


@pytest.mark.asyncio
async def test_ca02_origin_instruction_page_is_review_only_guidance() -> None:
    """Origin instructions should not become origin proof evidence."""

    decision = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_document(
        RULES_OF_ORIGIN_GUIDANCE_TEXT,
        filename="rules_of_origin_guidance.pdf",
        page_number=1,
    )

    assert decision.document_type == DocumentType.RULES_OR_GUIDANCE
    assert decision.role == DocumentRole.IGNORE
    assert decision.recommended_extraction_profile == ExtractionProfile.IGNORE
    assert decision.usable_for == [DocumentEvidenceUse.REVIEW_ONLY]
    assert decision.legal_function == "review_only_guidance"


@pytest.mark.asyncio
async def test_ca02_commercial_invoice_with_transport_terms_beats_bl_reference() -> None:
    """Commercial invoice structure should beat incidental B/L transport terms."""

    decision = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_document(
        COMMERCIAL_INVOICE_WITH_TRANSPORT_TEXT,
        filename="commercial_invoice_with_bl_reference.pdf",
        page_number=1,
    )

    assert decision.document_type == DocumentType.COMMERCIAL_INVOICE
    assert decision.role == DocumentRole.PRIMARY_GOODS_INVOICE
    assert decision.recommended_extraction_profile == ExtractionProfile.INVOICE
    assert decision.document_type != DocumentType.BILL_OF_LADING


@pytest.mark.asyncio
async def test_triage_deterministic_only_audit_shape() -> None:
    """Deterministic-only triage should preserve deterministic and final opinions."""

    provider = AsyncMock()
    provider.generate = AsyncMock()
    classifier = DocumentTriageClassifier(provider=provider)

    decision = await classifier.classify_document(
        COMMERCIAL_INVOICE_TEXT,
        filename="invoice.pdf",
        page_number=1,
    )

    audit = decision.triage_audit
    assert isinstance(audit, TriageDecisionAudit)
    assert audit.deterministic.document_type == DocumentType.COMMERCIAL_INVOICE
    assert audit.deterministic.source == "deterministic"
    assert audit.llm is None
    assert audit.final.document_type == decision.document_type
    assert audit.final.role == decision.role
    assert audit.disagreement_scope == []
    assert audit.final_decision_reason == "deterministic_no_llm_needed"
    assert audit.deterministic.triage_audit is None
    assert audit.final.triage_audit is None
    assert COMMERCIAL_INVOICE_TEXT.strip() not in audit.model_dump_json()
    provider.generate.assert_not_awaited()


@pytest.mark.asyncio
async def test_page_triage_exposes_stable_top_k_and_family_threshold() -> None:
    classifier = DocumentTriageClassifier(
        llm_fallback_enabled=False,
        family_thresholds={DocumentType.COMMERCIAL_INVOICE: 0.99},
        ambiguity_margin=0.05,
    )

    decision = await classifier.classify_document(
        COMMERCIAL_INVOICE_TEXT,
        filename="invoice.pdf",
        page_number=1,
    )

    assert decision.candidates
    assert decision.candidates[0].document_type == decision.document_type
    assert decision.applied_threshold == 0.99
    assert decision.abstained is True
    assert decision.needs_human_review is True
    assert "family_threshold_not_met" in decision.missing_signals
    assert decision.candidates == sorted(
        decision.candidates,
        key=lambda item: (-item.score, item.document_type.value),
    )


@pytest.mark.asyncio
async def test_conflicting_family_scores_abstain_on_margin() -> None:
    classifier = DocumentTriageClassifier(
        llm_fallback_enabled=False,
        ambiguity_margin=1.5,
    )
    text = (
        "COMMERCIAL INVOICE\nPACKING LIST\nSeller Buyer\n"
        "Description Quantity Unit Price Amount\nGross weight Net weight Packages"
    )

    decision = await classifier.classify_document(text, filename="mixed.pdf", page_number=1)

    assert len(decision.candidates) >= 2
    assert decision.abstained is True
    assert decision.candidate_margin is not None
    assert decision.needs_human_review is True
    assert decision.missing_signals.count("family_candidate_margin_too_small") == 1
    assert decision.triage_audit is not None
    assert decision.triage_audit.deterministic.candidates
    assert decision.triage_audit.llm is None


@pytest.mark.asyncio
async def test_triage_low_confidence_known_type_calls_llm_fallback() -> None:
    """Low-confidence known deterministic triage should call injected LLM fallback."""

    provider = AsyncMock()
    provider.generate = AsyncMock(
        return_value=json.dumps(
            {
                "document_type": "commercial_invoice",
                "role": "primary_goods_invoice",
                "confidence": 0.99,
                "evidence_snippets": ["Commercial Invoice"],
                "missing_signals": [],
                "recommended_extraction_profile": "invoice",
                "needs_human_review": False,
                "rationale": "Invoice signals confirm the deterministic type.",
            }
        )
    )
    classifier = DocumentTriageClassifier(provider=provider, confidence_threshold=0.99)

    decision = await classifier.classify_document(
        COMMERCIAL_INVOICE_TEXT,
        filename="low_confidence_invoice.pdf",
        page_number=1,
    )

    assert decision.document_type == DocumentType.COMMERCIAL_INVOICE
    assert decision.input_chars_sent_to_llm > 0
    provider.generate.assert_awaited_once()


@pytest.mark.asyncio
async def test_triage_llm_failure_returns_deterministic_review_decision() -> None:
    """LLM fallback failures should preserve deterministic triage for review."""

    provider = AsyncMock()
    provider.generate = AsyncMock(side_effect=RuntimeError("provider down"))
    classifier = DocumentTriageClassifier(provider=provider, confidence_threshold=0.99)

    decision = await classifier.classify_document(
        COMMERCIAL_INVOICE_TEXT,
        filename="low_confidence_invoice.pdf",
        page_number=1,
    )

    assert decision.document_type == DocumentType.COMMERCIAL_INVOICE
    assert decision.source == "deterministic"
    assert decision.needs_human_review is True
    assert "llm_fallback_failed" in decision.missing_signals
    provider.generate.assert_awaited_once()


@pytest.mark.asyncio
async def test_triage_llm_fallback_classifies_ambiguous_document() -> None:
    """Unknown deterministic pages should fall back to the typed LLM classifier."""

    provider = AsyncMock()
    provider.generate = AsyncMock(
        return_value=json.dumps(
            {
                "document_type": "bill_of_lading",
                "role": "supporting_transport",
                "confidence": 0.91,
                "evidence_snippets": ["Cargo movement document"],
                "missing_signals": [],
                "recommended_extraction_profile": "transport",
                "needs_human_review": False,
                "rationale": "Transport route and port signals identify a B/L.",
            }
        )
    )
    classifier = DocumentTriageClassifier(provider=provider)

    decision = await classifier.classify_document(
        "Cargo movement document\nCarrier reference CM-334\nConsignee details attached",
        filename="cargo.pdf",
        page_number=2,
    )

    assert decision.document_type == DocumentType.BILL_OF_LADING
    assert decision.role == DocumentRole.SUPPORTING_TRANSPORT
    assert decision.recommended_extraction_profile == ExtractionProfile.TRANSPORT
    assert decision.confidence == pytest.approx(0.728)
    assert decision.source == "llm"
    assert decision.source_provenance
    assert decision.source_provenance[0].source_type == "llm_extraction"
    assert decision.source_provenance[0].field_path == "document_triage"
    assert decision.decision_id.startswith("document-triage-")
    assert decision.model_provider
    assert decision.model_id
    assert len(decision.prompt_sha) == 12
    assert decision.taric_version
    provider.generate.assert_awaited_once()


@pytest.mark.asyncio
async def test_triage_llm_fallback_audit_shape_and_round_trip() -> None:
    """LLM fallback audit should preserve both opinions and survive JSON state."""

    provider = AsyncMock()
    provider.generate = AsyncMock(
        return_value=json.dumps(
            {
                "document_type": "bill_of_lading",
                "role": "supporting_transport",
                "confidence": 0.91,
                "evidence_snippets": ["Cargo movement document"],
                "missing_signals": [],
                "recommended_extraction_profile": "transport",
                "needs_human_review": False,
                "rationale": "Transport route and port signals identify a B/L.",
            }
        )
    )
    classifier = DocumentTriageClassifier(provider=provider)

    decision = await classifier.classify_document(
        "Cargo movement document\nCarrier reference CM-334\nConsignee details attached",
        filename="cargo.pdf",
        page_number=2,
    )

    audit = decision.triage_audit
    assert isinstance(audit, TriageDecisionAudit)
    assert audit.deterministic.document_type == DocumentType.UNKNOWN
    assert audit.llm is not None
    assert audit.llm.document_type == DocumentType.BILL_OF_LADING
    assert audit.final.document_type == decision.document_type
    assert audit.final.role == decision.role
    assert audit.final_decision_reason == "llm_confidence_ge_deterministic"
    assert {"family", "role"} & set(audit.disagreement_scope)
    assert audit.llm.triage_audit is None
    assert audit.final.triage_audit is None

    restored = DocumentTriageDecision.model_validate_json(decision.model_dump_json())
    assert restored.triage_audit is not None
    assert restored.triage_audit.llm is not None
    assert restored.triage_audit.llm.document_type == DocumentType.BILL_OF_LADING
    assert restored.triage_audit.final_decision_reason == "llm_confidence_ge_deterministic"
    provider.generate.assert_awaited_once()


@pytest.mark.asyncio
async def test_triage_page_group_and_segment_audits_do_not_duplicate_full_text() -> None:
    """Stored page/group/segment audits should carry decisions, not full OCR text."""

    classifier = DocumentTriageClassifier(llm_fallback_enabled=False)

    result = await classifier.classify_pages(
        [COMMERCIAL_INVOICE_TEXT],
        filename="invoice_bundle.pdf",
    )

    page_audit = result.page_decisions[0].triage_audit
    assert isinstance(page_audit, TriageDecisionAudit)
    assert result.groups[0].triage_audits == [page_audit]

    segments = build_document_page_segments(
        file_id=42,
        filename="invoice_bundle.pdf",
        full_text=COMMERCIAL_INVOICE_TEXT,
        page_texts=[COMMERCIAL_INVOICE_TEXT],
        triage_result=result,
    )

    assert segments[0].triage_audits == [page_audit]
    inputs = document_inputs_from_page_segments(segments)
    assert inputs[0].triage_audits == [page_audit]
    assert COMMERCIAL_INVOICE_TEXT.strip() not in page_audit.model_dump_json()


@pytest.mark.asyncio
async def test_page_context_adjustment_refreshes_audit_final_decision() -> None:
    """Context-adjusted page decisions should keep audit.final in sync."""

    classifier = DocumentTriageClassifier(llm_fallback_enabled=False)

    result = await classifier.classify_pages(
        [
            "Inspection Certificate\nCertificate 3.1 EN 10204\nMaterial analysis",
            COMMERCIAL_INVOICE_TEXT,
        ],
        filename="supporting_invoice_bundle.pdf",
    )

    adjusted_invoice = result.page_decisions[1]
    audit = adjusted_invoice.triage_audit
    assert isinstance(audit, TriageDecisionAudit)
    assert adjusted_invoice.document_type == DocumentType.COMMERCIAL_INVOICE
    assert adjusted_invoice.role == DocumentRole.SUPPORTING_VALUATION
    assert adjusted_invoice.needs_human_review is True
    assert adjusted_invoice.source.endswith("page_context")
    assert audit.final.document_type == adjusted_invoice.document_type
    assert audit.final.role == adjusted_invoice.role
    assert audit.final.needs_human_review == adjusted_invoice.needs_human_review
    assert audit.final.source == adjusted_invoice.source
    assert "page_context_supporting_invoice" in audit.final_decision_reason
    assert audit.final.triage_audit is None


@pytest.mark.asyncio
async def test_triage_llm_response_has_regex_fallback() -> None:
    """Malformed LLM output should still recover a conservative classification."""

    provider = AsyncMock()
    provider.generate = AsyncMock(return_value="The document type is BILL_OF_LADING with confidence 0.88.")
    classifier = DocumentTriageClassifier(provider=provider)

    decision = await classifier.classify_document(
        "Unclear carrier form",
        filename="carrier.pdf",
        page_number=1,
    )

    assert decision.document_type == DocumentType.BILL_OF_LADING
    assert decision.confidence == pytest.approx(0.67)
    assert decision.needs_human_review is True
    assert "llm_evidence_span" in decision.missing_signals
    assert decision.role == DocumentRole.SUPPORTING_TRANSPORT
    assert decision.recommended_extraction_profile == ExtractionProfile.TRANSPORT


@pytest.mark.asyncio
async def test_triage_mock_provider_classifies_invoice_heading(monkeypatch) -> None:
    """Mock mode should return useful document-triage JSON for invoice prompts."""

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    classifier = DocumentTriageClassifier()

    decision = await classifier.classify_document(
        "ORIGINAL INVOICE\nReference RA-E19061103",
        filename="inv_1.pdf",
        page_number=1,
    )

    assert decision.document_type == DocumentType.COMMERCIAL_INVOICE
    assert decision.role == DocumentRole.PRIMARY_GOODS_INVOICE
    assert decision.recommended_extraction_profile == ExtractionProfile.INVOICE
    assert decision.source == "llm"


@pytest.mark.asyncio
async def test_triage_groups_consecutive_pages_by_document_type() -> None:
    """Page-level triage should group neighboring pages with the same type."""

    classifier = DocumentTriageClassifier(llm_fallback_enabled=False)

    result = await classifier.classify_pages(
        [
            COMMERCIAL_INVOICE_TEXT,
            BILL_OF_LADING_TEXT,
            BILL_OF_LADING_TEXT.replace("Aurora", "Aurora II"),
            PACKING_LIST_TEXT,
        ],
        filename="shipment.pdf",
    )

    assert [group.document_type for group in result.groups] == [
        DocumentType.COMMERCIAL_INVOICE,
        DocumentType.BILL_OF_LADING,
        DocumentType.PACKING_LIST,
    ]
    assert result.groups[0].page_range == [1]
    assert result.groups[1].page_range == [2, 3]
    assert result.groups[2].page_range == [4]
    assert result.needs_human_review is False


@pytest.mark.asyncio
async def test_bill_of_lading_context_page_stays_conservative_confidence() -> None:
    """B/L page context may retain a weak page but must not inflate confidence."""

    classifier = DocumentTriageClassifier(
        confidence_threshold=0.68,
        llm_fallback_enabled=False,
    )
    standalone_context_decision = await classifier.classify_document(
        BILL_OF_LADING_WEAK_CONTEXT_PAGE,
        filename="sanitized_bill_of_lading.pdf",
        page_number=2,
    )

    result = await classifier.classify_pages(
        [
            BILL_OF_LADING_ANCHOR_PAGE,
            BILL_OF_LADING_WEAK_CONTEXT_PAGE,
        ],
        filename="sanitized_bill_of_lading.pdf",
    )

    page_2 = result.page_decisions[1]

    assert standalone_context_decision.confidence < classifier.confidence_threshold
    assert page_2.document_type == DocumentType.BILL_OF_LADING
    assert page_2.needs_human_review is True
    assert "bill_of_lading_parent_context" in page_2.missing_signals
    assert page_2.confidence <= standalone_context_decision.confidence
    assert page_2.confidence < classifier.confidence_threshold


@pytest.mark.asyncio
async def test_standalone_freight_invoice_is_not_bill_of_lading_without_anchor() -> None:
    """Freight invoice signals alone should not become B/L without adjacent B/L context."""

    result = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_pages(
        [
            COMMERCIAL_INVOICE_TEXT,
            STANDALONE_FREIGHT_INVOICE_TEXT,
        ],
        filename="invoice_and_freight_invoice.pdf",
    )

    page_2 = result.page_decisions[1]

    assert page_2.document_type == DocumentType.FREIGHT_INVOICE
    assert page_2.document_type != DocumentType.BILL_OF_LADING
    assert [group.document_type for group in result.groups] == [
        DocumentType.COMMERCIAL_INVOICE,
        DocumentType.FREIGHT_INVOICE,
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("heading,expected", [
    ("FREIGHT INVOICE", DocumentType.FREIGHT_INVOICE),
    ("TRANSPORT INVOICE", DocumentType.FREIGHT_INVOICE),
    ("SERVICE INVOICE", DocumentType.SERVICE_INVOICE),
])
async def test_explicit_charge_invoice_heading_precedes_generic_service_text(heading, expected) -> None:
    text = STANDALONE_FREIGHT_INVOICE_TEXT.replace("FREIGHT INVOICE", heading)
    result = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_pages([text], filename="charges.pdf")
    assert result.page_decisions[0].document_type is expected
    assert result.page_decisions[0].role is not DocumentRole.PRIMARY_GOODS_INVOICE


@pytest.mark.asyncio
async def test_bill_of_lading_context_group_keeps_page_ranges() -> None:
    """A B/L anchor plus weak terms page should stay one page-ranged segment."""

    result = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_pages(
        [
            BILL_OF_LADING_ANCHOR_PAGE,
            BILL_OF_LADING_WEAK_CONTEXT_PAGE,
            PACKING_LIST_TEXT,
        ],
        filename="bill_of_lading_then_packing.pdf",
    )

    assert [(group.document_type, group.page_range) for group in result.groups] == [
        (DocumentType.BILL_OF_LADING, [1, 2]),
        (DocumentType.PACKING_LIST, [3]),
    ]


@pytest.mark.asyncio
async def test_triage_covers_long_llm_input_in_chunks() -> None:
    """Long LLM-escalated documents should be covered without silent truncation."""

    reset_config()
    set_config(CustomsConfig(triage_max_llm_chars=80))
    provider = AsyncMock()
    provider.generate = AsyncMock(
        return_value=json.dumps(
            {
                "document_type": "commercial_invoice",
                "role": "primary_goods_invoice",
                "confidence": 0.95,
                "evidence_snippets": ["Cargo movement document"],
                "missing_signals": [],
                "recommended_extraction_profile": "invoice",
                "needs_human_review": False,
                "rationale": "Invoice evidence found.",
            }
        )
    )
    classifier = DocumentTriageClassifier(provider=provider)

    try:
        decision = await classifier.classify_document(
            "Cargo movement document\n" + ("Line item detail\n" * 40),
            filename="long.pdf",
        )
    finally:
        reset_config()

    assert decision.text_truncated is False
    assert decision.input_chars_original == decision.input_chars_sent_to_llm
    assert "text_truncated_for_llm" not in decision.missing_signals


@pytest.mark.asyncio
async def test_triage_chunks_long_text_and_merges_in_source_order() -> None:
    """Triage sends decisive beginning, middle, and ending evidence."""

    reset_config()
    set_config(CustomsConfig(triage_max_llm_chars=80))
    provider = AsyncMock()
    provider.generate = AsyncMock(return_value=json.dumps({
        "document_type": "unknown", "role": "unknown", "confidence": 0.2,
        "evidence_snippets": ["composition"], "missing_signals": [],
        "recommended_extraction_profile": "generic", "needs_human_review": True,
        "rationale": "Uncertain document type.",
    }))
    classifier = DocumentTriageClassifier(provider=provider)
    text = "BEGIN FACT\n" + ("middle filler " * 18) + "MIDDLE COMPOSITION\n" + ("tail filler " * 15) + "END FACT"

    try:
        decision = await classifier._classify_with_llm(text, filename="combined.pdf", page_number=1)
    finally:
        reset_config()

    prompts = [call.kwargs.get("prompt", call.args[0]) for call in provider.generate.call_args_list]
    assert len(prompts) > 2
    assert "BEGIN FACT" in prompts[0]
    assert any("MIDDLE COMPOSITION" in prompt for prompt in prompts)
    assert "END FACT" in prompts[-1]
    assert decision.text_truncated is False
    assert decision.input_chars_sent_to_llm == len(text)


def test_triage_calibrates_llm_confidence_from_config() -> None:
    """LLM confidence should be haircutted by the configured calibration value."""

    reset_config()
    set_config(CustomsConfig(triage_llm_confidence_haircut=0.5))
    classifier = DocumentTriageClassifier()

    try:
        decision = classifier._parse_llm_response(
            json.dumps(
                {
                    "document_type": "commercial_invoice",
                    "role": "primary_goods_invoice",
                    "confidence": 0.9,
                    "evidence_snippets": ["Commercial Invoice"],
                    "recommended_extraction_profile": "invoice",
                }
            ),
            filename="invoice.pdf",
            page_number=1,
            source_text="Commercial Invoice",
        )
    finally:
        reset_config()

    assert decision.confidence == pytest.approx(0.45)


def test_triage_demotes_high_confidence_llm_without_evidence_span() -> None:
    """High-confidence LLM results must cite copied OCR evidence."""

    classifier = DocumentTriageClassifier()

    decision = classifier._parse_llm_response(
        json.dumps(
            {
                "document_type": "commercial_invoice",
                "role": "primary_goods_invoice",
                "confidence": 0.95,
                "evidence_snippets": ["Not present in OCR"],
                "recommended_extraction_profile": "invoice",
                "needs_human_review": False,
            }
        ),
        filename="invoice.pdf",
        page_number=1,
        source_text="Commercial Invoice",
    )

    assert decision.confidence == pytest.approx(0.67)
    assert decision.needs_human_review is True
    assert "llm_evidence_span" in decision.missing_signals


def test_triage_requires_review_when_calibrated_llm_confidence_is_low() -> None:
    """LLM review flags must not bypass calibrated confidence thresholds."""

    classifier = DocumentTriageClassifier()

    decision = classifier._parse_llm_response(
        json.dumps(
            {
                "document_type": "commercial_invoice",
                "role": "primary_goods_invoice",
                "confidence": 0.7,
                "evidence_snippets": ["Commercial Invoice"],
                "recommended_extraction_profile": "invoice",
                "needs_human_review": False,
            }
        ),
        filename="invoice.pdf",
        page_number=1,
        source_text="Commercial Invoice",
    )

    assert decision.confidence == pytest.approx(0.56)
    assert decision.needs_human_review is True


@pytest.mark.asyncio
async def test_triage_grouping_majority_vote_smooths_single_page_anomaly() -> None:
    """One anomalous middle page should not split a three-page invoice."""

    classifier = DocumentTriageClassifier(llm_fallback_enabled=False)

    result = await classifier.classify_pages(
        [
            COMMERCIAL_INVOICE_TEXT,
            "Continuation page\n100 cartons\nGross Weight: 1,050 kg\n",
            COMMERCIAL_INVOICE_TEXT.replace("INV-1001", "INV-1001 page 3"),
        ],
        filename="three_page_invoice.pdf",
    )

    assert len(result.groups) == 1
    assert result.groups[0].document_type == DocumentType.COMMERCIAL_INVOICE
    assert result.groups[0].page_range == [1, 2, 3]
    assert "grouping_smoothed_from_page_anomaly" in result.groups[0].missing_signals


@pytest.mark.asyncio
async def test_triage_grouping_does_not_smooth_strong_middle_document() -> None:
    """A confident supporting document between invoices remains separate."""

    classifier = DocumentTriageClassifier(llm_fallback_enabled=False)

    result = await classifier.classify_pages(
        [
            COMMERCIAL_INVOICE_TEXT,
            PACKING_LIST_TEXT,
            COMMERCIAL_INVOICE_TEXT.replace("INV-1001", "INV-1001 page 3"),
        ],
        filename="invoice_packing_invoice.pdf",
    )

    assert [group.document_type for group in result.groups] == [
        DocumentType.COMMERCIAL_INVOICE,
        DocumentType.PACKING_LIST,
        DocumentType.COMMERCIAL_INVOICE,
    ]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_triage_integration_three_page_invoice_with_page_two_anomaly() -> None:
    """A 3-page invoice with a noisy second page should group as one invoice."""

    classifier = DocumentTriageClassifier(llm_fallback_enabled=False)

    result = await classifier.classify_pages(
        [
            COMMERCIAL_INVOICE_TEXT,
            "Continuation page\n100 cartons\nGross Weight: 1,050 kg\n",
            COMMERCIAL_INVOICE_TEXT.replace("Fresh oranges", "Fresh oranges continued"),
        ],
        filename="invoice_bundle.pdf",
    )

    assert [group.document_type for group in result.groups] == [DocumentType.COMMERCIAL_INVOICE]
    assert result.groups[0].page_range == [1, 2, 3]


def test_triage_config_threshold_overrides_apply() -> None:
    """Triage thresholds should come from centralized config."""

    reset_config()
    set_config(
        CustomsConfig(
            triage_confidence_threshold=0.9,
            triage_ambiguity_margin=0.2,
            triage_llm_confidence_haircut=0.5,
            triage_max_llm_chars=25,
        )
    )

    try:
        classifier = DocumentTriageClassifier()
        assert classifier.confidence_threshold == pytest.approx(0.9)
        assert classifier._calibrate_llm_confidence(0.8) == pytest.approx(0.4)
        assert get_config().triage_max_llm_chars == 25
    finally:
        reset_config()


@pytest.mark.asyncio
async def test_triage_emits_escalation_and_coverage_telemetry(caplog) -> None:
    """LLM escalation and lossless chunk coverage should be visible in logs."""

    reset_config()
    set_config(CustomsConfig(triage_max_llm_chars=64))
    provider = AsyncMock()
    provider.generate = AsyncMock(
        return_value=json.dumps(
            {
                "document_type": "commercial_invoice",
                "role": "primary_goods_invoice",
                "confidence": 0.95,
                "evidence_snippets": ["Cargo movement document"],
                "missing_signals": [],
                "recommended_extraction_profile": "invoice",
            }
        )
    )
    classifier = DocumentTriageClassifier(provider=provider)
    caplog.set_level(
        logging.INFO,
        logger="customs_assistant.batch.document_intelligence.triage",
    )

    try:
        await classifier.classify_document(
            "Cargo movement document\n" + ("Unclear text\n" * 30),
            filename="long.pdf",
        )
    finally:
        reset_config()

    events = {getattr(record, "event", "") for record in caplog.records}
    assert "document_triage_llm_escalation" in events
    assert "document_triage_coverage_chunking" in events


@pytest.mark.asyncio
async def test_triage_emits_deterministic_disagreement_and_grouping_events(caplog) -> None:
    """Core triage branches should expose structured telemetry."""

    provider = AsyncMock()
    provider.generate = AsyncMock(
        return_value=json.dumps(
            {
                "document_type": "bill_of_lading",
                "role": "supporting_transport",
                "confidence": 0.95,
                "evidence_snippets": ["Cargo movement document"],
                "missing_signals": [],
                "recommended_extraction_profile": "transport",
            }
        )
    )
    classifier = DocumentTriageClassifier(provider=provider)
    caplog.set_level(
        logging.INFO,
        logger="customs_assistant.batch.document_intelligence.triage",
    )

    await classifier.classify_document(
        "Cargo movement document\nCarrier reference CM-334",
        filename="cargo.pdf",
    )
    await classifier.classify_document(COMMERCIAL_INVOICE_TEXT, filename="invoice.pdf")
    await DocumentTriageClassifier(llm_fallback_enabled=False).classify_pages(
        [
            COMMERCIAL_INVOICE_TEXT,
            "Continuation page\n100 cartons\nGross Weight: 1,050 kg\n",
            COMMERCIAL_INVOICE_TEXT.replace("INV-1001", "INV-1001 page 3"),
        ],
        filename="invoice_bundle.pdf",
    )

    events = {getattr(record, "event", "") for record in caplog.records}
    assert "document_triage_deterministic_llm_disagreement" in events
    assert "document_triage_deterministic_only_success" in events
    assert "document_triage_grouping_anomaly" in events
    disagreement_payloads = [
        json.loads(record.message)
        for record in caplog.records
        if getattr(record, "event", "") == "document_triage_deterministic_llm_disagreement"
    ]
    assert disagreement_payloads
    assert all("triage_disagreement_scope" in payload for payload in disagreement_payloads)
    assert all(payload["evidence_preview"].startswith("[redacted:") for payload in disagreement_payloads)
    assert all("Cargo movement document" not in json.dumps(payload) for payload in disagreement_payloads)


@pytest.mark.asyncio
async def test_material_triage_disagreement_needs_review_not_confidence_selection() -> None:
    """Proof/customs disagreements must not be resolved by confidence alone."""

    provider = AsyncMock()
    provider.generate = AsyncMock(
        return_value=json.dumps(
            {
                "document_type": "customs_declaration",
                "role": "ignore",
                "confidence": 0.90,
                "evidence_snippets": [
                    "Customs Office Sofia",
                    "Declaration No 26BG005807H000001",
                ],
                "missing_signals": [],
                "recommended_extraction_profile": "ignore",
                "needs_human_review": False,
                "rationale": "Customs office and declaration number indicate a customs helper document.",
            }
        )
    )
    classifier = DocumentTriageClassifier(provider=provider)

    decision = await classifier.classify_document(
        "Proof of origin\n"
        "Packing list\n"
        "Customs Office Sofia\n"
        "Declaration No 26BG005807H000001\n"
        "Broker: Sanitized Customs Agency\n"
        "Commodity code 39012090\n",
        filename="some_helper_custom_doc.pdf",
        page_number=3,
    )

    assert decision.needs_human_review is True
    assert decision.document_type == DocumentType.CUSTOMS_DECLARATION
    assert decision.document_type != DocumentType.PROOF_OF_ORIGIN
    assert decision.usable_for == [DocumentEvidenceUse.REVIEW_ONLY]
    assert "legal_material_triage_disagreement" in decision.missing_signals


@pytest.mark.asyncio
async def test_deterministic_proof_vs_llm_customs_becomes_review_not_proof() -> None:
    """A proof/customs material disagreement should not keep deterministic proof."""

    provider = AsyncMock()
    provider.generate = AsyncMock(
        return_value=json.dumps(
            {
                "document_type": "customs_declaration",
                "role": "ignore",
                "confidence": 0.90,
                "evidence_snippets": ["The document is a helper customs declaration"],
                "missing_signals": [],
                "recommended_extraction_profile": "ignore",
                "needs_human_review": False,
                "rationale": "The helper document appears customs-related.",
            }
        )
    )
    classifier = DocumentTriageClassifier(provider=provider)

    decision = await classifier.classify_document(
        "Proof of origin\nPacking list\nGoods Synthetic customs fixture goods\nGross weight 1,000 kg\n",
        filename="some_helper_custom_doc.pdf",
        page_number=3,
    )

    assert decision.needs_human_review is True
    assert decision.document_type != DocumentType.PROOF_OF_ORIGIN
    assert "legal_material_triage_disagreement" in decision.missing_signals


def test_same_family_role_disagreement_preserves_family_and_requires_review() -> None:
    """Role/legal-use disagreements should not erase a clear document family."""

    classifier = DocumentTriageClassifier()
    decision = classifier._resolve_material_disagreement(
        "МИТНИЧЕСКА ДЕКЛАРАЦИЯ\n"
        "MRN 26BG005807H000001\n"
        "Единен административен документ\n"
        "Customs Office Sofia\n"
        "Commodity code 39012090\n",
        deterministic=DocumentTriageDecision(
            filename="bulgarian_customs_declaration.pdf",
            document_type=DocumentType.CUSTOMS_DECLARATION,
            role=DocumentRole.IGNORE,
            confidence=0.84,
            evidence_snippets=["МИТНИЧЕСКА ДЕКЛАРАЦИЯ"],
            recommended_extraction_profile=ExtractionProfile.IGNORE,
            needs_human_review=False,
            applied_language_packs=["bg"],
        ),
        llm_decision=DocumentTriageDecision(
            filename="bulgarian_customs_declaration.pdf",
            document_type=DocumentType.CUSTOMS_DECLARATION,
            role=DocumentRole.SUPPORTING_VALUATION,
            confidence=0.90,
            evidence_snippets=["MRN 26BG005807H000001"],
            recommended_extraction_profile=ExtractionProfile.GENERIC,
            needs_human_review=False,
            applied_language_packs=["bg"],
        ),
    )

    assert decision is not None
    assert decision.document_type == DocumentType.CUSTOMS_DECLARATION
    assert decision.role == DocumentRole.SUPPORTING_VALUATION
    assert decision.needs_human_review is True
    assert decision.usable_for == [DocumentEvidenceUse.REVIEW_ONLY]
    assert "role" in decision.triage_disagreement_scope
    assert "legal_material_triage_disagreement" in decision.missing_signals


def test_non_english_cmr_family_evidence_preserves_llm_family_for_review() -> None:
    """Language-pack CMR structure should beat weak conflicting proof evidence."""

    classifier = DocumentTriageClassifier()
    decision = classifier._resolve_material_disagreement(
        "СЕРТИФИКАТ ПРОИСХОЖДЕНИЯ\n"
        "МЕЖДУНАРОДНАЯ ТОВАРНО-ТРАНСПОРТНАЯ НАКЛАДНАЯ\n"
        "1 Отправитель: Exporter GmbH\n"
        "2 Получатель: Importer EOOD\n"
        "3 Место разгрузки: Sofia\n",
        deterministic=DocumentTriageDecision(
            filename="ru_cmr.pdf",
            document_type=DocumentType.PROOF_OF_ORIGIN,
            role=DocumentRole.SUPPORTING_ORIGIN,
            confidence=0.79,
            evidence_snippets=["СЕРТИФИКАТ ПРОИСХОЖДЕНИЯ"],
            recommended_extraction_profile=ExtractionProfile.ORIGIN,
            needs_human_review=False,
        ),
        llm_decision=DocumentTriageDecision(
            filename="ru_cmr.pdf",
            document_type=DocumentType.CMR,
            role=DocumentRole.SUPPORTING_TRANSPORT,
            confidence=0.81,
            evidence_snippets=["МЕЖДУНАРОДНАЯ ТОВАРНО-ТРАНСПОРТНАЯ НАКЛАДНАЯ"],
            recommended_extraction_profile=ExtractionProfile.TRANSPORT,
            needs_human_review=False,
            applied_language_packs=["ru"],
        ),
    )

    assert decision is not None
    assert decision.document_type == DocumentType.CMR
    assert decision.role == DocumentRole.SUPPORTING_TRANSPORT
    assert DocumentEvidenceUse.TRANSPORT in decision.usable_for
    assert decision.needs_human_review is True
    assert "family" in decision.triage_disagreement_scope


def test_atr_template_identity_preserves_family_but_marks_disagreement_review() -> None:
    """Strong A.TR template identity should survive conflicting role/use signals."""

    classifier = DocumentTriageClassifier()
    decision = classifier._resolve_material_disagreement(
        "A.TR\nA.TR Movement Certificate\nA.TR Dolaşım Belgesi\nREQUEST FOR VERIFICATION\n",
        deterministic=DocumentTriageDecision(
            filename="a_tr.pdf",
            document_type=DocumentType.ATR_MOVEMENT_CERTIFICATE,
            role=DocumentRole.SUPPORTING_ORIGIN,
            confidence=0.88,
            evidence_snippets=["A.TR Movement Certificate"],
            recommended_extraction_profile=ExtractionProfile.ORIGIN,
            needs_human_review=False,
        ),
        llm_decision=DocumentTriageDecision(
            filename="a_tr.pdf",
            document_type=DocumentType.FREIGHT_INVOICE,
            role=DocumentRole.SUPPORTING_TRANSPORT,
            confidence=0.84,
            evidence_snippets=["REQUEST FOR VERIFICATION"],
            recommended_extraction_profile=ExtractionProfile.TRANSPORT,
            needs_human_review=False,
        ),
    )

    assert decision is not None
    assert decision.document_type == DocumentType.ATR_MOVEMENT_CERTIFICATE
    assert decision.legal_function == "movement_free_circulation"
    assert DocumentEvidenceUse.MOVEMENT in decision.usable_for
    assert decision.needs_human_review is True
    assert "family" in decision.triage_disagreement_scope


@pytest.mark.asyncio
async def test_helper_customs_context_suppresses_generic_origin_proof() -> None:
    """Customs helper pages must not become proof-of-origin without certificate structure."""

    decision = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_document(
        "Proof of origin\n"
        "Customs authority reference\n"
        "MRN 26BG005807H000001\n"
        "Customs broker: Sanitized Agency\n"
        "Goods Synthetic customs fixture goods\n",
        filename="helper_customs.pdf",
        page_number=1,
    )

    assert decision.document_type != DocumentType.PROOF_OF_ORIGIN
    assert decision.usable_for == [DocumentEvidenceUse.REVIEW_ONLY]


@pytest.mark.asyncio
async def test_triage_marks_unknown_low_confidence_for_review() -> None:
    """Unknown pages should remain reviewable when LLM fallback is disabled."""

    classifier = DocumentTriageClassifier(llm_fallback_enabled=False)

    decision = await classifier.classify_document(
        "Reference 123\nThank you for your message.",
        filename="unknown.pdf",
    )

    assert decision.document_type == DocumentType.UNKNOWN
    assert decision.needs_human_review is True
    schema_keys = {field.key for field in get_review_schema(DocumentType.UNKNOWN).fields}
    assert "goods.material_family" in schema_keys
    assert "goods.grade_or_application" in schema_keys
    assert "document_family_signals" in decision.missing_signals


@pytest.mark.asyncio
async def test_triage_classifies_bulgarian_commercial_invoice() -> None:
    """Bulgarian invoice labels should not fall through to UNKNOWN."""

    classifier = DocumentTriageClassifier(llm_fallback_enabled=False)

    decision = await classifier.classify_document(
        BG_COMMERCIAL_INVOICE_TEXT,
        filename="bg_invoice.pdf",
    )

    assert decision.document_type == DocumentType.COMMERCIAL_INVOICE
    assert decision.needs_human_review is False
    assert "bg" in decision.applied_language_packs


@pytest.mark.asyncio
async def test_triage_classifies_bulgarian_cmr_transport_document() -> None:
    """Bulgarian CMR and transport labels should classify as transport."""

    classifier = DocumentTriageClassifier(llm_fallback_enabled=False)

    decision = await classifier.classify_document(
        BG_CMR_TEXT,
        filename="bg_cmr.pdf",
    )

    assert decision.document_type in {DocumentType.CMR, DocumentType.TRANSPORT_DOCUMENT}
    assert decision.role == DocumentRole.SUPPORTING_TRANSPORT
    assert "bg" in decision.applied_language_packs


@pytest.mark.asyncio
async def test_triage_classifies_international_consignment_note_as_cmr() -> None:
    """CMR OCR title text should beat attached-document invoice noise."""

    classifier = DocumentTriageClassifier(llm_fallback_enabled=False)

    decision = await classifier.classify_document(
        """
        INTERNATIONAL CONSIGNMENT NOTE
        Sender TASPER PERLIT SANAYI VE TICARET LTD STI
        Consignee GLOBULINKS LTD SOFIA BULGARIA
        Place of delivery of the goods VARNA BULGARIA
        Taking over the goods ISTANBUL TURKEY
        Documents attached INVOICE PACKING LIST ATR
        Number of packages 1 CAPS
        EXPANDED PERLITE
        Gross weight 540 KGS
        """,
        filename="transport_note.pdf",
    )

    assert decision.document_type == DocumentType.CMR
    assert decision.role == DocumentRole.SUPPORTING_TRANSPORT
    assert decision.recommended_extraction_profile == ExtractionProfile.TRANSPORT


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "invoice_text",
    [
        """
        Facture commerciale
        Numéro de facture: FR-1
        Date de facture: 12.05.2026
        Vendeur: Paris Export
        Acheteur: Sofia Import
        Description Quantité Prix unitaire Prix total
        Pièces métalliques 10 5.00 50.00 EUR
        Total facture: 50.00 EUR
        """,
        """
        Fattura commerciale
        Numero fattura: IT-1
        Data fattura: 12.05.2026
        Venditore: Roma Export
        Acquirente: Sofia Import
        Descrizione Quantità Prezzo unitario Prezzo totale
        Componenti metallici 10 5.00 50.00 EUR
        Totale fattura: 50.00 EUR
        """,
        """
        Factură comercială
        Număr factură: RO-1
        Data facturii: 12.05.2026
        Vânzător: Bucuresti Export
        Cumpărător: Sofia Import
        Descriere Cantitate Preț unitar Preț total
        Piese metalice 10 5.00 50.00 EUR
        Total factură: 50.00 EUR
        """,
    ],
)
async def test_triage_eu_invoice_samples_avoid_review_when_primary_fields_exist(
    invoice_text: str,
) -> None:
    """EU-language invoice samples with core fields should stay deterministic."""

    classifier = DocumentTriageClassifier(llm_fallback_enabled=False)

    decision = await classifier.classify_document(invoice_text, filename="eu_invoice.pdf")

    assert decision.document_type == DocumentType.COMMERCIAL_INVOICE
    assert decision.needs_human_review is False


def test_verified_context_includes_cached_triage_summary(monkeypatch) -> None:
    """Confirmed batch context should preserve OCR triage page groups."""

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    from app.main import _build_verified_documents_context

    triage = DocumentTriageResult(
        filename="bol.pdf",
        groups=[
            DocumentTriageGroup(
                filename="bol.pdf",
                document_type=DocumentType.BILL_OF_LADING,
                role=DocumentRole.SUPPORTING_TRANSPORT,
                confidence=0.86,
                page_range=[1, 2],
                evidence_snippets=["Port of Loading: Shanghai"],
                recommended_extraction_profile=ExtractionProfile.TRANSPORT,
                needs_human_review=False,
                rationale="Transport route document.",
            )
        ],
        needs_human_review=False,
    )

    context, active_file_id, _bundle = _build_verified_documents_context(
        [{"id": 5, "filename": "bol.pdf", "is_primary": False}],
        {"document_file_id": "5", "document_filename": "bol.pdf"},
        BILL_OF_LADING_TEXT,
        {},
        {5: triage},
    )

    assert active_file_id == 5
    assert "TRIAGE DOCUMENT TYPE: bill_of_lading" in context
    assert "TRIAGE DOCUMENT ROLE: supporting_transport" in context
    assert "TRIAGE EXTRACTION PROFILE: transport" in context
    assert "TRIAGE PAGE GROUPS: pages 1, 2: bill_of_lading (0.86)" in context


@pytest.mark.asyncio
async def test_llm_family_override_requires_review() -> None:
    """An LLM type override must not silently replace the deterministic family."""

    classifier = DocumentTriageClassifier(llm_fallback_enabled=True)
    classifier._should_use_llm = lambda *args, **kwargs: True
    classifier._is_legally_material_disagreement = lambda *args, **kwargs: False
    classifier._deterministic_decision = lambda *args, **kwargs: DocumentTriageDecision(
        filename="packing.pdf",
        document_type=DocumentType.PACKING_LIST,
        role=DocumentRole.SUPPORTING_PACKING,
        confidence=0.70,
        evidence_snippets=["Packing list"],
        recommended_extraction_profile=ExtractionProfile.PACKING,
        needs_human_review=False,
    )

    async def _llm_invoice(*args, **kwargs) -> DocumentTriageDecision:
        return DocumentTriageDecision(
            filename="packing.pdf",
            document_type=DocumentType.COMMERCIAL_INVOICE,
            role=DocumentRole.PRIMARY_GOODS_INVOICE,
            confidence=0.75,
            evidence_snippets=["Invoice"],
            recommended_extraction_profile=ExtractionProfile.INVOICE,
            needs_human_review=False,
        )

    classifier._classify_with_llm = _llm_invoice
    decision = await classifier.classify_document(
        "Packing list cartons 10 net weight 100 kg",
        filename="packing.pdf",
        page_number=1,
    )

    assert decision.document_type == DocumentType.COMMERCIAL_INVOICE
    assert decision.needs_human_review is True
    assert "triage_type_disagreement" in decision.missing_signals
    assert "family" in decision.triage_disagreement_scope


@pytest.mark.asyncio
async def test_classify_pages_preserves_order_with_bounded_concurrency() -> None:
    """Page triage may run concurrently but must keep OCR page order."""

    previous = get_config()
    set_config(previous.model_copy(update={"triage_page_max_concurrency": 2}))
    classifier = DocumentTriageClassifier(llm_fallback_enabled=False)
    current = 0
    peak = 0
    lock = asyncio.Lock()
    original = classifier.classify_document

    async def _slow_classify(text, **kwargs):
        nonlocal current, peak
        async with lock:
            current += 1
            peak = max(peak, current)
        await asyncio.sleep(0.04)
        try:
            return await original(text, **kwargs)
        finally:
            async with lock:
                current -= 1

    classifier.classify_document = _slow_classify
    pages = [
        f"Commercial Invoice INV-{index}\nSeller Acme\nBuyer Beta\nGoods polypropylene granules\nQuantity {index} cartons\nUnit price 12.00 EUR\nTotal {index * 12} EUR"
        for index in range(1, 7)
    ]
    try:
        result = await classifier.classify_pages(pages, filename="invoice.pdf")
    finally:
        set_config(previous)

    assert [decision.page_range[0] for decision in result.page_decisions] == [1, 2, 3, 4, 5, 6]
    assert peak <= 2
    assert peak >= 2


def test_catalog_aliases_cover_new_customs_types() -> None:
    """New catalog types remain reachable from triage aliases."""

    from customs_assistant.batch.document_intelligence.triage import _DOCUMENT_TYPE_ALIASES

    assert _DOCUMENT_TYPE_ALIASES["eur.1"] is DocumentType.EUR1_MOVEMENT_CERTIFICATE
    assert _DOCUMENT_TYPE_ALIASES["eur-med"] is DocumentType.EUR_MED_MOVEMENT_CERTIFICATE
    assert _DOCUMENT_TYPE_ALIASES["proforma invoice"] is DocumentType.PROFORMA_INVOICE
    assert _DOCUMENT_TYPE_ALIASES["veterinary health certificate"] is DocumentType.VETERINARY_CERTIFICATE
    assert _DOCUMENT_TYPE_ALIASES["safety data sheet"] is DocumentType.SAFETY_DATA_SHEET
    assert _DOCUMENT_TYPE_ALIASES["entry summary declaration"] is DocumentType.ENTRY_SUMMARY_DECLARATION


@pytest.mark.asyncio
async def test_freight_reference_does_not_change_service_invoice_family() -> None:
    text = "INVOICE\nDocumentation fee 40 EUR\nHandling fee 60 EUR\nTotal 100 EUR\nFreight invoice reference: OTHER-123"
    result = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_pages([text], filename="service.pdf")
    assert result.page_decisions[0].document_type is DocumentType.SERVICE_INVOICE
    assert result.page_decisions[0].role is DocumentRole.SUPPORTING_VALUATION
