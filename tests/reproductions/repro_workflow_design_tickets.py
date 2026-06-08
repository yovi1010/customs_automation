"""Reproduce workflow chooser and chat panel design tickets."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.chat.fasthtml_routes import (
    ClassificationContent,
    OriginState,
    ValuationState,
    WelcomeCard,
    render_chat_page,
)
from app.pages.landing.routes import render_landing

ROOT = Path(__file__).resolve().parents[2]
CUSTOM_CSS = ROOT / "app" / "assets" / "custom.css"

if TYPE_CHECKING:
    from collections.abc import Callable


def _css() -> str:
    return CUSTOM_CSS.read_text(encoding="utf-8")


def _css_block(css: str, selector: str) -> str:
    match = re.search(rf"(?ms)^{re.escape(selector)} \{{(?P<body>.*?)^\}}", css)
    if match:
        return match.group("body")
    return css.split(f"{selector} {{", 1)[1].split("}", 1)[0]


def _render_english(component: object | Callable[[], object]) -> str:
    set_lang("en")
    html = to_xml(component() if callable(component) else component)
    set_lang("bg")
    return html


def test_landing_note_and_workflow_card_spacing_follow_design() -> None:
    """Ticket 1: landing copy, note placement, and card rhythm are enforced."""
    html = _render_english(render_landing)

    assert "Guided Classification" in html
    assert "Chat investigation" not in html
    assert html.index("Choose your workflow") < html.index("Import")
    assert html.index("Import") < html.index("Guided Classification")
    assert "Note: This algorithm is currently optimized" not in html
    assert "Import optimized" in html
    assert "Export mode coming soon" in html
    assert 'id="trade-import"' in html
    assert 'id="trade-export"' in html
    assert "start-work-limitations" not in html

    css = html
    assert "background: #F1F5F9;" in css
    assert "height: 48px;" in css
    assert "border-radius: 6px;" in css
    assert "background: #EFF6FF;" in css
    assert "color: #2563EB;" in css
    assert 'content: "";' in css
    assert ".start-work-session:has(#trade-export:checked)" in css
    assert "startWorkTradeDirection" in css
    assert "border: 1px solid #E2E8F0;" in css
    assert "padding: 8px 16px;" in css
    assert "color: #64748B;" in css
    assert "margin: 0 0 16px 0;" in css
    assert "margin: 0 0 24px 0;" in css
    assert "margin: 0 0 32px 0;" in css
    assert "min-height: 40px;" in css


def test_welcome_bubble_markdown_examples_and_input_specs() -> None:
    """Ticket 2: welcome bubble, markdown, examples, and input controls are correct."""
    welcome_html = _render_english(lambda: WelcomeCard("classification"))
    page_html = _render_english(render_chat_page)
    css = _css()

    assert "_Describe it in detail" not in welcome_html
    assert "<em>Describe it in detail" in welcome_html
    assert "Wooden Pallets" in welcome_html
    assert "vibeSubmitSuggestion" in welcome_html
    assert "Let's classify your product." in welcome_html
    assert "I'll find the correct TARIC / CN code based on your description." in welcome_html
    assert "What are you looking to classify?" in welcome_html
    assert "<textarea" in page_html
    assert "Describe product materials and manufacturing location..." in page_html
    assert "Provide value details or invoice amount..." in page_html

    welcome_block = _css_block(css, ".vibe-welcome-card")
    assert "background-color: #FFFFFF !important;" in welcome_block
    assert "border: 1px solid #E2E8F0 !important;" in welcome_block
    assert "border-radius: 8px !important;" in welcome_block
    assert "padding: 16px !important;" in welcome_block
    assert "max-width: 75% !important;" in welcome_block

    assert "padding: 16px !important;" in _css_block(css, ".vibe-input-container")
    send_block = _css_block(css, ".vibe-send-btn")
    assert "border-radius: 6px !important;" in send_block
    assert "background-color: #2563EB !important;" in send_block


def test_right_panel_empty_state_width_and_headers() -> None:
    """Ticket 3: right panel is fixed-width, structured, and consistently headed."""
    css = _css()
    panel_block = _css_block(css, ".vibe-results-panel")
    section_block = _css_block(css, ".vibe-section-header")

    assert "width: 480px !important;" in panel_block
    assert "flex-shrink: 0 !important;" in panel_block
    assert "font-size: 16px !important;" in section_block
    assert "font-weight: 600 !important;" in section_block
    assert "color: #0F172A !important;" in section_block

    classification_html = _render_english(ClassificationContent)
    origin_html = _render_english(lambda: OriginState({}))
    valuation_html = _render_english(lambda: ValuationState({}))

    for html, tab_name in (
        (classification_html, "Classification"),
        (origin_html, "Origin"),
        (valuation_html, "Valuation"),
    ):
        assert f">{tab_name}</h2>" in html
        assert f"Awaiting details. Start chatting to generate {tab_name} results." in html
        assert "Use the chat on the left" not in html

    assert "Wooden Pallets" not in classification_html

    set_lang("bg")
    bg_origin_html = to_xml(OriginState({}))
    set_lang("bg")
    assert "Awaiting details" not in bg_origin_html
    assert "Очакват се данни" in bg_origin_html  # noqa: RUF001


def test_session_status_dot_uses_design_success_alignment() -> None:
    """Ticket 4: session status indicator uses the semantic success token."""
    css = _css()
    status_block = _css_block(css, ".vibe-session-status")
    dot_block = _css_block(css, ".vibe-status-dot")

    assert "align-items: center !important;" in status_block
    assert "font-size: 12px !important;" in status_block
    assert "font-weight: 500 !important;" in status_block
    assert "color: #64748B !important;" in status_block
    assert "text-transform: uppercase !important;" in status_block
    assert "background-color: #166534 !important;" in dot_block
