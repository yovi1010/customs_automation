"""Reproduce Item Details classification panel polish regressions.

Run:
    python tests/reproductions/repro_batch_item_details_panel_final_classification.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from fasthtml.common import to_xml  # noqa: E402

from app.i18n import set_lang  # noqa: E402
from app.pages.batch.fasthtml_routes import ItemDetailPanel  # noqa: E402


def _css_rule(css: str, selector: str) -> str:
    """Return a CSS rule block for a selector.

    Args:
        css: Stylesheet source.
        selector: Selector prefix to locate.

    Returns:
        Matching CSS rule body.

    Raises:
        AssertionError: If the selector is missing.
    """

    start = css.find(selector)
    assert start >= 0, f"Missing CSS selector: {selector}"
    end = css.find("}", start)
    assert end >= 0, f"Malformed CSS rule: {selector}"
    return css[start : end + 1]


def _panel_html() -> str:
    """Render an item detail panel with medium-confidence classification data.

    Args:
        None.

    Returns:
        Rendered panel HTML.

    Raises:
        AssertionError: If rendering fails in the underlying component.
    """

    set_lang("en")
    item_data = {
        "line_number": 1,
        "description": "Wine of fresh grapes in containers holding 2 l or less",
        "taric_code": "2204217810",
        "origin_country": "",
        "invoice_value": 2100.0,
        "currency": "CAD",
        "status": "success",
        "classification_confidence": "medium",
        "missing_information": ["origin_data", "valuation_data"],
        "classification_workbench": {
            "confidence": "medium",
            "gir_reasoning": (
                "GIR 1 applies because Heading 2204 covers wine of fresh grapes. "
                "GIR 6 then supports Subheading 2204.21 for containers holding 2 l or less."
            ),
            "candidates": [
                {
                    "rank": 1,
                    "taric_code": "2204217810",
                    "description": "Wine in containers holding 2 l or less.",
                    "source": "model_primary",
                    "reasoning": "Selected under Heading 2204 and Subheading 2204.21.",
                    "selected": True,
                }
            ],
        },
    }
    return to_xml(ItemDetailPanel("item-detail-polish", 0, item_data))


def test_duplicate_confidence_warning_removed() -> None:
    """Classification tab should only retain the workbench confidence badge.

    Args:
        None.

    Returns:
        None.

    Raises:
        AssertionError: If duplicate medium-confidence UI remains.
    """

    html = _panel_html()
    classification_tab = html.split("vibe-detail-tab-panel-classification", 1)[1].split(
        "vibe-detail-tab-panel-origin",
        1,
    )[0]
    assert classification_tab.count("vibe-conf-pill vibe-conf-medium") == 1
    assert "vibe-batch-clarification-alert" not in classification_tab
    assert "Missing origin data" not in classification_tab


def test_decision_summary_and_reason_pills_are_flat() -> None:
    """Decision Summary and review reason pills should use the sharpened style.

    Args:
        None.

    Returns:
        None.

    Raises:
        AssertionError: If CSS keeps the older bordered treatment.
    """

    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")
    summary_rule = _css_rule(css, ".vibe-detail-global-summary .vibe-detail-summary-card")
    assert "border: none !important;" in summary_rule
    assert "background-color: #FFFFFF !important;" in summary_rule
    assert "border-bottom: 1px solid #E2E8F0 !important;" in summary_rule

    pill_rule = _css_rule(css, ".vibe-detail-review-reason-pill")
    assert "border: 0 !important;" in pill_rule
    assert "background-color: #F1F5F9 !important;" in pill_rule
    assert "color: #64748B !important;" in pill_rule
    assert "padding: 2px 8px !important;" in pill_rule
    assert "font-size: 12px !important;" in pill_rule


def test_gir_reasoning_uses_legal_emphasis() -> None:
    """GIR reasoning should render key legal terms in bold.

    Args:
        None.

    Returns:
        None.

    Raises:
        AssertionError: If legal-term parsing or block styling is missing.
    """

    html = _panel_html()
    assert "vibe-gir-reasoning-text" in html
    assert "<strong>GIR 1</strong>" in html
    assert "<strong>Heading 2204</strong>" in html
    assert "<strong>Subheading 2204.21</strong>" in html

    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")
    rule = _css_rule(css, ".vibe-gir-reasoning-text")
    assert "border-left: 3px solid #E2E8F0 !important;" in rule
    assert "padding-left: 16px !important;" in rule
    assert "color: #334155 !important;" in rule
    assert "line-height: 1.6 !important;" in rule


def test_taric_action_icons_and_loading_state() -> None:
    """TARIC code header should include external-link and edit actions.

    Args:
        None.

    Returns:
        None.

    Raises:
        AssertionError: If icon actions or save loading state are missing.
    """

    html = _panel_html()
    assert "vibe-taric-external-link" in html
    assert "bi-box-arrow-up-right" in html
    assert "vibe-taric-edit-button" in html
    assert "bi-pencil" in html
    assert 'hx-indicator="#detail-panel-loading-item-detail-polish-0"' in html
    assert "vibe-detail-loading-overlay" in html
    assert "vibe-detail-loading-spinner" in html

    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")
    icon_rule = _css_rule(css, ".vibe-taric-icon-button")
    assert "color: #64748B !important;" in icon_rule
    hover_rule = _css_rule(css, ".vibe-taric-icon-button:hover")
    assert "color: #2563EB !important;" in hover_rule


def test_valuation_pending_and_overrides_are_detached() -> None:
    """Valuation pending text and override spacing should follow the final spec.

    Args:
        None.

    Returns:
        None.

    Raises:
        AssertionError: If valuation status or override styling regresses.
    """

    html = _panel_html()
    assert "vibe-valuation-pending" in html

    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")
    pending_rule = _css_rule(css, ".vibe-valuation-pending")
    assert "color: #64748B !important;" in pending_rule

    override_rule = _css_rule(css, ".vibe-domain-override-card.vibe-domain-override-valuation")
    assert "margin-top: 24px !important;" in override_rule
    assert "border-top: 1px solid #E2E8F0 !important;" in override_rule
    assert "padding-top: 16px !important;" in override_rule


if __name__ == "__main__":
    for test in [
        test_duplicate_confidence_warning_removed,
        test_decision_summary_and_reason_pills_are_flat,
        test_gir_reasoning_uses_legal_emphasis,
        test_taric_action_icons_and_loading_state,
        test_valuation_pending_and_overrides_are_detached,
    ]:
        test()
    print("SUCCESS: Item Details classification panel polish contracts hold.")
