"""Reproduce batch result-review loading-state feedback regressions."""

from __future__ import annotations

import sys
from pathlib import Path

from fasthtml.core import to_xml

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from app.i18n import set_lang  # noqa: E402
from app.pages.batch.fasthtml_routes import (  # noqa: E402
    ProgressiveReviewTable,
    _build_review_grid_script,
)
from customs_assistant.batch.models import (  # noqa: E402
    BatchJob,
    ItemStatus,
    JobStatus,
    ProcessedLineItem,
)

CUSTOM_CSS = ROOT_DIR / "app" / "assets" / "custom.css"


def _processing_job() -> BatchJob:
    """Return a processing batch that should render loading placeholders."""

    return BatchJob(
        job_id="batch-review-loading-feedback",
        status=JobStatus.PROCESSING,
        total_items=4,
        processed_items=0,
        items=[
            ProcessedLineItem(
                line_number=idx + 1,
                description=f"Ford Fusion 2017 Accidented Vehicle line {idx + 1}",
                invoice_value=2100.0 + (idx * 100),
                currency="CAD",
                status=ItemStatus.PENDING,
            )
            for idx in range(4)
        ],
    )


def main() -> None:
    """Assert the loading table matches the reviewed UX contract."""

    set_lang("en")
    job = _processing_job()
    html = to_xml(ProgressiveReviewTable(job.job_id, job))
    grid_script = _build_review_grid_script(
        job.job_id,
        job.items,
        is_progressive=True,
    )
    css = CUSTOM_CSS.read_text(encoding="utf-8")

    assert html.index('id="review-table-header"') < html.index(
        'class="vibe-batch-review-layout"'
    )
    layout_start = html.index('class="vibe-batch-review-layout"')
    table_start = html.index('class="vibe-batch-table-col"')
    assert "vibe-review-progress-panel" not in html[layout_start:table_start]

    assert '"workflow_key": "processing"' in grid_script
    assert '"classification_confidence": "pending"' in grid_script
    confidence_column = grid_script.split("field: 'classification_confidence'", 1)[1].split(
        "field: 'origin_country'",
        1,
    )[0]
    assert "if (isProcessingRow(params)) return skeleton('w-confidence');" in confidence_column
    assert "batch-review-confidence-medium" not in confidence_column.split(
        "if (isProcessingRow(params))",
        1,
    )[0]

    assert ".batch-review-cell-skeleton {" in css
    assert "animation: vibe-skeleton-shimmer 1.4s ease-in-out infinite !important;" in css
    assert "background: linear-gradient(90deg, #CBD5E1 0%, #F1F5F9 50%, #CBD5E1 100%) !important;" in css
    assert "border-radius: 6px !important;" in css
    assert ".batch-review-cell-skeleton.w-code" in css
    assert "width: 96px !important;" in css
    assert ".batch-review-cell-skeleton.w-confidence" in css
    assert ".batch-review-cell-skeleton.w-duty" in css
    assert "skeleton('w-duty')" in grid_script
    assert ".ag-grid-container .ag-theme-alpine .ag-cell.cell-numeric .batch-review-cell-skeleton" in css
    assert "margin-left: auto !important;" in css
    assert ".batch-review-duty-cell .batch-review-cell-skeleton.w-duty" in css
    duty_cell_rule = css.split(
        ".ag-grid-container .ag-theme-alpine .ag-cell.batch-review-duty-cell {",
        1,
    )[1].split("}", 1)[0]
    assert "align-items: center !important;" in duty_cell_rule
    assert "display: flex !important;" in duty_cell_rule
    assert "justify-content: flex-end !important;" in duty_cell_rule
    assert "margin-right: auto !important;" in css
    assert ".batch-review-workflow-processing::before" in css
    assert "animation: vibe-processing-spin 0.8s linear infinite !important;" in css
    assert "background: #EFF6FF !important;" in css
    assert "color: #1D4ED8 !important;" in css

    print("Batch review loading-state feedback reproduction passed.")


if __name__ == "__main__":
    main()
