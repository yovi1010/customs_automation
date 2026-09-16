"""Preserve Scan progress and explicit invoice confirmation through segmentation."""

import pytest
from fasthtml.common import to_xml

from app.i18n import t_strict
from app.pages.batch_flow.scan import ScanView, render_scan_list_panel
from customs_assistant.batch.document_intelligence import (
    DocumentReconciler, DocumentTriageGroup, DocumentTriageResult, DocumentType, DocumentRole,
)


@pytest.mark.parametrize("phase", ["ready_diffs", "ready_draft"])
def test_reextraction_preserves_progress_and_fact_layout(phase):
    page = str(to_xml(render_scan_list_panel(ScanView(
        phase=phase, job_id="synthetic", reextracting=True, finalization_percent=100,
        facts=(("invoice.invoice_number", "Invoice", "SYN-1"),),
    ))))
    assert 'class="flow-wait-grid"' in page
    assert 'flow-extracted-card' in page
    assert 'SYN-1' in page
    assert 'stage-item is-current' in page
    assert t_strict("flow.scan_reextracting") in page


@pytest.mark.parametrize("has_pages", [True, False])
@pytest.mark.parametrize("confirmed", [True, False])
def test_file_confirmation_reaches_unchanged_invoice_input(has_pages, confirmed):
    import app.main as app_main

    text = "COMMERCIAL INVOICE\nInvoice No: SYN-1\nSeller: Example Exporter\nBuyer: Example Importer\nDescription Quantity Unit Price Amount\nResin 10 KG USD2 USD20\nTotal USD20"
    fields = {"field_document_type": "commercial_invoice", "field_document_role": "primary_goods_invoice",
              "field_document_review_confirmed": str(confirmed).lower()}
    triage = DocumentTriageResult(groups=[DocumentTriageGroup(
        group_id="synthetic-group", page_range=[1], document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE, needs_human_review=True,
    )])
    inputs, _ = app_main._segment_inputs_from_verified_context(
        [{"id": 987654, "filename": "synthetic.pdf", "is_primary": True}], None, "",
        {987654: text}, {987654: [text]} if has_pages else {}, {},
        {987654: triage} if has_pages else {}, {987654: fields}, {},
    )
    assert len(inputs) == 1
    assert inputs[0].reviewer_confirmed is confirmed
    if confirmed:
        assert inputs[0].confirmed_document_type == DocumentType.COMMERCIAL_INVOICE
        bundle = DocumentReconciler().reconcile_documents(inputs)
        assert bundle.documents[0].primary_invoice_selection_decision != "rejected_explicit_primary_ineligible"


def test_upload_confirmation_does_not_confirm_unreviewed_sibling_segments():
    from customs_assistant.batch.document_intelligence.segments import build_document_page_segments

    triage = DocumentTriageResult(groups=[
        DocumentTriageGroup(group_id="invoice", page_range=[1], document_type=DocumentType.COMMERCIAL_INVOICE,
                            role=DocumentRole.PRIMARY_GOODS_INVOICE),
        DocumentTriageGroup(group_id="packing", page_range=[2], document_type=DocumentType.PACKING_LIST,
                            role=DocumentRole.SUPPORTING_PACKING),
    ])
    segments = build_document_page_segments(file_id=987654, filename="mixed.pdf",
        full_text="COMMERCIAL INVOICE\nTOTAL USD20\fPACKING LIST\n10 PACKAGES",
        page_texts=["COMMERCIAL INVOICE\nTOTAL USD20", "PACKING LIST\n10 PACKAGES"], triage_result=triage,
        review_fields={"field_document_review_confirmed": "true", "field_document_type": "commercial_invoice",
                       "field_document_role": "primary_goods_invoice"})
    assert len(segments) == 2
    assert not any(segment.reviewer_confirmed for segment in segments)


def test_file_confirmation_covers_one_multi_page_invoice():
    from customs_assistant.batch.document_intelligence.segments import build_document_page_segments

    pages = ["COMMERCIAL INVOICE\nInvoice No: SYN-1\nTOTAL USD20", "Continuation of invoice SYN-1\nShipment details"]
    triage = DocumentTriageResult(groups=[DocumentTriageGroup(
        group_id="invoice", page_range=[1, 2], document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE, needs_human_review=True,
    )])
    fields = {"field_document_review_confirmed": "true", "field_document_type": "commercial_invoice",
              "field_document_role": "primary_goods_invoice"}
    segments = build_document_page_segments(file_id=987654, filename="invoice.pdf",
        full_text="\f".join(pages), page_texts=pages, triage_result=triage, review_fields=fields)
    assert len(segments) == 1
    assert segments[0].reviewer_confirmed
    assert segments[0].page_range == [1, 2]
    assert not any(key.startswith("field_segment_") for key in fields)
