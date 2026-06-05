"""Reproduce batch review layout refinements before fixing them."""

from __future__ import annotations

import sys
from pathlib import Path

from fasthtml.core import to_xml

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import (  # noqa: E402
    ItemDetailPanel,
    ProgressiveReviewTable,
    _build_review_grid_script,
)
from customs_assistant.batch.models import BatchJob, ItemStatus, JobStatus, ProcessedLineItem  # noqa: E402

CUSTOM_CSS = ROOT_DIR / "app" / "assets" / "custom.css"


def _detail_item() -> ProcessedLineItem:
    return ProcessedLineItem(
        line_number=1,
        description="Ford Fusion 2017 Accidented Vehicle for Export",
        taric_code="8703249090",
        origin_country="",
        invoice_value=2100.0,
        currency="CAD",
        status=ItemStatus.SUCCESS,
        classification_confidence="medium",
        clarification="Confirm whether this is a passenger vehicle or another goods type.",
        missing_information=["country_of_origin", "valuation_data"],
        alternatives=[
            {
                "code": "8704311000",
                "description": "Motor vehicles for the transport of goods",
                "reason_rejected": (
                    "The model considered this goods-transport code because the invoice says "
                    "vehicle for export, but rejected it because the description identifies a "
                    "passenger Ford Fusion rather than a cargo vehicle with goods-transport design."
                ),
            }
        ],
    )


def _job() -> BatchJob:
    return BatchJob(
        job_id="batch-review-layout",
        status=JobStatus.COMPLETE,
        total_items=1,
        processed_items=1,
        items=[_detail_item()],
    )


def main() -> None:
    set_lang("en")
    grid_html = to_xml(ProgressiveReviewTable("batch-review-layout", _job()))
    panel_html = to_xml(ItemDetailPanel("batch-review-layout", 0, _detail_item()))
    grid_script = _build_review_grid_script("batch-review-layout", [_detail_item()])
    css = CUSTOM_CSS.read_text(encoding="utf-8")

    assert "cellRenderer: NativeCheckboxRenderer" in grid_script
    assert "headerComponent: NativeCheckboxHeader" in grid_script
    assert "checkboxSelection: true" not in grid_script
    assert "headerCheckboxSelection: true" not in grid_script
    assert "minWidth: 128" in grid_script
    assert "white-space: nowrap !important;" in css
    assert "text-overflow: ellipsis !important;" in css

    summary_index = panel_html.index("review-decision-summary")
    footer_index = panel_html.index("vibe-batch-detail-action-footer")
    classification_tab = panel_html.split("vibe-detail-tab-panel-classification", 1)[1].split(
        "vibe-detail-tab-panel-origin",
        1,
    )[0]
    assert footer_index > summary_index
    assert "vibe-batch-clarification-alert" not in classification_tab
    assert classification_tab.count("vibe-conf-pill vibe-conf-medium") == 1
    assert "vibe-detail-review-actions" not in panel_html
    assert "vibe-save-override-btn" in panel_html
    assert "vibe-batch-action-approve" in panel_html
    assert "background-color: #FEF9C3 !important;" not in css[
        css.index(".vibe-batch-add-details-alert") : css.index(".vibe-batch-add-details-alert p")
    ]

    assert "vibe-detail-review-reason-list" in panel_html
    assert "Country of origin" in panel_html
    assert "country_of_origin" not in panel_html
    assert "vibe-alt-reason-text" in panel_html
    assert "Show more" in panel_html

    assert "vibe-review-field-label" in panel_html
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

    print("Batch review layout refinement reproduction passed.")


if __name__ == "__main__":
    main()
