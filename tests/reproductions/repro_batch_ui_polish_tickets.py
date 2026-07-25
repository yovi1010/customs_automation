"""Reproduce the Batch workflow UI polish tickets before fixing them."""

from __future__ import annotations

import re
import sys
from pathlib import Path

from fasthtml.core import to_xml

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

import app.pages.batch.fasthtml_routes as batch_routes
from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import (
    BatchOriginControls,
    DocumentEvidencePanel,
    FileQueueItem,
    ItemDetailPanel,
    OcrVerificationPanel,
    OcrTextPanel,
    ProgressiveReviewTable,
    UploadGuidanceCard,
    WorkflowHeader,
    render_batch_page,
)
from customs_assistant.batch.models import BatchJob, ItemStatus, JobStatus, ProcessedLineItem

CUSTOM_CSS = ROOT_DIR / "app" / "assets" / "custom.css"
MAIN_APP = ROOT_DIR / "app" / "main.py"

OCR_WITH_TEXT_BUT_NO_GOODS = """
COMMERCIAL INVOICE
Seller: Example Foods Ltd.
Invoice total: EUR 1200
Schedule attached separately.
"""

OCR_WITH_ANOMALIES = """
COMMERCIAL INVOICE
Seller</b>: Example Foods Ltd.
| # | Description | HS Code | Qty | Unit | Unit Price | Total |
| 1 | Red wine, Cabernet Sauvignon, bottled 750ml, 13% S.A.B.V., vintage 2023 | 13294ABV, | 2023 | btl | 4.5 | 10800.0 |
"""


def _fake_files() -> list[dict[str, object]]:
    return [
        {"id": idx, "filename": f"invoice_{idx:02d}_long_name.pdf", "is_primary": idx == 1}
        for idx in range(1, 13)
    ]


def _job() -> BatchJob:
    return BatchJob(
        job_id="batch-ui-polish",
        status=JobStatus.COMPLETE,
        total_items=1,
        processed_items=1,
        items=[
            ProcessedLineItem(
                line_number=1,
                description="Red wine, Cabernet Sauvignon, bottled 750ml",
                taric_code="2204217800",
                origin_country="CA",
                invoice_value=10800.0,
                duty_amount=540.0,
                status=ItemStatus.SUCCESS,
                classification_confidence="high",
                valuation_cascade_review={
                    "selected_method_code": "A",
                    "selected_method": "Transaction Value",
                    "methods": [
                        {
                            "method_code": "A",
                            "method_name": "Transaction Value",
                            "article": "UCC Article 70",
                            "status": "selected",
                            "required_data": [
                                {
                                    "key": "invoice_value",
                                    "label": "Commercial invoice value",
                                    "status": "present",
                                    "article": "UCC Article 70",
                                }
                            ],
                        },
                        {
                            "method_code": "D",
                            "method_name": "Deductive Value",
                            "article": "UCC Article 74(2)(c)",
                            "status": "skipped",
                            "required_data": [
                                {
                                    "key": "resale_price",
                                    "label": "Resale price",
                                    "status": "missing",
                                    "article": "UCC Article 74",
                                }
                            ],
                            "fallback_reason": "Not needed when Method A is selected.",
                        },
                    ],
                    "currency_rate": {
                        "key": "rate",
                        "label": "ECB rate",
                        "status": "present",
                    },
                    "manual_inputs": [
                        {
                            "method_code": "D",
                            "label": "Method D - Deductive Value",
                            "provided": False,
                            "required_fields": [
                                {
                                    "key": "resale_price",
                                    "label": "Resale price",
                                    "status": "missing",
                                }
                            ],
                        }
                    ],
                },
            )
        ],
    )


def _batch_upload_and_route_contract() -> None:
    html = to_xml(render_batch_page(session_id="batch-ui-polish"))
    header_html = to_xml(WorkflowHeader("upload"))
    main_source = MAIN_APP.read_text(encoding="utf-8")

    assert "AI draft only" not in html
    assert "responsibility-notice" not in html
    assert "show_demo_banner=False" in main_source.split('@rt("/batch")', 1)[1].split("def _batch_row_value", 1)[0]
    assert "workflow-header" in header_html
    assert "vibe-step-dot-active" in header_html
    assert "vibe-step-text-pending" in header_html


def _batch_upload_stepper_and_spacing_contract() -> None:
    css = CUSTOM_CSS.read_text(encoding="utf-8")

    assert "#workflow-header" in css
    assert "max-width: 720px !important;" in css
    assert "gap: 32px !important;" in css
    assert ".workflow-content" in css
    assert "margin-top: 32px !important;" in css
    assert ".vibe-step-line" in css
    assert "background-color: var(--vibe-slate-200) !important;" in css
    assert ".vibe-step-text-pending" in css
    assert "color: var(--vibe-slate-500) !important;" in css


def _batch_instruction_cards_contract() -> None:
    html = to_xml(UploadGuidanceCard())
    css = CUSTOM_CSS.read_text(encoding="utf-8")

    assert html.count("vibe-upload-guidance-step") == 3
    assert "text-primary" not in html
    assert ".vibe-upload-guidance-step" in css
    assert "border-radius: 6px !important;" in css
    assert "height: 100% !important;" in css
    assert "align-items: stretch !important;" in css
    assert ".vibe-upload-guidance-step i" in css
    assert "color: #2563EB !important;" in css


def _batch_file_list_contract() -> None:
    html = to_xml(
        FileQueueItem(
            {
                "id": 99,
                "filename": "inv_1.pdf",
                "is_primary": False,
                "size_bytes": 0,
                "source_type": "invoice",
            }
        )
    )
    css = CUSTOM_CSS.read_text(encoding="utf-8")

    assert "Technical Details" not in html
    assert "0 B" not in html
    assert "Empty file" in html
    assert "file-size-error" in html
    assert "file-name" in html
    assert "file-size" in html
    assert "file-badge-source" in html
    assert ".file-badge-primary" in css
    assert "background-color: #2563EB !important;" in css
    assert "color: #FFFFFF !important;" in css
    assert ".file-badge-source" in css
    assert "background-color: #F1F5F9 !important;" in css
    assert "color: #334155 !important;" in css
    assert ".file-delete-btn:hover" in css
    assert "background-color: #F1F5F9 !important;" in css
    assert "border-radius: 6px !important;" in css
    assert 'hx-target="#file-item-99"' in html
    assert 'hx-swap="delete"' in html
    assert "file-item-removing" in html


def _batch_context_and_primary_action_contract() -> None:
    html = to_xml(BatchOriginControls(trade_direction="export"))
    css = CUSTOM_CSS.read_text(encoding="utf-8")

    assert 'type="hidden" name="trade_direction" value="export"' in html
    assert "Inherited from session settings." in html
    assert ".vibe-inherited-control" in css
    assert "opacity: 0.5 !important;" in css
    assert "pointer-events: none !important;" in css
    assert "cursor: not-allowed !important;" in css
    assert ".upload-context-textarea" in css
    assert "border: 1px solid #E2E8F0 !important;" in css
    assert "border-radius: 6px !important;" in css
    assert "#batch-origin-mode-box" in css
    assert "padding: 16px !important;" in css
    assert "#batch-origin-auto-copy" in css
    assert "font-size: 12px !important;" in css
    assert ".vibe-btn-primary:hover i.bi-arrow-right" in css
    assert "transform: translateX(2px) !important;" in css


def _ocr_document_selector_contract() -> None:
    original = batch_routes.get_session_batch_files
    batch_routes.get_session_batch_files = lambda _session_id: _fake_files()
    try:
        html = to_xml(
            OcrVerificationPanel(
                active_file_id=1,
                extracted_text=OCR_WITH_ANOMALIES,
                session_id="batch-ui-polish",
            )
        )
    finally:
        batch_routes.get_session_batch_files = original

    assert "vibe-verify-tabs" not in html
    assert 'id="vibe-verify-document-select"' not in html
    assert "vibe-verify-document-select" in html
    assert "vibe-verify-document-menu" in html
    assert 'data-review-status="pending"' in html
    assert "0/12" not in html
    assert "Document 1 of 12" in html
    assert "verification-toolbar" not in html
    assert "verify-context-strip" not in html
    assert "vibe-verify-prev-next" not in html
    assert "Text Only" not in html
    assert "Confirm &amp; Next" in html
    assert all(
        'type="button"' in button
        for button in re.findall(r'<button[^>]*class="seg-btn[^"]*"[^>]*>', html)
    )
    assert "vibe-verify-sticky-header" in html
    assert "vibe-verify-title-group" not in html
    assert "vibe-doc-evidence-origin-settings" not in html
    assert "batch-origin-controls" not in html
    assert "verification-review-panels" in html


def _ocr_fallback_and_warning_contract() -> None:
    html = to_xml(DocumentEvidencePanel(OCR_WITH_TEXT_BUT_NO_GOODS, filename="invoice.pdf"))
    warning_html = to_xml(DocumentEvidencePanel(OCR_WITH_ANOMALIES, filename="invoice.pdf"))

    assert "Data present in raw text but could not be automatically structured." in html
    assert "vibe-doc-evidence-empty-actionable" in html
    assert "vibe-ocr-warning-banner" not in warning_html
    assert 'class="vibe-doc-evidence-card"' in warning_html
    assert "vibe-doc-evidence-card warning" not in warning_html
    assert "vibe-doc-evidence-badge warning" in warning_html
    assert "OCR Warnings" not in warning_html
    assert "View OCR Warnings" not in warning_html
    assert "vibe-ocr-warning-accordion" not in warning_html
    assert "Formatting altered during extraction. Please double-check table values." not in warning_html
    assert "Column alignment may be shifted. Verify that amounts match their descriptions." not in warning_html
    assert "Compare the structured fields" not in warning_html
    assert "vibe-ocr-warning-footnote" not in warning_html
    assert "HTML or markup artifacts" not in warning_html
    assert "Broken closing tags" not in warning_html


def _ocr_goods_candidate_cards_contract() -> None:
    html = to_xml(
        DocumentEvidencePanel(
            "COMMERCIAL INVOICE\n"
            "Item: Ford Fusion 2017 accidented vehicle VIN 1FA6P8TH5H5300001 for export\n"
            "Value: 2600.0 CAD\n",
            filename="inv_1.pdf",
        )
    )
    css = CUSTOM_CSS.read_text(encoding="utf-8")

    assert 'type="radio"' not in html
    assert "vibe-doc-line-grid" in html
    assert "vibe-doc-line-grid-row" in html
    assert "vibe-doc-line-source-detail" in html
    assert 'name="field_goods_candidate_1"' in html
    assert 'name="field_goods_candidate_1_value"' in html
    assert 'name="field_document_type"' in html
    assert 'name="field_document_role"' in html
    assert "field_goods_candidate_1_decision" in html
    assert "field_goods_candidates_removed_all" in html
    assert "field_goods_candidates_reviewed" in html
    assert "data-remove-goods-candidate" in html
    assert "vibe-doc-remove-line-item" in html
    assert 'role="checkbox"' not in html
    assert 'aria-checked="true"' not in html
    assert "+ Add Line Item" in html
    assert ".vibe-doc-line-input" in css
    assert ".vibe-doc-line-grid" in css
    assert "flex-shrink: 0 !important;" in css
    assert "border-left: 3px solid #FACC15" not in css
    assert ".vibe-doc-add-line-item" in css
    assert ".vibe-doc-remove-line-item" in css
    assert "color: #2563EB !important;" in css


def _ocr_verify_css_contract() -> None:
    css = CUSTOM_CSS.read_text(encoding="utf-8")

    assert ".vibe-verify-sticky-header" in css
    assert ".vibe-verify-sticky-header .vibe-btn-action" in css
    assert "width: auto !important;" in css
    assert "position: sticky !important;" in css
    assert "border-bottom: 1px solid #E2E8F0 !important;" in css
    assert ".verification-toolbar" in css
    assert "background: transparent !important;" in css
    assert ".verification-split" in css
    assert "gap: 24px !important;" in css
    assert ".verification-left" in css
    assert "overflow-y: auto !important;" in css
    assert ".vibe-verify-document-option.active" in css
    assert ".vibe-document-status-icon.confirmed::before" in css
    assert "\\2713" in css
    assert ".vibe-doc-evidence-badge.success" in css
    assert ".vibe-doc-evidence-badge.warning" in css
    assert "font-weight: 500 !important;" in css
    assert ".ocr-markdown-preview" in css
    assert "font-size: 12px !important;" in css
    assert ".vibe-ocr-source-drawer" in css
    assert ".vibe-doc-evidence-select:focus" in css


def _ocr_verify_interaction_contract() -> None:
    main_source = MAIN_APP.read_text(encoding="utf-8")
    html = to_xml(
        DocumentEvidencePanel(
            "COMMERCIAL INVOICE\n"
            "Item: Ford Fusion 2017 accidented vehicle VIN 1FA6P8TH5H5300001 for export\n",
            filename="inv_1.pdf",
        )
    )
    panel_html = to_xml(
        OcrTextPanel(
            "COMMERCIAL INVOICE\nItem: Ford Fusion 2017 accidented vehicle",
            filename="inv_1.pdf",
            file_id=1,
        )
    )

    assert "vibe-doc-evidence-origin-settings" not in html
    assert "vibe-doc-evidence-origin-settings" not in panel_html
    assert "verification-review-panels" in panel_html
    assert "vibe-ocr-source-drawer" not in panel_html
    assert "seg-btn" not in panel_html
    assert 'name="ocr_text"' in panel_html
    assert 'name="ocr_text_raw"' not in panel_html
    assert "document.getElementById('vibe-verify-prev-btn')" not in main_source
    assert "prevBtn.setAttribute('data-target-id', prevOption.value)" not in main_source
    assert "nextBtn.setAttribute('data-target-id', nextOption.value)" not in main_source
    assert "window.handleBatchOcrReviewSubmit" in main_source
    assert "window.setBatchOcrConfirmBusy(true)" in main_source
    assert "window.setBatchOcrConfirmBusy(false)" in main_source
    assert "button && button.disabled" in main_source
    assert "target: '#verification-review-panels'" in main_source


def _review_detail_contract() -> None:
    html = to_xml(ProgressiveReviewTable("batch-ui-polish", _job()))
    panel_html = to_xml(ItemDetailPanel("batch-ui-polish", 0, _job().items[0]))
    css = CUSTOM_CSS.read_text(encoding="utf-8")
    grid_source = html + (ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py").read_text(
        encoding="utf-8"
    )

    assert "batch-review-queue-filters" not in html
    assert "batch-review-secondary-actions" in html
    assert "vibe-batch-detail-action-footer" in panel_html
    assert "vibe-batch-action-outline" in panel_html
    assert "vibe-batch-action-approve" in panel_html
    assert 'aria-label="Close item details"' in panel_html
    assert "Method D - Deductive Value" in panel_html
    assert "UCC Article 74(2)(c)" in panel_html
    skipped_section = panel_html.split("Method D - Deductive Value", 1)[1].split(
        "Currency rate", 1
    )[0]
    assert "Resale price" not in skipped_section
    assert "Missing" not in skipped_section
    assert "headerClass: 'batch-review-header-left'" in grid_source
    assert "headerClass: 'batch-review-header-right'" in grid_source
    assert "headerName: i18n.status" in grid_source
    assert "batch-review-status-cell" in grid_source
    assert "batch-review-status-stack" not in grid_source
    assert "batch-review-status-reason" not in grid_source
    assert "batch-review-confidence" in grid_source
    assert "cellClass: 'cell-monospace'" in grid_source
    assert "cell-numeric" in grid_source
    assert "suppressRowClickSelection: true" in grid_source
    assert "batch-review-active-row" in grid_source
    assert "window.refreshBatchReviewActiveRow" in grid_source
    selection_section = grid_source.split("onSelectionChanged: function(event)", 1)[1].split(
        "onGridReady", 1
    )[0]
    assert "lastSelectedRowIdx = null" not in selection_section
    assert "backgroundColor: '#FEF9C3'" not in grid_source
    assert ".ag-row.ag-row-selected::before" not in css
    assert ".ag-row.batch-review-active-row::before" in css
    assert "background-color: #EFF6FF !important;" in css
    assert "box-shadow: 0 -1px 2px 0 rgba(0, 0, 0, 0.05) !important;" in css
    assert ".vibe-detail-summary-label" in css and "font-size: 12px !important;" in css
    assert ".vibe-detail-summary-value" in css and "font-size: 14px !important;" in css
    assert ".vibe-batch-detail-title" in css and "font-size: 16px !important;" in css
    assert ".vibe-detail-taric-code" in css and "font-size: 18px !important;" in css


def _css_design_contract() -> None:
    css = CUSTOM_CSS.read_text(encoding="utf-8")

    assert ".vibe-upload-guidance-card" in css
    assert "border-radius: 8px !important;" in css
    assert ".batch-review-secondary-menu-btn" in css
    assert "border-radius: 6px !important;" in css
    assert ".batch-review-secondary-menu-btn:focus-visible" in css
    assert "box-shadow: 0 0 0 2px rgba(37, 99, 235, 0.25) !important;" in css
    assert ".batch-review-status-reason" not in css
    assert "font-size: 12px !important;" in css
    assert ".batch-review-confidence-dot" in css
    assert ".vibe-batch-action-btn" in css
    assert "border-radius: 6px !important;" in css
    assert ".vibe-batch-reviewed-badge" in css
    assert "background: #DCFCE7 !important;" in css
    assert "color: #166534 !important;" in css
    assert ".vibe-ocr-warning-accordion" not in css
    assert ".vibe-batch-detail-panel .vibe-accordion-item" in css
    assert ".ag-grid-container .ag-theme-alpine .ag-header-cell-text" in css


def main() -> int:
    set_lang("en")
    checks = [
        ("Batch upload and route banner removal", _batch_upload_and_route_contract),
        ("Batch upload stepper and spacing", _batch_upload_stepper_and_spacing_contract),
        ("Batch instruction cards", _batch_instruction_cards_contract),
        ("Batch file list", _batch_file_list_contract),
        ("Batch context and primary action", _batch_context_and_primary_action_contract),
        ("OCR scalable document selector", _ocr_document_selector_contract),
        ("OCR fallback and warning copy", _ocr_fallback_and_warning_contract),
        ("OCR goods candidate cards", _ocr_goods_candidate_cards_contract),
        ("OCR verify CSS contract", _ocr_verify_css_contract),
        ("OCR verify interaction contract", _ocr_verify_interaction_contract),
        ("Review status and sticky detail actions", _review_detail_contract),
        ("CSS design-system contract", _css_design_contract),
    ]

    failures = 0
    for label, check in checks:
        try:
            check()
        except AssertionError as exc:
            failures += 1
            print(f"FAIL: {label}: {exc}")
        else:
            print(f"PASS: {label}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
