"""Reproduce right-panel accordion minimalism regressions."""

from __future__ import annotations

import re
from pathlib import Path

from fasthtml.core import to_xml

from app.pages.chat.fasthtml_routes import CollapsibleSection
from app.pages.shared.design_system import render_flush_accordion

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
    """Extract a CSS block for an exact selector.

    Args:
        css: Stylesheet source.
        selector: Exact selector to find.

    Returns:
        The body of the matching CSS block.

    Raises:
        AssertionError: If the block is missing.
    """
    match = re.search(rf"(?ms)^{re.escape(selector)} \{{(?P<body>.*?)^\}}", css)
    assert match is not None, f"{selector} missing from CSS"
    return match.group("body")


def _css_block_containing(css: str, selector: str) -> str:
    """Extract the first CSS block whose selector list contains text.

    Args:
        css: Stylesheet source.
        selector: Selector fragment expected in the selector list.

    Returns:
        The body of the matching CSS block.

    Raises:
        AssertionError: If the selector fragment is not found.
    """
    pattern = re.compile(r"(?ms)^(?P<selectors>[^{]+) \{(?P<body>.*?)^\}")
    for match in pattern.finditer(css):
        if selector in match.group("selectors"):
            return match.group("body")
    raise AssertionError(f"{selector} missing from CSS")


def test_right_panel_accordion_markup_uses_shared_header_and_chevron() -> None:
    """Shared right-panel accordions should render a title and right chevron."""
    html = to_xml(
        render_flush_accordion(
            "Legal context",
            "sec-legal-context",
            "Evidence details",
            initially_open=True,
        )
    )

    assert "ca-accordion-header" in html
    assert "vibe-accordion-header" in html
    assert "ca-accordion-title" in html
    assert "ca-accordion-chevron" in html
    assert "is-open" in html


def test_right_panel_accordion_header_minimal_css_contract() -> None:
    """Accordion headers should stay white and typographically minimal."""
    css = _source()

    base_header = _css_block(css, ".ca-accordion-header")
    normal_padding = _css_block(css, ".ca-accordion-header--normal")
    flush_padding = _css_block(css, ".ca-accordion-header--flush")
    open_header = _css_block_containing(
        css,
        ".vibe-accordion-item.is-open > .vibe-accordion-header",
    )
    vibe_header = _css_block(css, ".vibe-accordion-header")
    chevron = _css_block(css, ".ca-accordion-chevron")

    assert "background: #FFFFFF" in base_header
    assert "border-bottom: 1px solid #E2E8F0" in base_header
    assert "color: #0F172A" in base_header
    assert "font-size: 14px" in base_header
    assert "font-weight: 600" in base_header
    assert "justify-content: space-between" in base_header
    assert "align-items: center" in base_header
    assert "padding: 16px" in normal_padding
    assert "padding: 16px" in flush_padding
    assert "background: #FFFFFF" in open_header
    assert "background: #FFFFFF" in vibe_header
    assert "color: #64748B" in chevron
    assert "background: var(--ca-canvas)" not in open_header
    assert "#EFF6FF" not in open_header


def test_right_panel_collapsible_markup_uses_minimal_header_classes() -> None:
    """Classification detail collapsibles should not render as primary buttons."""
    html = to_xml(
        CollapsibleSection(
            "Classification Reasoning",
            "sec-reasoning",
            "Reasoning details",
        )
    )

    assert "vibe-collapsible-section" in html
    assert "vibe-collapsible-header" in html
    assert "vibe-collapsible-title" in html
    assert "vibe-collapsible-chevron" in html
    assert "btn-primary" not in html


def test_right_panel_collapsible_header_minimal_css_contract() -> None:
    """Classification detail collapsibles should stay white in all states."""
    css = _source()

    header = _css_block(css, ".vibe-collapsible-header")
    button_header = _css_block(css, "button.vibe-collapsible-header")
    state_header = _css_block_containing(
        css,
        ".vibe-collapsible-header:active",
    )
    title = _css_block(css, ".vibe-collapsible-title")
    chevron = _css_block(css, ".vibe-collapsible-chevron")

    for block in (header, button_header, state_header):
        assert "background: #FFFFFF" in block
        assert "#2563EB" not in block
        assert "var(--vibe-blue" not in block

    assert "border-bottom: 1px solid #E2E8F0" in header
    assert "color: #0F172A" in title
    assert "font-size: 14px" in title
    assert "font-weight: 600" in title
    assert "color: #64748B" in chevron
