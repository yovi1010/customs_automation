"""Reproduce batch review loading status and table alignment regressions."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from app.i18n import set_lang  # noqa: E402
from fasthtml.core import to_xml  # noqa: E402

from app.pages.batch.fasthtml_routes import ProgressiveReviewTable, _build_review_grid_script  # noqa: E402
from customs_assistant.batch.models import BatchJob, ItemStatus, JobStatus, ProcessedLineItem  # noqa: E402

CUSTOM_CSS = ROOT_DIR / "app" / "assets" / "custom.css"


def main() -> None:
    """Assert pending rows and grid chrome render with the expected review affordances."""

    set_lang("en")
    pending_item = ProcessedLineItem(
        line_number=1,
        description="Ford Fusion 2017 Accidented Vehicle for Export",
        invoice_value=2100.0,
        currency="CAD",
        status=ItemStatus.PENDING,
    )
    grid_script = _build_review_grid_script(
        "batch-review-loading-alignment",
        [pending_item],
        is_progressive=True,
    )
    table_html = to_xml(
        ProgressiveReviewTable(
            "batch-review-loading-alignment",
            BatchJob(
                job_id="batch-review-loading-alignment",
                status=JobStatus.PROCESSING,
                total_items=1,
                processed_items=0,
                items=[pending_item],
            ),
        )
    )
    css = CUSTOM_CSS.read_text(encoding="utf-8")

    assert '"workflow_key": "processing"' in grid_script
    assert '"workflow_label": "Processing"' in grid_script
    assert '"workflow_key": "ready"' not in grid_script
    assert '"approval_blocked": true' in grid_script
    assert "minWidth: 160" in grid_script
    assert "minWidth: 128" in grid_script
    assert "autoSizeFinancialColumns" in grid_script
    assert "processingItemStatus(item)" in table_html
    assert ".batch-review-workflow-processing" in css
    assert ".summary-bar-right .vibe-approve-selected-btn" in css
    assert "background: #2563EB !important;" in css
    assert "color: #FFFFFF !important;" in css
    assert "transform: translateY(1px);" in css
    assert "outline: 1px solid #64748B !important;" in css
    assert "margin-right: 8px !important;" in css
    assert "align-self: center !important;" in css
    assert ".ag-grid-container .ag-theme-alpine .ag-header-cell.batch-review-header-right" in css
    assert ".ag-grid-container .ag-theme-alpine .ag-cell.batch-review-duty-cell" in css
    assert "padding-right: 16px !important;" in css

    print("Batch review loading/alignment reproduction passed.")


if __name__ == "__main__":
    main()
