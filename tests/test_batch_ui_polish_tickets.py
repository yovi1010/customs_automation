"""Regression coverage for Batch workflow UI polish tickets."""

from __future__ import annotations

import re
from pathlib import Path

from fasthtml.core import to_xml

import app.pages.batch.fasthtml_routes as batch_routes
from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import (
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
from customs_assistant.batch.document_intelligence import (
    DocumentReconciler,
    DocumentRole,
    DocumentType,
    GoodsLineCandidate,
)
from customs_assistant.batch.models import BatchJob, ItemStatus, JobStatus, ProcessedLineItem

ROOT_DIR = Path(__file__).resolve().parents[1]


def _css_rule(css: str, selector: str) -> str:
    """Return a single CSS rule body for focused contract assertions."""

    start = css.index(selector)
    end = css.index("}", start)
    return css[start:end]


def _job() -> BatchJob:
    """Return a representative completed batch job for UI rendering tests."""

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


def test_batch_workflow_hides_global_draft_notice() -> None:
    """Upload, OCR, and review surfaces should not spend space on the draft banner."""

    set_lang("en")
    upload_html = to_xml(render_batch_page(session_id="batch-ui-polish"))
    main_source = (ROOT_DIR / "app" / "main.py").read_text(encoding="utf-8")

    assert "AI draft only" not in upload_html
    assert "responsibility-notice" not in upload_html
    assert "show_demo_banner=False" in main_source.split('@rt("/batch")', 1)[1]


def test_batch_upload_stepper_uses_shared_content_rhythm() -> None:
    """The upload wizard header should align to the same pillar as upload content."""

    set_lang("en")
    header_html = to_xml(WorkflowHeader("upload"))
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert "workflow-header" in header_html
    assert "vibe-step-dot-active" in header_html
    assert "vibe-step-text-pending" in header_html
    assert "#workflow-header" in css and "max-width: 720px !important;" in css
    assert "gap: 32px !important;" in css
    assert ".workflow-content" in css and "margin-top: 32px !important;" in css
    assert ".vibe-step-line" in css
    assert "background-color: var(--vibe-slate-200) !important;" in css
    assert ".vibe-step-text-pending" in css
    assert "color: var(--vibe-slate-500) !important;" in css


def test_upload_guidance_cards_are_consistent() -> None:
    """Instruction cards should use one icon color, equal heights, and 6px radius."""

    set_lang("en")
    html = to_xml(UploadGuidanceCard())
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert html.count("vibe-upload-guidance-step") == 3
    assert "text-primary" not in html
    assert ".vibe-upload-guidance-step" in css
    assert "border-radius: 6px !important;" in css
    assert "height: 100% !important;" in css
    assert "align-items: stretch !important;" in css
    assert ".vibe-upload-guidance-step i" in css
    assert "color: #2563EB !important;" in css


def test_uploaded_file_rows_use_minimal_badges_and_typography() -> None:
    """Uploaded file rows should avoid technical clutter and colorful secondary badges."""

    set_lang("en")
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
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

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
    assert "border-radius: 999px !important;" in css


def test_upload_context_and_primary_action_polish() -> None:
    """Bottom context controls should use design tokens and a directional CTA hover."""

    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert ".upload-context-textarea" in css
    assert "border: 1px solid #E2E8F0 !important;" in css
    assert "border-radius: 6px !important;" in css
    assert "#batch-origin-mode-box" in css
    assert "padding: 16px !important;" in css
    assert "#batch-origin-auto-copy" in css
    assert "font-size: 12px !important;" in css
    assert ".vibe-btn-primary:hover i.bi-arrow-right" in css
    assert "transform: translateX(2px) !important;" in css


def test_ocr_verification_uses_scalable_document_select(monkeypatch) -> None:
    """OCR verification should compress document controls into one sticky row."""

    set_lang("en")
    files = [
        {"id": idx, "filename": f"invoice_{idx:02d}_long_name.pdf", "is_primary": idx == 1}
        for idx in range(1, 13)
    ]
    monkeypatch.setattr(batch_routes, "get_session_batch_files", lambda _session_id: files)

    html = to_xml(
        OcrVerificationPanel(
            active_file_id=1,
            extracted_text="COMMERCIAL INVOICE\nSeller</b>: Example",
            session_id="batch-ui-polish",
        )
    )

    assert "vibe-verify-tabs" not in html
    assert "vibe-verify-document-select" in html
    assert "Document 1 of 12" in html
    assert "verification-toolbar" not in html
    assert "verify-context-strip" not in html
    assert "vibe-verify-prev-next" not in html
    assert "Text Only" not in html
    assert "Confirm Document 1" in html
    assert all(
        'type="button"' in button
        for button in re.findall(r'<button[^>]*class="seg-btn[^"]*"[^>]*>', html)
    )
    assert "vibe-verify-sticky-header" in html
    assert "vibe-doc-evidence-origin-settings" not in html
    assert "batch-origin-controls" not in html
    assert "verification-review-panels" in html


def test_ocr_empty_goods_state_explains_unstructured_raw_text() -> None:
    """Evidence review should minimize warning clutter and acknowledge raw text."""

    set_lang("en")
    html = to_xml(
        DocumentEvidencePanel(
            "COMMERCIAL INVOICE\nSeller: Example Foods Ltd.\nInvoice total: EUR 1200\n",
            filename="invoice.pdf",
        )
    )

    assert "Data present in raw text but could not be automatically structured." in html
    assert "vibe-doc-evidence-empty-actionable" in html
    warning_html = to_xml(
        DocumentEvidencePanel(
            "COMMERCIAL INVOICE\nSeller</b>: Example Foods Ltd.\n| # | Description | HS Code | Qty | Unit | Unit Price | Total |\n| 1 | Wine | 13294ABV, | 2023 | btl | 4.5 | 10800.0 |",
            filename="invoice.pdf",
        )
    )
    assert "vibe-ocr-warning-banner" not in warning_html
    assert "vibe-doc-evidence-card warning" in warning_html
    assert "OCR Warnings" in warning_html
    assert "View OCR Warnings" not in warning_html
    assert "vibe-ocr-warning-accordion" in warning_html
    assert "Formatting altered during extraction. Please double-check table values." in warning_html
    assert "Column alignment may be shifted. Verify that amounts match their descriptions." in warning_html
    assert "Compare the structured fields" not in warning_html
    assert re.search(r'class="vibe-doc-evidence-title">Verify Data</div>', warning_html)
    assert "vibe-ocr-warning-footnote" not in warning_html
    assert "HTML or markup artifacts" not in warning_html
    assert "Broken closing tags" not in warning_html

    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")
    warning_rule = _css_rule(css, ".vibe-ocr-warning-accordion {")
    warning_descendant_rule = _css_rule(css, ".vibe-ocr-warning-accordion * {")
    warning_list_rule = _css_rule(css, ".vibe-ocr-warning-list {")
    assert "color: #854D0E" in warning_rule
    assert "color: #854D0E" in warning_descendant_rule
    assert "color: #854D0E" in warning_list_rule


def test_ocr_goods_candidates_use_editable_fields(monkeypatch) -> None:
    """Goods candidates should use editable fields, not read-only selectable cards."""

    set_lang("en")
    monkeypatch.setattr(
        batch_routes,
        "get_session_batch_files",
        lambda _session_id: [{"id": 1, "filename": "inv_1.pdf", "is_primary": True}],
    )
    html = to_xml(
        DocumentEvidencePanel(
            "COMMERCIAL INVOICE\n"
            "Item: Ford Fusion 2017 accidented vehicle VIN 1FA6P8TH5H5300001 for export\n"
            "Value: 2600.0 CAD\n",
            filename="inv_1.pdf",
        )
    )
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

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
    assert "removeBatchOcrGoodsCandidate" in to_xml(
        OcrVerificationPanel(
            active_file_id=1,
            extracted_text="COMMERCIAL INVOICE\nItem: widgets\nValue: 100.00 EUR",
            session_id="remove-line-item-test",
        )
    )
    assert "reviewedCandidates" in to_xml(
        OcrVerificationPanel(
            active_file_id=1,
            extracted_text="COMMERCIAL INVOICE\nItem: widgets\nValue: 100.00 EUR",
            session_id="remove-line-item-test",
        )
    )
    assert ".vibe-doc-line-input" in css
    assert ".vibe-doc-line-grid" in css
    assert "flex-shrink: 0 !important;" in css
    assert "border-left: 3px solid #FACC15" not in css
    assert ".vibe-doc-add-line-item" in css
    assert ".vibe-doc-remove-line-item" in css
    assert "color: #2563EB !important;" in css


def test_ocr_line_items_use_dense_three_column_layout() -> None:
    """Line items should fit the fixed review panel without horizontal scrolling."""

    set_lang("en")
    candidate = GoodsLineCandidate(
        description=(
            "Industrial timing controller with extra long commercial "
            "description for clipping"
        ),
        quantity=None,
        unit="Not detected",
        origin_country="Not detected",
        value=1288.4,
        currency="CAD",
    )
    html = to_xml(
        batch_routes._line_items_grid(
            [batch_routes._line_item_grid_item(1, candidate)],
            raw_text_has_content=True,
        )
    )
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")
    line_grid_rule = _css_rule(css, ".vibe-doc-line-grid {")
    line_row_rule = _css_rule(css, ".vibe-doc-line-grid-header,\n.vibe-doc-line-grid-row")
    line_item_rule = _css_rule(css, ".vibe-doc-line-grid-item {")
    amount_header_rule = _css_rule(
        css, ".vibe-doc-line-header-cell.amount,\n.vibe-doc-line-cell.amount {"
    )
    primary_rule = _css_rule(css, ".vibe-doc-line-primary {")
    amount_input_rule = _css_rule(css, ".vibe-doc-line-input.amount {")

    assert html.count("vibe-doc-line-header-cell") == 3
    assert "ITEM" in html
    assert "QTY / UNIT" in html
    assert "TOTAL" in html
    assert 'value="1,288.40 CAD"' in html
    assert "Not detected" not in html
    assert "—" in html
    assert "data-toggle-goods-source" in html
    assert "vibe-doc-source-toggle" in html
    assert 'style="display:none;height:0;overflow:hidden;"' in html
    assert "vibe-doc-line-subinput" in html
    assert 'name="field_goods_candidate_1_origin_country"' in html
    assert 'name="field_goods_candidate_1_quantity"' in html
    assert "overflow-x: auto" not in line_grid_rule
    assert "min-width: 736px" not in line_row_rule
    assert "min-width: 736px" not in line_item_rule
    assert "grid-template-columns: minmax(0, 1fr) 72px 136px" in line_row_rule
    assert "min-width: 136px" in amount_header_rule
    assert "grid-template-columns: 20px minmax(0, 1fr) 20px 20px 20px" in primary_rule
    assert "white-space: nowrap" in amount_input_rule
    assert "text-overflow: clip" in amount_input_rule
    assert ".vibe-doc-line-grid-item > .vibe-doc-line-source-detail:not([open])" in css
    assert ".vibe-doc-source-toggle" in css
    assert ".vibe-doc-line-grid-item:hover .vibe-doc-source-toggle" in css

    routes_source = (ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py").read_text(
        encoding="utf-8"
    )
    assert "sanitizeDenseLineValue" in routes_source
    assert "syncDenseSourceToggle" in routes_source
    assert "detail.style.display = isOpen ? '' : 'none'" in routes_source
    assert "document.addEventListener('toggle'" in routes_source
    assert "input.hasAttribute('data-goods-candidate-input')" in routes_source


def test_ocr_line_item_warnings_render_as_single_tooltip_icon() -> None:
    """Dense rows should not expand with paragraph-length warning text."""

    set_lang("en")
    candidate = GoodsLineCandidate(
        description="Zitrusfrüchte",
        value=None,
        currency="EUR",
        missing_information=["commercial_invoice_value", "origin_country"],
        requires_confirmation=True,
    )
    html = to_xml(batch_routes._line_item_grid_item(1, candidate))
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")
    tooltip_rule = _css_rule(css, ".vibe-doc-line-warning-icon::after {")

    assert html.count("vibe-doc-line-warning-icon") == 1
    assert "Commercial invoice value" in html
    assert "Origin country" in html
    assert "Review required" in html
    assert ">commercial invoice value<" not in html
    assert "data-tooltip" in html
    assert "color: #854D0E" in css
    assert "content: attr(data-tooltip)" in tooltip_rule


def test_ocr_invoice_workspace_uses_summary_grid_and_totals() -> None:
    """Commercial invoice verification should be structured around business fields."""

    set_lang("en")
    html = to_xml(
        DocumentEvidencePanel(
            "COMMERCIAL INVOICE\n"
            "Seller: 9378-6135 QUEBEC INC\n"
            "Bill to Party: REBEL IMPEX\n"
            "Invoice Number: RA-E19061103\n"
            "Invoice Date: 11.06.2019\n"
            "Terms of Delivery: CIF Burgas\n\n"
            "| N | Make | Model | Year | VIN | Details | Amount, CAD |\n"
            "| 1 | Ford | Fusion | 2017 | 3FA6P0LU4HR371331 | Accidented Vehicle for Export | 2,100.00 |\n"
            "| 2 | Chevrolet | Volt | 2016 | 1G1RA6S53GU124758 | Accidented Vehicle for Export | 2,600.00 |\n\n"
            "Subtotal 4,700.00\n"
            "Invoice Total, CAD 4,700.00\n",
            filename="inv_1.pdf",
        )
    )
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert "vibe-doc-summary-grid" in html
    assert "Invoice number" in html
    assert "RA-E19061103" in html
    assert "vibe-doc-line-grid" in html
    assert "vibe-doc-line-source-detail" in html
    assert 'name="field_goods_candidate_1_quantity"' in html
    assert 'name="field_goods_candidate_1_origin_country"' in html
    assert "vibe-doc-totals-reconciliation success" in html
    assert "Math matches" in html
    assert ".vibe-doc-summary-grid" in css
    assert ".vibe-doc-totals-reconciliation" in css


def test_ocr_totals_reconciliation_uses_design_system_typography() -> None:
    """Totals reconciliation should distinguish labels, values, and missing states."""

    set_lang("en")
    html = to_xml(
        DocumentEvidencePanel(
            "COMMERCIAL INVOICE\n"
            "Invoice Number: RA-E19061103\n"
            "Currency CAD\n"
            "Item: Ford Fusion 2017 accidented vehicle\n"
            "Value: 2100.00 CAD\n"
            "Invoice Total, CAD 2100.00\n",
            filename="inv_1.pdf",
        )
    )
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")
    totals_card_rule = _css_rule(css, ".vibe-doc-totals-reconciliation {")
    label_rule = _css_rule(css, ".vibe-doc-totals-label {")
    value_rule = _css_rule(css, ".vibe-doc-totals-value {")
    missing_rule = _css_rule(css, ".vibe-doc-totals-value.missing {")
    mono_group = _css_rule(css, ".vibe-doc-summary-input.mono,")

    assert "vibe-doc-totals-reconciliation" in html
    assert 'class="vibe-doc-totals-value missing">Not detected' in html
    assert "width: 100%" in totals_card_rule
    assert "max-width: 100%" in totals_card_rule
    assert "max-width: 360px" not in totals_card_rule
    assert "font-size: 12px" in label_rule
    assert "font-weight: 500" in label_rule
    assert "color: #64748B" in label_rule
    assert "text-transform: uppercase" in label_rule
    assert "JetBrains Mono" not in label_rule
    assert "font-size: 14px" in value_rule
    assert "font-weight: 600" in value_rule
    assert "color: #0F172A" in value_rule
    assert "JetBrains Mono" in value_rule
    assert "font-size: 13px" in missing_rule
    assert "font-weight: 400" in missing_rule
    assert "color: #94A3B8" in missing_rule
    assert "text-transform: none" in missing_rule
    assert "JetBrains Mono" not in missing_rule
    assert "vibe-doc-totals-value" not in mono_group


def test_ocr_summary_seller_buyer_use_textareas() -> None:
    """Seller and buyer summary fields should preserve address visibility."""

    set_lang("en")
    html = to_xml(
        DocumentEvidencePanel(
            "COMMERCIAL INVOICE\n"
            "Seller: 9378-6135 QUEBEC INC 4880 rue Bennett, Montreal, QC H1V 3N7, Canada\n"
            "Buyer: REBEL IMPEX 1 Belmeken Str, apt. 15, Burgas 8000, Bulgaria\n"
            "Invoice Number: RA-E19061103\n"
            "Invoice Date: 2019-06-11\n"
            "Currency CAD\n"
            "Item: Ford Fusion 2017 accidented vehicle\n"
            "Value: 2100.00 CAD\n"
            "Invoice Total, CAD 2100.00\n",
            filename="inv_1.pdf",
        )
    )
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")
    base_rule = _css_rule(css, ".vibe-doc-summary-input,\n.vibe-doc-summary-textarea,")
    textarea_rule = _css_rule(css, ".vibe-doc-summary-textarea {")

    assert re.search(r"<textarea[^>]*name=\"field_seller\"", html)
    assert re.search(r"<textarea[^>]*name=\"field_buyer\"", html)
    assert re.search(r"<textarea[^>]*name=\"field_seller\"[^>]*rows=\"4\"", html)
    assert re.search(r"<textarea[^>]*name=\"field_buyer\"[^>]*rows=\"4\"", html)
    assert not re.search(r"<input[^>]*name=\"field_seller\"", html)
    assert not re.search(r"<input[^>]*name=\"field_buyer\"", html)
    assert re.search(r"<input[^>]*name=\"field_invoice_number\"", html)
    assert "border: 1px solid #E2E8F0" in base_rule
    assert "border-radius: 6px" in base_rule
    assert "padding: 8px" in base_rule
    assert "resize: none" in textarea_rule
    assert "min-height: 96px" in textarea_rule
    assert "scrollbar-width: thin" in textarea_rule


def test_ocr_raw_source_textarea_uses_code_editor_treatment() -> None:
    """Raw OCR source should avoid spellcheck and read like a compact code editor."""

    set_lang("en")
    html = to_xml(
        OcrTextPanel(
            "COMMERCIAL INVOICE\nSeller: Example Ltd.\nInvoice Total: 9,100.00 CAD",
            filename="inv_1.pdf",
            file_id=1,
        )
    )
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")
    raw_textarea_rule = _css_rule(css, "#raw-view .extracted-text-area {")

    raw_textarea = re.search(r"<textarea[^>]*id=\"ocr-text-raw\"[^>]*>", html)
    assert raw_textarea is not None
    assert 'spellcheck="false"' in raw_textarea.group(0)
    assert "padding: 16px" in raw_textarea_rule
    assert "JetBrains Mono" in raw_textarea_rule
    assert "font-size: 12px" in raw_textarea_rule
    assert "line-height: 1.5" in raw_textarea_rule
    assert "resize: none" in raw_textarea_rule


def test_ocr_verify_css_enforces_workspace_compression() -> None:
    """Verify screen CSS should favor a compressed, independently scrolling workspace."""

    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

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
    selected_option_rule = _css_rule(css, ".vibe-verify-document-select option:checked {")
    hover_option_rule = _css_rule(
        css,
        ".vibe-verify-document-select option:hover,\n.vibe-verify-document-select option:focus",
    )
    assert "#FFFFFF" in selected_option_rule
    assert "#EFF6FF" not in selected_option_rule
    assert "background-color: #EFF6FF !important;" in hover_option_rule
    assert "color: #0F172A !important;" in hover_option_rule
    assert "#2563EB" not in selected_option_rule
    assert "#2563EB" not in hover_option_rule
    assert ".vibe-doc-evidence-badge.success" in css
    assert ".vibe-doc-evidence-badge.warning" in css
    assert "font-weight: 500 !important;" in css
    assert ".ocr-markdown-preview" in css
    assert "font-size: 12px !important;" in css
    assert ".vibe-ocr-source-drawer" in css
    assert ".vibe-doc-evidence-select:focus" in css


def test_ocr_verify_interactions_preserve_state() -> None:
    """Verify interactions should submit card state and not reset origin controls."""

    set_lang("en")
    evidence_html = to_xml(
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
    main_source = (ROOT_DIR / "app" / "main.py").read_text(encoding="utf-8")

    assert "vibe-doc-evidence-origin-settings" not in evidence_html
    assert "vibe-doc-evidence-origin-settings" not in panel_html
    assert "verification-review-panels" in panel_html
    assert "vibe-ocr-source-drawer" in panel_html
    assert all(
        'type="button"' in button
        for button in re.findall(r'<button[^>]*class="seg-btn[^"]*"[^>]*>', panel_html)
    )
    assert "document.getElementById('vibe-verify-prev-btn')" not in main_source
    assert "prevBtn.setAttribute('data-target-id', prevOption.value)" not in main_source
    assert "nextBtn.setAttribute('data-target-id', nextOption.value)" not in main_source
    assert "window.handleBatchOcrReviewSubmit" in main_source
    assert "window.setBatchOcrConfirmBusy(true)" in main_source
    assert "window.setBatchOcrConfirmBusy(false)" in main_source
    assert "button && button.disabled" in main_source
    assert "target: '#verification-review-panels'" in main_source


def test_review_status_and_detail_actions_have_visible_states() -> None:
    """Review status cells and detail actions should stay compact and visible."""

    set_lang("en")
    html = to_xml(ProgressiveReviewTable("batch-ui-polish", _job()))
    panel_html = to_xml(ItemDetailPanel("batch-ui-polish", 0, _job().items[0]))
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")
    grid_source = (ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py").read_text(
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
    assert "batch-review-confidence" in grid_source
    assert "cellClass: 'cell-monospace'" in grid_source
    assert "cellClass: 'cell-numeric'" in grid_source
    assert "suppressRowClickSelection: true" in grid_source
    assert "batch-review-active-row" in grid_source
    assert "window.refreshBatchReviewActiveRow" in grid_source
    selection_section = grid_source.split("onSelectionChanged", 1)[1].split(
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


def test_batch_css_enforces_design_system_tokens() -> None:
    """Batch CSS should enforce requested radii, semantic colors, and AG Grid headers."""

    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert ".vibe-upload-guidance-card" in css
    assert ".batch-review-secondary-menu-btn" in css and "border-radius: 6px !important;" in css
    assert ".batch-review-secondary-menu-btn:focus-visible" in css
    assert "box-shadow: 0 0 0 2px rgba(37, 99, 235, 0.25) !important;" in css
    assert ".batch-review-status-reason" in css and "font-size: 12px !important;" in css
    assert ".batch-review-confidence-dot" in css
    assert ".vibe-batch-action-btn" in css and "border-radius: 6px !important;" in css
    assert ".vibe-batch-reviewed-badge" in css and "background: #DCFCE7 !important;" in css
    assert ".vibe-ocr-warning-accordion" in css and "background: #FEF9C3 !important;" in css
    assert ".vibe-batch-detail-panel .vibe-accordion-item" in css
    assert ".ag-grid-container .ag-theme-alpine .ag-header-cell-text" in css
    assert "color: #64748B !important;" in css


def test_schema_adaptive_panel_hides_invoice_only_fields_for_freight_docs() -> None:
    """Supporting transport documents should not show the full invoice workspace."""

    set_lang("en")
    bundle = DocumentReconciler().reconcile_text(
        "Freight invoice F-100\nFreight 1850.00 EUR",
        filename="freight.pdf",
    )
    bundle.documents[0].document_type = DocumentType.FREIGHT_INVOICE
    bundle.documents[0].role = DocumentRole.SUPPORTING_TRANSPORT

    html = to_xml(
        DocumentEvidencePanel(
            "Freight invoice F-100\nFreight 1850.00 EUR",
            filename="freight.pdf",
            evidence_bundle=bundle,
        )
    )

    assert 'name="field_freight_amount"' in html
    assert 'name="field_goods_value"' not in html
    assert "vibe-doc-line-grid" not in html
    assert "vibe-doc-totals-reconciliation" not in html


def test_schema_adaptive_panel_keeps_invoice_fields_for_commercial_invoice() -> None:
    """Commercial invoices should keep the invoice line and totals workspace."""

    set_lang("en")
    html = to_xml(
        DocumentEvidencePanel(
            "Invoice INV-1\nProduct Fresh oranges 1200.00 EUR\nInvoice total 1200.00 EUR",
            filename="invoice.pdf",
        )
    )

    assert 'name="field_goods_value"' in html
    assert "vibe-doc-line-grid" in html
    assert "vibe-doc-totals-reconciliation" in html
