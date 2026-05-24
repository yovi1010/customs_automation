"""Regression coverage for Batch workflow UI polish tickets."""

from __future__ import annotations

from pathlib import Path

from fasthtml.core import to_xml

import app.pages.batch.fasthtml_routes as batch_routes
from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import (
    DocumentEvidencePanel,
    ItemDetailPanel,
    OcrVerificationPanel,
    ProgressiveReviewTable,
    render_batch_page,
)
from customs_assistant.batch.models import BatchJob, ItemStatus, JobStatus, ProcessedLineItem

ROOT_DIR = Path(__file__).resolve().parents[1]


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
                status=ItemStatus.SUCCESS,
                classification_confidence="high",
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


def test_ocr_verification_uses_scalable_document_select(monkeypatch) -> None:
    """OCR verification should use a select control instead of horizontal tabs."""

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


def test_ocr_empty_goods_state_explains_unstructured_raw_text() -> None:
    """Empty goods extraction should acknowledge raw text instead of implying no data."""

    set_lang("en")
    html = to_xml(
        DocumentEvidencePanel(
            "COMMERCIAL INVOICE\nSeller: Example Foods Ltd.\nInvoice total: EUR 1200\n",
            filename="invoice.pdf",
        )
    )

    assert "Data present in raw text but could not be automatically structured." in html
    assert "vibe-doc-evidence-empty-actionable" in html


def test_review_filters_and_detail_actions_have_visible_states() -> None:
    """Review filters need active state and detail actions need a sticky footer wrapper."""

    set_lang("en")
    html = to_xml(ProgressiveReviewTable("batch-ui-polish", _job()))
    panel_html = to_xml(ItemDetailPanel("batch-ui-polish", 0, _job().items[0]))

    assert "batch-review-filter-chip active" in html
    assert "vibe-batch-detail-action-footer" in panel_html


def test_batch_css_enforces_design_system_tokens() -> None:
    """Batch CSS should enforce requested radii, semantic colors, and AG Grid headers."""

    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert ".vibe-upload-guidance-card" in css
    assert ".batch-review-filter-chip" in css and "border-radius: 6px;" in css
    assert ".vibe-batch-action-btn" in css and "border-radius: 6px !important;" in css
    assert ".vibe-batch-reviewed-badge" in css and "background: #DCFCE7 !important;" in css
    assert ".vibe-ocr-warning-banner" in css and "background: #FEF9C3 !important;" in css
    assert ".vibe-batch-detail-panel .vibe-accordion-item" in css
    assert ".ag-grid-container .ag-theme-alpine .ag-header-cell-text" in css
    assert "color: #64748B !important;" in css
