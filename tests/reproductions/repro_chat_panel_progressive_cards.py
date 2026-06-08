"""Reproduce right-panel progressive disclosure and evidence card polish."""

from __future__ import annotations

import re
from pathlib import Path

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.chat.fasthtml_routes import ClassificationState

ROOT = Path(__file__).resolve().parents[2]
CUSTOM_CSS = ROOT / "app" / "assets" / "custom.css"


def _source() -> str:
    """Return the app stylesheet."""
    return CUSTOM_CSS.read_text(encoding="utf-8")


def _css_block(css: str, selector: str) -> str:
    """Extract a CSS declaration block by exact selector."""
    match = re.search(rf"(?ms)^{re.escape(selector)} \{{(?P<body>.*?)^\}}", css)
    assert match is not None, f"{selector} missing from CSS"
    return match.group("body")


def _classification_html(confidence: str = "medium") -> str:
    """Render a representative classification detail panel."""
    set_lang("en")
    return to_xml(
        ClassificationState(
            {
                "classification": {
                    "taric_code": "8507600000",
                    "taric_code_formatted": "8507.60.00.00",
                    "description": "Lithium-ion batteries",
                    "confidence": confidence,
                    "reasoning": "Candidate codes overlap.",
                    "classification_warnings": [
                        {
                            "message": (
                                "Similar BTI precedents point to different candidate codes. "
                                "Manual review is recommended."
                            )
                        }
                    ],
                    "alternatives": [],
                    "bti_references": [
                        {
                            "bti_reference": "IEBTIIENEN2024-123",
                            "issuing_country": "IE",
                            "nomenclature_code": "85076000************",
                            "binding_status": "persuasive_only",
                            "description_of_goods": "Rechargeable lithium-ion battery pack.",
                            "classification_justification": "GIR 1 and GIR 6.",
                        }
                    ],
                },
                "ecj_rulings": [
                    {
                        "case_number": "62008CJ0173",
                        "title": "Classification of lithium-ion batteries under CN heading 8507",
                        "url": "https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:62008CJ0173",
                        "summary": (
                            "The Court considered objective product characteristics for "
                            "tariff classification under CN heading 8507."
                        ),
                        "relevance": "heading match 8507; product overlap: lithium-ion, battery",
                        "confidence_score": 0.9,
                        "semantic_score": 0.82,
                        "heading_match": True,
                        "classification_issue_match": True,
                        "product_overlap_score": 0.67,
                        "relevance_score": 0.9,
                        "relevance_reason": "heading match 8507; product overlap: lithium-ion, battery",
                        "taric_codes_discussed": ["8507"],
                        "detected_headings": ["8507"],
                        "official_source_verified": True,
                    }
                ],
            }
        )
    )


def test_confidence_alert_is_expandable_and_collapsed_by_default() -> None:
    """Medium confidence should be a collapsed mini-accordion."""
    html = _classification_html()
    css = _source()
    alert = _css_block(css, ".vibe-confidence-alert")
    toggle = _css_block(css, ".vibe-confidence-alert-toggle")
    toggle_focus = _css_block(css, ".vibe-confidence-alert-toggle:focus, .vibe-confidence-alert-toggle:focus-visible")
    chevron = _css_block(css, ".vibe-confidence-alert-chevron")
    chevron_open = _css_block(css, ".vibe-confidence-alert-toggle[aria-expanded=\"true\"] .vibe-confidence-alert-chevron")
    title = _css_block(css, ".vibe-confidence-alert-title")
    body = _css_block(css, ".vibe-confidence-alert-body")
    open_body = _css_block(css, ".vibe-confidence-alert.is-open .vibe-confidence-alert-body")
    body_text = _css_block(css, ".vibe-confidence-alert-text")

    assert "vibe-confidence-alert-toggle" in html
    assert "vibe-confidence-alert-chevron" in html
    assert "vibe-confidence-alert-body" in html
    assert "aria-expanded=\"false\"" in html
    assert "Similar BTI precedents point to different candidate codes." in html
    assert "class=\"vibe-confidence-alert-text\"" in html

    assert "background: #FEF9C3 !important;" in alert
    assert "border: 1px solid rgba(133, 77, 14, 0.2) !important;" in alert
    assert "border-radius: 6px !important;" in alert
    assert "color: #854D0E !important;" in alert
    assert "margin-bottom: 16px !important;" in alert
    assert "padding: 0 !important;" in alert

    assert "display: flex !important;" in toggle
    assert "justify-content: space-between !important;" in toggle
    assert "align-items: center !important;" in toggle
    assert "cursor: pointer !important;" in toggle
    assert "outline: none !important;" in toggle
    assert "user-select: none !important;" in toggle
    assert "padding: 8px 12px !important;" in toggle
    assert "outline: none !important;" in toggle_focus
    assert "box-shadow: none !important;" in toggle_focus

    assert "transition: transform 0.18s ease !important;" in chevron
    assert "transform: rotate(180deg) !important;" in chevron_open

    assert "margin: 0 !important;" in title
    assert "line-height: 1.2 !important;" in title

    assert "max-height: 0 !important;" in body
    assert "opacity: 0 !important;" in body
    assert "transition: max-height 0.2s ease, opacity 0.18s ease, padding 0.18s ease !important;" in body
    assert "padding: 0 12px 12px 12px !important;" in open_body
    assert "font-size: 12px !important;" in body
    assert "line-height: 1.5 !important;" in body
    assert "margin-top: 4px !important;" in body_text


def test_legal_and_bti_items_use_card_containers() -> None:
    """ECJ and BTI accordion items should render as bordered nested cards."""
    html = _classification_html()
    css = _source()
    card = _css_block(css, ".vibe-evidence-card-lite")
    link = _css_block(css, ".vibe-legal-link, .vibe-bti-link")
    hover = _css_block(css, ".vibe-legal-link:hover, .vibe-bti-link:hover")
    badge = _css_block(css, ".vibe-bti-status-badge")
    meta_strip = _css_block(css, ".vibe-evidence-meta-strip")
    meta_row = _css_block(css, ".vibe-evidence-meta-row")

    assert "vibe-precedent-card" in html
    assert "vibe-bti-card" in html
    assert "62008CJ0173" in html
    assert "IEBTIIENEN2024-123" in html

    assert "background: #FFFFFF !important;" in card
    assert "border: 1px solid #E2E8F0 !important;" in card
    assert "border-radius: 8px !important;" in card
    assert "padding: 16px !important;" in card
    assert "margin-bottom: 12px !important;" in card

    assert "color: #0F172A !important;" in link
    assert "font-size: 14px !important;" in link
    assert "font-weight: 600 !important;" in link
    assert "margin-bottom: 8px !important;" in link
    assert "text-decoration: none !important;" in link
    assert "text-decoration: none !important;" in hover

    assert "border-radius: 6px !important;" in badge
    assert "margin-bottom: 8px !important;" in meta_strip
    assert "margin-bottom: 8px !important;" in meta_row


def test_tab_container_positions_active_border_on_parent_divider() -> None:
    """The tab group should anchor the active underline against the parent divider."""
    css = _source()
    tabs = _css_block(css, ".vibe-tabs-list")
    active = _css_block(css, ".vibe-tab-btn.active")

    assert "position: relative !important;" in tabs
    assert "margin-bottom: -1px !important;" in active
