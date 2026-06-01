"""Reproduce classification-complete message containment regressions."""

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


def test_classification_complete_block_has_surface_wrapper() -> None:
    """The whole classification-complete block should be one contained surface."""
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
                    '"suggested_actions":[{"label":"Check origin",'
                    '"message":"Check origin","target_tab":"origin"}]}'
                ),
            }
        )
    )

    surface_index = html.index("vibe-classification-complete-surface")
    assert surface_index < html.index("vibe-taric-chat-card")
    assert surface_index < html.index("vibe-suggested-action")
    assert "bi-check-circle-fill" in html


def test_classification_complete_surface_css_contract() -> None:
    """The classification-complete surface should match DESIGN.md containment."""
    css = _source()
    block = _css_block(css, ".vibe-classification-complete-surface")

    assert "background-color: #FFFFFF !important;" in block
    assert "border: 1px solid #E2E8F0 !important;" in block
    assert "border-radius: 8px !important;" in block
    assert "padding: 24px !important;" in block
    assert "box-shadow: 0 1px 2px 0 rgba(0, 0, 0, 0.05) !important;" in block
    assert "display: flex !important;" in block
    assert "flex-direction: column !important;" in block
    assert "gap: 16px !important;" in block
