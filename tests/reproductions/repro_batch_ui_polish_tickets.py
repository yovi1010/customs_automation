"""Reproduce the Batch workflow UI polish tickets before fixing them."""

from __future__ import annotations

import sys
from pathlib import Path

from fasthtml.core import to_xml

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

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
                status=ItemStatus.SUCCESS,
                classification_confidence="high",
            )
        ],
    )


def _batch_upload_and_route_contract() -> None:
    html = to_xml(render_batch_page(session_id="batch-ui-polish"))
    main_source = MAIN_APP.read_text(encoding="utf-8")

    assert "AI draft only" not in html
    assert "responsibility-notice" not in html
    assert "show_demo_banner=False" in main_source.split('@rt("/batch")', 1)[1].split("def _batch_row_value", 1)[0]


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
    assert "vibe-verify-document-select" in html
    assert "Document 1 of 12" in html


def _ocr_fallback_and_warning_contract() -> None:
    html = to_xml(DocumentEvidencePanel(OCR_WITH_TEXT_BUT_NO_GOODS, filename="invoice.pdf"))
    warning_html = to_xml(DocumentEvidencePanel(OCR_WITH_ANOMALIES, filename="invoice.pdf"))

    assert "Data present in raw text but could not be automatically structured." in html
    assert "vibe-doc-evidence-empty-actionable" in html
    assert "vibe-ocr-warning-banner" in warning_html


def _review_detail_contract() -> None:
    html = to_xml(ProgressiveReviewTable("batch-ui-polish", _job()))
    panel_html = to_xml(ItemDetailPanel("batch-ui-polish", 0, _job().items[0]))

    assert "batch-review-filter-chip active" in html
    assert "vibe-batch-detail-action-footer" in panel_html


def _css_design_contract() -> None:
    css = CUSTOM_CSS.read_text(encoding="utf-8")

    assert ".vibe-upload-guidance-card" in css
    assert "border-radius: 8px !important;" in css
    assert ".batch-review-filter-chip" in css
    assert "border-radius: 6px;" in css
    assert ".vibe-batch-action-btn" in css
    assert "border-radius: 6px !important;" in css
    assert ".vibe-batch-reviewed-badge" in css
    assert "background: #DCFCE7 !important;" in css
    assert "color: #166534 !important;" in css
    assert ".vibe-ocr-warning-banner" in css
    assert "background: #FEF9C3 !important;" in css
    assert ".vibe-batch-detail-panel .vibe-accordion-item" in css
    assert ".ag-grid-container .ag-theme-alpine .ag-header-cell-text" in css


def main() -> int:
    set_lang("en")
    checks = [
        ("Batch upload and route banner removal", _batch_upload_and_route_contract),
        ("OCR scalable document selector", _ocr_document_selector_contract),
        ("OCR fallback and warning copy", _ocr_fallback_and_warning_contract),
        ("Review filter and sticky detail actions", _review_detail_contract),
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
