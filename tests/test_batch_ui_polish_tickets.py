"""Regression coverage for Batch workflow UI polish tickets."""

from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path

from fasthtml.core import to_xml

import app.pages.batch.fasthtml_routes as batch_routes
from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import (
    BatchOriginControls,
    DocumentEvidencePanel,
    FileQueueItem,
    ItemDetailPanel,
    OcrTextPanel,
    OcrVerificationPanel,
    ProgressiveReviewTable,
    UploadGuidanceCard,
    WorkflowHeader,
    _build_review_grid_script,
    _detail_tabs_script,
    _manual_override_script,
    render_batch_page,
    review_grid_row_payload,
)
from customs_assistant.batch.document_intelligence import (
    CurrencyDeclarationFacts,
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentReconciler,
    DocumentRecord,
    DocumentReviewSchema,
    DocumentRole,
    DocumentType,
    DocumentValidationSeverity,
    DocumentValidationStatus,
    GoodsLineCandidate,
    InvoiceDeclarationFacts,
    PacketReviewIssueCard,
    PacketReviewIssueSection,
    PacketReviewIssueSectionSummary,
    PacketReviewStatus,
    PacketReviewSummary,
    ReviewFieldSpec,
)
from customs_assistant.batch.models import (
    BatchJob,
    ItemStatus,
    JobStatus,
    OriginEvidenceAttachment,
    OriginProofAcknowledgement,
    ProcessedLineItem,
)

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
    flow_source = (ROOT_DIR / "app" / "pages" / "batch_flow" / "routes.py").read_text(
        encoding="utf-8"
    )
    main_source = (ROOT_DIR / "app" / "main.py").read_text(encoding="utf-8")

    assert "AI draft only" not in upload_html
    assert "responsibility-notice" not in upload_html
    assert "show_demo_banner=False" in flow_source
    assert "render_flow_entry_page" in main_source.split('@rt("/batch")', 1)[1]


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
    assert "border-radius: 6px !important;" in css


def test_uploaded_file_delete_is_row_scoped_and_optimistic() -> None:
    """Deleting one upload row should not repaint the full upload card."""

    set_lang("en")
    html = to_xml(
        FileQueueItem(
            {
                "id": 99,
                "filename": "inv_1.pdf",
                "is_primary": False,
                "size_bytes": 2048,
                "source_type": "invoice",
            }
        )
    )

    assert 'id="file-item-99"' in html
    assert 'hx-delete="/batch/file/99/delete"' in html
    assert 'hx-target="#file-item-99"' in html
    assert 'hx-swap="delete"' in html
    assert "file-item-removing" in html
    assert 'hx-target="#file-queue-container"' not in html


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
    assert ".vibe-regulatory-grid" in css
    assert ".vibe-origin-mode-field[readonly]" in css
    assert "grid-template-columns: repeat(3, minmax(0, 1fr)) !important;" in css
    assert "border: 1px solid #E2E8F0 !important;" in css
    assert ".vibe-preference-menu" in css
    assert "box-shadow: 0 10px 15px -3px rgba(0, 0, 0, 0.1) !important;" in css
    assert ".vibe-preference-option.active" in css
    assert "background: #EFF6FF !important;" in css
    assert ".vibe-btn-primary:hover i.bi-arrow-right" in css
    assert "transform: translateX(2px) !important;" in css


def test_trade_direction_is_inherited_disabled_and_submitted() -> None:
    """Trade direction should display session state without allowing edits."""

    set_lang("en")
    html = to_xml(BatchOriginControls(trade_direction="export"))
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert 'type="hidden" name="trade_direction" value="export"' in html
    assert 'class="form-select vibe-inherited-control"' in html
    assert "Inherited from session settings." in html
    assert "selected" in html and 'value="export"' in html
    assert ".vibe-inherited-control" in css
    assert "opacity: 0.5 !important;" in css
    assert "pointer-events: none !important;" in css
    assert "cursor: not-allowed !important;" in css


def test_origin_tab_distinguishes_physical_and_digital_proof_states() -> None:
    """Origin tab should label physical acknowledgement without digital-validation claims."""

    item = ProcessedLineItem(
        line_number=1,
        description="Cotton shirt",
        taric_code="6205200000",
        origin_country="TR",
        status=ItemStatus.SUCCESS,
        origin_proof_acknowledgement=OriginProofAcknowledgement(
            acknowledgement_id="ack-1",
            origin_country="TR",
        ),
        origin_evidence_attachments=[
            OriginEvidenceAttachment(
                attachment_id="att-1",
                filename="origin-proof.pdf",
                sha256="c" * 64,
                mime_type="application/pdf",
                size_bytes=32,
                extraction_status="extracted",
                extracted_origin_country="TR",
                proof_type="Statement on origin",
            )
        ],
    )

    set_lang("en")
    html = to_xml(ItemDetailPanel("origin-proof-ui", 0, item, active_tab="origin"))
    assert "Physical proof acknowledged by reviewer" in html
    assert "not digitally validated" in html
    assert "Digital proof extracted" in html
    assert "origin-proof.pdf" in html
    payload = review_grid_row_payload(0, item)
    assert "Physical proof acknowledged by reviewer" in payload["review_reason_summary"]

    set_lang("bg")
    bg_html = to_xml(ItemDetailPanel("origin-proof-ui", 0, item, active_tab="origin"))
    assert "Физическо доказателство" in bg_html
    assert "не е валидиран цифрово" in bg_html
    set_lang("en")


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
    main_source = (ROOT_DIR / "app" / "main.py").read_text(encoding="utf-8")

    assert "vibe-verify-tabs" not in html
    assert 'id="vibe-verify-document-select"' not in html
    assert "vibe-verify-document-select" in html
    assert "vibe-verify-document-menu" in html
    assert 'data-review-status="pending"' in html
    assert "batch-ocr-confirmed-count" not in html
    assert "vibe-verify-document-count" not in html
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
    assert "vibe-verify-action-group" in html
    assert "vibe-verify-title-group" not in html
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")
    dropdown_rule = _css_rule(css, ".vibe-verify-document-dropdown {")
    menu_rule = _css_rule(css, ".vibe-verify-document-menu {")
    sticky_rule = _css_rule(css, ".vibe-verify-sticky-header {")
    assert "max-width: 448px !important;" in dropdown_rule
    assert "min-width: 0 !important;" in dropdown_rule
    assert "z-index: 1050 !important;" in menu_rule
    assert "background: #FFFFFF !important;" in menu_rule
    assert "z-index: 50 !important;" in sticky_rule
    assert html.index('id="ocr-draft-save-status"') < html.index(
        'id="batch-ocr-confirm-btn"'
    )
    assert 'data-ocr-draft-save-state="idle"' in html
    assert "vibe-doc-evidence-origin-settings" not in html
    assert "batch-origin-controls" not in html
    assert "verification-review-panels" in html
    assert 'id="pdf-page-input-1"' in html
    assert 'inputmode="numeric"' in html
    assert 'pattern="[0-9]*"' in html
    assert 'type="number"' in html
    assert 'min="1"' in html
    assert 'step="1"' in html
    assert 'data-action="jump-page-input"' in html
    pager_start = html.index('class="pdf-viewer-pagination"')
    pager_end = html.index('class="pdf-zoom-controls"', pager_start)
    pager_html = html[pager_start:pager_end]
    assert 'class="pdf-toolbar-icon"' in pager_html
    assert 'bi-chevron-left' not in pager_html
    assert 'bi-chevron-right' not in pager_html
    assert "window.__pdfPageInputHandlerRegistered" in html
    assert "jumpToPage" in html
    assert "syncBatchDetectedSegmentForPage" in html
    assert 'data-approved-label="Approved"' in html
    assert "showBatchOcrConfirmApproved" in main_source
    assert "vibe-button-spinner" in main_source
    assert 'data-batch-ocr-confirm-icon="true"' in html
    assert "querySelector('[data-batch-ocr-confirm-icon]')" in main_source
    assert "icon.style.display = 'none'" in main_source
    assert "icon.style.removeProperty('display')" in main_source
    assert "button.removeAttribute('data-busy-previous-label')" in main_source


def test_ocr_verification_does_not_render_yellow_workflow_warnings(monkeypatch) -> None:
    """Workflow blockers should remain stateful without yellow warning banners."""

    set_lang("en")
    monkeypatch.setattr(
        batch_routes,
        "get_session_batch_files",
        lambda _session_id: [{"id": 1, "filename": "freight.pdf", "is_primary": True}],
    )

    html = to_xml(
        OcrVerificationPanel(
            active_file_id=1,
            extracted_text="Freight invoice",
            session_id="main-invoice-warning",
            warning_message="A main commercial invoice is required before batch classification.",
        )
    )

    assert "A main commercial invoice is required before batch classification." not in html
    assert "alert-warning" not in html
    assert "verification-container" in html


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
    assert 'class="vibe-doc-evidence-card"' in warning_html
    assert "vibe-doc-evidence-card warning" not in warning_html
    assert "vibe-doc-evidence-badge warning" not in warning_html
    assert "OCR Warnings" not in warning_html
    assert "View OCR Warnings" not in warning_html
    assert "vibe-ocr-warning-accordion" not in warning_html
    assert "Formatting altered during extraction. Please double-check table values." not in warning_html
    assert "Column alignment may be shifted. Verify that amounts match their descriptions." not in warning_html
    assert "Compare the structured fields" not in warning_html
    assert re.search(r'class="vibe-doc-evidence-title">Verify Data</div>', warning_html)
    assert "vibe-ocr-warning-footnote" not in warning_html
    assert "HTML or markup artifacts" not in warning_html
    assert "Broken closing tags" not in warning_html

    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")
    assert ".vibe-ocr-warning-accordion" not in css
    assert ".vibe-ocr-warning-list" not in css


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
    primary_children_rule = _css_rule(css, ".vibe-doc-line-primary > * {")
    source_toggle_rule = _css_rule(css, ".vibe-doc-source-toggle {")
    amount_input_rule = _css_rule(css, ".vibe-doc-line-input.amount {")
    material_review_rule = _css_rule(css, ".vibe-material-field-review {")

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
    row_start = html.index('class="vibe-doc-line-grid-row"')
    detail_start = html.index('class="vibe-doc-line-source-detail"', row_start)
    metadata_start = html.index("vibe-material-field-review", row_start)
    assert metadata_start < detail_start
    assert "overflow-x: auto" not in line_grid_rule
    assert "min-width: 736px" not in line_row_rule
    assert "min-width: 736px" not in line_item_rule
    assert "grid-template-columns: minmax(0, 1fr) 72px 136px" in line_row_rule
    assert "min-width: 136px" in amount_header_rule
    assert "grid-template-columns: 20px minmax(0, 1fr) 20px 20px 20px" in primary_rule
    assert "white-space: nowrap" in amount_input_rule
    assert "text-overflow: clip" in amount_input_rule
    assert "display: flex" in material_review_rule
    assert "justify-content: space-between" in material_review_rule
    assert "grid-template-columns" not in material_review_rule
    assert ".vibe-doc-line-grid-item > .vibe-doc-line-source-detail:not([open])" in css
    assert ".vibe-doc-line-grid-row > .vibe-material-field-review" in css
    assert ".vibe-doc-source-toggle" in css
    assert ".vibe-doc-line-grid-item:hover .vibe-doc-source-toggle" in css
    assert "pointer-events: none !important;" in primary_rule
    assert "pointer-events: auto !important;" in primary_children_rule
    assert "pointer-events: auto !important;" in source_toggle_rule
    assert "position: relative !important;" in source_toggle_rule
    assert "z-index: 2 !important;" in source_toggle_rule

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
    tooltip_arrow_rule = _css_rule(css, ".vibe-doc-line-warning-icon::before {")

    assert html.count("vibe-doc-line-warning-icon") == 1
    assert "Commercial invoice value missing" in html
    assert "Origin country missing" in html
    assert "Review required" in html
    assert ">commercial invoice value<" not in html
    assert "data-tooltip" in html
    assert "title=\"Commercial invoice" not in html
    assert "color: #854D0E" in css
    assert "content: attr(data-tooltip)" in tooltip_rule
    assert "border-top-color: #0F172A" in tooltip_arrow_rule


def test_ocr_line_item_warning_tooltip_uses_bulgarian_copy() -> None:
    """Canonical warning strings should render as localized reviewer copy."""

    set_lang("bg")
    candidate = GoodsLineCandidate(
        description="Toplam Tutarı 22.",
        value=None,
        currency="EUR",
        missing_information=[
            "Commercial invoice value missing; product detected from transport/freight document.",
            "Review commercial invoice, quantity, and goods value before valuation.",
        ],
        requires_confirmation=True,
    )
    html = to_xml(batch_routes._line_item_grid_item(1, candidate))

    assert "Commercial invoice value missing" not in html
    assert "Review commercial invoice" not in html
    assert "транспортен или фрахтов документ" in html
    assert "Проверете търговската фактура" in html
    assert "Нужен е преглед" in html
    set_lang("en")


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


def test_ocr_totals_reconciliation_preserves_single_dot_thousands() -> None:
    """OCR review totals should not display 22.176 EUR as 22.18 EUR."""

    assert batch_routes._decimal_from_text("22.176 EUR") == Decimal("22176")
    assert batch_routes._decimal_from_text("1.700.EURO") == Decimal("1700")
    assert batch_routes._money_text(Decimal("22176"), "EUR") == "22,176.00 EUR"


def test_ocr_totals_reconciliation_uses_anchor_when_numeric_fact_is_scaled() -> None:
    """Numeric facts coerced from localized thousands should use source evidence."""

    amount_anchor = DeclarationSourceAnchor(
        source_document="invoice.pdf",
        field_path="invoice.total_amount",
        excerpt="TOTAL AMOUNT 25,712.50 EUR",
    )
    bundle = DocumentBundle(
        goods_candidates=[
            GoodsLineCandidate(
                description="PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
                value=25712.50,
                currency="EUR",
            )
        ],
        declaration_facts=DeclarationFactBundle(
            invoice=InvoiceDeclarationFacts(
                goods_value=DeclarationFact(
                    key="invoice.goods_value",
                    category=DeclarationFactCategory.INVOICE,
                    value=25.7125,
                    anchors=[amount_anchor],
                ),
                total_amount=DeclarationFact(
                    key="invoice.total_amount",
                    category=DeclarationFactCategory.INVOICE,
                    value=25.7125,
                    anchors=[amount_anchor],
                ),
            ),
            currencies=CurrencyDeclarationFacts(
                transaction_currency=DeclarationFact(
                    key="currency.transaction_currency",
                    category=DeclarationFactCategory.CURRENCY,
                    value="EUR",
                )
            ),
        ),
    )

    html = to_xml(batch_routes._totals_reconciliation(bundle))

    assert batch_routes._decimal_from_fact(
        bundle.declaration_facts.invoice.total_amount
    ) == Decimal("25712.50")
    assert "25,712.50 EUR" in html
    assert "25.71 EUR" not in html
    assert "vibe-doc-totals-reconciliation success" in html


def test_ocr_totals_reconciliation_does_not_treat_kgs_as_invoice_currency() -> None:
    """Weights and package counts must not render as monetary invoice totals."""

    bundle = DocumentBundle(
        goods_candidates=[
            GoodsLineCandidate(
                description="PVC INOVYN 267RD",
                value=20700.0,
                currency="EUR",
            )
        ],
        declaration_facts=DeclarationFactBundle(
            invoice=InvoiceDeclarationFacts(
                goods_value=DeclarationFact(
                    key="invoice.goods_value",
                    category=DeclarationFactCategory.INVOICE,
                    value="20.700,00 EUR",
                ),
                total_amount=DeclarationFact(
                    key="invoice.total_amount",
                    category=DeclarationFactCategory.INVOICE,
                    value="18 KGS",
                ),
            ),
            currencies=CurrencyDeclarationFacts(
                transaction_currency=DeclarationFact(
                    key="currency.transaction_currency",
                    category=DeclarationFactCategory.CURRENCY,
                    value="KGS",
                )
            ),
        ),
    )

    html = to_xml(batch_routes._totals_reconciliation(bundle))

    assert "20,700.00 EUR" in html
    assert "18.00 KGS" not in html
    assert 'data-currency="EUR"' in html


def test_ocr_totals_difference_can_be_acknowledged() -> None:
    """A totals mismatch should expose a reviewer escape hatch that persists."""

    set_lang("en")
    html = to_xml(
        DocumentEvidencePanel(
            "COMMERCIAL INVOICE\n"
            "Currency CAD\n"
            "Item: Ford Fusion 2017 accidented vehicle\n"
            "Value: 2100.00 CAD\n"
            "Invoice Total, CAD 2400.00\n",
            filename="inv_1.pdf",
        )
    )
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert "vibe-doc-totals-reconciliation error" in html
    assert "Difference found" in html
    assert "Acknowledge difference" in html
    assert 'name="field_totals_difference_acknowledged"' in html
    assert "acknowledgeBatchTotalsDifference" in html
    assert ".vibe-doc-totals-reconciliation.acknowledged" in css
    assert ".vibe-doc-totals-ack-btn" in css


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


def test_ocr_validation_panel_hides_source_drawer_but_preserves_text() -> None:
    """OCR validation should focus on extracted fields while preserving submitted text."""

    set_lang("en")
    html = to_xml(
        OcrTextPanel(
            "COMMERCIAL INVOICE\nSeller: Example Ltd.\nInvoice Total: 9,100.00 CAD",
            filename="inv_1.pdf",
            file_id=1,
        )
    )

    assert "View OCR source" not in html
    assert "vibe-ocr-source-drawer" not in html
    assert "ocr-text-raw" not in html
    assert "seg-btn" not in html
    assert 'id="ocr-text-hidden"' in html
    assert 'name="ocr_text"' in html
    assert 'id="ocr-draft-save-status"' not in html


def test_ocr_review_uses_implicit_field_auditing_and_transient_save_feedback() -> None:
    """Typing marks corrections and confirmation verifies untouched material fields."""

    routes_source = (ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py").read_text(
        encoding="utf-8"
    )
    main_source = (ROOT_DIR / "app" / "main.py").read_text(encoding="utf-8")
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert "syncImplicitMaterialFieldState" in routes_source
    assert "stateControl.value = 'corrected'" in routes_source
    assert "markUntouchedBatchReviewFieldsVerified" in main_source
    assert "window.markUntouchedBatchReviewFieldsVerified" in main_source
    assert main_source.index(
        "window.markUntouchedBatchReviewFieldsVerified && window.markUntouchedBatchReviewFieldsVerified();"
    ) < main_source.index(
        "window.batchOcrActiveReviewHasBlockers && window.batchOcrActiveReviewHasBlockers()"
    )
    assert "setTimeout(function()" in routes_source
    assert "setDraftSaveState('idle')" in routes_source
    assert '.vibe-ocr-draft-save-status[data-ocr-draft-save-state="idle"]' in css
    assert "opacity: 0 !important;" in css
    assert ".vibe-review-low-confidence" in css
    assert "#batch-ocr-submit-error[hidden]" in css
    assert "display: none !important;" in css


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
    picker_rule = _css_rule(css, ".vibe-verify-document-select {")
    option_rule = _css_rule(css, ".vibe-verify-document-option {")
    active_option_rule = _css_rule(css, ".vibe-verify-document-option.active {")
    confirmed_icon_rule = _css_rule(css, ".vibe-document-status-icon.confirmed::before {")
    assert "border: 1px solid #E2E8F0" in picker_rule
    assert "border-radius: 6px" in picker_rule
    assert "min-height: 40px" in option_rule
    assert "background: #EFF6FF" in active_option_rule
    assert '\\2713' in confirmed_icon_rule
    assert ".vibe-doc-evidence-badge.success" in css
    assert ".vibe-doc-evidence-badge.warning" in css
    assert "font-weight: 500 !important;" in css
    assert ".vibe-btn-action.is-busy" in css
    assert ".vibe-btn-action.is-approved" in css
    assert ".ocr-markdown-preview" in css
    assert "font-size: 12px !important;" in css
    assert ".vibe-ocr-source-drawer" in css
    assert ".vibe-doc-evidence-select:focus" in css
    assert ".pdf-page-input" in css
    assert ".pdf-page-input::-webkit-outer-spin-button," in css
    assert ".pdf-toolbar-icon" in css
    assert "background: #F1F5F9 !important;" in _css_rule(css, ".pdf-page-input {")
    assert ".vibe-segment-jump-btn" in css
    assert "grid-column: 1 / -1 !important;" in css
    assert ".vibe-segment-row > :nth-child(n+6)" not in css
    assert ".vibe-segment-row.active" in css
    assert ".vibe-segment-page-summary" not in css
    assert ".vibe-segment-card-body" in css
    assert ".vibe-segment-footer" in css
    assert ".vibe-segment-footer .vibe-segment-footer-fields" in css
    assert ".vibe-segment-card-list:has(.vibe-segment-row.active)" in css
    assert ".vibe-segment-row:not(.active) .vibe-segment-card-body" in css
    assert "display: none !important;" in _css_rule(
        css,
        ".vibe-segment-card-list:has(.vibe-segment-row.active) .vibe-segment-row:not(.active) .vibe-segment-card-body",
    )
    assert ".vibe-segment-card-list .vibe-segment-row.ignored" in css
    assert "opacity: 0.5 !important;" in _css_rule(
        css, ".vibe-segment-card-list .vibe-segment-row.ignored"
    )
    assert ".vibe-segment-actions-label" in css
    assert ".vibe-segment-detail-panels" in css
    assert ".vibe-segment-detail-panel[hidden]" in css
    assert ".pdf-page-divider" in css
    assert ".pdf-page-count" in css
    assert "grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr)" in _css_rule(
        css,
        ".pdf-viewer-toolbar {",
    )
    assert "border: 0 !important;" in _css_rule(css, ".pdf-viewer-pagination {")
    assert "border: 0 !important;" in _css_rule(css, ".pdf-zoom-controls {")
    segment_warning_rule = _css_rule(css, ".vibe-segment-quality-warning {")
    assert "background: #FEFCE8 !important;" in segment_warning_rule
    assert "color: #A16207 !important;" in segment_warning_rule
    optional_rule = _css_rule(css, ".vibe-doc-summary-optional-summary {")
    assert "color: #334155 !important;" in optional_rule
    assert "font-weight: 600 !important;" in optional_rule
    assert ".vibe-doc-summary-optional-summary::after" in css
    assert ".vibe-doc-summary-optional-icon" in css
    assert ".vibe-doc-summary-optional-summary .bi-chevron-right" not in css
    route_source = (ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py").read_text(
        encoding="utf-8"
    )
    ocr_panel_source = route_source.split("def OcrVerificationPanel(", 1)[1].split(
        "\ndef _file_record_value",
        1,
    )[0]
    assert "scrollIntoView" not in ocr_panel_source
    assert "scrollPacketDetailIntoView" in route_source


def test_ocr_optional_summary_uses_prominent_additional_data_bar() -> None:
    """Optional OCR fields should read as important additional data."""

    set_lang("bg")
    bundle = DocumentBundle(
        documents=[
            DocumentRecord(
                filename="support.pdf",
                document_type=DocumentType.TRANSPORT_DOCUMENT,
                role=DocumentRole.SUPPORTING_TRANSPORT,
            )
        ]
    )
    schema = DocumentReviewSchema(
        document_type=DocumentType.TRANSPORT_DOCUMENT,
        role=DocumentRole.SUPPORTING_TRANSPORT,
        title="Transport context",
        fields=[
            ReviewFieldSpec(
                key="country.origin_country",
                label="Origin country",
                form_field="field_origin_country",
            ),
            ReviewFieldSpec(
                key="valuation.insurance_amount",
                label="Insurance",
                form_field="field_insurance_amount",
            ),
        ],
    )

    html = to_xml(batch_routes._schema_summary_grid(bundle, bundle.documents[0], schema))

    assert "Допълнителни данни (Произход, Застраховка...)" in html
    assert "vibe-doc-summary-optional-icon" in html
    assert "vibe-doc-summary-optional-title" in html
    assert "bi-chevron-right" not in html
    assert "field_origin_country" in html
    assert "field_insurance_amount" in html
    set_lang("en")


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
    assert "vibe-ocr-source-drawer" not in panel_html
    assert "seg-btn" not in panel_html
    assert 'name="ocr_text"' in panel_html
    assert "document.getElementById('vibe-verify-prev-btn')" not in main_source
    assert "prevBtn.setAttribute('data-target-id', prevOption.value)" not in main_source
    assert "nextBtn.setAttribute('data-target-id', nextOption.value)" not in main_source
    assert "window.handleBatchOcrReviewSubmit" in main_source
    assert "window.markBatchOcrDocumentConfirmed" in main_source
    assert "window.findNextUnreviewedBatchOcrDocument" in main_source
    assert "window.setBatchOcrConfirmBusy(true)" in main_source
    assert "window.setBatchOcrConfirmBusy(false)" in main_source
    assert "button && button.disabled" in main_source
    assert "target: '#verification-review-panels'" in main_source
    assert "currentIndex < total - 1" not in main_source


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
    assert 'hx-target="#batch-review-row-payloads"' in html
    assert 'data-bs-boundary="viewport"' in html
    assert 'data-bs-offset="0,8"' in html
    assert "vibe-batch-detail-action-footer" in panel_html
    assert "vibe-batch-action-approve" in panel_html
    assert "Mark as Reviewed" not in panel_html
    assert "vibe-domain-override-card" in panel_html
    assert "vibe-save-override-btn" in panel_html
    assert 'pattern="\\d{10}"' in panel_html
    assert 'step="0.01"' in panel_html
    assert 'name="origin_country"' in panel_html
    assert "Save Changes" in panel_html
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
    assert "title=\"" in grid_source
    assert "batch-review-confidence" in grid_source
    assert "cellClass: 'cell-monospace'" in grid_source
    assert "batch-review-description-inline" in grid_source
    assert "batch-review-row-detail-icon" in grid_source
    assert "bi bi-eye" in grid_source
    assert "approveSelectedHint" in grid_source
    assert "aria-disabled" in html
    assert "Select at least one unblocked row to approve." in html
    assert "batch-review-native-checkbox" in grid_source
    assert "checkboxSelection: true" not in grid_source
    assert "headerCheckboxSelection: true" not in grid_source
    assert "cell-numeric" in grid_source
    assert "cellClass: 'cell-numeric batch-review-value-cell'" in grid_source
    assert "cellClass: 'cell-numeric font-weight-semibold batch-review-duty-cell'" in grid_source
    assert "suppressRowClickSelection: true" in grid_source
    assert "isRowSelectable:" not in grid_source
    assert "window.closeBatchItemDetails" in grid_source
    assert "event.key === 'Escape'" in grid_source
    assert "window.updateBatchReviewRow" in grid_source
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
    assert ".batch-review-secondary-actions" in css
    assert ".batch-review-native-checkbox" in css
    assert "accent-color: #2563EB !important;" in css
    checkbox_disabled_rule = _css_rule(
        css,
        ".ag-grid-container .ag-theme-alpine .batch-review-native-checkbox:disabled",
    )
    assert "opacity: 0.5 !important;" in checkbox_disabled_rule
    assert "outline: 1px solid #64748B !important;" in checkbox_disabled_rule
    assert ".batch-review-row-detail-icon" in css
    assert "color: #64748B !important;" in css
    eye_rule = _css_rule(
        css,
        ".ag-grid-container .ag-theme-alpine .batch-review-row-detail-icon",
    )
    assert "margin-right: 8px !important;" in eye_rule
    assert "opacity: 0 !important;" in eye_rule
    assert ".ag-row:hover .batch-review-row-detail-icon" in css
    assert "border-right: 1px solid #E2E8F0 !important;" in css
    assert ".vibe-domain-override-card" in css
    assert ".vibe-detail-summary-label" in css and "font-size: 12px !important;" in css
    assert "text-align: left !important;" in css
    assert ".vibe-detail-summary-value" in css and "font-size: 14px !important;" in css
    assert ".vibe-batch-detail-title" in css and "font-size: 16px !important;" in css
    assert ".vibe-detail-taric-code" in css
    assert "font-size: 18px !important;" in css


def test_detail_review_actions_are_outside_warning_container() -> None:
    """Accept and save actions should live in the sticky footer after warning consolidation."""

    set_lang("en")
    item = {
        "line_number": 1,
        "description": "Ford Fusion 2017 accidented vehicle",
        "taric_code": "8703249090",
        "origin_country": "",
        "invoice_value": 2100.0,
        "currency": "CAD",
        "status": "success",
        "classification_confidence": "medium",
        "clarification": "Confirm whether the vehicle has a hybrid powertrain.",
    }

    panel_html = to_xml(ItemDetailPanel("detail-actions", 0, item))
    summary_index = panel_html.index("review-decision-summary")
    classification_tab = panel_html.split("vibe-detail-tab-panel-classification", 1)[1].split(
        "vibe-detail-tab-panel-origin",
        1,
    )[0]
    footer_index = panel_html.index("vibe-batch-detail-action-footer")

    assert footer_index > summary_index
    assert "vibe-batch-clarification-alert" not in classification_tab
    assert classification_tab.count("vibe-conf-pill vibe-conf-medium") == 1
    assert "vibe-batch-action-ghost" in panel_html
    assert "vibe-save-override-btn" in panel_html
    assert "vibe-batch-action-approve" in panel_html
    assert "vibe-batch-clarification-actions" not in panel_html
    assert "vibe-origin-review-actions" not in panel_html
    assert "vibe-detail-review-actions" not in panel_html


def test_item_detail_panel_uses_tabbed_domain_architecture() -> None:
    """Batch side sheet should use chat-style domain tabs with contextual overrides."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="Ford Fusion 2017 accidented vehicle",
        taric_code="8703249090",
        origin_country="",
        invoice_value=2100.0,
        currency="CAD",
        status=ItemStatus.SUCCESS,
        classification_confidence="medium",
        clarification="Confirm whether this is a passenger vehicle or another goods type.",
    )

    panel_html = to_xml(ItemDetailPanel("tabbed-detail", 0, item, show_add_details=True))
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert "vibe-detail-persistent-header" in panel_html
    assert "batch-review-workflow-chip batch-review-workflow-" in panel_html
    assert "Ford Fusion 2017 accidented vehicle" in panel_html
    assert "vibe-detail-tab-nav" in panel_html
    assert 'role="tablist"' in panel_html
    assert "Classification" in panel_html
    assert "Origin" in panel_html
    assert "Valuation" in panel_html
    assert "vibe-detail-tab-panel-classification" in panel_html
    assert "vibe-detail-tab-panel-origin" in panel_html
    assert "vibe-detail-tab-panel-valuation" in panel_html
    assert "vibe-detail-footer-action-row" in panel_html
    assert "vibe-detail-override-card" not in panel_html
    assert "vibe-domain-override-classification" not in panel_html
    assert "vibe-domain-override-origin" in panel_html
    assert "vibe-domain-override-valuation" in panel_html
    classification_tab = panel_html.split("vibe-detail-tab-panel-classification", 1)[1].split(
        "vibe-detail-tab-panel-origin",
        1,
    )[0]
    origin_tab = panel_html.split("vibe-detail-tab-panel-origin", 1)[1].split(
        "vibe-detail-tab-panel-valuation",
        1,
    )[0]
    valuation_tab = panel_html.split("vibe-detail-tab-panel-valuation", 1)[1].split(
        "vibe-batch-detail-action-footer",
        1,
    )[0]
    assert "vibe-taric-inline-editor" in classification_tab
    assert "vibe-taric-edit-button" in classification_tab
    assert "vibe-taric-inline-input" in classification_tab
    assert "vibe-taric-inline-save" in classification_tab
    assert "vibe-taric-inline-cancel" in classification_tab
    assert 'name="taric_code"' in classification_tab
    assert "vibe-detail-subtitle mt-2" not in classification_tab
    assert 'name="origin_country"' in origin_tab
    assert 'name="invoice_value"' in valuation_tab
    assert 'name="duty_rate"' in valuation_tab
    assert 'name="duty_amount"' in valuation_tab
    assert "Cancel" in panel_html
    assert ">Save<" in panel_html
    assert "Approve for declaration" in panel_html
    assert 'aria-label="Save Changes"' in panel_html
    assert 'aria-label="Approve for declaration"' in panel_html

    header_rule = _css_rule(css, ".vibe-detail-persistent-header")
    assert "background: #FFFFFF !important;" in header_rule
    assert "border-bottom: 1px solid #E2E8F0 !important;" in header_rule
    tab_nav_rule = _css_rule(css, ".vibe-detail-tab-nav")
    assert "position: sticky !important;" in tab_nav_rule
    assert "border-bottom: 1px solid #E2E8F0 !important;" in tab_nav_rule
    footer_rule = _css_rule(css, ".vibe-batch-detail-action-footer")
    action_row_rule = _css_rule(css, ".vibe-detail-footer-action-row")
    footer_button_rule = _css_rule(
        css,
        ".vibe-batch-detail-action-footer .vibe-batch-action-btn",
    )
    helper_rule = _css_rule(css, ".vibe-save-override-helper")
    assert "flex-direction: column !important;" in footer_rule
    assert "align-items: stretch !important;" in footer_rule
    assert "padding: 16px !important;" in footer_rule
    assert "display: grid !important;" in action_row_rule
    assert "justify-content: stretch !important;" in action_row_rule
    assert "gap: 8px !important;" in action_row_rule
    assert "grid-template-columns" in action_row_rule
    assert "height: 40px !important;" in footer_button_rule
    assert "white-space: nowrap !important;" in footer_button_rule
    assert "flex: 1 1 104px !important;" in footer_button_rule
    assert "overflow: visible !important;" in footer_button_rule
    assert "text-align: right !important;" in helper_rule
    assert "max-width: none !important;" in helper_rule
    assert "bi bi-floppy" in panel_html
    assert ".vibe-batch-action-ghost" in css
    ghost_rule = _css_rule(css, ".vibe-batch-action-ghost {")
    outline_rule = _css_rule(css, ".vibe-batch-action-outline {")
    assert "border: none !important;" in ghost_rule
    assert "color: #475569 !important;" in ghost_rule
    assert "border: 1px solid #CBD5E1 !important;" in outline_rule
    assert "color: #334155 !important;" in outline_rule
    assert ".vibe-domain-override-card" in css
    assert ".vibe-taric-inline-editor" in css
    taric_row_rule = _css_rule(css, ".vibe-taric-display-row {")
    assert "align-items: center !important;" in taric_row_rule
    assert "justify-content: flex-start !important;" in taric_row_rule
    assert "justify-content: space-between !important;" not in taric_row_rule
    assert ".vibe-taric-icon-button i" in css


def test_classification_overview_contains_hierarchy_but_origin_tab_does_not() -> None:
    """Classification hierarchy belongs to the classification result overview."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="PVC INOVYN 267RD",
        taric_code="3904100090",
        origin_country="BE",
        invoice_value=20700.0,
        currency="EUR",
        status=ItemStatus.SUCCESS,
        classification_confidence="high",
    )

    panel_html = to_xml(ItemDetailPanel("classification-hierarchy", 0, item))
    classification_tab = panel_html.split("vibe-detail-tab-panel-classification", 1)[1].split(
        "vibe-detail-tab-panel-origin",
        1,
    )[0]
    origin_tab = panel_html.split("vibe-detail-tab-panel-origin", 1)[1].split(
        "vibe-detail-tab-panel-valuation",
        1,
    )[0]

    assert "Classification Hierarchy" in classification_tab
    assert "TARIC Code 3904.10.00.90" in classification_tab
    assert "Classification Hierarchy" not in origin_tab


def test_classification_overview_renders_partial_hierarchy_for_hs_subheading() -> None:
    """A 6-digit source code should still show available hierarchy levels."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="PVC INOVYN 267RD",
        taric_code="390410",
        origin_country="BE",
        invoice_value=20700.0,
        currency="EUR",
        status=ItemStatus.WARNING,
        classification_confidence="medium",
    )

    panel_html = to_xml(ItemDetailPanel("classification-partial-hierarchy", 0, item))
    classification_tab = panel_html.split("vibe-detail-tab-panel-classification", 1)[1].split(
        "vibe-detail-tab-panel-origin",
        1,
    )[0]

    assert "Classification Hierarchy" in classification_tab
    assert "Chapter 39" in classification_tab
    assert "Heading 39.04" in classification_tab
    assert "Subheading 3904.10" in classification_tab
    assert "TARIC Code 3904.10" not in classification_tab


def test_review_grid_labels_hs_subheading_and_blocks_taric_approval() -> None:
    """HS evidence must not appear as an approvable TARIC code in the grid."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="PVC INOVYN 267RD",
        taric_code="390410",
        origin_country="BE",
        invoice_value=20700.0,
        currency="EUR",
        status=ItemStatus.SUCCESS,
        classification_confidence="high",
        classification_candidate_confirmed=True,
        approved=True,
    )

    row = review_grid_row_payload(0, item)

    assert row["taric_code"] == "HS 3904.10"
    assert row["taric_code_raw"] == "390410"
    assert row["approval_blocked"] is True
    assert row["approved"] is False
    assert row["select"] is False
    assert row["workflow_key"] == "blocked"
    assert "declarable 10-digit TARIC code is required" in str(row["approval_missing"])

    panel_html = to_xml(ItemDetailPanel("classification-hs-subheading", 0, item))
    classification_tab = panel_html.split("vibe-detail-tab-panel-classification", 1)[1].split(
        "vibe-detail-tab-panel-origin",
        1,
    )[0]
    assert "Subheading" in classification_tab
    assert "3904.10" in classification_tab
    assert "TARIC Code 3904.10" not in classification_tab


def test_classification_overview_renders_bulgarian_hierarchy_descriptions() -> None:
    """Bulgarian hierarchy rows should include available code descriptions."""

    set_lang("bg")
    try:
        item = ProcessedLineItem(
            line_number=1,
            description="PVC INOVYN 267RD",
            taric_code="3904100015",
            origin_country="BE",
            invoice_value=20700.0,
            currency="EUR",
            status=ItemStatus.WARNING,
            classification_confidence="medium",
        )

        panel_html = to_xml(ItemDetailPanel("classification-bg-hierarchy", 0, item))
        classification_tab = panel_html.split("vibe-detail-tab-panel-classification", 1)[1].split(
            "vibe-detail-tab-panel-origin",
            1,
        )[0]

        assert "Класификационна йерархия" in classification_tab
        assert "Глава 39" in classification_tab
        assert "Пластмаси и пластмасови изделия" in classification_tab
        assert "Позиция 39.04" in classification_tab
        assert "Полимери на винилхлорида" in classification_tab
        assert "Подпозиция 3904.10" in classification_tab
        assert "Поли(винилхлорид), несмесен с други вещества" in classification_tab
        assert "TARIC код 3904.10.00.15" in classification_tab
        assert "Под формата на гранули" in classification_tab
    finally:
        set_lang("en")


def test_item_detail_panel_final_polish_contract() -> None:
    """Side-sheet summary, overrides, citations, and codes should stay premium and scannable."""

    set_lang("en")
    item_data = {
        "line_number": 1,
        "description": "Ford Fusion 2017 accidented vehicle",
        "taric_code": "8703239000",
        "origin_country": "",
        "invoice_value": 2100.0,
        "currency": "CAD",
        "status": "success",
        "classification_confidence": "medium",
        "classification_workbench": {
            "confidence": "medium",
            "confidence_explanation": {
                "source": "model",
                "calibrated_meaning": "**Medium confidence** because vehicle attributes need confirmation.",
                "explanation": "Confirm **passenger vehicle design** before declaration approval.",
            },
            "candidates": [
                {
                    "rank": 1,
                    "taric_code": "8703239000",
                    "description": "Passenger vehicle with spark-ignition engine.",
                    "source": "model_primary",
                    "reasoning": "Primary suggestion based on vehicle description.",
                    "selected": True,
                },
                {
                    "rank": 2,
                    "taric_code": "8704311000",
                    "description": "Goods transport vehicle.",
                    "source": "model_alternative",
                    "reasoning": "Rejected because the item is designed for passengers, not goods.",
                    "selected": False,
                },
            ],
        },
        "origin_citations": [
            {
                "title": "Origin citation",
                "excerpt": "No preferential origin proof was declared on the invoice.",
                "source_family": "origin_treaty",
                "legal_weight": "document_evidence",
            }
        ],
    }

    panel_html = to_xml(ItemDetailPanel("final-polish", 0, item_data))
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert panel_html.index("review-decision-summary") < panel_html.index("vibe-detail-tab-nav")
    classification_tab = panel_html.split("vibe-detail-tab-panel-classification", 1)[1].split(
        "vibe-detail-tab-panel-origin",
        1,
    )[0]
    assert "review-decision-summary" not in classification_tab
    assert "vibe-domain-override-classification" not in classification_tab
    assert classification_tab.index("vibe-detail-primary-code") < classification_tab.index(
        "vibe-classification-candidate-card"
    )
    assert classification_tab.index("hierarchy-final-polish-0") < classification_tab.index(
        "classification-workbench-final-polish-0"
    )
    hierarchy_section = classification_tab.split("hierarchy-final-polish-0", 1)[1].split(
        "classification-workbench-final-polish-0",
        1,
    )[0]
    assert "Ford Fusion 2017 accidented vehicle" not in hierarchy_section
    assert "Passenger vehicle with spark-ignition engine" in hierarchy_section
    assert "vibe-taric-inline-editor" in classification_tab
    assert "vibe-detail-subtitle mt-2" not in classification_tab
    assert 'name="taric_code"' in classification_tab
    assert "vibe-classification-candidate-code taric-code" in classification_tab
    assert "vibe-confidence-help" in panel_html
    assert "Medium confidence" in panel_html
    assert "passenger vehicle design" in panel_html
    assert "<strong>Medium confidence</strong>" not in panel_html
    assert "Pending - duty rate has not been resolved" in panel_html

    taric_rule = _css_rule(css, ".vibe-batch-detail-panel .taric-code,")
    assert "JetBrains Mono" in taric_rule
    assert "SF Mono" in taric_rule
    origin_citation_rule = _css_rule(
        css,
        ".vibe-batch-detail-panel .vibe-detail-tab-panel-origin .source-citation-card",
    )
    assert "border: 0 !important;" in origin_citation_rule
    assert "border-bottom: 1px solid #E2E8F0 !important;" in origin_citation_rule
    assert "border-radius: 0 !important;" in origin_citation_rule
    valuation_value_rule = _css_rule(
        css,
        ".vibe-batch-detail-panel .vibe-detail-kv-row .vibe-detail-summary-value",
    )
    assert "text-align: right !important;" in valuation_value_rule
    assert ".vibe-confidence-markdown-text strong" in css
    summary_rule = _css_rule(css, ".vibe-detail-global-summary .vibe-detail-summary-card")
    assert "padding: 8px 16px !important;" in summary_rule
    low_conf_rule = _css_rule(css, ".vibe-conf-low")
    assert "background: #FEE2E2 !important;" in low_conf_rule
    assert "color: #991B1B !important;" in low_conf_rule


def test_item_detail_panel_does_not_render_empty_clarification_warning() -> None:
    """Empty clarification text should not produce a blank yellow warning box."""

    set_lang("en")
    item_data = {
        "line_number": 1,
        "description": "Ford Fusion 2017 accidented vehicle",
        "taric_code": "8703239000",
        "origin_country": "",
        "invoice_value": 2100.0,
        "currency": "CAD",
        "status": "success",
        "classification_confidence": "low",
        "clarification": "",
    }

    panel_html = to_xml(ItemDetailPanel("empty-clarification", 0, item_data))

    assert "vibe-batch-clarification-alert" not in panel_html


def test_review_layout_refinements_have_sticky_footer_and_stable_grid() -> None:
    """Review grid and side-sheet controls should remain scanable under compression."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="Ford Fusion 2017 accidented vehicle",
        taric_code="8703249090",
        origin_country="",
        invoice_value=2100.0,
        currency="CAD",
        status=ItemStatus.SUCCESS,
        classification_confidence="medium",
        clarification="Confirm whether this is a passenger vehicle or another goods type.",
    )

    grid_source = _build_review_grid_script("layout-refinements", [item])
    panel_html = to_xml(ItemDetailPanel("layout-refinements", 0, item, show_add_details=True))
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert "cellRenderer: NativeCheckboxRenderer" in grid_source
    assert "headerComponent: NativeCheckboxHeader" in grid_source
    assert "checkboxSelection: true" not in grid_source
    assert "headerCheckboxSelection: true" not in grid_source
    assert "minWidth: 128" in grid_source
    assert "event.api.refreshCells({ columns: ['select'], force: true })" in grid_source
    assert "window.reviewGridApi = params.api || window.reviewGridApi || null" in grid_source
    assert ".ag-header-cell-text" in css
    assert "white-space: nowrap !important;" in css
    assert "text-overflow: ellipsis !important;" in css
    assert ".vibe-batch-detail-action-footer" in css
    footer_rule = _css_rule(css, ".vibe-batch-detail-action-footer")
    assert "position: sticky !important;" in footer_rule
    assert "bottom: 0 !important;" in footer_rule
    assert "z-index: 10 !important;" in footer_rule
    add_details_rule = _css_rule(css, ".vibe-batch-add-details-alert")
    assert "background-color: #FFFFFF !important;" in add_details_rule
    assert "border: 1px solid #E2E8F0 !important;" in add_details_rule
    assert "background-color: #FEF9C3 !important;" not in add_details_rule
    assert "vibe-batch-detail-action-footer" in panel_html
    assert "hx-include=\"#add-details-form-layout-refinements-0\"" in panel_html
    assert "hx-post=\"/batch/item/layout-refinements/0/override\"" in panel_html
    assert panel_html.index("vibe-batch-detail-action-footer") > panel_html.index(
        "vibe-batch-add-details-alert"
    )
    assert "vibe-batch-action-warning-primary" not in panel_html


def test_detail_panel_progressive_disclosure_and_display_sanitization() -> None:
    """Alternatives and review reasons should be compact and human-readable."""

    set_lang("en")
    item_data = {
        "line_number": 1,
        "description": "Ford Fusion 2017 accidented vehicle",
        "taric_code": "8703249090",
        "origin_country": "",
        "invoice_value": 2100.0,
        "currency": "CAD",
        "status": "success",
        "classification_confidence": "medium",
        "missing_classification_attributes": [
            "Engine capacity (cc)",
            "Fuel type",
        ],
        "missing_information": [
            "partner_country",
            "country_of_origin",
            "country of origin is required for duty calculation",
            "valuation_data",
        ],
        "alternatives": [
            {
                "code": "8704311000",
                "description": "Motor vehicles for the transport of goods",
                "reason_rejected": (
                    "The model considered this goods-transport code because the invoice says "
                    "vehicle for export, but rejected it because the description identifies a "
                    "passenger Ford Fusion rather than a cargo vehicle with goods-transport design."
                ),
            },
            {
                "code": "8705900000",
                "description": "Special purpose motor vehicles",
                "reason_rejected": "Rejected because no special-purpose equipment is described.",
            }
        ],
    }

    panel_html = to_xml(ItemDetailPanel("progressive-disclosure", 0, item_data))
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert "vibe-detail-review-reason-list" not in panel_html
    assert "vibe-detail-review-reason-pill" not in panel_html
    decision_summary = panel_html.split('id="review-decision-summary"', 1)[1].split(
        "vibe-detail-tab-nav",
        1,
    )[0]
    reason_summary = decision_summary.split("Review Reasons", 1)[1].split("Origin", 1)[0]
    assert "Missing Fields" not in decision_summary
    assert "Country of origin is required for duty calculation" in reason_summary
    assert reason_summary.count("Country of origin") == 1
    assert "Partner country" not in reason_summary
    assert "Valuation data" not in reason_summary
    assert (
        '<span class="vibe-detail-review-reason-pill">Country of origin is required for duty calculation</span>'
        not in reason_summary
    )
    assert "vibe-detail-review-reason-detail" in reason_summary
    assert "vibe-detail-review-reason-detail-list" in reason_summary
    assert "list-disc pl-4 space-y-1 mt-2" in reason_summary
    assert "<ul" in reason_summary
    assert "<li" in reason_summary
    assert "vibe-detail-review-reason-stack" in reason_summary
    assert "country_of_origin" not in panel_html
    assert "Missing data" in panel_html
    assert "Engine capacity (cc)" in panel_html
    assert "Fuel type" in panel_html
    long_alt = panel_html.split("8704311000", 1)[1].split("8705900000", 1)[0]
    short_alt = panel_html.split("8705900000", 1)[1]
    assert "vibe-alt-reason-text is-clamped" in long_alt
    assert "vibe-alt-show-more" in long_alt
    assert "Show more" in panel_html
    assert "vibe-alt-show-more" not in short_alt
    assert "vibe-alt-reason-text is-clamped" not in short_alt
    assert "grid-template-columns: 140px minmax(0, 1fr)" in css
    reason_stack_rule = _css_rule(css, ".vibe-detail-review-reason-stack")
    reason_detail_rule = _css_rule(css, ".vibe-detail-review-reason-detail")
    assert "width: 100% !important;" in reason_stack_rule
    assert "color: #334155 !important;" in reason_detail_rule
    assert "font-size: 14px !important;" in reason_detail_rule
    assert ".vibe-detail-review-reason-detail-list" in css
    assert "-webkit-line-clamp: 2 !important;" in css
    assert ".vibe-alt-reason-text.is-clamped.is-expanded" in css


def test_decision_summary_splits_concatenated_review_reason_text() -> None:
    """Concatenated backend reason copy should become readable bullets."""

    set_lang("bg")
    item_data = {
        "line_number": 1,
        "description": "PVC INOVYN 267RD",
        "taric_code": "3904100090",
        "origin_country": "BE",
        "invoice_value": 20700.0,
        "currency": "EUR",
        "status": "success",
        "classification_confidence": "medium",
        "classification_candidate_confirmed": False,
        "missing_information": [
            (
                "Експертът трябва да одобри AI черновата\n"
                "Потвърдете класификацията: документните доказателства си противоречат."
            )
        ],
    }

    panel_html = to_xml(ItemDetailPanel("reason-list-bg", 0, item_data))
    decision_summary = panel_html.split('id="review-decision-summary"', 1)[1].split(
        "vibe-detail-tab-nav",
        1,
    )[0]

    assert "vibe-detail-review-reason-pill" not in decision_summary
    assert "vibe-detail-review-reason-detail-list" in decision_summary
    assert "Експертът трябва да одобри AI черновата</li>" in decision_summary
    assert (
        "Потвърдете класификацията: документните доказателства си противоречат.</li>"
        in decision_summary
    )
    assert "<p>Експертът трябва" not in decision_summary


def test_decision_summary_localizes_declarable_taric_reason_as_list_item() -> None:
    """Review reasons must render as localized list items without grey tags."""

    set_lang("bg")
    item_data = {
        "line_number": 1,
        "description": "PVC INOVYN 267RD",
        "taric_code": "3904100090",
        "origin_country": "BE",
        "invoice_value": 20700.0,
        "currency": "EUR",
        "status": "success",
        "classification_confidence": "medium",
        "missing_information": ["Declarable taric required"],
    }

    panel_html = to_xml(ItemDetailPanel("localized-review-reason", 0, item_data))
    decision_summary = panel_html.split('id="review-decision-summary"', 1)[1].split(
        "vibe-detail-tab-nav",
        1,
    )[0]

    assert "Изисква се декларируем ТАРИК" in decision_summary
    assert "Declarable taric required" not in decision_summary
    assert "vibe-detail-review-reason-detail-list" in decision_summary
    assert "vibe-detail-review-reason-pill" not in decision_summary
    assert "bg-slate-100" not in decision_summary


def test_decision_summary_hides_and_localizes_machine_blockers() -> None:
    """Decision Summary details should hide raw status codes and localize blockers."""

    item_data = {
        "line_number": 1,
        "description": "Ford Fusion 2017 accidented vehicle",
        "taric_code": "8703249090",
        "origin_country": "",
        "invoice_value": 2100.0,
        "currency": "CAD",
        "status": "success",
        "classification_confidence": "medium",
        "missing_information": [
            "origin evidence",
            "country of origin is required for duty calculation",
            (
                "REQUIRES_MORE_INFO: The valuation flow still needs explicit "
                "incoterm_named_place before a filing-ready customs value can "
                "be calculated."
            ),
            "confirmed duty rate is required before landed cost is final",
        ],
    }

    set_lang("en")
    en_html = to_xml(ItemDetailPanel("machine-blocker-copy", 0, item_data))
    en_summary = en_html.split('id="review-decision-summary"', 1)[1].split(
        "vibe-detail-tab-nav",
        1,
    )[0]
    assert "REQUIRES_MORE_INFO" not in en_summary
    assert "The valuation flow still needs" not in en_summary
    assert batch_routes.t("batch.valuation_incoterm_required_for_customs_value") in en_summary
    assert batch_routes.t("batch.duty_rate_required_before_landed_cost_final") in en_summary

    set_lang("bg")
    bg_html = to_xml(ItemDetailPanel("machine-blocker-copy-bg", 0, item_data))
    bg_summary = bg_html.split('id="review-decision-summary"', 1)[1].split(
        "vibe-detail-tab-nav",
        1,
    )[0]
    assert "REQUIRES_MORE_INFO" not in bg_summary
    assert "The valuation flow still needs" not in bg_summary
    assert batch_routes.t("batch.valuation_incoterm_required_for_customs_value") in bg_summary
    assert batch_routes.t("batch.duty_rate_required_before_landed_cost_final") in bg_summary


def test_provisional_valuation_inputs_have_persistent_labels() -> None:
    """Provisional valuation form should not rely on placeholders for meaning."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="Ford Fusion 2017 accidented vehicle",
        taric_code="8703249090",
        invoice_value=2100.0,
        currency="CAD",
        status=ItemStatus.SUCCESS,
        classification_confidence="high",
    )

    panel_html = to_xml(ItemDetailPanel("valuation-labels", 0, item))
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert "vibe-provisional-disclosure" in panel_html
    assert "Provisional value required" in panel_html
    assert "vibe-provisional-summary" in panel_html
    assert "vibe-provisional-form" in panel_html
    assert "open=" not in panel_html
    for label in [
        "Reason",
        "Adjustment Type",
        "Follow-up Date",
        "Min Value",
        "Max Value",
        "Currency",
        "Guarantee Required",
        "Guarantee Amount",
        "Supporting Evidence",
    ]:
        assert label in panel_html
    assert "vibe-review-field-label" in panel_html
    label_rule = _css_rule(css, ".vibe-review-field-label")
    assert "font-size: 12px !important;" in label_rule
    assert "font-weight: 500 !important;" in label_rule
    assert "color: #64748B !important;" in label_rule
    assert "text-transform: uppercase !important;" in label_rule
    assert 'placeholder="Min value"' not in panel_html
    assert 'placeholder="Currency"' not in panel_html


def test_packet_review_value_conflict_routes_to_inline_valuation_field() -> None:
    """Packet review value conflicts should appear next to the editable value field."""

    set_lang("bg")
    item = ProcessedLineItem(
        line_number=1,
        description="PVC INOVYN 267RD",
        taric_code="3904100090",
        invoice_value=20700.0,
        duty_amount=0.0,
        currency="EUR",
        origin_country="BE",
        status=ItemStatus.SUCCESS,
        classification_confidence="high",
    )
    issue = PacketReviewIssueCard(
        issue_id="value_disagreement:invoice.total_amount",
        severity=DocumentValidationSeverity.REVIEW_REQUIRED,
        field_key="invoice.total_amount",
        document="commercial_invoice.pdf",
        page_range=[1],
        message=(
            "value_disagreement: conflicting declaration values were extracted for "
            "invoice.total_amount: commercial_invoice.pdf#pages=1: 20.700,00 EUR; "
            "packing_list.pdf#pages=1: 18 KGS. Selected commercial_invoice evidence "
            "for invoice.total_amount; source priority starts with commercial_invoice."
        ),
        suggested_action="Review conflicting source documents and confirm the correct value.",
        evidence_snippets=["20.700,00 EUR", "18 KGS"],
        section=PacketReviewIssueSection.TOTALS,
    )
    packet_summary = PacketReviewSummary(
        status=PacketReviewStatus.NEEDS_REVIEW,
        validation_status=DocumentValidationStatus.REVIEW_REQUIRED,
        can_process=True,
        issue_count=1,
        review_issue_count=1,
        issues=[issue],
        issue_sections=[
            PacketReviewIssueSectionSummary(
                section=PacketReviewIssueSection.TOTALS,
                issue_count=1,
                issues=[issue],
            )
        ],
    )

    panel_html = to_xml(
        ItemDetailPanel(
            "packet-conflict",
            0,
            item,
            active_tab="valuation",
            packet_review_summary=packet_summary,
        )
    )

    assert "vibe-packet-conflict-field" in panel_html
    assert "Разминаване в документите" in panel_html
    assert "vibe-packet-conflict-source-summary" in panel_html
    assert 'data-packet-conflict-field="invoice.total_amount"' in panel_html
    assert 'data-packet-conflict-control="invoice_value"' in panel_html
    assert 'data-packet-conflict-value="20700"' in panel_html
    assert "commercial_invoice.pdf#pages=1" in panel_html
    assert "packing_list.pdf#pages=1" in panel_html
    assert 'id="resolved-packet-conflict-fields-packet-conflict-0"' in panel_html

    item.packet_conflict_resolved_fields = ["invoice.total_amount"]
    resolved_html = to_xml(
        ItemDetailPanel(
            "packet-conflict",
            0,
            item,
            active_tab="valuation",
            packet_review_summary=packet_summary,
        )
    )
    assert "vibe-packet-conflict-field" not in resolved_html
    assert "Разминаване в документите" not in resolved_html


def test_packet_review_pills_wire_to_grid_filter_metadata() -> None:
    """Step 3 packet issue pills should be clickable table filters."""

    set_lang("bg")
    item = _job().items[0]
    issue = PacketReviewIssueCard(
        issue_id="missing_fact:invoice.invoice_number",
        severity=DocumentValidationSeverity.REVIEW_REQUIRED,
        field_key="invoice.invoice_number",
        document="commercial_invoice.pdf",
        page_range=[1],
        message="Invoice number needs reviewer confirmation.",
        suggested_action="Confirm the invoice number.",
        section=PacketReviewIssueSection.INVOICE_FACTS,
    )
    packet_summary = PacketReviewSummary(
        status=PacketReviewStatus.NEEDS_REVIEW,
        validation_status=DocumentValidationStatus.REVIEW_REQUIRED,
        can_process=True,
        issue_count=1,
        review_issue_count=1,
        issues=[issue],
        issue_sections=[
            PacketReviewIssueSectionSummary(
                section=PacketReviewIssueSection.INVOICE_FACTS,
                issue_count=1,
                issues=[issue],
            )
        ],
    )
    job = BatchJob(
        job_id="packet-filter-grid",
        status=JobStatus.COMPLETE,
        total_items=1,
        processed_items=1,
        items=[item],
        packet_review_summary=packet_summary,
    )

    html = to_xml(ProgressiveReviewTable(job.job_id, job))

    assert "Данни по фактура" in html
    assert "vibe-packet-review-pill" in html
    assert "flex flex-wrap items-center gap-3 py-4" in html
    assert 'data-packet-filter-section="invoice_facts"' in html
    assert "toggleBatchPacketIssueFilter" in html
    assert "isExternalFilterPresent" in html
    assert "doesExternalFilterPass" in html
    assert '"packet_review_sections": ["invoice_facts"]' in html


def test_value_tab_localizes_backend_strings_and_uses_progressive_disclosure() -> None:
    """Value tab should avoid backend English and keep provisional valuation collapsed."""

    set_lang("bg")
    item = _job().items[0].model_copy(deep=True)
    item.approved = True
    item.duty_rate = None
    item.duty_amount = None
    item_data = item.model_dump(mode="python")
    item_data["valuation_cascade_review"] = {
        "selected_method_code": "A",
        "selected_method": "Transaction Value",
        "methods": [
            {
                "method_code": "A",
                "method_name": "Transaction Value",
                "article": "UCC Article 70",
                "status": "selected",
            },
            {
                "method_code": "B",
                "method_name": "Identical Goods",
                "article": "UCC Article 74(2)(a)",
                "status": "not_applicable",
            },
            {
                "method_code": "F",
                "method_name": "Fall-back / Reasonable Means",
                "article": "UCC Article 74(3)",
                "status": "skipped",
            },
        ],
        "currency_rate": {
            "status": "missing",
            "note": "Non-EUR invoice requires an exchange rate for valuation review.",
        },
        "incoterm": {
            "logic": "Named-place coverage is reviewed to confirm freight and insurance reach the EU border.",
        },
        "related_party": {
            "status": "not_applicable",
            "note": "No related-party relationship was identified.",
        },
        "additions": [
            {
                "label": "Assists, tooling, materials, or design work",
                "status": "needs_review",
                "amount": 0,
                "currency": "CAD",
            }
        ],
    }

    panel_html = to_xml(ItemDetailPanel("value-bg", 0, item_data, active_tab="valuation"))
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert "Confirm valuation" not in panel_html
    assert "Чернова на митническата стойност" in panel_html
    assert "vibe-batch-action-approve" in panel_html
    assert "Метод A - стойност на сделката" in panel_html
    assert "— Неприложимо" in panel_html
    assert "— Пропуснато" in panel_html
    assert "Липсва" in panel_html
    assert "Изисква преглед" in panel_html
    assert "Съдействия, инструменти, материали или проектантска работа" in panel_html
    assert "Изисква се временна стойност" in panel_html
    assert "vibe-provisional-disclosure" in panel_html
    assert "vibe-detail-kv-row-stack" in panel_html
    for leaked_text in [
        "Method A - Transaction Value",
        "Not Applicable",
        "Skipped",
        "Needs Review",
        "Assists, tooling",
        "Unknown adjustment",
        "dd-----yyyy",
    ]:
        assert leaked_text not in panel_html

    approved_rule = _css_rule(css, ".vibe-batch-action-approved")
    valuation_input_rule = _css_rule(
        css,
        ".vibe-domain-override-valuation input.vibe-override-input",
    )
    assert "background: #2563EB !important;" in approved_rule
    assert "color: #FFFFFF !important;" in approved_rule
    assert "height: 40px !important;" in valuation_input_rule
    assert 'placeholder="Guarantee amount"' not in panel_html


def test_value_tab_makes_adjustments_editable_with_source_badges_and_fallback_help() -> None:
    """Fallback estimates should be editable, sourced, and visibly review-only."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="PVC INOVYN 267RD",
        taric_code="3904100090",
        origin_country="BE",
        invoice_value=20700.0,
        customs_value=20762.10,
        duty_amount=0.0,
        currency="EUR",
        incoterm="FCA",
        status=ItemStatus.SUCCESS,
        classification_confidence="high",
        valuation_cascade_review={
            "selected_method_code": "A",
            "selected_method": "Transaction Value",
            "additions": [
                {
                    "key": "transport_to_border",
                    "label": "Transport to EU border",
                    "category": "addition",
                    "article": "UCC Article 71",
                    "status": "missing",
                    "source": "missing",
                    "amount": 0,
                    "currency": "EUR",
                },
                {
                    "key": "insurance",
                    "label": "Insurance to EU border",
                    "category": "addition",
                    "article": "UCC Article 71",
                    "status": "needs_review",
                    "source": "fallback_estimate",
                    "source_state": "fallback_estimate",
                    "amount": "62.10",
                    "currency": "EUR",
                    "note": (
                        "No insurance amount was found in uploaded documents. "
                        "20,700.00 EUR × 0.3% = 62.10 EUR."
                    ),
                },
                {
                    "key": "assists",
                    "label": "Assists, tooling, materials, or design work",
                    "category": "addition",
                    "article": "UCC Article 71",
                    "status": "needs_review",
                    "source": "manual condition check",
                    "amount": 0,
                    "currency": "EUR",
                },
                {
                    "key": "royalties",
                    "label": "Royalties and licence fees",
                    "category": "addition",
                    "article": "UCC Article 71",
                    "status": "needs_review",
                    "source": "manual condition check",
                    "amount": 0,
                    "currency": "EUR",
                },
            ],
            "deductions": [
                {
                    "key": "transport_internal_eu",
                    "label": "Transport after EU entry",
                    "category": "deduction",
                    "article": "UCC Article 72",
                    "status": "not_applicable",
                    "source": "not_applicable",
                    "amount": 0,
                    "currency": "EUR",
                }
            ],
            "incoterm": {
                "incoterm": "FCA",
                "logic": "Freight to the EU border and insurance are includable additions.",
                "insurance_estimated": True,
                "review_required": True,
            },
        },
    )

    panel_html = to_xml(ItemDetailPanel("valuation-adjustments", 0, item, active_tab="valuation"))
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert "vibe-valuation-adjustment-row" in panel_html
    assert 'name="valuation_addition_transport_to_border"' in panel_html
    assert 'name="valuation_addition_insurance"' in panel_html
    assert 'name="valuation_addition_assists"' in panel_html
    assert 'name="valuation_addition_royalties"' in panel_html
    assert 'name="valuation_deduction_transport_internal_eu"' in panel_html
    assert 'data-valuation-source-state="fallback_estimate"' in panel_html
    assert "Fallback estimate" in panel_html
    assert "No insurance amount was found in uploaded documents" in panel_html
    assert "not extracted evidence" in panel_html
    assert "20,700.00 EUR × 0.3% = 62.10 EUR" in panel_html
    assert "replace it with the actual insurance cost" in panel_html
    assert "vibe-valuation-estimate-info" in panel_html
    assert re.search(
        r'class="vibe-valuation-estimate-info"[^>]*title="[^"]*No insurance amount was found',
        panel_html,
    )
    assert "</i>No insurance amount was found" not in panel_html
    row_rule = _css_rule(css, ".vibe-valuation-adjustment-row")
    name_rule = _css_rule(css, ".vibe-valuation-adjustment-name")
    assert "display: flex !important;" in row_rule
    assert "flex-wrap: nowrap !important;" in row_rule
    assert "overflow: hidden !important;" in row_rule
    assert "min-width: 112px !important;" in name_rule
    assert "vibe-batch-action-approve" in panel_html
    approve_match = re.search(
        r'<button[^>]*id="approve-item-valuation-adjustments-0"[^>]*>',
        panel_html,
    )
    assert approve_match is not None
    assert "disabled" in approve_match.group(0)


def test_value_adjustment_labels_and_badges_localize_in_bulgarian() -> None:
    """Valuation adjustment rows should not leak English labels or badge text in BG."""

    set_lang("bg")
    item = ProcessedLineItem(
        line_number=1,
        description="PVC INOVYN 267RD",
        taric_code="3904100090",
        origin_country="BE",
        invoice_value=20700.0,
        currency="EUR",
        status=ItemStatus.SUCCESS,
        classification_confidence="high",
        valuation_cascade_review={
            "selected_method_code": "A",
            "selected_method": "Transaction Value",
            "additions": [
                {
                    "key": "transport_to_border",
                    "label": "Transport to EU border",
                    "category": "addition",
                    "article": "UCC Article 71",
                    "status": "missing",
                    "source": "missing",
                    "amount": 0,
                    "currency": "EUR",
                },
                {
                    "key": "insurance",
                    "label": "Insurance to EU border",
                    "category": "addition",
                    "article": "UCC Article 71",
                    "status": "needs_review",
                    "source": "fallback_estimate",
                    "source_state": "fallback_estimate",
                    "amount": "62.10",
                    "currency": "EUR",
                },
                {
                    "key": "brokerage",
                    "label": "Brokerage fees",
                    "category": "addition",
                    "article": "UCC Article 71",
                    "status": "not_applicable",
                    "source": "not_applicable",
                    "amount": 0,
                    "currency": "EUR",
                },
            ],
            "deductions": [
                {
                    "key": "buying_commissions",
                    "label": "Buying commissions",
                    "category": "deduction",
                    "article": "UCC Article 72",
                    "status": "not_applicable",
                    "source": "not_applicable",
                    "amount": 0,
                    "currency": "EUR",
                }
            ],
        },
    )

    panel_html = to_xml(ItemDetailPanel("valuation-bg-adjustments", 0, item, active_tab="valuation"))

    assert "Транспорт до границата на ЕС" in panel_html
    assert "Застраховка до границата на ЕС" in panel_html
    assert "Брокерски такси" in panel_html
    assert "Комисиони за покупка" in panel_html
    assert "Липсва" in panel_html
    assert "Неприложимо" in panel_html
    assert "Прогнозна оценка" in panel_html
    assert "Transport to EU border" not in panel_html
    assert "Insurance to EU border" not in panel_html
    assert "Brokerage fees" not in panel_html
    assert ">Missing<" not in panel_html
    assert ">Not applicable<" not in panel_html


def test_valuation_adjustment_override_preserves_estimate_audit_and_recalculates() -> None:
    """Reviewer edits to fallback valuation rows become audited overrides."""

    from app.main import _apply_valuation_adjustment_overrides

    item = ProcessedLineItem(
        line_number=1,
        description="PVC INOVYN 267RD",
        taric_code="3904100090",
        origin_country="BE",
        invoice_value=20700.0,
        currency="EUR",
        duty_rate=6.5,
        status=ItemStatus.SUCCESS,
        valuation_cascade_review={
            "selected_method_code": "A",
            "selected_method": "Transaction value",
            "incoterm": {"incoterm": "FCA", "review_required": True},
            "additions": [
                {
                    "key": "transport_to_border",
                    "label": "Transport to EU border",
                    "category": "addition",
                    "article": "UCC Art. 71(1)(e)",
                    "amount": Decimal("0"),
                    "currency": "EUR",
                    "status": "missing",
                    "source": "missing",
                    "source_state": "missing",
                },
                {
                    "key": "insurance",
                    "label": "Insurance to EU border",
                    "category": "addition",
                    "article": "UCC Art. 71(1)(e)",
                    "amount": Decimal("62.10"),
                    "currency": "EUR",
                    "status": "needs_review",
                    "source": "estimate",
                    "source_state": "fallback_estimate",
                },
            ],
        },
    )

    changed = _apply_valuation_adjustment_overrides(
        item,
        {"valuation_addition_insurance": "75.00"},
        reviewer_identity="reviewer-test",
        target_row_index=0,
    )

    assert changed is True
    assert item.customs_value == 20775.0
    assert item.duty_amount == 1350.38
    assert item.valuation_cascade_review is not None
    insurance = item.valuation_cascade_review.additions[1]
    assert insurance.amount == Decimal("75.00")
    assert insurance.source_state == "reviewer_override"
    assert insurance.status == "present"
    assert len(item.valuation_override_records) == 1
    record = item.valuation_override_records[0]
    assert record.old_value == "62.10 EUR (fallback_estimate)"
    assert record.new_value == "75.00 EUR (reviewer_override)"


def test_valuation_adjustment_save_confirms_unchanged_extracted_freight() -> None:
    """Saving a prefilled review amount confirms it without forcing a fake edit."""

    from app.main import _apply_valuation_adjustment_overrides

    item = ProcessedLineItem(
        line_number=1,
        description="PVC INOVYN 267RC",
        taric_code="3904220090",
        origin_country="BE",
        invoice_value=20250.0,
        currency="EUR",
        duty_rate=0.0,
        status=ItemStatus.SUCCESS,
        valuation_cascade_review={
            "selected_method_code": "A",
            "selected_method": "Transaction value",
            "incoterm": {"incoterm": "FCA", "review_required": True},
            "additions": [
                {
                    "key": "transport_to_border",
                    "label": "Transport to EU border",
                    "category": "addition",
                    "article": "UCC Art. 71(1)(e)",
                    "amount": Decimal("1250.00"),
                    "currency": "EUR",
                    "status": "needs_review",
                    "source": "freight-forwarding-invoice.pdf:valuation.freight_amount",
                    "source_state": "document_extracted",
                }
            ],
        },
    )

    changed = _apply_valuation_adjustment_overrides(
        item,
        {"valuation_addition_transport_to_border": "1250.00"},
        reviewer_identity="reviewer-test",
        target_row_index=0,
    )

    assert changed is True
    assert item.customs_value == 21500.0
    assert item.duty_amount == 0.0
    assert item.valuation_cascade_review is not None
    freight = item.valuation_cascade_review.additions[0]
    assert freight.amount == Decimal("1250.00")
    assert freight.status == "present"
    assert freight.source_state == "reviewer_override"
    assert len(item.valuation_override_records) == 1
    record = item.valuation_override_records[0]
    assert record.old_value == "1250.00 EUR (document_extracted)"
    assert record.new_value == "1250.00 EUR (reviewer_override)"
    assert record.reviewer_identity == "reviewer-test"
    assert record.recalculation_status == "completed"


def test_progressive_review_table_processing_script_renders_progress_placeholders() -> None:
    """Processing table script should keep JS placeholders out of Python f-string scope."""

    set_lang("en")
    job = BatchJob(
        job_id="batch-processing",
        status=JobStatus.PROCESSING,
        total_items=4,
        processed_items=1,
        items=[
            ProcessedLineItem(
                line_number=1,
                description="Ford Fusion 2017 Accidented Vehicle for Export",
                invoice_value=2100.0,
                currency="CAD",
                status=ItemStatus.SUCCESS,
            )
        ],
    )

    html = to_xml(ProgressiveReviewTable("batch-processing", job))

    assert "new EventSource(`/batch/stream/${jobId}?cursor=${lastItemCursor}`)" in html
    assert ".replace('{processed}', processed)" in html
    assert ".replace('{total}', total)" in html


def test_pending_progressive_rows_render_processing_not_ready() -> None:
    """Pending rows should not look ready while batch classification is still loading."""

    set_lang("en")
    pending_item = ProcessedLineItem(
        line_number=1,
        description="Ford Fusion 2017 Accidented Vehicle for Export",
        invoice_value=2100.0,
        currency="CAD",
        status=ItemStatus.PENDING,
    )

    script = _build_review_grid_script("pending-status", [pending_item], is_progressive=True)
    job = BatchJob(
        job_id="pending-status",
        status=JobStatus.PROCESSING,
        total_items=1,
        processed_items=0,
        items=[pending_item],
    )
    html = to_xml(ProgressiveReviewTable("pending-status", job))
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert '"workflow_key": "processing"' in script
    assert '"workflow_label": "Processing"' in script
    assert '"approval_blocked": true' in script
    assert '"review_reason_summary": "Processing"' in script
    assert '"workflow_key": "ready"' not in script
    assert "workflow_processing" in html
    assert "processingItemStatus(item)" in html
    assert ".batch-review-workflow-processing" in css
    assert "background: #F1F5F9 !important;" in css
    assert "color: #64748B !important;" in css


def test_progressive_review_loading_state_uses_full_width_table_header() -> None:
    """Processing progress and placeholders should not steal table width."""

    set_lang("en")
    items = [
        ProcessedLineItem(
            line_number=idx + 1,
            description=f"Ford Fusion 2017 Accidented Vehicle line {idx + 1}",
            invoice_value=2100.0 + (idx * 100),
            currency="CAD",
            status=ItemStatus.PENDING,
        )
        for idx in range(4)
    ]
    job = BatchJob(
        job_id="progressive-loading-layout",
        status=JobStatus.PROCESSING,
        total_items=4,
        processed_items=0,
        items=items,
    )

    html = to_xml(ProgressiveReviewTable(job.job_id, job))
    grid_source = _build_review_grid_script(job.job_id, items, is_progressive=True)
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert html.index('id="review-table-header"') < html.index(
        'class="vibe-batch-review-layout"'
    )
    layout_start = html.index('class="vibe-batch-review-layout"')
    table_start = html.index('class="vibe-batch-table-col"')
    assert "vibe-review-progress-panel" not in html[layout_start:table_start]

    confidence_column = grid_source.split("field: 'classification_confidence'", 1)[1].split(
        "field: 'origin_country'",
        1,
    )[0]
    duty_column = grid_source.split("field: 'duty_amount_display'", 1)[1].split(
        "const rowData",
        1,
    )[0]
    assert '"classification_confidence": "pending"' in grid_source
    assert "if (isProcessingRow(params)) return skeleton('w-confidence');" in confidence_column
    assert "skeleton('w-duty')" in duty_column

    progress_copy_rule = _css_rule(css, ".vibe-review-progress-copy {")
    code_skeleton_rule = _css_rule(css, ".batch-review-cell-skeleton.w-code")
    numeric_skeleton_rule = _css_rule(
        css,
        ".ag-grid-container .ag-theme-alpine .ag-cell.cell-numeric .batch-review-cell-skeleton",
    )
    duty_skeleton_rule = _css_rule(
        css,
        ".ag-grid-container .ag-theme-alpine .batch-review-duty-cell .batch-review-cell-skeleton.w-duty",
    )
    assert "justify-content: flex-start !important;" in progress_copy_rule
    assert "text-align: left !important;" in progress_copy_rule
    assert "animation: vibe-skeleton-shimmer 1.4s ease-in-out infinite !important;" in css
    assert (
        "background: linear-gradient(90deg, #CBD5E1 0%, #F1F5F9 50%, #CBD5E1 100%) !important;"
        in css
    )
    assert "width: 96px !important;" in code_skeleton_rule
    assert ".batch-review-cell-skeleton.w-confidence" in css
    assert ".batch-review-cell-skeleton.w-duty" in css
    assert "margin-left: auto !important;" in numeric_skeleton_rule
    duty_cell_rule = _css_rule(
        css,
        ".ag-grid-container .ag-theme-alpine .ag-cell.batch-review-duty-cell {",
    )
    assert "align-items: center !important;" in duty_cell_rule
    assert "display: flex !important;" in duty_cell_rule
    assert "justify-content: flex-end !important;" in duty_cell_rule
    assert "margin-right: auto !important;" in duty_skeleton_rule


def test_standalone_review_status_keeps_classification_grid_visible() -> None:
    """The direct status route must not collapse its classified rows to zero height."""

    set_lang("en")
    html = to_xml(ProgressiveReviewTable("standalone-review", _job()))
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")
    main_source = (ROOT_DIR / "app" / "main.py").read_text(encoding="utf-8")

    assert html.startswith('<div id="review-table-container"')
    assert 'id="review-ag-grid"' in html
    assert '"taric_code": "2204.21.78"' in html
    assert '"origin_country": "CA"' in html
    assert "'/batch/item/standalone-review/' + event.data.idx + '/detail'" in html
    assert "event.data.details_available === false" not in html
    standalone_rule = _css_rule(css, "body > .review-table-card {")
    assert "min-height: calc(100dvh - 56px) !important;" in standalone_rule
    assert '/assets/custom.css?v=3.8' in main_source


def test_classification_detail_card_localizes_and_tracks_manual_override() -> None:
    """Classification card should avoid raw backend strings and show manual audit state."""

    set_lang("bg")
    item_data: dict[str, object] = {
        "line_number": 1,
        "description": "Ford Fusion 2017 Accidented Vehicle for Export",
        "taric_code": "8703239000",
        "invoice_value": 2100.0,
        "currency": "CAD",
        "origin_country": "",
        "duty_amount": None,
        "status": "success",
        "classification_confidence": "medium",
        "classification_candidate_confirmed": False,
        "missing_information": [
            "clarification_needed",
            "value_missing",
            "partner country",
            "country of origin",
            "Country of origin is required for duty calculation",
        ],
        "classification_workbench": {
            "confidence": "medium",
            "confidence_explanation": {
                "source": "mixed",
                "calibrated_meaning": (
                    "Evidence supports a likely answer, but one or more material "
                    "facts should be reviewed."
                ),
                "explanation": (
                    "The classification is based on the description 'Ford Fusion 2017'. "
                    "The exact engine displacement is not provided."
                ),
                "downgrade_reasons": [],
            },
            "candidates": [
                {
                    "rank": 1,
                    "taric_code": "8703239000",
                    "description": "Motor vehicles with spark-ignition engine",
                    "source": "model_primary",
                    "reasoning": (
                        "Used\nThe item is a motor vehicle designed for the "
                        "transport of persons."
                    ),
                    "selected": True,
                }
            ],
        },
    }
    manual_item: dict[str, object] = {
        "line_number": 1,
        "description": "Ford Fusion 2017 Accidented Vehicle for Export",
        "taric_code": "8703239000",
        "invoice_value": 2100.0,
        "currency": "CAD",
        "origin_country": "CA",
        "duty_amount": 0.0,
        "status": "success",
        "classification_confidence": "medium",
        "classification_candidate_confirmed": True,
        "user_edited": True,
        "classification_workbench": {
            "confidence": "medium",
            "confidence_explanation": {
                "source": "reviewer",
                "calibrated_meaning": (
                    "Expert manually entered this classification code."
                ),
                "explanation": (
                    "The reviewer overrode model suggestions after checking the "
                    "entered TARIC code."
                ),
                "downgrade_reasons": [],
            },
            "candidates": [
                {
                    "rank": 1,
                    "taric_code": "8703239000",
                    "description": "Used passenger motor vehicle",
                    "source": "model_primary",
                    "reasoning": "Reviewer selected this code.",
                    "selected": True,
                },
                {
                    "rank": 2,
                    "taric_code": "8704311000",
                    "description": "Goods transport vehicle",
                    "source": "model_alternative",
                    "reasoning": "Rejected model alternative.",
                    "selected": False,
                },
            ],
        },
    }

    panel_html = to_xml(ItemDetailPanel("classification-feedback", 0, item_data))
    manual_panel_html = to_xml(ItemDetailPanel("classification-feedback", 0, manual_item))
    manual_row = review_grid_row_payload(0, manual_item)
    grid_script = _build_review_grid_script("classification-feedback", [manual_item])
    override_script = to_xml(_manual_override_script("classification-feedback", 0))
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert "Mixed" not in panel_html
    assert "vibe-confidence-help" in panel_html
    assert "Evidence supports a likely answer" not in panel_html
    assert "Доказателствата подкрепят вероятен отговор" in panel_html
    assert "Приложена логика" in panel_html
    assert ">Used" not in panel_html
    assert "vibe-classification-regulatory-block" in panel_html
    assert "margin-top: 16px !important;" in _css_rule(
        css,
        ".vibe-batch-detail-panel .vibe-classification-regulatory-block",
    )

    assert "Ръчно въведен" in manual_panel_html
    assert "Аудит на действието" not in manual_panel_html
    assert "vibe-confidence-help" in manual_panel_html
    assert "Значение на увереността" not in manual_panel_html
    assert "Запазването ще преизчисли митото и регулациите." in manual_panel_html
    assert "8704311000" not in manual_panel_html
    assert "Отхвърлени AI предложения" not in manual_panel_html
    assert "vibe-confidence-help" in manual_panel_html
    assert "vibe-confidence-source-row" not in manual_panel_html
    assert "vibe-confidence-code-token" not in manual_panel_html
    assert ".vibe-confidence-code-token" in css
    assert manual_row["classification_confidence"] == "manual"
    assert "getRowId: function(params) { return params.data.idx.toString(); }" in grid_script
    assert "manualEntry" in grid_script
    assert "classificationCodeDisplay(taricCodeRaw)" in override_script
    assert "taric_code: ''," not in override_script
    assert "batch-review-confidence-manual" in css
    legal_list_item_rule = _css_rule(css, ".vibe-legal-context-list li")
    assert "margin-bottom: 8px !important;" in legal_list_item_rule


def test_review_values_preserve_invoice_currency_and_eur_duty() -> None:
    """Invoice values display source currency while customs amounts stay EUR."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="Артикул 1",
        taric_code="0805900020",
        origin_country="TR",
        invoice_value=2340.0,
        currency="BGN",
        customs_value=1196.42,
        duty_amount=28.08,
        status=ItemStatus.SUCCESS,
        classification_confidence="medium",
    )

    script = _build_review_grid_script("currency-display", [item])
    panel_html = to_xml(ItemDetailPanel("currency-display", 0, item))

    assert "2,340.00 BGN" in script
    assert "\\u20ac 28.08" in script
    assert "2,340.00 BGN" in panel_html
    assert "€ 1,196.42" in panel_html
    assert "€ 28.08" in panel_html


def test_origin_tab_filters_domain_leaks_and_exposes_exception_workflows() -> None:
    """Origin details should stay origin-scoped and support proof/risk workflows."""

    set_lang("bg")
    item_data: dict[str, object] = {
        "line_number": 1,
        "description": "Ford Fusion 2017 Accidented Vehicle for Export",
        "taric_code": "8703239000",
        "origin_country": "CZ",
        "invoice_value": 2100.0,
        "currency": "CAD",
        "status": "success",
        "classification_confidence": "medium",
        "classification_candidate_confirmed": True,
        "origin_flow_status": "review_required",
        "origin_reasoning": (
            "Partner country (origin) is required to determine the applicable agreement."
        ),
        "requires_proof_review": True,
        "required_documents": ["Statement on origin"],
        "missing_information": [
            "country_of_origin",
            "Country of origin is required for duty calculation",
            "origin evidence",
            "Incoterm named place",
            "Duty rate",
            "Необходимо е място по Incoterm, преди митническата стойност да бъде финализирана.",
            "Необходима е потвърдена митническа ставка, преди крайната стойност да бъде финална.",
        ],
        "origin_evidence": [
            "Claimed origin country: CZ",
            "Country of dispatch: CA",
            "Exporter country: CA",
        ],
        "origin_citations": [
            {
                "title": "Origin citation",
                "source_family": "origin_treaty",
                "legal_weight": "binding_law",
                "citation_anchor": "inv_1.pdf",
                "excerpt": "inv_1.pdf",
            },
            {
                "title": "Origin citation",
                "source_family": "origin_treaty",
                "legal_weight": "binding_law",
                "citation_anchor": "inv_1.pdf",
                "excerpt": "inv_1.pdf",
            },
        ],
    }

    html = to_xml(ItemDetailPanel("origin-workflow", 0, item_data))
    origin_tab = html.split("vibe-detail-tab-panel-origin", 1)[1].split(
        "vibe-detail-tab-panel-valuation",
        1,
    )[0]
    script = to_xml(_manual_override_script("origin-workflow", 0))
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert "Incoterm named place" not in origin_tab
    assert "Duty rate" not in origin_tab
    assert "митническата стойност" not in origin_tab
    assert "митническа ставка" not in origin_tab
    assert "Държава на произход</li>" not in origin_tab
    assert "Доказателство за произход" in origin_tab
    assert origin_tab.count("inv_1.pdf") == 1
    assert "source-citation-card" not in origin_tab
    assert "Документи за произход" in origin_tab
    assert "Качи доказателство за произход" in origin_tab
    assert "Само този артикул" in origin_tab
    assert "Всички артикули без доказателство" in origin_tab
    assert "Одобри с резерви" in html
    assert "поемам отговорност" in html
    assert "setTimeout" in script
    assert "Времето за изчакване изтече" in script
    assert "Приложи" in script and "за всички" in script
    assert ".vibe-batch-origin-toast" in css
    assert ".vibe-origin-modal-card" in css


def test_origin_feedback_loop_polish_uses_localized_controls_and_status_feedback() -> None:
    """Origin upload/apply/approve controls should not create dead-end states."""

    set_lang("bg")
    item_data: dict[str, object] = {
        "line_number": 1,
        "description": "Ford Fusion 2017 Accidented Vehicle for Export",
        "taric_code": "8703239000",
        "origin_country": "",
        "invoice_value": 2100.0,
        "currency": "CAD",
        "status": "success",
        "classification_confidence": "medium",
        "classification_candidate_confirmed": True,
        "origin_flow_status": "review_required",
        "origin_reasoning": (
            "Partner country (origin) is required to determine the applicable agreement."
        ),
        "requires_proof_review": True,
        "missing_information": [
            "partner_country",
            "country_of_origin",
            "origin evidence",
        ],
        "origin_evidence": [
            "Country of dispatch: CA",
            "Exporter country: CA",
            "Direct transport hint: Canada → Burgas",
            "BOM component: Ford Fusion 2017 value 2,100.00 CAD",
        ],
        "origin_citations": ["inv_1.pdf"],
    }

    html = to_xml(ItemDetailPanel("origin-polish", 0, item_data))
    origin_tab = html.split("vibe-detail-tab-panel-origin", 1)[1].split(
        "vibe-detail-tab-panel-valuation",
        1,
    )[0]
    override_script = to_xml(_manual_override_script("origin-polish", 0))
    tab_script = to_xml(_detail_tabs_script("origin-polish", 0))
    active_origin_html = to_xml(
        ItemDetailPanel("origin-polish", 0, item_data, active_tab="origin")
    )
    banner = to_xml(batch_routes.OriginBulkApplyBanner("origin-polish", 0, "CA", 3))
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")
    classification_button = html.split('data-detail-tab="classification"', 1)[1].split(
        "</button>",
        1,
    )[0]
    origin_button = html.split('data-detail-tab="origin"', 1)[1].split(
        "</button>",
        1,
    )[0]

    assert "is-active" in classification_button
    assert "is-active" not in origin_button
    assert 'name="active_tab"' in html
    assert 'value="classification"' in html
    assert 'value="origin"' in active_origin_html
    assert "detail-inline-action-bar-origin-polish-0" in active_origin_html
    assert "active-tab-origin-polish-0" in tab_script
    assert "activeInput.value = tab" in tab_script
    assert "function isOriginOnlyChange()" in override_script
    assert "if (isOriginOnlyChange())" in override_script
    assert "nextWorkflowKey" in override_script
    assert "vibe-origin-assessment-content" in origin_tab
    assert "Partner country (origin)" not in origin_tab
    assert "Държава на изпращане: CA" in origin_tab
    assert "Държава на износителя: CA" in origin_tab
    assert "Компонент от BOM:" in origin_tab
    assert "vibe-origin-list" in origin_tab
    assert "Избери файл" in origin_tab
    assert "Няма избран файл" in origin_tab
    assert "Анализиране на документа" in origin_tab
    assert "data-batch-loading-button" in html
    assert "vibe-origin-risk-popover" in html
    assert "origin-risk-submit-origin-polish-0" in html
    assert "vibe-batch-origin-toast" in banner
    assert 'id="detail-inline-action-bar-origin-polish-0"' in banner
    assert "batch-inline-action-bar" not in banner
    assert "#EFF6FF" in css
    assert "#2563EB" in css
    assert "white-space: nowrap" in css
    assert ".vibe-origin-risk-popover" in css
    toast_rule = _css_rule(css, ".vibe-batch-origin-toast")
    toast_message_rule = _css_rule(css, ".vibe-batch-origin-toast-message")
    toast_copy_rule = _css_rule(css, ".vibe-batch-origin-toast-copy")
    toast_actions_rule = _css_rule(css, ".vibe-batch-origin-toast-actions")
    assert "flex-direction: row !important;" in toast_rule
    assert "color: #1E293B !important;" in toast_rule
    assert "flex: 1 1 0% !important;" in toast_message_rule
    assert "max-width: none !important;" in toast_copy_rule
    assert "color: #1E293B !important;" in toast_copy_rule
    assert "flex: 0 0 auto !important;" in toast_actions_rule
    assert "Още 3 реда без произход" in banner
    assert "Времето за изчакване изтече" in override_script
    assert "15000" in override_script


def test_numeric_grid_cells_preserve_ag_grid_column_widths() -> None:
    """Numeric cells must not override AG Grid inline widths and overlap columns."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="Ford Fusion 2017 Accidented Vehicle for Export",
        taric_code="8703239000",
        invoice_value=2100.0,
        customs_value=2150.0,
        currency="CAD",
        duty_rate=5.0,
        duty_amount=0.0,
        status=ItemStatus.SUCCESS,
        classification_confidence="medium",
    )

    grid_source = _build_review_grid_script("numeric-widths", [item])
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    value_column = grid_source.split("field: 'customs_value_display'", 1)[1].split(
        "field: 'duty_rate_display'",
        1,
    )[0]
    duty_rate_column = grid_source.split("field: 'duty_rate_display'", 1)[1].split(
        "field: 'duty_amount_display'",
        1,
    )[0]
    duty_column = grid_source.split("field: 'duty_amount_display'", 1)[1].split(
        "const rowData",
        1,
    )[0]
    numeric_cell_rule = _css_rule(
        css,
        ".ag-grid-container .ag-theme-alpine .ag-cell.cell-numeric {",
    )
    numeric_value_rule = _css_rule(
        css,
        ".ag-grid-container .ag-theme-alpine .ag-cell.cell-numeric .ag-cell-value",
    )

    assert "\\u20ac 2,150.00" in grid_source
    assert "5.00%" in grid_source
    assert "minWidth: 160" in value_column
    assert "minWidth: 96" in duty_rate_column
    assert "minWidth: 128" in duty_column
    assert "autoSizeFinancialColumns" in grid_source
    assert "api.autoSizeColumns(['customs_value_display', 'duty_rate_display', 'duty_amount_display'], false)" in grid_source
    assert "onFirstDataRendered: function(params)" in grid_source
    assert "width: 100%" not in numeric_cell_rule
    assert "width: 100% !important;" in numeric_value_rule
    assert "text-overflow: ellipsis !important;" in numeric_value_rule
    numeric_padding_rule = _css_rule(
        css,
        ".ag-grid-container .ag-theme-alpine .ag-cell.batch-review-value-cell {",
    )
    assert "padding-right: 16px !important;" in numeric_padding_rule


def test_batch_review_grid_row_payloads_have_oob_fallback() -> None:
    """Manual and bulk row updates should not depend only on response scripts."""

    set_lang("bg")
    first = ProcessedLineItem(
        line_number=1,
        description="Ford Fusion",
        taric_code="8703239000",
        origin_country="GB",
        invoice_value=2100.0,
        currency="CAD",
        status=ItemStatus.SUCCESS,
    )
    second = ProcessedLineItem(
        line_number=2,
        description="Chevrolet Volt",
        taric_code="8703809000",
        origin_country="GB",
        invoice_value=2600.0,
        currency="CAD",
        status=ItemStatus.SUCCESS,
    )

    from app.main import _grid_row_update_script, _grid_rows_update_script

    one_row_html = to_xml(_grid_row_update_script(0, first))
    bulk_html = to_xml(_grid_rows_update_script([(0, first), (1, second)]))
    grid_source = _build_review_grid_script("origin-sync", [first, second])
    table_html = to_xml(batch_routes.ReviewTable("origin-sync", [first, second]))

    assert '"origin_country": "GB"' in one_row_html
    assert '"workflow_key": "processing"' not in one_row_html
    assert "batch-review-row-payloads" in one_row_html
    assert "data-rows" in one_row_html
    assert bulk_html.count('"origin_country": "GB"') >= 2
    assert "batch-review-row-payloads" in bulk_html
    assert 'id="batch-review-row-payloads"' in table_html
    assert "function applyBatchReviewPayloadElement()" in grid_source
    assert "MutationObserver" in grid_source
    assert "document.addEventListener('htmx:oobAfterSwap'" in grid_source


def test_batch_css_enforces_design_system_tokens() -> None:
    """Batch CSS should enforce requested radii, semantic colors, and AG Grid headers."""

    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert ".vibe-upload-guidance-card" in css
    assert ".batch-review-secondary-menu-btn" in css and "border-radius: 6px !important;" in css
    assert ".vibe-approve-selected-btn" in css and "height: 36px;" in css
    approve_rule = _css_rule(css, ".vibe-approve-selected-btn,")
    assert "background: #2563EB !important;" in approve_rule
    assert "border: 1px solid #2563EB !important;" in approve_rule
    assert "color: #FFFFFF !important;" in approve_rule
    approve_icon_rule = _css_rule(css, ".vibe-approve-selected-btn i")
    assert "align-items: center;" in approve_icon_rule
    assert "transform: translateY(1px);" in approve_icon_rule
    approve_disabled_rule = _css_rule(css, ".vibe-approve-selected-btn:disabled")
    assert "background: #E2E8F0 !important;" in approve_disabled_rule
    assert "border-color: #CBD5E1 !important;" in approve_disabled_rule
    assert "color: #64748B !important;" in approve_disabled_rule
    assert "opacity: 0.75 !important;" in approve_disabled_rule
    detail_disabled_rule = _css_rule(css, ".vibe-batch-action-approve:disabled")
    assert "background: #E2E8F0 !important;" in detail_disabled_rule
    assert "border: 1px solid #CBD5E1 !important;" in detail_disabled_rule
    assert "color: #64748B !important;" in detail_disabled_rule
    assert ".batch-review-secondary-menu-btn" in css and "height: 36px !important;" in css
    summary_actions_rule = _css_rule(css, ".summary-bar-right .vibe-approve-selected-btn")
    assert "align-self: center !important;" in summary_actions_rule
    assert "vertical-align: middle !important;" in summary_actions_rule
    summary_right_rule = _css_rule(css, ".summary-bar-right")
    assert "min-height: 36px !important;" in summary_right_rule
    numeric_border_rule = _css_rule(
        css,
        ".ag-grid-container .ag-theme-alpine .ag-header-cell.batch-review-header-right",
    )
    assert "border-right: 1px solid #E2E8F0 !important;" in numeric_border_rule
    assert "padding-right: 16px !important;" in numeric_border_rule
    assert ".batch-review-secondary-menu-btn:focus-visible" in css
    assert "box-shadow: 0 0 0 2px rgba(37, 99, 235, 0.25) !important;" in css
    secondary_menu_rule = _css_rule(css, ".batch-review-secondary-menu {")
    assert "min-width: 280px !important;" in secondary_menu_rule
    assert "max-width: min(360px, calc(100vw - 32px)) !important;" in secondary_menu_rule
    assert "z-index: 1080 !important;" in secondary_menu_rule
    secondary_note_rule = _css_rule(css, ".batch-review-secondary-note")
    assert "white-space: normal !important;" in secondary_note_rule
    assert "line-height: 1.35 !important;" in secondary_note_rule
    assert ".batch-review-status-reason" not in css
    assert ".batch-review-confidence-dot" in css
    assert ".vibe-batch-action-btn" in css and "border-radius: 6px !important;" in css
    assert ".vibe-batch-reviewed-badge" in css and "background: #DCFCE7 !important;" in css
    assert ".batch-review-workflow-reviewed" not in css
    assert ".batch-review-workflow-processing" in css and "background: #EFF6FF !important;" in css
    assert ".batch-review-workflow-processing::before" in css
    assert "animation: vibe-processing-spin 0.8s linear infinite !important;" in css
    assert ".batch-review-workflow-blocked" in css and "background: #FEF9C3 !important;" in css
    assert ".batch-review-workflow-blocked" in css and "color: #854D0E !important;" in css
    assert ".batch-review-workflow-needs_review" in css and "background: #FEF9C3 !important;" in css
    assert ".batch-review-workflow-approved" in css and "background: #DCFCE7 !important;" in css
    assert ".batch-review-workflow-approved" in css and "color: #166534 !important;" in css
    assert ".vibe-ocr-warning-accordion" not in css
    assert ".vibe-batch-detail-panel .vibe-accordion-item" in css
    assert ".ag-grid-container .ag-theme-alpine .ag-header-cell-text" in css
    assert "color: #64748B !important;" in css
    footer_row_rule = _css_rule(css, ".vibe-detail-footer-action-row")
    footer_button_rule = _css_rule(css, ".vibe-detail-footer-action-row .vibe-batch-action-btn")
    assert "display: grid !important;" in footer_row_rule
    assert (
        "grid-template-columns: minmax(72px, 0.7fr) minmax(120px, 1fr) minmax(168px, 1.35fr) !important;"
        in footer_row_rule
    )
    assert "width: 100% !important;" in footer_button_rule
    assert "min-width: 0 !important;" in footer_button_rule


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
