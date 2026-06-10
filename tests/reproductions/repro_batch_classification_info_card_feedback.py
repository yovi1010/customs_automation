"""Reproduce BATCH item detail classification-card feedback regressions."""

from __future__ import annotations

import sys
from pathlib import Path

from fasthtml.core import to_xml

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from app.i18n import set_lang  # noqa: E402
from app.pages.batch.fasthtml_routes import (  # noqa: E402
    ItemDetailPanel,
    _build_review_grid_script,
    _manual_override_script,
    review_grid_row_payload,
)

CUSTOM_CSS = ROOT_DIR / "app" / "assets" / "custom.css"


def _classification_item() -> dict[str, object]:
    """Return a Bulgarian side-panel item with backend confidence strings."""

    return {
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


def _manual_override_item() -> dict[str, object]:
    """Return an item after a reviewer manually overrode TARIC."""

    return {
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


def main() -> None:
    """Assert the classification detail card matches the requested UX contract."""

    set_lang("bg")
    panel_html = to_xml(ItemDetailPanel("classification-feedback", 0, _classification_item()))
    manual_panel_html = to_xml(
        ItemDetailPanel("classification-feedback", 0, _manual_override_item())
    )
    manual_row = review_grid_row_payload(0, _manual_override_item())
    grid_script = _build_review_grid_script(
        "classification-feedback",
        [_manual_override_item()],
        is_progressive=False,
    )
    override_script = to_xml(_manual_override_script("classification-feedback", 0))
    css = CUSTOM_CSS.read_text(encoding="utf-8")

    assert "Mixed" not in panel_html
    assert "Комбинирани доказателства" in panel_html
    assert "Evidence supports a likely answer" not in panel_html
    assert "Доказателствата подкрепят вероятен отговор" in panel_html

    assert "Приложена логика" in panel_html
    assert "Употребявани" not in panel_html
    assert ">Used" not in panel_html

    assert "vibe-classification-regulatory-block" in panel_html
    assert ".vibe-batch-detail-panel .vibe-classification-regulatory-block" in css
    assert "margin-top: 16px !important;" in css

    assert "Ръчно въведен" in manual_panel_html
    assert "Аудит на действието" in manual_panel_html
    assert "Значение на увереността" not in manual_panel_html
    assert manual_row["classification_confidence"] == "manual"
    assert "vibe-detail-footer-action-row" in manual_panel_html
    assert "manualEntry" in grid_script
    assert "getRowId: function(params) { return params.data.idx.toString(); }" in grid_script
    assert "batch-review-confidence-manual" in grid_script
    assert ".batch-review-confidence-manual" in css
    assert "8704311000" not in manual_panel_html
    assert "Отхвърлени AI предложения" not in manual_panel_html

    assert "Запазването ще преизчисли митото и регулациите." in manual_panel_html
    assert "vibe-save-override-helper" in manual_panel_html
    footer_action_rule = css.split(".vibe-detail-footer-action-row {", 1)[1].split(
        "}",
        1,
    )[0]
    footer_button_rule = css.split(
        ".vibe-batch-detail-action-footer .vibe-batch-action-btn {",
        1,
    )[1].split("}", 1)[0]
    assert "grid-template-columns: repeat(3, minmax(0, 1fr)) !important;" not in footer_action_rule
    assert "justify-content: flex-end !important;" in footer_action_rule
    assert "height: 40px !important;" in footer_button_rule
    assert "white-space: nowrap !important;" in footer_button_rule
    assert "flex: 1 1 104px !important;" in footer_button_rule
    assert "width: auto !important;" in footer_button_rule
    assert "overflow: visible !important;" in footer_button_rule
    assert "bi bi-floppy" in manual_panel_html
    taric_row_rule = css.split(
        ".vibe-taric-display-row {", 1
    )[1].split("}", 1)[0]
    assert "align-items: center !important;" in taric_row_rule
    assert "justify-content: space-between !important;" not in taric_row_rule
    assert ".vibe-taric-icon-button i" in css
    assert "vibe-confidence-source-row" in manual_panel_html
    assert "vibe-confidence-code-token" in manual_panel_html
    assert ".vibe-confidence-code-token" in css
    assert "margin-bottom: 8px !important;" in css.split(
        ".vibe-legal-context-list li {", 1
    )[1].split("}", 1)[0]
    assert "workflow_key: 'processing'" in override_script
    assert "classification_confidence: 'pending'" in override_script
    assert "formatTaricDisplay(taricCodeRaw)" in override_script
    assert "taric_code: ''," not in override_script
    assert "window.updateBatchReviewRow" in override_script

    print("Batch classification info-card feedback reproduction passed.")


if __name__ == "__main__":
    main()
