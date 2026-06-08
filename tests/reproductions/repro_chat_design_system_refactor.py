"""Reproduce DESIGN.md alignment issues in the chat classification workflow."""

from __future__ import annotations

import re
from pathlib import Path

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.chat.fasthtml_routes import ChatMessage, ClassificationState

ROOT = Path(__file__).resolve().parents[2]
CUSTOM_CSS = ROOT / "app" / "assets" / "custom.css"
PROGRESSIVE_CSS = ROOT / "app" / "assets" / "progressive-loading.css"


def setup_function() -> None:
    """Render assertions against English UI copy."""
    set_lang("en")


def test_classification_result_chat_message_is_contained_card() -> None:
    """Completed classification output should sit inside a standard card."""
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

    assert "vibe-chat-result-card" in html
    assert "4415.20.20.00" in html
    assert "vibe-taric-code-text" in html
    assert "vibe-details-btn" not in html
    assert "Explain this" not in html
    assert "vibe-suggested-action" not in html
    assert "Compare code" not in html


def test_classification_detail_formats_codes_and_error_surface() -> None:
    """TARIC codes and rejected alternatives should use the detail-view contract."""
    html = to_xml(
        ClassificationState(
            {
                "classification": {
                    "taric_code": "4415202000",
                    "description": "Flat pallets; pallet collars",
                    "confidence": "medium",
                    "reasoning": "The description maps directly to flat pallets.",
                    "alternatives": [
                        {
                            "code": "4415100000",
                            "description": "Packing cases, boxes, crates and drums",
                            "reason_rejected": (
                                "This heading covers containers with sides, whereas "
                                "pallets are load boards without sides."
                            ),
                        }
                    ],
                    "bti_references": [
                        {
                            "bti_reference": "PLBTIWIT-2024-001107",
                            "issuing_country": "PL",
                            "nomenclature_code": "44152020************",
                            "binding_status": "persuasive_only",
                            "description_of_goods": "Paleta plaska.",
                            "classification_justification": "AV 1 / AV 6",
                        }
                    ],
                },
                "ecj_rulings": [
                    {
                        "case_number": "62017CJ0592",
                        "title": "Classification of flat pallets under CN heading 4415",
                        "url": "https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:62017CJ0592",
                        "summary": (
                            "The ruling discusses tariff classification of flat pallets "
                            "under CN heading 4415."
                        ),
                        "relevance": "heading match 4415; product overlap: flat, pallet",
                        "confidence_score": 0.91,
                        "semantic_score": 0.83,
                        "heading_match": True,
                        "classification_issue_match": True,
                        "product_overlap_score": 0.67,
                        "relevance_score": 0.91,
                        "relevance_reason": "heading match 4415; product overlap: flat, pallet",
                        "taric_codes_discussed": ["4415"],
                        "detected_headings": ["4415"],
                        "official_source_verified": True,
                    }
                ],
            }
            )
    )

    assert "4415.20.20.00" in html
    assert "4415.10.00.00" in html
    assert "4415.20.20************" in html
    assert "vibe-taric-inline-code" in html
    assert "vibe-alt-rejection" in html
    assert "bi-x-circle-fill" not in html
    assert "vibe-legal-link" in html
    assert "vibe-bti-link" in html
    assert "vibe-evidence-meta-row" in html
    assert "text-decoration: underline" not in html


def test_chat_design_system_css_contract() -> None:
    """Chat CSS should use DESIGN.md canvas, radii, tabs, and link states."""
    css = CUSTOM_CSS.read_text(encoding="utf-8")
    progressive_css = PROGRESSIVE_CSS.read_text(encoding="utf-8")
    combined = f"{css}\n{progressive_css}"

    assert "background-color: var(--ca-canvas) !important;" in css
    assert ".vibe-chat-result-card" in css
    assert "background: #FFFFFF !important;" in css
    assert "border: 1px solid #E2E8F0 !important;" in css
    assert "border-radius: 8px !important;" in css
    assert ".vibe-details-btn" in css
    assert "color: #334155 !important;" in css
    assert ".vibe-details-btn:hover" in css
    assert "border-color: #2563EB !important;" in css
    assert ".vibe-tabs-bar" in css
    assert "align-items: center !important;" in css
    assert "text-decoration: none !important;" in _css_block(css, ".vibe-export-btn")
    assert "gap: 8px !important;" in _css_block(css, ".vibe-tabs-list")
    assert "flex: 0 0 auto !important;" in _css_block(css, ".vibe-tab-btn")
    assert "min-width: 0 !important;" in _css_block(css, ".vibe-tab-btn")
    assert "height: 32px !important;" in _css_block(css, ".vibe-taric-actions")
    assert "width: 32px !important;" in _css_block(css, ".vibe-taric-ext-link,")
    assert "margin: 0 !important;" in _css_block(css, ".vibe-taric-ext-link,")
    assert ".vibe-tab-btn:not(.active)" in css
    assert "color: #64748B !important;" in css
    assert ".vibe-legal-link:hover" in css
    assert ".vibe-alt-rejection" in css
    alt_block = _css_block(css, ".vibe-alt-rejection")
    assert "background: #F8FAFC !important;" in alt_block
    assert "border: 1px solid #E2E8F0 !important;" in alt_block
    assert "color: #64748B !important;" in alt_block
    combined_without_quick_replies = re.sub(
        r"(?ms)^\.vibe-suggested-action \{.*?^\}",
        "",
        combined,
    )
    assert re.search(r"border-radius:\s*999", combined_without_quick_replies) is None


def _css_block(css: str, selector: str) -> str:
    start = css.find(selector)
    assert start >= 0, f"{selector} missing from CSS"
    end = css.find("}", start)
    assert end >= 0, f"{selector} block is not closed"
    return css[start : end + 1]
