"""Reproduce chat secondary action button styling regressions."""

from __future__ import annotations

import re
from pathlib import Path

from fasthtml.core import to_xml

from app.pages.chat.fasthtml_routes import ChatMessage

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


def test_classification_result_renders_remaining_secondary_action_buttons() -> None:
    """Classification cards should trim sidebar/explain actions and keep next steps."""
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
    assert "vibe-suggested-action" in html
    assert "Explain this" not in html
    assert "Compare code" in html


def test_chat_secondary_action_button_css_contract() -> None:
    """Secondary chat actions should use neutral premium button styling."""
    css = _source()

    for selector in (".vibe-details-btn", ".vibe-suggested-action"):
        block = _css_block(css, selector)
        assert "background: #FFFFFF !important;" in block
        assert "border: 1px solid #E2E8F0 !important;" in block
        assert "color: #334155 !important;" in block
        assert "border-radius: 6px !important;" in block
        assert "padding: 8px 16px !important;" in block
        assert "font-size: 14px !important;" in block

    for selector in (".vibe-details-btn:hover", ".vibe-suggested-action:hover"):
        block = _css_block(css, selector)
        assert "background: #F8FAFC !important;" in block
        assert "border-color: #CBD5E1 !important;" in block
        assert "color: #0F172A !important;" in block
        assert "#2563EB" not in block
