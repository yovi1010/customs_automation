"""Reproduce chat right-panel flex alignment regressions."""

from __future__ import annotations

import re
from pathlib import Path

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.chat.fasthtml_routes import ClassificationState, render_chat_page

ROOT = Path(__file__).resolve().parents[2]
CUSTOM_CSS = ROOT / "app" / "assets" / "custom.css"


def _source() -> str:
    """Return the app stylesheet.

    Returns:
        Contents of ``custom.css``.

    Raises:
        FileNotFoundError: If the stylesheet is missing.
    """
    return CUSTOM_CSS.read_text(encoding="utf-8")


def _css_block(css: str, selector: str) -> str:
    """Extract a CSS declaration block by exact selector.

    Args:
        css: Stylesheet source.
        selector: Exact selector text.

    Returns:
        CSS declarations for the matching block.

    Raises:
        AssertionError: If the selector block is missing.
    """
    match = re.search(rf"(?ms)^{re.escape(selector)} \{{(?P<body>.*?)^\}}", css)
    assert match is not None, f"{selector} missing from CSS"
    return match.group("body")


def test_taric_code_header_wraps_text_and_icons_in_flex_row() -> None:
    """The TARIC code and action icons should share one centered flex row."""
    set_lang("en")
    html = to_xml(
        ClassificationState(
            {
                "classification": {
                    "taric_code": "4415202000",
                    "taric_code_formatted": "4415.20.20.00",
                    "description": "Flat pallets; pallet collars",
                    "confidence": "high",
                }
            }
        )
    )
    set_lang("bg")

    header_index = html.index("vibe-taric-code-header")
    assert header_index < html.index("vibe-taric-code-text", header_index)
    assert header_index < html.index("vibe-taric-actions", header_index)
    assert html.index("vibe-taric-code-text", header_index) < html.index(
        "vibe-taric-actions", header_index
    )


def test_taric_code_header_css_contract() -> None:
    """The TARIC header row should center code text and icons with 8px gap."""
    block = _css_block(_source(), ".vibe-taric-code-header")

    assert "display: flex !important;" in block
    assert "align-items: center !important;" in block
    assert "gap: 8px !important;" in block


def test_result_header_places_export_above_left_grouped_tabs() -> None:
    """Export should render in the result header before the tabs row."""
    set_lang("en")
    html = to_xml(render_chat_page())
    set_lang("bg")

    header_index = html.index("vibe-result-header")
    export_index = html.index("vibe-export-btn")
    bar_index = html.index("vibe-tabs-bar")
    tabs_index = html.index("vibe-tabs-list")
    assert header_index < export_index < bar_index < tabs_index


def test_tabs_header_css_contract() -> None:
    """Tabs bar should align controls and place active underline on divider."""
    css = _source()
    bar = _css_block(css, ".vibe-tabs-bar")
    tabs = _css_block(css, ".vibe-tabs-list")
    tab = _css_block(css, ".vibe-tab-btn")
    active = _css_block(css, ".vibe-tab-btn.active")
    export = _css_block(css, ".vibe-result-header .vibe-export-btn")

    assert "display: flex !important;" in bar
    assert "align-items: center !important;" in bar
    assert "justify-content: flex-start !important;" in bar
    assert "border-bottom: 1px solid #E2E8F0 !important;" in bar
    assert "padding: 0 24px !important;" in bar
    assert "flex: 0 1 auto !important;" in tabs
    assert "justify-content: flex-start !important;" in tabs
    assert "align-self: stretch !important;" in tabs
    assert "flex: 0 0 auto !important;" in tab
    assert "margin-bottom: -1px !important;" in active
    assert "position: absolute !important;" in export
    assert "right: 24px !important;" in export
