"""Reproduce chat workflow UI tickets 1-8."""

from __future__ import annotations

import re
from pathlib import Path

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.chat.fasthtml_routes import (
    ChatMessage,
    ClassificationState,
    ValuationState,
)

ROOT = Path(__file__).resolve().parents[2]
CHAT_ROUTES = ROOT / "app" / "pages" / "chat" / "fasthtml_routes.py"
CUSTOM_CSS = ROOT / "app" / "assets" / "custom.css"
MAIN_APP = ROOT / "app" / "main.py"


def _source(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _css_block(css: str, selector: str) -> str:
    match = re.search(rf"(?ms)^{re.escape(selector)} \{{(?P<body>.*?)^\}}", css)
    if match:
        return match.group("body")
    return css.split(f"{selector} {{", 1)[1].split("}", 1)[0]


def test_context_listener_switches_to_classification_for_new_classification_result() -> None:
    """A classification result must activate the classification tab regardless of current tab."""
    source = _source(MAIN_APP)

    assert 'has_new_result = bool(getattr(response, "has_new_result", False))' in source
    assert 'elif response.classification and str(response.stage) in {"classification", "SessionStage.CLASSIFICATION"}:' not in source
    assert "vibeRevealResultsPanel" in source
    assert 'placeholder_msg.get("module")' in source


def test_classification_followup_restores_right_panel_after_loading_state() -> None:
    """Classification follow-ups should refresh the panel even without a new result."""
    source = _source(MAIN_APP)

    assert 'elif active_tab == "classification" and response.classification:' in source
    assert 'panel_content = ClassificationState(resp_data, include_header=False)' in source
    assert '_build_panel_inner(panel_content, "classification")' in source


def test_classification_result_omits_sidebar_focus_action() -> None:
    """Compact classification cards should not render the old sidebar action."""
    html = to_xml(
        ChatMessage(
            {
                "id": 42,
                "role": "assistant",
                "content": "Done",
                "data": (
                    '{"classification": {"taric_code": "8471300000", '
                    '"description": "Portable computer", "confidence": "high"}}'
                ),
            }
        )
    )

    assert "vibeFocusResult" not in html
    assert "View in Sidebar" not in html
    assert "Фокус в панела" not in html


def test_user_bubble_uses_alignment_without_avatar_or_row_reverse() -> None:
    """The user bubble should rely on alignment and color, not avatar chrome."""
    html = to_xml(
        ChatMessage({"id": 7, "role": "user", "content": "Cotton shirt", "data": None})
    )
    css = _source(CUSTOM_CSS)
    user_block = _css_block(css, ".vibe-msg-user")

    assert "vibe-user-bubble" in html
    assert "vibe-avatar" not in html
    assert "row-reverse" not in user_block
    assert "gap: 1rem !important;" not in _css_block(css, ".vibe-msg")
    assert "gap: 8px !important;" in _css_block(css, ".vibe-msg")


def test_input_bar_uses_action_blue_focus_and_slate_attachment_icon() -> None:
    """Input focus and attachment icon follow DESIGN.md tokens without layout shift."""
    css = _source(CUSTOM_CSS)

    assert "border-color: #2563EB !important;" in _css_block(
        css, ".vibe-input-wrapper:focus-within"
    )
    assert "box-shadow: none !important;" in _css_block(
        css, ".vibe-input-wrapper:focus-within"
    )
    assert "color: #64748B !important;" in _css_block(css, ".vibe-input-action")
    assert "display: inline-flex !important;" in _css_block(css, ".vibe-send-btn")


def test_panel_metadata_is_hidden_from_standard_users() -> None:
    """Model/timestamp metadata should not render for standard users."""
    try:
        set_lang("en")
        html = to_xml(
            ClassificationState(
                {
                    "classification": {
                        "taric_code": "8471300000",
                        "description": "Portable computer",
                        "confidence": "high",
                        "model_id": "deepseek-v4-flash",
                        "taric_version": "2026-01-01",
                        "decided_at": "2026-05-24T09:00:00",
                    }
                }
            )
        )
    finally:
        set_lang("bg")

    assert "vibe-lineage-footer" not in html
    assert "Developer Logs" not in html
    assert "vibe-developer-logs" not in html
    assert "sec-classification-lineage" not in html


def test_panel_metadata_is_available_to_developer_roles_at_panel_bottom() -> None:
    """Developer-role render payloads should retain support lineage details."""
    try:
        set_lang("en")
        html = to_xml(
            ClassificationState(
                {
                    "user_role": "developer",
                    "classification": {
                        "taric_code": "8471300000",
                        "description": "Portable computer",
                        "confidence": "high",
                        "model_id": "deepseek-v4-flash",
                        "taric_version": "2026-01-01",
                        "decided_at": "2026-05-24T09:00:00",
                    },
                }
            )
        )
    finally:
        set_lang("bg")

    assert "Developer Logs" in html
    assert html.rfind("vibe-developer-logs") > html.rfind("vibe-feedback")
    assert html.rfind("sec-classification-lineage") > html.rfind("vibe-feedback")


def test_valuation_amount_column_is_right_aligned_and_decimal_formatted() -> None:
    """Amount (EUR) header and cells align right with two decimal places."""
    html = to_xml(
        ValuationState(
            {
                "valuation": {
                    "valuation_method": "Method A",
                    "customs_value": 1234,
                    "breakdown": {
                        "steps": [
                            {"label": "Invoice", "category": "base", "eur_amount": 1234}
                        ]
                    },
                }
            }
        )
    )

    assert 'class="text-end"' in html
    assert "€1,234.00" in html


def test_component_standardization_styles_are_present() -> None:
    """Badges, info boxes, and accordions use the standardized containment rules."""
    css = _source(CUSTOM_CSS)
    source = _source(CHAT_ROUTES)

    assert "border-radius: 6px !important;" in _css_block(css, ".vibe-conf-pill")
    assert "background: #FFFFFF !important;" in _css_block(css, ".vibe-origin-banner")
    assert "border: 1px solid #E2E8F0 !important;" in _css_block(
        css, ".vibe-origin-banner"
    )
    assert "border: none !important;" in _css_block(css, ".vibe-collapsible-section")
    assert "border-start border-3" not in source


def test_navigation_chrome_uses_exact_gap_radius_and_action_blue() -> None:
    """Global chrome spacing and New Session button match DESIGN.md."""
    css = _source(CUSTOM_CSS)

    assert "gap: 8px !important;" in _css_block(css, ".nav-link-custom")
    assert "gap: 8px !important;" in _css_block(css, ".btn-language")
    assert "height: 34px !important;" in _css_block(css, ".header-actions .nav-item")
    assert "width: 16px !important;" in _css_block(css, ".header-actions .bi")
    assert "border-top-color: #64748B !important;" in _css_block(
        css, ".btn-language.dropdown-toggle::after"
    )
    assert "max-width: 160px !important;" in css
    assert ".header-actions .nav-link-operations" in css
    assert ".btn-language span" in css
    new_session = _css_block(css, ".btn-new-session")
    assert "background-color: #2563EB !important;" in new_session
    assert "border-radius: 6px !important;" in new_session


def test_refreshed_results_tabs_remain_localized() -> None:
    """OOB and HTMX tab chrome should use locale keys rather than hardcoded English."""
    source = _source(CHAT_ROUTES)

    assert 't("tabs.classification")' in source
    assert 't("tabs.origin")' in source
    assert 't("tabs.valuation")' in source
    assert 't("btn.export")' in source
    assert '"Classification",' not in source
    assert '"Customs Value",' not in source
