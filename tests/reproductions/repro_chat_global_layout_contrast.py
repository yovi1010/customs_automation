"""Reproduce chat global layout contrast regressions."""

from __future__ import annotations

import re
from pathlib import Path

from fasthtml.core import to_xml

from app.pages.chat.fasthtml_routes import render_chat_page

ROOT = Path(__file__).resolve().parents[2]
CUSTOM_CSS = ROOT / "app" / "assets" / "custom.css"


def _source() -> str:
    """Return the chat stylesheet source.

    Returns:
        Contents of ``custom.css``.

    Raises:
        FileNotFoundError: If the stylesheet is missing.
    """
    return CUSTOM_CSS.read_text(encoding="utf-8")


def _css_block(css: str, selector: str) -> str:
    """Extract a top-level CSS block by selector.

    Args:
        css: Stylesheet source.
        selector: Exact selector text.

    Returns:
        Body of the matching CSS block.

    Raises:
        AssertionError: If the selector cannot be found.
    """
    match = re.search(rf"(?ms)^{re.escape(selector)} \{{(?P<body>.*?)^\}}", css)
    assert match is not None, f"{selector} missing from CSS"
    return match.group("body")


def test_chat_layout_renders_distinct_workspace_surfaces() -> None:
    """Chat page should expose dedicated left and right workspace containers."""
    html = to_xml(render_chat_page())

    assert 'class="vibe-panel vibe-chat-panel"' in html
    assert 'id="results-panel"' in html
    assert 'class="vibe-panel vibe-results-panel"' in html
    assert 'id="chat-input-wrapper"' in html


def test_chat_global_layout_contrast_css_contract() -> None:
    """Workspace surfaces should follow the DESIGN.md contrast contract."""
    css = _source()

    body_block = _css_block(css, "html, body")
    container_block = _css_block(css, ".vibe-container")
    chat_panel_block = _css_block(css, ".vibe-chat-panel")
    results_panel_block = _css_block(css, ".vibe-results-panel")
    input_block = _css_block(css, ".vibe-input-wrapper")

    assert "#F8FAFC" in body_block or "#F8FAFC" in container_block
    assert "background: #FFFFFF !important;" in chat_panel_block
    assert "border: 1px solid #E2E8F0 !important;" in chat_panel_block
    assert "box-shadow: 0 1px 2px 0 rgba(0, 0, 0, 0.05) !important;" in chat_panel_block
    assert "background: #FFFFFF !important;" in results_panel_block
    assert "border-left: 1px solid #E2E8F0 !important;" in results_panel_block
    assert "box-shadow: -1px 0 2px rgba(0, 0, 0, 0.02) !important;" in results_panel_block
    assert "background: #FFFFFF !important;" in input_block
    assert "border: 1px solid #E2E8F0 !important;" in input_block
    assert "border-radius: 8px !important;" in input_block
    assert "box-shadow: 0 1px 2px 0 rgba(0, 0, 0, 0.05) !important;" in input_block
