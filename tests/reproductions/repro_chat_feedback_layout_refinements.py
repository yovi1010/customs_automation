"""Reproduce the chat layout refinements requested from UI feedback."""

from __future__ import annotations

import re
from pathlib import Path

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.chat.fasthtml_routes import (
    ChatMessage,
    ClassificationState,
    SuggestedActionDock,
    render_chat_page,
)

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


def setup_function() -> None:
    """Render assertions against English UI copy."""
    set_lang("en")


def test_classification_complete_chat_card_uses_short_summary_without_actions() -> None:
    """The left chat result should be concise; actions live in the composer dock."""
    long_description = (
        "Lithium-ion accumulators, including lithium-ion polymer accumulators, "
        "with a nominal voltage of 48 V or more but not more than 50.4 V and a "
        "nominal energy between 0.3 kWh and 0.9 kWh."
    )
    html = to_xml(
        ChatMessage(
            {
                "id": 42,
                "role": "assistant",
                "content": "Classification complete",
                "module": "classification",
                "data": (
                    '{"classification":{"taric_code":"8507600000",'
                    f'"description":{long_description!r},'
                    '"product_summary":"Lithium-ion batteries"},'
                    '"suggested_actions":[{"label":"Explain this",'
                    '"message":"Explain this","target_tab":"classification"},'
                    '{"label":"View in Sidebar","message":"View in Sidebar",'
                    '"target_tab":"classification"},'
                    '{"label":"Compare code","message":"Compare code",'
                    '"target_tab":"classification"},'
                    '{"label":"Check origin","message":"Check origin",'
                    '"target_tab":"origin"}]}'
                ).replace("'", '"'),
            }
        )
    )

    assert "Lithium-ion batteries" in html
    assert "nominal energy between" not in html
    assert "View in Sidebar" not in html
    assert "vibe-details-btn" not in html
    assert "Explain this" not in html
    assert "Compare code" not in html
    assert "Check origin" not in html
    assert "vibe-suggested-action" not in html


def test_suggested_actions_render_under_assistant_message() -> None:
    """Remaining secondary actions should render under the assistant message."""

    html = to_xml(
        ChatMessage(
            {
                "id": 43,
                "role": "assistant",
                "content": "Classification complete",
                "module": "classification",
                "data": (
                    '{"classification":{"taric_code":"8507600000",'
                    '"description":"Lithium-ion batteries"},'
                    '"suggested_actions":[{"label":"Explain this",'
                    '"message":"Explain this","target_tab":"classification"},'
                    '{"label":"Compare code","message":"Compare code",'
                    '"target_tab":"classification"},'
                    '{"label":"Check origin","message":"Check origin",'
                    '"target_tab":"origin"}]}'
                ),
            },
            show_suggested_actions=True,
        )
    )
    dock_html = to_xml(SuggestedActionDock({"suggested_actions": []}))

    assert "vibe-suggested-action" in html
    assert "Explain this" not in html
    assert "Compare code" in html
    assert "Check origin" in html
    assert "vibe-quick-reply-dock" in dock_html
    assert "vibe-suggested-action" not in dock_html


def test_classification_complete_actions_stay_in_single_gap_row() -> None:
    """Anchored quick replies should render as one 8px flex row."""
    block = _css_block(_source(), ".vibe-suggested-actions")

    assert "display: flex !important;" in block
    assert "flex-wrap: wrap !important;" in block
    assert "gap: 8px !important;" in block


def test_right_panel_uses_480px_width_and_header_export() -> None:
    """Export should live in the result header above the tabs row."""
    html = to_xml(render_chat_page())
    css = _source()
    panel = _css_block(css, ".vibe-results-panel")
    panel_child = _css_block(css, ".vibe-split-view > .vibe-panel:last-child")

    assert "width: 480px !important;" in panel
    assert "max-width: 480px !important;" in panel
    assert "flex: 0 0 480px !important;" in panel
    assert "width: 480px !important;" in panel_child
    assert "max-width: 480px !important;" in panel_child

    header_index = html.index("vibe-result-header")
    export_index = html.index("vibe-export-btn")
    tabs_index = html.index("vibe-tabs-bar")
    assert header_index < export_index < tabs_index


def test_right_panel_header_and_tabs_css_contract() -> None:
    """Header owns Export; tabs remain a left-aligned group on the divider."""
    css = _source()
    header = _css_block(css, ".vibe-result-header")
    export = _css_block(css, ".vibe-result-header .vibe-export-btn")
    tabs = _css_block(css, ".vibe-tabs-bar")
    active = _css_block(css, ".vibe-tab-btn.active")

    assert "position: relative !important;" in header
    assert "display: flex !important;" in header
    assert "align-items: center !important;" in header
    assert "position: absolute !important;" in export
    assert "right: 24px !important;" in export
    assert "top: 50% !important;" in export
    assert "justify-content: flex-start !important;" in tabs
    assert "border-bottom: 1px solid #E2E8F0 !important;" in tabs
    assert "margin-bottom: -1px !important;" in active


def test_medium_confidence_alert_is_collapsed_progressive_disclosure() -> None:
    """Medium confidence warnings should render as collapsed progressive disclosure."""
    html = to_xml(
        ClassificationState(
            {
                "classification": {
                    "taric_code": "8507600000",
                    "taric_code_formatted": "8507.60.00.00",
                    "description": "Lithium-ion batteries",
                    "confidence": "medium",
                    "reasoning": "Candidate codes overlap.",
                    "classification_warnings": [
                        {
                            "message": (
                                "Similar BTI precedents point to different candidate codes. "
                                "Manual review is recommended."
                            )
                        }
                    ],
                }
            }
        )
    )
    css = _source()
    alert = _css_block(css, ".vibe-confidence-alert")
    toggle = _css_block(css, ".vibe-confidence-alert-toggle")
    title = _css_block(css, ".vibe-confidence-alert-title")
    body = _css_block(css, ".vibe-confidence-alert-body")
    open_body = _css_block(css, ".vibe-confidence-alert.is-open .vibe-confidence-alert-body")
    body_text = _css_block(css, ".vibe-confidence-alert-text")

    assert 'class="vibe-confidence-alert-body"' in html
    assert 'class="vibe-confidence-alert-text"' in html
    assert "aria-expanded=\"false\"" in html
    assert "vibe-confidence-alert-chevron" in html
    assert "background: #FEF9C3 !important;" in alert
    assert "border: 1px solid rgba(133, 77, 14, 0.2) !important;" in alert
    assert "border-radius: 6px !important;" in alert
    assert "margin-bottom: 16px !important;" in alert
    assert "padding: 0 !important;" in alert
    assert "display: flex !important;" in toggle
    assert "justify-content: space-between !important;" in toggle
    assert "align-items: center !important;" in toggle
    assert "cursor: pointer !important;" in toggle
    assert "outline: none !important;" in toggle
    assert "user-select: none !important;" in toggle
    assert "padding: 8px 12px !important;" in toggle
    assert "font-size: 14px !important;" in title
    assert "font-weight: 600 !important;" in title
    assert "margin: 0 !important;" in title
    assert "line-height: 1.2 !important;" in title
    assert "max-height: 0 !important;" in body
    assert "opacity: 0 !important;" in body
    assert "padding: 0 12px 12px 12px !important;" in open_body
    assert "font-size: 12px !important;" in body
    assert "font-weight: 400 !important;" in body
    assert "line-height: 1.5 !important;" in body
    assert "margin-top: 4px !important;" in body_text


def test_classification_description_normalizes_break_tags_and_status_order() -> None:
    """Serialized line breaks should display as text flow, with confidence first."""
    html = to_xml(
        ClassificationState(
            {
                "classification": {
                    "taric_code": "8507600015",
                    "taric_code_formatted": "8507.60.00.15",
                    "description": "Lithium-ion accumulators c:<br> <br>- Nominal capacity 8.8 Ah",
                    "confidence": "high",
                    "reasoning": "Clear heading match.",
                }
            }
        )
    )

    assert "&lt;br&gt;" not in html
    assert "c:&lt;br" not in html
    assert "vibe-conf-pill vibe-conf-high" in html
    assert html.index("vibe-conf-pill vibe-conf-high") < html.index("vibe-taric-description")


def test_alternative_rejection_copy_is_humanized_for_bulgarian_chat() -> None:
    """Developer-facing alternative reasons should become user-facing review copy."""
    set_lang("bg")
    html = to_xml(
        ClassificationState(
            {
                "classification": {
                    "taric_code": "8507600015",
                    "taric_code_formatted": "8507.60.00.15",
                    "description": "Литиево-йонни акумулатори",
                    "confidence": "high",
                    "alternatives": [
                        {
                            "code": "8507600090",
                            "description": "Други",
                            "reason_rejected": (
                                "LLM selected a residual Other code without explaining why "
                                "no more specific child applied; specificity score -10.00."
                            ),
                        }
                    ],
                }
            }
        )
    )

    assert "Отхвърлен" in html
    assert "твърде общ" in html
    assert "LLM selected" not in html
    assert "specificity score" not in html


def test_classification_sources_render_inline_metadata() -> None:
    """Chat source counts should render as muted metadata, not an accordion."""
    set_lang("bg")
    html = to_xml(
        ClassificationState(
            {
                "classification": {
                    "taric_code": "8507600015",
                    "taric_code_formatted": "8507.60.00.15",
                    "description": "Литиево-йонни акумулатори",
                    "confidence": "high",
                    "bti_references": [
                        {
                            "bti_reference": "LTBTI2025-DEC-0080/14",
                            "nomenclature_code": "85076000",
                            "binding_status": "binding_on_user",
                            "status": "valid",
                        }
                    ],
                }
            }
        )
    )

    assert "vibe-source-meta" in html
    assert "Източници: 1 ОТИ, 1 TARIC" in html
    assert "Източници и решения" not in html
    assert "Виж пълните правни източници" not in html
    assert "source-citation-card" not in html


def test_alternatives_considered_uses_subtle_rejected_style() -> None:
    """Rejected alternatives should use restrained warning styling."""
    block = _css_block(_source(), ".vibe-alt-rejection")

    assert "background: #FFF7ED !important;" in block
    assert "border: 1px solid #FED7AA !important;" in block
    assert "color: #9A3412 !important;" in block
    assert "font-size: 12px !important;" in block
    assert "display: flex !important;" in block
    assert "gap: 8px !important;" in block
