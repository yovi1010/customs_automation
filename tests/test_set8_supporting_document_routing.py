"""SET8-003 regression coverage for supporting-document routing."""

from __future__ import annotations

import pytest

from customs_assistant.batch.document_intelligence import (
    DocumentEvidenceUse,
    DocumentRole,
    DocumentTriageClassifier,
    DocumentType,
    ExtractionProfile,
    get_review_schema,
)

ROUTING_CASES = [
    (
        "notice.pdf",
        "NOTICE OF ARRIVAL\nVessel Aurora\nContainer TEST1234567\nETA 20 July 2026",
        DocumentType.NOTICE_OF_ARRIVAL,
        DocumentRole.SUPPORTING_TRANSPORT,
        ExtractionProfile.TRANSPORT,
    ),
    (
        "dispatch.pdf",
        "DISPATCH INSTRUCTION\nPort of loading Shanghai\nConsignee Example Importer\nContainer TEST1234567",
        DocumentType.DISPATCH_INSTRUCTION,
        DocumentRole.SUPPORTING_TRANSPORT,
        ExtractionProfile.TRANSPORT,
    ),
    (
        "terminal.pdf",
        "TERMINAL HANDLING INVOICE\nInvoice No TH-001\nTerminal handling charges EUR 125.00\nVAT EUR 25.00",
        DocumentType.SERVICE_INVOICE,
        DocumentRole.SUPPORTING_VALUATION,
        ExtractionProfile.VALUATION,
    ),
    (
        "payment.pdf",
        "PAYMENT ORDER\nBank transfer confirmation\nAmount EUR 150.00\nBeneficiary Example Terminal",
        DocumentType.PAYMENT_ORDER,
        DocumentRole.IGNORE,
        ExtractionProfile.IGNORE,
    ),
    (
        "health.pdf",
        "HEALTH CERTIFICATE\nCertificate No HC-001\nCommodity synthetic food product\nMeans of transport: road freight",
        DocumentType.HEALTH_CERTIFICATE,
        DocumentRole.SUPPORTING_GOODS_DETAIL,
        ExtractionProfile.TECHNICAL,
    ),
    (
        "freight.pdf",
        "FREIGHT INVOICE\nInvoice No FR-001\nRoute Shanghai to Varna\nFreight amount USD 1000.00",
        DocumentType.FREIGHT_INVOICE,
        DocumentRole.SUPPORTING_TRANSPORT,
        ExtractionProfile.TRANSPORT,
    ),
    (
        "commercial.pdf",
        "COMMERCIAL INVOICE\nSeller Example Exporter\nBuyer Example Importer\nDescription Quantity Unit Price Amount\nSynthetic goods 2 KG 10 EUR 20 EUR",
        DocumentType.COMMERCIAL_INVOICE,
        DocumentRole.PRIMARY_GOODS_INVOICE,
        ExtractionProfile.INVOICE,
    ),
    (
        "NOA-18.05.2020.pdf",
        "УВЕДОМЛЕНИЕ ЗА ПРИСТИГАНЕ\nКоносамент: BLTEST0000001\nКонтейнер: ABCD1234567",
        DocumentType.NOTICE_OF_ARRIVAL,
        DocumentRole.SUPPORTING_TRANSPORT,
        ExtractionProfile.TRANSPORT,
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("filename", "text", "document_type", "role", "profile"),
    ROUTING_CASES,
)
async def test_set8_observed_document_types_route_to_legal_function(
    filename: str,
    text: str,
    document_type: DocumentType,
    role: DocumentRole,
    profile: ExtractionProfile,
) -> None:
    """Observed SET_8 documents route deterministically without role promotion."""

    decision = await DocumentTriageClassifier(
        llm_fallback_enabled=False,
    ).classify_document(text, filename=filename, page_number=1)

    assert decision.document_type is document_type
    assert decision.role is role
    assert decision.recommended_extraction_profile is profile
    assert decision.signal_explanation.primary_signals
    assert decision.candidates
    assert decision.candidates[0].document_type is document_type
    assert decision.triage_audit is not None
    assert decision.triage_audit.deterministic.signal_explanation.family_scores
    assert decision.triage_audit.llm is None
    if document_type is not DocumentType.COMMERCIAL_INVOICE:
        assert decision.role is not DocumentRole.PRIMARY_GOODS_INVOICE


@pytest.mark.asyncio
async def test_service_and_health_evidence_keep_secondary_legal_uses() -> None:
    """Charge and regulatory evidence remain useful without becoming goods value."""

    classifier = DocumentTriageClassifier(llm_fallback_enabled=False)
    terminal = await classifier.classify_document(
        ROUTING_CASES[2][1],
        filename="terminal.pdf",
        page_number=1,
    )
    health = await classifier.classify_document(
        ROUTING_CASES[4][1],
        filename="health.pdf",
        page_number=1,
    )

    assert terminal.document_type is DocumentType.SERVICE_INVOICE
    assert terminal.document_type is not DocumentType.PAYMENT_ORDER
    assert terminal.legal_function == "service_charge"
    assert get_review_schema(terminal.document_type).field_by_key("valuation.service_gross_amount") is not None
    assert health.document_type is DocumentType.HEALTH_CERTIFICATE
    assert health.document_type is not DocumentType.FREIGHT_INVOICE
    assert health.legal_function == "regulatory_health_certificate_evidence"
    assert DocumentEvidenceUse.REVIEW_ONLY in health.usable_for


@pytest.mark.asyncio
async def test_low_margin_supporting_case_abstains_with_one_reviewer_signal() -> None:
    """A low-margin mixed page keeps alternatives and one stable review reason."""

    decision = await DocumentTriageClassifier(
        llm_fallback_enabled=False,
        ambiguity_margin=2.0,
    ).classify_document(
        "DISPATCH INSTRUCTION\nPACKING LIST\nDescription Quantity\nPort of loading Alpha",
        filename="mixed-support.pdf",
        page_number=1,
    )

    assert decision.abstained is True
    assert decision.needs_human_review is True
    assert len(decision.candidates) >= 2
    assert decision.candidate_margin is not None
    assert decision.missing_signals.count("family_candidate_margin_too_small") == 1


@pytest.mark.asyncio
async def test_set8_mixed_packet_assigns_every_page_once_in_order() -> None:
    """Supporting types preserve exact page coverage and deterministic ordering."""

    result = await DocumentTriageClassifier(
        llm_fallback_enabled=False,
    ).classify_pages(
        [case[1] for case in ROUTING_CASES],
        filename="set8-mixed.pdf",
    )

    assigned_pages = [page for group in result.groups for page in group.page_range]
    assert assigned_pages == list(range(1, len(ROUTING_CASES) + 1))
    assert len(assigned_pages) == len(set(assigned_pages))
    assert [decision.page_range for decision in result.page_decisions] == [[page] for page in assigned_pages]
