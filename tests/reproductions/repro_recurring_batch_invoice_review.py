"""Reproduce recurring batch invoice extraction and review-state failures."""

from __future__ import annotations

import json

import pytest
from fasthtml.core import to_xml

from app.main import _build_verified_documents_context, _ReviewRoleStateConflict
from app.pages.batch.fasthtml_routes import NoExtractedGoodsState, OcrTextPanel
from customs_assistant.batch.document_intelligence import (
    DocumentReconciler,
    DocumentRole,
    DocumentTriageGroup,
    DocumentTriageResult,
    DocumentType,
)

COMMERCIAL_INVOICE_TEXT_WITHOUT_STRUCTURED_ROWS = """
COMMERCIAL INVOICE
Invoice No: INV-SYNTH-064
Invoice Date: 2024-02-09
Seller: Synthetic Exporter
Buyer: Synthetic Importer
Currency: EUR
Invoice total EUR 20,700.00
"""


def _commercial_invoice_triage(filename: str) -> DocumentTriageResult:
    """Return deterministic one-page commercial-invoice triage."""

    return DocumentTriageResult(
        filename=filename,
        groups=[
            DocumentTriageGroup(
                filename=filename,
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                confidence=0.92,
                page_range=[1],
                needs_human_review=True,
            )
        ],
    )


def test_full_invoice_html_table_finds_late_goods_header() -> None:
    """A provider table containing the whole form must find its row-8 goods header."""

    metadata_rows = "".join(
        f"<tr><td colspan='5'>Synthetic invoice metadata {index}</td></tr>" for index in range(1, 7)
    )
    ocr_text = f"""
    <table>
      <tr><td colspan="5">COMMERCIAL INVOICE</td></tr>
      {metadata_rows}
      <tr>
        <th>QUANTITY (MT)</th><th>DESCRIPTION</th><th></th>
        <th>UNIT PRICE EUR/MT</th><th>TOTAL PRICE EUR</th>
      </tr>
      <tr><td>22,50</td><td>PVC TEST GRADE 267RD</td><td></td><td>EUR 920,00</td><td>EUR 20.700,00</td></tr>
      <tr><td>TOTAL FCA</td><td></td><td></td><td></td><td>EUR 20.700,00</td></tr>
    </table>
    """

    bundle = DocumentReconciler().reconcile_text(
        ocr_text,
        filename="synthetic_commercial_invoice.pdf",
        source_type="synthetic_mistral_ocr",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert len(bundle.goods_candidates) == 1
    candidate = bundle.goods_candidates[0]
    assert candidate.description == "PVC TEST GRADE 267RD"
    assert candidate.quantity == pytest.approx(22.5)
    assert (candidate.unit or "").upper() == "MT"
    assert candidate.value == pytest.approx(20700.0)
    assert candidate.currency == "EUR"


def test_reviewer_added_goods_line_reaches_bundle_before_validation() -> None:
    """A document-scoped manual line must become authoritative bundle evidence."""

    filename = "synthetic_commercial_invoice.pdf"
    review_fields = {
        "field_document_review_confirmed": "true",
        "field_segment_1_segment_id": "segment-main",
        "field_segment_1_document_type": "commercial_invoice",
        "field_segment_1_role": "primary_goods_invoice",
        "field_segment_1_primary": "true",
        "field_segment_1_page_range": "1",
        "field_goods_candidates_reviewed": "true",
        "field_goods_candidate_1": "PVC TEST GRADE 267RD",
        "field_goods_candidate_1_quantity": "22.50",
        "field_goods_candidate_1_unit": "MT",
        "field_goods_candidate_1_value": "20700.00 EUR",
        "field_goods_candidate_1_decision": "use",
        "field_currency": "EUR",
    }
    form = {
        "document_file_id": "1",
        "document_filename": filename,
        "field_review_state_json": json.dumps({"1": review_fields}),
        **review_fields,
    }
    files = [{"id": 1, "filename": filename, "is_primary": True}]

    _context, _active_file_id, bundle = _build_verified_documents_context(
        files,
        form,
        COMMERCIAL_INVOICE_TEXT_WITHOUT_STRUCTURED_ROWS,
        {1: COMMERCIAL_INVOICE_TEXT_WITHOUT_STRUCTURED_ROWS},
        {1: _commercial_invoice_triage(filename)},
        {1: [COMMERCIAL_INVOICE_TEXT_WITHOUT_STRUCTURED_ROWS]},
        {},
    )

    primary_candidates = bundle.primary_extraction_candidates()
    assert len(primary_candidates) == 1
    candidate = primary_candidates[0]
    assert candidate.description == "PVC TEST GRADE 267RD"
    assert candidate.quantity == pytest.approx(22.5)
    assert candidate.unit == "MT"
    assert candidate.value == pytest.approx(20700.0)


def test_contradictory_role_payload_stops_before_bundle_construction() -> None:
    """Finalization must reject stale document and segment role decisions."""

    filename = "synthetic_commercial_invoice.pdf"
    review_fields = {
        "field_segment_1_segment_id": "segment-main",
        "field_segment_1_document_type": "commercial_invoice",
        "field_segment_1_role": "primary_goods_invoice",
        "field_segment_1_primary": "true",
        "field_document_type": "commercial_invoice",
        "field_document_role": "supporting_goods_detail",
    }
    form = {
        "document_file_id": "1",
        "document_filename": filename,
        "field_review_state_json": json.dumps({"1": review_fields}),
        **review_fields,
    }

    with pytest.raises(_ReviewRoleStateConflict):
        _build_verified_documents_context(
            [{"id": 1, "filename": filename, "is_primary": True}],
            form,
            COMMERCIAL_INVOICE_TEXT_WITHOUT_STRUCTURED_ROWS,
            {1: COMMERCIAL_INVOICE_TEXT_WITHOUT_STRUCTURED_ROWS},
            {1: _commercial_invoice_triage(filename)},
            {1: [COMMERCIAL_INVOICE_TEXT_WITHOUT_STRUCTURED_ROWS]},
            {},
        )


def test_non_selected_invoice_primary_suggestion_is_demoted_in_browser_state() -> None:
    """An e-invoice must not become a second explicit primary during panel setup."""

    filename = "synthetic_e_faktura.pdf"
    html = to_xml(
        OcrTextPanel(
            "e-FATURA\nFatura No: SYNTH-408\n20.700,00 EUR",
            filename=filename,
            file_id=2,
            triage_result=_commercial_invoice_triage(filename),
            file_is_primary=False,
            primary_file_selected_elsewhere=True,
        )
    )

    assert 'data-auto-primary-candidate="true"' in html
    assert "demoteConflictingAutoPrimary" in html


def test_empty_goods_actions_have_equal_dimensions() -> None:
    """Both recovery actions should use one explicit width and height contract."""

    html = to_xml(NoExtractedGoodsState("synthetic-job"))

    assert html.count("min-width: 192px") == 2
    assert html.count("min-height: 40px") == 2
