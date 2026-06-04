"""Reproduce the batch side-panel tabbed architecture epic."""

from __future__ import annotations

import sys
from pathlib import Path

from fasthtml.core import to_xml

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from app.i18n import set_lang  # noqa: E402
from app.pages.batch.fasthtml_routes import ItemDetailPanel  # noqa: E402


def main() -> None:
    """Assert the batch item detail panel follows the tabbed epic contract."""

    set_lang("en")
    html = to_xml(
        ItemDetailPanel(
            "tabbed-side-panel",
            0,
            {
                "line_number": 1,
                "description": "Ford Fusion 2017 Accidented Vehicle for Export",
                "taric_code": "8703239000",
                "origin_country": "",
                "invoice_value": 2100.0,
                "currency": "CAD",
                "duty_amount": 0.0,
                "status": "success",
                "classification_confidence": "medium",
                "clarification": "Confirm passenger vehicle classification.",
                "classification_workbench": {
                    "confidence": "medium",
                    "confidence_explanation": {
                        "source": "model",
                        "calibrated_meaning": "**Medium confidence** because attributes need confirmation.",
                        "explanation": "Confirm **passenger vehicle design** before approval.",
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
                        "excerpt": "No preferential origin proof was declared.",
                        "source_family": "origin_treaty",
                        "legal_weight": "document_evidence",
                    }
                ],
            },
        )
    )
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert "vibe-detail-tab-nav" in html
    assert "Classification" in html
    assert "Origin" in html
    assert "Valuation" in html
    assert "vibe-detail-tab-panel-classification" in html
    assert "vibe-detail-tab-panel-origin" in html
    assert "vibe-detail-tab-panel-valuation" in html
    assert html.index("review-decision-summary") < html.index("vibe-detail-tab-nav")
    assert "vibe-detail-override-card" not in html
    assert "vibe-domain-override-classification" not in html
    assert "vibe-domain-override-origin" in html
    assert "vibe-domain-override-valuation" in html
    classification_tab = html.split("vibe-detail-tab-panel-classification", 1)[1].split(
        "vibe-detail-tab-panel-origin",
        1,
    )[0]
    assert "review-decision-summary" not in classification_tab
    assert classification_tab.index("vibe-detail-primary-code") < classification_tab.index(
        "vibe-classification-candidate-card"
    )
    assert "vibe-taric-inline-editor" in classification_tab
    assert "vibe-taric-edit-button" in classification_tab
    assert "vibe-taric-inline-input" in classification_tab
    assert "vibe-taric-inline-save" in classification_tab
    assert "vibe-taric-inline-cancel" in classification_tab
    assert "vibe-detail-subtitle mt-2" not in classification_tab
    assert "vibe-classification-candidate-code taric-code" in html
    assert "<strong>Medium confidence</strong>" in html
    assert "<strong>passenger vehicle design</strong>" in html
    assert "Cancel" in html
    assert "Save Changes" in html
    assert "Approve Item" in html
    assert ".vibe-detail-tab-nav" in css
    assert "position: sticky !important;" in css
    assert ".vibe-detail-tab-panel" in css
    assert ".vibe-domain-override-card" in css
    assert ".vibe-batch-detail-panel .taric-code," in css
    assert ".vibe-batch-detail-panel .vibe-detail-tab-panel-origin .source-citation-card" in css
    assert ".vibe-confidence-markdown-text strong" in css

    print("Batch side-panel tabbed epic reproduction passed.")


if __name__ == "__main__":
    main()
