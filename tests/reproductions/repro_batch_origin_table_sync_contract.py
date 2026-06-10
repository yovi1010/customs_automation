"""Reproduce batch origin table-sync regressions for manual and bulk updates."""

from __future__ import annotations

from pathlib import Path
import sys

from fasthtml.core import to_xml


ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from app.i18n import set_lang  # noqa: E402
from app.main import _grid_row_update_script, _grid_rows_update_script  # noqa: E402
from app.pages.batch.fasthtml_routes import (  # noqa: E402
    _build_review_grid_script,
    _manual_override_script,
)
from customs_assistant.batch.models import ItemStatus, ProcessedLineItem  # noqa: E402


def main() -> None:
    """Assert origin row patches cannot be dropped by AG Grid timing."""

    set_lang("bg")
    first = ProcessedLineItem(
        line_number=1,
        description="Ford Fusion",
        taric_code="8703239000",
        origin_country="CA",
        invoice_value=2100.0,
        currency="CAD",
        status=ItemStatus.SUCCESS,
    )
    second = ProcessedLineItem(
        line_number=2,
        description="Chevrolet Volt",
        taric_code="8703809000",
        origin_country="CA",
        invoice_value=2600.0,
        currency="CAD",
        status=ItemStatus.SUCCESS,
    )

    one_row_script = to_xml(_grid_row_update_script(0, first))
    bulk_script = to_xml(_grid_rows_update_script([(0, first), (1, second)]))
    grid_script = _build_review_grid_script("origin-sync", [first, second])
    override_script = to_xml(_manual_override_script("origin-sync", 0))

    assert '"origin_country": "CA"' in one_row_script
    assert '"workflow_key": "processing"' not in one_row_script
    assert "batch-review-row-payloads" in one_row_script
    assert "data-rows" in one_row_script
    assert "window.__pendingBatchReviewRows" in one_row_script
    assert "window.applyBatchReviewRowPayloads" in one_row_script
    assert bulk_script.count('"origin_country": "CA"') >= 2
    assert "batch-review-row-payloads" in bulk_script
    assert "data-rows" in bulk_script
    assert "function applyBatchReviewRowPayloads(rows)" in grid_script
    assert "function flushPendingBatchReviewRows()" in grid_script
    assert "function applyBatchReviewPayloadElement()" in grid_script
    assert "batch-review-row-payloads" in grid_script
    assert "MutationObserver" in grid_script
    assert "document.addEventListener('batch-review-rows-pending'" in grid_script
    assert "flushPendingBatchReviewRows();" in grid_script
    assert "function isOriginOnlyChange()" in override_script
    assert "if (isOriginOnlyChange())" in override_script
    assert "nextWorkflowKey" in override_script
    assert "workflow_key: 'processing'" in override_script


if __name__ == "__main__":
    main()
