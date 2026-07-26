"""Regression coverage for bundled PDF OCR segmentation."""

from __future__ import annotations

import pytest
from fasthtml.core import to_xml

from app.i18n import set_lang
from app.main import (
    _build_verified_documents_context,
    _linked_supporting_verified_text,
    _primary_verified_invoice_text,
    _shipment_has_confirmed_primary_invoice,
)
from app.pages.batch.fasthtml_routes import DetectedDocumentsPanel
from customs_assistant.batch.document_intelligence import (
    DocumentEvidenceUse,
    DocumentInput,
    DocumentReconciler,
    DocumentRole,
    DocumentTriageClassifier,
    DocumentTriageGroup,
    DocumentTriageResult,
    DocumentType,
    ExtractionProfile,
)
from customs_assistant.batch.document_intelligence.segments import (
    build_document_page_segments,
    document_inputs_from_page_segments,
)
from customs_assistant.batch.ocr_quality import OcrPageResult


def _synthetic_bundle_pages() -> list[str]:
    """Return representative per-page OCR text for one bundled shipment PDF."""

    return [
        "CUSTOMS DECLARATION\nMRN 24BG005807265632R0\nImporter: Example BG",
        "Temporary storage declaration\nWarehouse cession declaration\nGoods received",
        (
            "COMMERCIAL INVOICE\nInvoice No INV-100\nSeller: Plasmar\nBuyer: BG Importer\n"
            "Description Quantity Unit Price Line Total\nPolypropylene granules 1000 kg 1.20 EUR 1200.00 EUR\n"
            "Goods value 1200.00 EUR"
        ),
        "PACKING LIST\nPolypropylene granules\nGross weight 1030 kg\nNet weight 1000 kg",
        "CMR INTERNATIONAL CONSIGNMENT NOTE\nSender Plasmar\nConsignee BG Importer",
        "SERVICE INVOICE\nCustoms representation service\nTotal 95.00 BGN",
        "A.TR MOVEMENT CERTIFICATE\nDOLAŞIM BELGESI\nExporter Plasmar",
        "CERTIFICATE OF ORIGIN\nCountry of origin Germany",
        "NON-MANIPULATION STATEMENT\nBonded warehouse\nGoods not released for free circulation",
        "TRANSIT ACCOMPANYING DOCUMENT\nNCTS MRN 24TR000000000001",
        "TRANSIT ITEM LIST\nItem list for transit\n1 Polypropylene granules",
        "MATERIAL CERTIFICATE 3.1\nEN 10204\nInspection certificate",
        "BILL OF LADING\nPort of Loading Hamburg\nPort of Discharge Varna\nB/L No BL-100",
        "BILL OF LADING\nBL-100 continuation page\nContainer MSKU1234567",
        "PAYMENT ORDER\nAllianz Bank Bulgaria\nPayment confirmation",
    ]


def _turkish_invoice_freight_cmr_pages() -> list[str]:
    """Return OCR snippets modeled on the 1_4.pdf four-page bundle."""

    return [
        (
            "e-FATURA\nFatura No: DES2019000000187\n"
            "<table><tr><th>Sıra No</th><th>Mal Hizmet</th><th>Miktar</th>"
            "<th>Birim Fiyat</th><th>Mal Hizmet Tutarı</th></tr>"
            "<tr><td>1</td><td>DOMATES PEMBE</td><td>18.480kg</td>"
            "<td>1,2EUR</td><td>22.176,00EUR</td></tr></table>\n"
            "Mal Hizmet Toplam Tutarı 22.176,00EUR"
        ),
        (
            "FATURA / Invoice\nTARİH / DATE 26 02 2019\n"
            "PLAKA NO 31 AHV 84 / 31 AYY 85\n"
            "TR (ANTALYA / SVILENGRAD) SVILENGRAD / BULGARISTAN NAVLUN BEDELİ\n"
            "TOUR NO:6000228594\nYALNIZ / İKİBİNÜÇYÜZYETMİŞBEŞ EURO."
        ),
        (
            "BEYNELMILEL HAMULE SENEDI\nINTERNATIONALLER FRACHTBRIEF\n"
            "1) Gönderen DESPAK TARIM\n5) Ek dökümanlar / Beşefüğte dokumente\n"
            "INVOICE, EUR-1,\nPHYTOSANITARY CERTIFICATE"
        ),
        "BENELHILLI HAMILS SENKUS\nINTERNATIONALIUS PERUSTIUM\n23) Nakliyeci ve kişisel",
    ]


@pytest.mark.asyncio
async def test_bundled_pdf_pages_classify_as_customs_specific_documents() -> None:
    """Page triage should identify separate customs documents in one PDF."""

    result = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_pages(
        _synthetic_bundle_pages(),
        filename="bundle.pdf",
    )

    assert [decision.document_type for decision in result.page_decisions] == [
        DocumentType.CUSTOMS_DECLARATION,
        DocumentType.TEMPORARY_STORAGE_DECLARATION,
        DocumentType.COMMERCIAL_INVOICE,
        DocumentType.PACKING_LIST,
        DocumentType.CMR,
        DocumentType.SERVICE_INVOICE,
        DocumentType.ATR_MOVEMENT_CERTIFICATE,
        DocumentType.CERTIFICATE_OF_ORIGIN,
        DocumentType.NON_MANIPULATION_STATEMENT,
        DocumentType.TRANSIT_DECLARATION,
        DocumentType.TRANSIT_ITEM_LIST,
        DocumentType.INSPECTION_CERTIFICATE,
        DocumentType.BILL_OF_LADING,
        DocumentType.BILL_OF_LADING,
        DocumentType.PAYMENT_ORDER,
    ]
    assert result.groups[2].document_type == DocumentType.COMMERCIAL_INVOICE
    assert result.groups[2].page_range == [3]
    assert result.groups[-2].document_type == DocumentType.BILL_OF_LADING
    assert result.groups[-2].page_range == [13, 14]


@pytest.mark.asyncio
async def test_turkish_freight_and_cmr_pages_do_not_merge_into_invoice() -> None:
    """Turkish freight invoice and CMR pages should split from the goods invoice."""

    result = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_pages(
        _turkish_invoice_freight_cmr_pages(),
        filename="1_4.pdf",
    )

    assert [decision.document_type for decision in result.page_decisions] == [
        DocumentType.COMMERCIAL_INVOICE,
        DocumentType.FREIGHT_INVOICE,
        DocumentType.CMR,
        DocumentType.UNKNOWN,
    ]
    assert [group.page_range for group in result.groups] == [[1], [2], [3], [4]]
    assert result.groups[0].document_type == DocumentType.COMMERCIAL_INVOICE
    assert result.groups[1].document_type == DocumentType.FREIGHT_INVOICE
    assert result.groups[2].document_type == DocumentType.CMR


@pytest.mark.asyncio
async def test_every_page_is_assigned_once_including_blank_separator() -> None:
    pages = [
        "COMMERCIAL INVOICE\nInvoice INV-A\nDescription Quantity Unit Price Amount",
        "",
        "CERTIFICATE OF ORIGIN\nCountry of origin Turkey",
    ]

    result = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_pages(
        pages,
        filename="mixed.pdf",
    )

    assigned = [page for group in result.groups for page in group.page_range]
    assert sorted(assigned) == [1, 2, 3]
    assert len(assigned) == len(set(assigned))
    assert result.page_decisions[1].document_type == DocumentType.UNKNOWN
    assert result.page_decisions[1].needs_human_review is True


@pytest.mark.asyncio
async def test_segment_builder_preserves_page_ranges_and_parent_provenance() -> None:
    """Triage groups should become segment-level reconciler inputs."""

    pages = _synthetic_bundle_pages()
    triage = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_pages(
        pages,
        filename="bundle.pdf",
    )

    segments = build_document_page_segments(
        file_id=77,
        filename="bundle.pdf",
        full_text="\n\n".join(pages),
        page_texts=pages,
        triage_result=triage,
    )
    inputs = document_inputs_from_page_segments(segments)

    invoice = next(segment for segment in segments if segment.document_type == DocumentType.COMMERCIAL_INVOICE)
    assert invoice.filename == "bundle.pdf#pages=3"
    assert invoice.page_range == [3]
    assert "Polypropylene granules" in invoice.text
    assert inputs[2].source_file_id == 77
    assert inputs[2].parent_filename == "bundle.pdf"
    assert inputs[2].page_range == [3]


def test_ca03_file_primary_is_tentative_for_segment_inputs() -> None:
    """Upload selection remains an intent until packet reconciliation."""

    page = (
        "COMMERCIAL INVOICE\nInvoice No INV-100\nSeller: Exporter\nBuyer: Importer\n"
        "Description Quantity Unit Price Line Total\nWidgets 10 PCS 10.00 EUR 100.00 EUR\n"
        "Goods value 100.00 EUR"
    )
    triage = DocumentTriageResult(
        filename="bundle.pdf",
        groups=[
            DocumentTriageGroup(
                filename="bundle.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                confidence=0.95,
                page_range=[1],
                needs_human_review=False,
            )
        ],
    )

    segments = build_document_page_segments(
        file_id=77,
        filename="bundle.pdf",
        full_text=page,
        page_texts=[page],
        triage_result=triage,
        file_is_primary=True,
    )
    inputs = document_inputs_from_page_segments(segments)

    assert segments[0].is_primary is False
    assert segments[0].tentative_primary is True
    assert segments[0].primary_selection_intent is True
    assert inputs[0].is_primary is False
    assert inputs[0].tentative_primary is True
    assert inputs[0].primary_selection_intent is True


def test_bundled_selected_file_resolves_invoice_segment_after_reconciliation() -> None:
    """A selected bundle remains tentative until its invoice segment is resolved."""

    pages = [
        (
            "COMMERCIAL INVOICE\nInvoice No INV-424\nSeller: Synthetic Exporter\n"
            "Buyer: Synthetic Importer\nDescription Quantity Unit Price Line Total\n"
            "Soap noodles 22000 KG 0.85 USD 18700.00 USD\n"
            "Goods value 18700.00 USD\nInvoice total 18581.20 USD"
        ),
        ("CREDIT NOTE\nCredit Note No CN-424\nRelated invoice INV-424\nSoap noodles rebate 118.80 USD"),
        (
            "INSURANCE CERTIFICATE\nPolicy INS-424\nInsured goods soap noodles\n"
            "Related invoice INV-424\nPremium 12.50 USD"
        ),
    ]
    triage = DocumentTriageResult(
        filename="set6_bundle.pdf",
        groups=[
            DocumentTriageGroup(
                filename="set6_bundle.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                confidence=0.95,
                page_range=[1],
                needs_human_review=False,
            ),
            DocumentTriageGroup(
                filename="set6_bundle.pdf",
                document_type=DocumentType.CREDIT_NOTE,
                role=DocumentRole.SUPPORTING_VALUATION,
                confidence=0.93,
                page_range=[2],
                needs_human_review=False,
            ),
            DocumentTriageGroup(
                filename="set6_bundle.pdf",
                document_type=DocumentType.INSURANCE_CERTIFICATE,
                role=DocumentRole.SUPPORTING_VALUATION,
                confidence=0.92,
                page_range=[3],
                needs_human_review=False,
            ),
        ],
    )

    segments = build_document_page_segments(
        file_id=424,
        filename="set6_bundle.pdf",
        full_text="\n\n".join(pages),
        page_texts=pages,
        triage_result=triage,
        file_is_primary=True,
    )

    invoice, credit_note, insurance = segments
    assert invoice.filename == "set6_bundle.pdf#pages=1"
    assert invoice.is_primary is False
    assert invoice.tentative_primary is True
    assert credit_note.role == DocumentRole.SUPPORTING_VALUATION
    assert credit_note.is_primary is False
    assert credit_note.tentative_primary is True
    assert insurance.role == DocumentRole.SUPPORTING_VALUATION
    assert insurance.is_primary is False
    assert insurance.tentative_primary is True

    inputs = document_inputs_from_page_segments(segments)
    assert [document_input.is_primary for document_input in inputs] == [
        False,
        False,
        False,
    ]
    assert [document_input.tentative_primary for document_input in inputs] == [
        True,
        True,
        True,
    ]

    bundle = DocumentReconciler().reconcile_documents(inputs)

    assert bundle.primary_goods_document == "set6_bundle.pdf#pages=1"
    assert {
        "set6_bundle.pdf#pages=2",
        "set6_bundle.pdf#pages=3",
    }.issubset(set(bundle.linked_supporting_documents()))
    assert bundle.linked_supporting_documents(DocumentEvidenceUse.ORIGIN) == []
    assert bundle.linked_supporting_documents(DocumentEvidenceUse.VALUATION) == []

    competing_bundle = DocumentReconciler().reconcile_documents(
        [
            *inputs,
            DocumentInput(
                filename="separate_commercial_invoice.pdf",
                text=(
                    "COMMERCIAL INVOICE\nInvoice No INV-425\n"
                    "Invoice Date 2024-02-01\nSeller: Alternate Exporter\n"
                    "Buyer: Synthetic Importer\n"
                    "Description Quantity Unit Price Line Total\n"
                    "Soap noodles 22000 KG 0.85 USD 18700.00 USD\n"
                    "Goods value 18700.00 USD\nInvoice total 18700.00 USD"
                ),
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
            ),
        ]
    )

    assert competing_bundle.primary_goods_document == "set6_bundle.pdf#pages=1"


@pytest.mark.asyncio
async def test_detected_document_segments_render_page_jump_controls() -> None:
    """Bundled PDF review rows should jump directly to their source pages."""

    pages = _synthetic_bundle_pages()
    triage = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_pages(
        pages,
        filename="bundle.pdf",
    )

    set_lang("en")
    html = to_xml(
        DetectedDocumentsPanel(
            ocr_text="\n\n".join(pages),
            filename="bundle.pdf",
            file_id=77,
            triage_result=triage,
        )
    )

    assert 'data-action="jump-page"' in html
    assert 'data-file-id="77"' in html
    assert 'data-page="3"' in html
    assert 'data-page-range="3"' in html
    assert "data-segment-id=" in html
    assert 'data-segment-page-summary="true"' not in html
    assert 'aria-label="Open page(s) 3"' in html
    assert "Pages 3" in html
    assert 'name="field_segment_3_page_range"' in html


@pytest.mark.asyncio
async def test_single_bundled_pdf_extracts_only_confirmed_primary_segment() -> None:
    """A bundled upload should process the invoice segment, not the whole bundle."""

    pages = _synthetic_bundle_pages()
    triage = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_pages(
        pages,
        filename="bundle.pdf",
    )
    files = [{"id": 77, "filename": "bundle.pdf", "is_primary": True}]
    form = {"document_file_id": "77", "document_filename": "bundle.pdf"}

    _context, active_file_id, bundle = _build_verified_documents_context(
        files,
        form,
        "\n\n".join(pages),
        {77: "\n\n".join(pages)},
        {77: triage},
        {77: pages},
    )

    assert active_file_id == 77
    assert _shipment_has_confirmed_primary_invoice(bundle) is True
    assert bundle.primary_goods_document == "bundle.pdf#pages=3"

    primary_text = _primary_verified_invoice_text(
        files,
        active_file_id=77,
        active_ocr_text="\n\n".join(pages),
        ocr_cache={77: "\n\n".join(pages)},
        shipment_bundle=bundle,
        review_state={77: {"field_invoice_number": "REVIEWER-SUMMARY-MUST-NOT-BE-EXTRACTED"}},
        ocr_page_text_cache={77: pages},
        triage_cache={77: triage},
        form=form,
    )
    support_text = _linked_supporting_verified_text(
        files,
        active_file_id=77,
        active_ocr_text="\n\n".join(pages),
        ocr_cache={77: "\n\n".join(pages)},
        shipment_bundle=bundle,
        ocr_page_text_cache={77: pages},
        triage_cache={77: triage},
        form=form,
    )

    assert "COMMERCIAL INVOICE" in primary_text
    assert "A.TR MOVEMENT CERTIFICATE" not in primary_text
    assert "PAYMENT ORDER" not in primary_text
    assert "VERIFIED SUMMARY" not in primary_text
    assert "REVIEWER-SUMMARY-MUST-NOT-BE-EXTRACTED" not in primary_text
    assert "A.TR MOVEMENT CERTIFICATE" in support_text


def test_reviewer_ocr_override_replaces_stale_page_cache_in_bundle() -> None:
    """Edited OCR text should feed final bundle facts instead of stale page cache."""

    stale_text = "COMMERCIAL INVOICE\nDescription Quantity Amount\nUnreadable old line 1 KG 0.00 USD"
    corrected_text = (
        "COMMERCIAL INVOICE\n"
        "Invoice No INV-SET6\n"
        "Country of origin Turkey\n"
        "Description Quantity Unit Price Amount\n"
        "Soap Noodles 80/20 22000 kg 1.00 18,581.20 USD\n"
        "Invoice total 18,581.20 USD"
    )
    triage = DocumentTriageResult(
        filename="set6.pdf",
        groups=[
            DocumentTriageGroup(
                filename="set6.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                confidence=0.94,
                page_range=[1],
            )
        ],
    )
    form = {
        "document_file_id": "66",
        "document_filename": "set6.pdf",
        "field_segment_1_document_type": DocumentType.COMMERCIAL_INVOICE.value,
        "field_segment_1_role": DocumentRole.PRIMARY_GOODS_INVOICE.value,
        "field_segment_1_primary": "true",
    }

    _context, _active_file_id, bundle = _build_verified_documents_context(
        [{"id": 66, "filename": "set6.pdf", "is_primary": True}],
        form,
        corrected_text,
        {66: stale_text},
        {66: triage},
        {66: [stale_text]},
        {
            66: [
                OcrPageResult(
                    page_number=1,
                    source="embedded_text",
                    text=stale_text,
                    source_decision="embedded_text",
                )
            ]
        },
    )

    assert any(candidate.description == "Soap Noodles 80/20" for candidate in bundle.goods_candidates)
    assert all("Unreadable old line" not in candidate.description for candidate in bundle.goods_candidates)


@pytest.mark.asyncio
async def test_service_invoice_cannot_become_primary_for_single_bundled_pdf() -> None:
    """A non-goods invoice in a single file should still block processing."""

    pages = ["SERVICE INVOICE\nCustoms representation service\nTotal 95.00 BGN"]
    triage = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_pages(
        pages,
        filename="service_bundle.pdf",
    )
    assert triage.groups[0].role is DocumentRole.SUPPORTING_VALUATION
    assert triage.groups[0].recommended_extraction_profile is ExtractionProfile.VALUATION
    files = [{"id": 88, "filename": "service_bundle.pdf", "is_primary": True}]
    form = {
        "document_file_id": "88",
        "document_filename": "service_bundle.pdf",
        "field_segment_1_primary": "true",
    }

    _context, _active_file_id, bundle = _build_verified_documents_context(
        files,
        form,
        pages[0],
        {88: pages[0]},
        {88: triage},
        {88: pages},
    )

    assert bundle.primary_goods_document is None
    assert _shipment_has_confirmed_primary_invoice(bundle) is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "expected_type"),
    [
        (
            "NOTICE OF ARRIVAL\nVessel Aurora\nContainer TEST1234567\nETA 20 July 2026",
            DocumentType.NOTICE_OF_ARRIVAL,
        ),
        (
            "DISPATCH INSTRUCTION\nPort of loading Alpha\nContainer TEST1234567",
            DocumentType.DISPATCH_INSTRUCTION,
        ),
    ],
)
async def test_transport_supporting_record_cannot_become_primary_from_file_flag(
    text: str,
    expected_type: DocumentType,
) -> None:
    """A parent-file primary flag cannot promote an arrival/dispatch segment."""

    triage = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_pages(
        [text],
        filename="supporting_bundle.pdf",
    )
    assert triage.groups[0].document_type is expected_type
    assert triage.groups[0].role is DocumentRole.SUPPORTING_TRANSPORT
    files = [{"id": 89, "filename": "supporting_bundle.pdf", "is_primary": True}]
    form = {
        "document_file_id": "89",
        "document_filename": "supporting_bundle.pdf",
        "field_segment_1_primary": "true",
    }

    _context, _active_file_id, bundle = _build_verified_documents_context(
        files,
        form,
        text,
        {89: text},
        {89: triage},
        {89: [text]},
    )

    assert bundle.primary_goods_document is None
    assert _shipment_has_confirmed_primary_invoice(bundle) is False
