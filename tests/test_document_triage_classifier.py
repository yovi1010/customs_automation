import json
from unittest.mock import AsyncMock

import pytest

from customs_assistant.batch.document_intelligence import (
    DocumentRole,
    DocumentTriageClassifier,
    DocumentTriageGroup,
    DocumentTriageResult,
    DocumentType,
    ExtractionProfile,
)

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
async def test_triage_llm_fallback_classifies_ambiguous_document() -> None:
    """Unknown deterministic pages should fall back to the typed LLM classifier."""

    provider = AsyncMock()
    provider.generate = AsyncMock(
        return_value=json.dumps(
            {
                "document_type": "bill_of_lading",
                "role": "supporting_transport",
                "confidence": 0.91,
                "evidence_snippets": ["Port of Loading: Ningbo"],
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
    assert decision.confidence == pytest.approx(0.91)
    assert decision.source == "llm"
    provider.generate.assert_awaited_once()


@pytest.mark.asyncio
async def test_triage_llm_response_has_regex_fallback() -> None:
    """Malformed LLM output should still recover a conservative classification."""

    provider = AsyncMock()
    provider.generate = AsyncMock(
        return_value="The document type is BILL_OF_LADING with confidence 0.88."
    )
    classifier = DocumentTriageClassifier(provider=provider)

    decision = await classifier.classify_document(
        "Unclear carrier form",
        filename="carrier.pdf",
        page_number=1,
    )

    assert decision.document_type == DocumentType.BILL_OF_LADING
    assert decision.confidence == pytest.approx(0.88)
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
async def test_triage_marks_unknown_low_confidence_for_review() -> None:
    """Unknown pages should remain reviewable when LLM fallback is disabled."""

    classifier = DocumentTriageClassifier(llm_fallback_enabled=False)

    decision = await classifier.classify_document(
        "Reference 123\nThank you for your message.",
        filename="unknown.pdf",
    )

    assert decision.document_type == DocumentType.UNKNOWN
    assert decision.needs_human_review is True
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
