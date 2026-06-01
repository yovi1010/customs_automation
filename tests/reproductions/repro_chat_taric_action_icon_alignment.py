"""Reproduce TARIC action icon alignment in chat classification results."""

from __future__ import annotations

import re
from pathlib import Path

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.chat.fasthtml_routes import ClassificationState

ROOT = Path(__file__).resolve().parents[2]
CUSTOM_CSS = ROOT / "app" / "assets" / "custom.css"


def _css() -> str:
    return CUSTOM_CSS.read_text(encoding="utf-8")


def _css_block(css: str, selector: str) -> str:
    match = re.search(rf"(?ms)^{re.escape(selector)} \{{(?P<body>.*?)^\}}", css)
    if match:
        return match.group("body")
    return css.split(f"{selector} {{", 1)[1].split("}", 1)[0]


def _render_classification_html() -> str:
    set_lang("en")
    html = to_xml(
        ClassificationState(
            {
                "classification": {
                    "taric_code": "8471300000",
                    "taric_code_formatted": "8471.30.00.00",
                    "description": "Portable automatic data-processing machine.",
                    "confidence": "high",
                    "reasoning": "Machine is portable and contains CPU, keyboard, and display.",
                }
            }
        )
    )
    set_lang("bg")
    return html


def test_taric_action_icons_render_in_dedicated_action_row() -> None:
    """TARIC external-link and copy buttons must be grouped beside the code."""

    html = _render_classification_html()

    assert "vibe-taric-card" in html
    assert "vibe-taric-actions" in html
    assert "vibe-taric-ext-link" in html
    assert "vibe-taric-copy-btn" in html
    assert html.count("vibe-taric-action-icon") == 2
    assert "View on EU TARIC database" in html
    assert "Copy TARIC code" in html


def test_taric_action_icon_css_prevents_overlap() -> None:
    """The TARIC action row and buttons use fixed square icon geometry."""

    css = _css()

    header_block = _css_block(css, ".vibe-taric-code-header")
    card_block = _css_block(css, ".vibe-taric-card")
    actions_block = _css_block(css, ".vibe-taric-actions")
    button_block = _css_block(css, ".vibe-taric-ext-link,\n.vibe-taric-copy-btn")
    icon_block = _css_block(css, ".vibe-taric-action-icon")

    assert "display: flex !important;" in header_block
    assert "align-items: center !important;" in header_block
    assert "gap: 8px !important;" in header_block
    assert "display: flex !important;" in card_block
    assert "justify-content: flex-start !important;" in card_block
    assert "display: flex !important;" in actions_block
    assert "align-items: center !important;" in actions_block
    assert "flex-shrink: 0 !important;" in actions_block
    assert "display: inline-flex !important;" in button_block
    assert "width: 32px !important;" in button_block
    assert "height: 32px !important;" in button_block
    assert "min-width: 32px !important;" in button_block
    assert "min-height: 32px !important;" in button_block
    assert "padding: 0 !important;" in button_block
    assert "width: 1rem !important;" in icon_block
    assert "height: 1rem !important;" in icon_block
    assert "flex: 0 0 1rem !important;" in icon_block
