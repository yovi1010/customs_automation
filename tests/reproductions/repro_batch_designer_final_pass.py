"""Reproduce the final designer feedback for the batch detail side sheet.

Run:
    python tests/reproductions/repro_batch_designer_final_pass.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from fasthtml.core import to_xml

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from app.i18n import set_lang  # noqa: E402
from app.pages.batch.fasthtml_routes import ItemDetailPanel  # noqa: E402


def _panel_html(item_data: dict[str, object], *, active_tab: str = "classification") -> str:
    """Render the batch item detail panel for test assertions.

    Args:
        item_data: Serialized line item fields for the panel.
        active_tab: Detail tab to activate.

    Returns:
        Rendered panel HTML.

    Raises:
        AssertionError: If rendering fails.
    """

    set_lang("bg")
    return to_xml(ItemDetailPanel("designer-final-pass", 0, item_data, active_tab=active_tab))


def test_origin_panel_hides_hashes_and_backend_references() -> None:
    """Origin proof details must not expose SHA hashes or source field paths.

    Args:
        None.

    Returns:
        None.

    Raises:
        AssertionError: If backend provenance leaks into the reviewer UI.
    """

    item_data: dict[str, object] = {
        "line_number": 1,
        "description": "PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
        "taric_code": "3901209000",
        "origin_country": "DE",
        "status": "success",
        "classification_confidence": "medium",
        "origin_flow_status": "review_required",
        "origin_reasoning": (
            "Select a preferential agreement, choose A.TR customs-union treatment, "
            "or mark no preferential claim. A generic certificate of origin supports "
            "country origin only; it does not prove preferential origin by itself."
        ),
        "origin_evidence": [
            "Missing evidence for: Choose a preferential agreement.",
            "A_TR.pdf#pages=1#pages=1 field=origin.proof_type",
            "A.TR movement/free-circulation evidence; not product-origin proof.",
        ],
        "origin_citations": [
            {
                "title": "Origin citation",
                "citation_anchor": "A_TR.pdf#pages=1#pages=1 field=origin.proof_type",
                "excerpt": "A_TR.pdf#pages=1#pages=1 field=origin.proof_type",
                "source_family": "origin_treaty",
                "legal_weight": "binding_law",
            }
        ],
        "origin_evidence_attachments": [
            {
                "filename": "A_TR.pdf",
                "sha256": "f6c5d57c22bcba368759019c500ecf53b96aa9c92d8b356c9e75a60375c5a611",
                "extraction_status": "extracted",
                "extracted_origin_country": "DE",
                "proof_type": "A.TR",
            }
        ],
    }

    html = _panel_html(item_data, active_tab="origin")
    origin_tab = html.split("vibe-detail-tab-panel-origin", 1)[1].split(
        "vibe-detail-tab-panel-valuation",
        1,
    )[0]

    assert "SHA-256" not in origin_tab
    assert "f6c5d57c22bcba" not in origin_tab
    assert "#pages=" not in origin_tab
    assert "field=origin" not in origin_tab
    assert "source-citation-card" not in origin_tab
    assert "A_TR.pdf" in origin_tab
    assert "Извлечен произход: DE" in origin_tab
    assert "Тип доказателство: A.TR" in origin_tab
    assert "Select a preferential agreement" not in origin_tab
    assert "Missing evidence" not in origin_tab
    assert "Изберете преференциално споразумение" in origin_tab
    assert "Липсващо доказателство" in origin_tab


def test_classification_hierarchy_uses_short_bulgarian_level_descriptions() -> None:
    """Hierarchy rows should show each level separately, not inherited ancestry.

    Args:
        None.

    Returns:
        None.

    Raises:
        AssertionError: If the final code repeats parent descriptions.
    """

    inherited_description = (
        "ПЛАСТМАСИ И ПЛАСТМАСОВИ ИЗДЕЛИЯ: I. ПЪРВИЧНИ ФОРМИ: "
        "Полимери на етилена в първични форми: Полиетилен с относителна "
        "плътност, равна или по-голяма от 0,94: Друг"
    )
    item_data: dict[str, object] = {
        "line_number": 1,
        "description": "PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
        "taric_code": "3901209000",
        "taric_description": inherited_description,
        "origin_country": "DE",
        "invoice_value": 25712.5,
        "currency": "EUR",
        "status": "success",
        "classification_confidence": "medium",
        "classification_candidate_confirmed": True,
    }

    html = _panel_html(item_data)
    hierarchy_section = html.split("hierarchy-designer-final-pass-0", 1)[1].split(
        "classification-workbench-designer-final-pass-0",
        1,
    )[0]

    assert "Глава 39" in hierarchy_section
    assert "Пластмаси и пластмасови изделия" in hierarchy_section
    assert "Позиция 39.01" in hierarchy_section
    assert "Полимери на етилена в първични форми" in hierarchy_section
    assert "Подпозиция 3901.20" in hierarchy_section
    assert "Полиетилен с относителна плътност" in hierarchy_section
    assert "Друг" in hierarchy_section
    assert inherited_description not in hierarchy_section


def test_confidence_explanation_is_tooltip_not_static_card() -> None:
    """Classification confidence meaning should not consume a large card.

    Args:
        None.

    Returns:
        None.

    Raises:
        AssertionError: If the static confidence meaning card is rendered.
    """

    item_data: dict[str, object] = {
        "line_number": 1,
        "description": "PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
        "taric_code": "3901209000",
        "origin_country": "DE",
        "invoice_value": 25712.5,
        "currency": "EUR",
        "status": "success",
        "classification_confidence": "medium",
        "classification_candidate_confirmed": False,
        "classification_workbench": {
            "confidence": "medium",
            "confidence_explanation": {
                "source": "mixed",
                "calibrated_meaning": (
                    "Evidence supports a likely answer, but one or more material "
                    "facts should be reviewed."
                ),
                "explanation": "Confirm HDPE density and primary-form presentation.",
                "missing_classification_attributes": ["HDPE density", "Primary form"],
            },
            "candidates": [
                {
                    "rank": 1,
                    "taric_code": "3901209000",
                    "description": "Other",
                    "source": "model_primary",
                    "reasoning": "HDPE granules in primary form.",
                    "selected": True,
                }
            ],
        },
    }

    html = _panel_html(item_data)
    classification_tab = html.split("vibe-detail-tab-panel-classification", 1)[1].split(
        "vibe-detail-tab-panel-origin",
        1,
    )[0]

    assert "Значение на увереността" not in classification_tab
    assert "vibe-confidence-source-row" not in classification_tab
    assert "vibe-confidence-help" in classification_tab
    assert "title=" in classification_tab
    assert "HDPE density" in classification_tab
    assert re.search(
        r'id="classification-workbench-designer-final-pass-0"[^>]*style="display:none;"',
        classification_tab,
        re.DOTALL,
    )
    assert re.search(
        r'id="hierarchy-designer-final-pass-0"[^>]*style="display:none;"',
        classification_tab,
        re.DOTALL,
    )


def main() -> None:
    """Run the reproduction assertions directly.

    Args:
        None.

    Returns:
        None.

    Raises:
        AssertionError: If any regression remains.
    """

    test_origin_panel_hides_hashes_and_backend_references()
    test_classification_hierarchy_uses_short_bulgarian_level_descriptions()
    test_confidence_explanation_is_tooltip_not_static_card()


if __name__ == "__main__":
    main()
