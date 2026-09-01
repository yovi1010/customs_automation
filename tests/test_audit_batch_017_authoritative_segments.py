"""Acceptance tests for AUDIT-BATCH-017 authoritative page segments."""

from __future__ import annotations

import pytest

from customs_assistant.batch.document_intelligence import (
    DocumentEvidenceUse,
    DocumentInput,
    DocumentRole,
    DocumentTriageClassifier,
    DocumentTriageGroup,
    DocumentTriageResult,
    DocumentType,
    SegmentEvidenceAuthority,
    summarize_file_role,
)
from customs_assistant.batch.document_intelligence.legal_evidence_policy import (
    legal_evidence_hard_negative_reason,
)
from customs_assistant.batch.document_intelligence.reconciler import DocumentReconciler
from customs_assistant.batch.document_intelligence.segment_authority import (
    segment_evidence_authority,
)
from customs_assistant.batch.document_intelligence.segments import (
    build_document_page_segments,
    document_inputs_from_page_segments,
)
from customs_assistant.batch.ocr_quality import (
    OcrLayoutArtifact,
    OcrLayoutBlock,
    OcrLayoutTable,
    OcrPageLayout,
    OcrTableCell,
)

_INVOICE_PAGE = """COMMERCIAL INVOICE
Invoice No INV-SET6
Seller: Synthetic Exporter
Buyer: Synthetic Importer
Description Quantity Unit Price Line Total
Soap noodles 22000 KG 0.85 USD 18700.00 USD
Goods value 18700.00 USD
Invoice total 18700.00 USD
"""

_LIVE_ATR_WITH_COMPLETION_NOTE = """DOLASIM BELGESI (MOVEMENT CERTIFICATE)
A.TR No G 1443208
Exporter: Synthetic Exporter Ltd.
Consignee: Synthetic Importer Ltd.
Country of exportation: Türkiye
Country of destination: Bulgaria
Rules to be observed when completing this certificate
"""


def _triage_group(
    *,
    document_type: DocumentType,
    role: DocumentRole,
    pages: list[int],
) -> DocumentTriageResult:
    return DocumentTriageResult(
        filename="mixed.pdf",
        groups=[
            DocumentTriageGroup(
                filename="mixed.pdf",
                document_type=document_type,
                role=role,
                confidence=0.95,
                page_range=pages,
                needs_human_review=False,
            )
        ],
    )


def test_set6_invoice_and_cargo_images_become_authoritative_separate_segments() -> None:
    """SET_6-style cargo images must never inherit the invoice-page role."""

    pages = [_INVOICE_PAGE, *[f"[CARGO PHOTOGRAPH {index}]" for index in range(2, 9)]]
    segments = build_document_page_segments(
        file_id=600,
        filename="SET_6 mixed.pdf",
        full_text="\n\n".join(pages),
        page_texts=pages,
        triage_result=_triage_group(
            document_type=DocumentType.COMMERCIAL_INVOICE,
            role=DocumentRole.PRIMARY_GOODS_INVOICE,
            pages=list(range(1, 9)),
        ),
    )
    assert [segment.page_range for segment in segments] == [[1], list(range(2, 9))]
    assert segments[0].document_type == DocumentType.COMMERCIAL_INVOICE
    assert segments[0].evidence_authority == SegmentEvidenceAuthority.DECLARATION_SOURCE
    assert segments[1].role == DocumentRole.IGNORE
    assert segments[1].evidence_authority == SegmentEvidenceAuthority.HARD_NEGATIVE
    assert segments[1].hard_negative_reason == "cargo_image_or_photograph"

    summary = summarize_file_role(segments)
    assert summary.summary_role == DocumentRole.PRIMARY_GOODS_INVOICE
    assert summary.declaration_segment_ids == [segments[0].segment_id]
    assert summary.hard_negative_segment_ids == [segments[1].segment_id]
    assert summary.segment_roles[segments[1].segment_id] == DocumentRole.IGNORE


def test_bill_of_lading_terms_segment_cannot_create_invoice_or_charge_facts() -> None:
    """B/L reverse terms remain visible but cannot emit monetary facts."""

    pages = [
        """OCEAN BILL OF LADING
B/L No BL-100
Shipper Synthetic Exporter
Consignee Synthetic Importer
Vessel Example Star
Port of Loading Mersin
Port of Discharge Varna
Container No TEST1234567
""",
        """TERMS AND CONDITIONS OF CARRIAGE
Carrier liability and standard terms
Reverse page
Freight payable 999.00 EUR
Invoice total 999.00 EUR
""",
    ]
    segments = build_document_page_segments(
        file_id=1700,
        filename="bill-of-lading.pdf",
        full_text="\n\n".join(pages),
        page_texts=pages,
        triage_result=_triage_group(
            document_type=DocumentType.BILL_OF_LADING,
            role=DocumentRole.SUPPORTING_TRANSPORT,
            pages=[1, 2],
        ),
    )
    terms_segment = segments[1]
    assert terms_segment.page_range == [2]
    assert terms_segment.hard_negative_reason == "bill_of_lading_terms_or_reverse_page"

    bundle = DocumentReconciler().reconcile_documents(document_inputs_from_page_segments(segments))
    terms_record = next(record for record in bundle.documents if record.segment_id == terms_segment.segment_id)
    assert terms_record.usable_for == [DocumentEvidenceUse.REVIEW_ONLY]
    assert terms_record.segment_authority == SegmentEvidenceAuthority.HARD_NEGATIVE
    assert all(
        anchor.source_segment_id != terms_segment.segment_id
        for fact in bundle.declaration_facts.all_facts()
        for anchor in fact.anchors
    )
    assert all(
        provenance.source_segment_id != terms_segment.segment_id
        for fact in [
            *bundle.valuation_evidence.freight_amounts,
            *bundle.valuation_evidence.insurance_amounts,
            *bundle.transport_evidence.freight_amounts,
        ]
        for provenance in fact.provenance
    )


def test_live_atr_form_is_not_rejected_for_its_printed_completion_note() -> None:
    """A live A.TR form may contain printed instructions without becoming guidance."""

    assert legal_evidence_hard_negative_reason(_LIVE_ATR_WITH_COMPLETION_NOTE) is None


def test_reviewer_confirmed_atr_type_and_role_survive_reconciliation() -> None:
    """A reviewer-confirmed A.TR cannot be overwritten by stale hard-negative metadata."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="synthetic_atr.pdf",
                text=_LIVE_ATR_WITH_COMPLETION_NOTE,
                segment_id="segment-atr-1",
                confirmed_document_type=DocumentType.ATR_MOVEMENT_CERTIFICATE,
                confirmed_role=DocumentRole.SUPPORTING_TRANSPORT,
                reviewer_confirmed=True,
                segment_authority=SegmentEvidenceAuthority.HARD_NEGATIVE,
                segment_hard_negative_reason="legal_evidence_guidance_or_instructions",
            )
        ]
    )

    record = bundle.documents[0]
    assert record.document_type is DocumentType.ATR_MOVEMENT_CERTIFICATE
    assert record.role is DocumentRole.SUPPORTING_ORIGIN
    assert record.segment_authority is SegmentEvidenceAuthority.SUPPORTING_SOURCE
    assert record.segment_hard_negative_reason == ""


@pytest.mark.asyncio
async def test_msds_cannot_become_air_waybill_without_positive_form_structure() -> None:
    """An incidental AWB reference in an MSDS is not an air waybill."""

    text = """MATERIAL SAFETY DATA SHEET (MSDS)
Product: Synthetic chemical
Section 14 Transport information
Shipment may travel under an air waybill.
UN Number 1234
"""
    decision = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_document(
        text,
        filename="product-msds.pdf",
    )
    authority, reason = segment_evidence_authority(
        text,
        document_type=DocumentType.AIR_WAYBILL,
        role=DocumentRole.SUPPORTING_TRANSPORT,
    )

    assert decision.document_type != DocumentType.AIR_WAYBILL
    assert authority == SegmentEvidenceAuthority.HARD_NEGATIVE
    assert reason == "msds_without_air_waybill_structure"


def test_consumed_segment_facts_retain_segment_page_and_region_provenance() -> None:
    """Every applied invoice fact must remain traceable to a segment region."""

    segments = build_document_page_segments(
        file_id=1701,
        filename="commercial invoice.pdf",
        full_text=_INVOICE_PAGE,
        page_texts=[_INVOICE_PAGE],
        triage_result=_triage_group(
            document_type=DocumentType.COMMERCIAL_INVOICE,
            role=DocumentRole.PRIMARY_GOODS_INVOICE,
            pages=[1],
        ),
        review_fields={"field_segment_1_primary": "on"},
    )
    bundle = DocumentReconciler().reconcile_documents(document_inputs_from_page_segments(segments))
    segment_id = segments[0].segment_id
    facts = bundle.declaration_facts.all_facts()

    assert facts
    assert bundle.goods_candidates
    assert all(fact.anchors for fact in facts)
    assert all(
        anchor.source_segment_id == segment_id
        and anchor.page_number == 1
        and bool(anchor.source_region)
        for fact in facts
        for anchor in fact.anchors
    )
    assert all(candidate.provenance for candidate in bundle.goods_candidates)
    assert all(
        provenance.source_segment_id == segment_id
        and provenance.page_number == 1
        and bool(provenance.source_region)
        for candidate in bundle.goods_candidates
        for provenance in candidate.provenance
    )


def test_unknown_segment_remains_explicit_and_cannot_feed_declaration_domains() -> None:
    """Unknown page text is reviewable without becoming an invoice or charge."""

    text = "Unidentified attachment\nInvoice total 999.00 EUR\nFreight 100.00 EUR"
    segments = build_document_page_segments(
        file_id=1702,
        filename="attachment.pdf",
        full_text=text,
        page_texts=[text],
        triage_result=_triage_group(
            document_type=DocumentType.UNKNOWN,
            role=DocumentRole.UNKNOWN,
            pages=[1],
        ),
    )
    bundle = DocumentReconciler().reconcile_documents(document_inputs_from_page_segments(segments))

    assert segments[0].evidence_authority == SegmentEvidenceAuthority.UNKNOWN
    assert bundle.documents[0].segment_authority == SegmentEvidenceAuthority.UNKNOWN
    assert bundle.documents[0].usable_for == [DocumentEvidenceUse.REVIEW_ONLY]
    assert bundle.declaration_facts.all_facts() == []
    assert bundle.goods_candidates == []
    assert bundle.valuation_evidence.freight_amounts == []
    assert summarize_file_role(segments).unknown_segment_ids == [segments[0].segment_id]


def _layout_page(
    page_number: int,
    *,
    header: str,
    table_id: str,
    row_text: str,
) -> OcrPageLayout:
    return OcrPageLayout(
        page_number=page_number,
        page_id=f"page-{page_number}",
        width=1000,
        height=1400,
        blocks=[OcrLayoutBlock(block_id=f"page-{page_number}-header", kind="header", text=header)],
        tables=[
            OcrLayoutTable(
                table_id=table_id,
                columns=["description"],
                cells=[
                    OcrTableCell(
                        row_index=0,
                        column_index=0,
                        column_name="description",
                        text=row_text,
                        page_number=page_number,
                    )
                ],
            )
        ],
    )


def test_segment_layout_artifacts_keep_only_overlapping_pages() -> None:
    """Invoice and B/L segments must not inherit each other's layout tables."""

    invoice_pages = [_INVOICE_PAGE, _INVOICE_PAGE.replace("INV-SET6", "INV-SET6-P2")]
    bl_page = """OCEAN BILL OF LADING
B/L No BL-AUDIT-017
Shipper Synthetic Exporter
Consignee Synthetic Importer
Vessel Example Star
Port of Loading Mersin
Port of Discharge Varna
"""
    artifact = OcrLayoutArtifact(
        artifact_id="mixed-layout",
        document_id="mixed-pdf",
        normalized_text="\n\n".join([*invoice_pages, bl_page]),
        pages=[
            _layout_page(1, header="COMMERCIAL INVOICE", table_id="invoice-table-1", row_text="Soap noodles"),
            _layout_page(2, header="COMMERCIAL INVOICE continued", table_id="invoice-table-2", row_text="Soap flakes"),
            _layout_page(3, header="OCEAN BILL OF LADING", table_id="bl-table-1", row_text="Container TEST1234567"),
        ],
    )
    segments = build_document_page_segments(
        file_id=1703,
        filename="mixed.pdf",
        full_text="\n\n".join([*invoice_pages, bl_page]),
        page_texts=[*invoice_pages, bl_page],
        triage_result=DocumentTriageResult(
            filename="mixed.pdf",
            groups=[
                DocumentTriageGroup(
                    filename="mixed.pdf",
                    document_type=DocumentType.COMMERCIAL_INVOICE,
                    role=DocumentRole.PRIMARY_GOODS_INVOICE,
                    confidence=0.95,
                    page_range=[1, 2],
                    needs_human_review=False,
                ),
                DocumentTriageGroup(
                    filename="mixed.pdf",
                    document_type=DocumentType.BILL_OF_LADING,
                    role=DocumentRole.SUPPORTING_TRANSPORT,
                    confidence=0.95,
                    page_range=[3],
                    needs_human_review=False,
                ),
            ],
        ),
        layout_artifacts=[artifact],
    )

    assert [segment.page_range for segment in segments] == [[1, 2], [3]]
    invoice_pages_kept = {
        page.page_number for artifact in segments[0].layout_artifacts for page in artifact.pages
    }
    bl_pages_kept = {
        page.page_number for artifact in segments[1].layout_artifacts for page in artifact.pages
    }
    invoice_tables = {
        table.table_id
        for artifact in segments[0].layout_artifacts
        for page in artifact.pages
        for table in page.tables
    }
    bl_tables = {
        table.table_id
        for artifact in segments[1].layout_artifacts
        for page in artifact.pages
        for table in page.tables
    }
    assert invoice_pages_kept == {1, 2}
    assert bl_pages_kept == {3}
    assert invoice_tables == {"invoice-table-1", "invoice-table-2"}
    assert bl_tables == {"bl-table-1"}
    assert "B/L No" not in segments[0].layout_artifacts[0].normalized_text
    assert "COMMERCIAL INVOICE" not in segments[1].layout_artifacts[0].normalized_text
