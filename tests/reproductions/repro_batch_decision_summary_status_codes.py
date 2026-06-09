"""Reproduce raw valuation status codes leaking into the Batch Decision Summary.

Run:
    python tests/reproductions/repro_batch_decision_summary_status_codes.py
"""

from __future__ import annotations

import sys
from pathlib import Path

from fasthtml.core import to_xml

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from app.i18n import set_lang  # noqa: E402
from app.pages.batch.fasthtml_routes import ItemDetailPanel  # noqa: E402


def _decision_summary_html() -> str:
    """Return the rendered Decision Summary for an item with valuation blockers."""

    set_lang("en")
    item_data = {
        "line_number": 1,
        "description": "Ford Fusion 2017 accidented vehicle for export",
        "taric_code": "8703239000",
        "origin_country": "CANADA",
        "invoice_value": 2100.0,
        "currency": "CAD",
        "status": "success",
        "classification_confidence": "medium",
        "missing_information": [
            "origin evidence",
            "country of origin is required for duty calculation",
            (
                "REQUIRES_MORE_INFO: The valuation flow still needs explicit "
                "Incoterm named place before a filing-ready customs value can "
                "be calculated."
            ),
            "confirmed duty rate is required before landed cost is final",
        ],
    }
    html = to_xml(ItemDetailPanel("decision-summary-status", 0, item_data))
    return html.split('id="review-decision-summary"', 1)[1].split(
        "vibe-detail-tab-nav",
        1,
    )[0]


def test_decision_summary_hides_machine_status_codes() -> None:
    """Decision Summary helper copy should not expose raw machine statuses.

    Args:
        None.

    Returns:
        None.

    Raises:
        AssertionError: If raw status-code copy is visible.
    """

    summary = _decision_summary_html()

    assert "Missing Origin Proof" in summary
    assert "Missing Valuation Data" in summary
    assert "REQUIRES_MORE_INFO" not in summary
    assert "The valuation flow still needs" not in summary
    assert "vibe-detail-review-reason-detail" in summary


if __name__ == "__main__":
    test_decision_summary_hides_machine_status_codes()
