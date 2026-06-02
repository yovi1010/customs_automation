"""Reproduce chat secondary action button styling regressions."""

from __future__ import annotations

import re
from pathlib import Path

from fasthtml.core import to_xml

from app.pages.chat.fasthtml_routes import ChatMessage, SuggestedActionDock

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


def test_classification_result_keeps_actions_out_of_message_bubble() -> None:
    """Classification cards should not render quick replies beside the bubble."""
    html = to_xml(
        ChatMessage(
            {
                "id": 42,
                "role": "assistant",
                "content": "Classification complete",
                "module": "classification",
                "data": (
                    '{"classification":{"taric_code":"4415202000",'
                    '"description":"Flat pallets; pallet collars"},'
                    '"suggested_actions":[{"label":"Explain this",'
                    '"message":"Explain this","target_tab":"classification"},'
                    '{"label":"Compare code","message":"Compare code",'
                    '"target_tab":"classification"}]}'
                ),
            }
        )
    )

    assert "vibe-details-btn" not in html
    assert "vibe-suggested-action" not in html
    assert "Explain this" not in html
    assert "Compare code" not in html


def test_assistant_message_renders_remaining_secondary_action_buttons() -> None:
    """Anchored quick replies should trim sidebar/explain actions and keep next steps."""

    html = to_xml(
        ChatMessage(
            {
                "id": 43,
                "role": "assistant",
                "content": "Classification complete",
                "module": "classification",
                "data": (
                    '{"classification":{"taric_code":"4415202000",'
                    '"description":"Flat pallets; pallet collars"},'
                    '"suggested_actions":[{"label":"Explain this",'
                    '"message":"Explain this","target_tab":"classification"},'
                    '{"label":"Compare code","message":"Compare code",'
                    '"target_tab":"classification"}]}'
                ),
            },
            show_suggested_actions=True,
        )
    )
    dock_html = to_xml(SuggestedActionDock({"suggested_actions": []}))

    assert "vibe-suggested-action" in html
    assert "Explain this" not in html
    assert "Compare code" in html
    assert "vibe-quick-reply-dock" in dock_html
    assert "vibe-suggested-action" not in dock_html


def test_chat_secondary_action_button_css_contract() -> None:
    """Secondary chat actions should use neutral premium button styling."""
    css = _source()

    details_block = _css_block(css, ".vibe-details-btn")
    assert "background: #FFFFFF !important;" in details_block
    assert "border: 1px solid #E2E8F0 !important;" in details_block
    assert "color: #334155 !important;" in details_block
    assert "border-radius: 6px !important;" in details_block
    assert "padding: 8px 16px !important;" in details_block
    assert "font-size: 14px !important;" in details_block

    suggested_block = _css_block(css, ".vibe-suggested-action")
    assert "background: #FFFFFF !important;" in suggested_block
    assert "border: 1px solid #CBD5E1 !important;" in suggested_block
    assert "color: #2563EB !important;" in suggested_block
    assert "border-radius: 999px !important;" in suggested_block
    assert "padding: 6px 16px !important;" in suggested_block
    assert "font-size: 13px !important;" in suggested_block

    details_hover = _css_block(css, ".vibe-details-btn:hover")
    assert "background: #F8FAFC !important;" in details_hover
    assert "border-color: #CBD5E1 !important;" in details_hover
    assert "color: #0F172A !important;" in details_hover

    suggested_hover = _css_block(css, ".vibe-suggested-action:hover")
    assert "background: #EFF6FF !important;" in suggested_hover
    assert "border-color: #2563EB !important;" in suggested_hover
