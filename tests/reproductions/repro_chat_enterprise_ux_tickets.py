"""Reproduce chat enterprise UX tickets for result-panel and chat polish."""

from __future__ import annotations

from pathlib import Path

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.chat.fasthtml_routes import (
    CarryoverInlinePrompt,
    ChatMessage,
    ClassificationState,
    _parse_reasoning,
)

ROOT = Path(__file__).resolve().parents[2]
CHAT_ROUTES = ROOT / "app" / "pages" / "chat" / "fasthtml_routes.py"


def setup_function() -> None:
    """Run reproduction assertions against English UI copy."""
    set_lang("en")


def test_reasoning_panel_renders_only_narrative_text() -> None:
    """Classification reasoning must not repeat summary or expose debug fields."""
    html = to_xml(
        _parse_reasoning(
            {
                "taric_code": "0702001007",
                "description": "Cherry tomatoes",
                "confidence": "high",
                "confidence_reasoning": "The item is clearly described as tomatoes.",
                "regulatory_warnings": [{"measure_type_id": 277}],
                "debug_metadata": {"prompt_sha": "abc123"},
                "model_provider": "deepseek",
                "gir_rule_applied": "GIR 1",
            }
        )
    )

    assert "The item is clearly described as tomatoes." in html
    assert "0702001007" not in html
    assert "Cherry tomatoes" not in html
    assert "HIGH" not in html
    assert "regulatory_warnings" not in html
    assert "debug_metadata" not in html
    assert "model_provider" not in html
    assert "gir_rule_applied" not in html
    assert "measure_type_id" not in html


def test_low_confidence_uses_one_primary_alert() -> None:
    """Low-confidence results should not stack provisional and review warnings."""
    html = to_xml(
        ClassificationState(
            {
                "classification": {
                    "taric_code": "6403999610",
                    "description": "Sports footwear",
                    "confidence": "low",
                    "reasoning": "Only women's shoes provided; material composition unknown.",
                    "classification_warnings": [
                        {
                            "message": (
                                "Similar BTI precedents point to different candidate "
                                "codes. Manual review is required."
                            )
                        }
                    ],
                }
            }
        )
    )

    assert html.count("vibe-low-confidence-alert") == 1
    assert "Warning: Low Confidence" in html
    assert "Similar BTI precedents point to different candidate codes." in html
    assert "vibe-provisional-banner" not in html
    assert "classification-warning-panel" not in html


def test_low_confidence_uses_specific_warning_without_generic_guidance() -> None:
    """Low-confidence alerts should not prepend unrelated warning copy."""
    html = to_xml(
        ClassificationState(
            {
                "classification": {
                    "taric_code": "6403999610",
                    "description": "Sports footwear",
                    "confidence": "low",
                    "reasoning": "Only women's shoes provided; material composition unknown.",
                    "classification_warnings": [
                        {"message": "Specificity score is below the review threshold."}
                    ],
                }
            }
        )
    )

    assert "Specificity score is below the review threshold." in html
    assert "Similar BTI precedents point to different candidate codes." not in html
    assert "Manual review is recommended." not in html
    assert html.count("vibe-low-confidence-alert") == 1


def test_regulatory_warnings_render_structured_rows_without_raw_dicts() -> None:
    """Regulatory warnings should become readable rows, never raw dictionaries."""
    html = to_xml(
        ClassificationState(
            {
                "classification": {
                    "taric_code": "0702001007",
                    "description": "Cherry tomatoes",
                    "confidence": "high",
                    "reasoning": "The item is clearly described as tomatoes.",
                    "regulatory_warnings": [
                        {
                            "measure_type_id": 277,
                            "label": "Prohibition/restriction",
                            "severity": "review_required",
                            "manual_signoff_required": True,
                            "summary": (
                                "TN Entry under this subheading is subject to the "
                                "conditions laid down in the relevant Union provisions."
                            ),
                            "source_url": "https://example.test/taric",
                        }
                    ],
                }
            }
        )
    )

    assert "vibe-regulatory-warning-row" in html
    assert "Restriction/licence exposure" in html
    assert "Manual signoff required" in html
    assert "measure_type_id" not in html
    assert "manual_signoff_required" not in html
    assert "{&#x27;" not in html


def test_regulatory_warnings_sanitize_stringified_and_nested_payloads() -> None:
    """Stringified or nested warning payloads should never render as raw values."""
    html = to_xml(
        ClassificationState(
            {
                "classification": {
                    "taric_code": "0702001007",
                    "description": "Cherry tomatoes",
                    "confidence": "high",
                    "reasoning": "The item is clearly described as tomatoes.",
                    "regulatory_warnings": (
                        "[{'measure_type_id': 277, 'label': 'Prohibition/restriction', "
                        "'manual_signoff_required': True, 'summary': {'raw': 'nested'}}]"
                    ),
                }
            }
        )
    )

    assert "vibe-regulatory-warning-row" in html
    assert "Manual signoff required" in html
    assert "raw" not in html
    assert "nested" not in html
    assert "{&#x27;" not in html


def test_carryover_prompt_is_chat_bubble_not_right_panel_card() -> None:
    """The carryover decision should live in the chat stream."""
    html = to_xml(
        CarryoverInlinePrompt(
            tab="origin",
            taric="0702.00.10.07",
            desc="Cherry tomatoes",
        )
    )

    assert "vibe-carryover-bubble" in html
    assert "Do you want to use classification" in html
    assert "Use this TARIC code" in html
    assert "Start fresh" in html
    assert "vibe-inline-prompt-box" not in html


def test_carryover_prompt_uses_current_taric_data_not_transient_flag() -> None:
    """Persisted classifications with panel data should still trigger carryover."""
    source = CHAT_ROUTES.read_text(encoding="utf-8")

    assert "var needsPrompt = taricCode && tabKey !== 'classification';" in source
    assert "window._vibeLatestClassification" in source
    assert "vibeRememberClassificationFromPanel();" in source
    assert "window._vibeClassificationReady && taricCode" not in source
    assert "htmx.ajax('GET', '/chat/history?module='" in source
    assert "target: '#chat-area'" in source
    assert "swap: 'outerHTML'" in source
    assert "fetch('/chat/history" not in source
    assert "fetch('/chat/carryover-prompt" not in source


def test_chat_messages_do_not_render_avatar_icons() -> None:
    """Sender alignment and bubble color are sufficient without avatar icons."""
    user_html = to_xml(
        ChatMessage({"id": 7, "role": "user", "content": "Cotton shirt", "data": None})
    )
    assistant_html = to_xml(
        ChatMessage({"id": 8, "role": "assistant", "content": "Tell me more.", "data": None})
    )

    assert "vibe-avatar" not in user_html
    assert "vibe-avatar" not in assistant_html
    assert "vibe-user-bubble" in user_html
    assert "vibe-assistant-bubble" in assistant_html
