"""Reproduce designer feedback for the chat classification side panel."""

from __future__ import annotations

from pathlib import Path

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.chat.fasthtml_routes import ClassificationState, OriginState, ValuationState

ROOT = Path(__file__).resolve().parents[2]
CUSTOM_CSS = ROOT / "app" / "assets" / "custom.css"


def _css_block(selector: str) -> str:
    """Return the CSS block for a selector from ``custom.css``.

    Args:
        selector: CSS selector to locate.

    Returns:
        CSS block body including declarations.

    Raises:
        AssertionError: If the selector cannot be found.
    """

    css = CUSTOM_CSS.read_text(encoding="utf-8")
    start = css.find(selector)
    assert start >= 0, f"Missing CSS selector: {selector}"
    brace = css.find("{", start)
    end = css.find("}", brace)
    assert brace >= 0 and end >= 0, f"Malformed CSS block: {selector}"
    return css[brace + 1 : end]


def test_chat_sources_are_inline_metadata_not_an_accordion() -> None:
    """Source counts should be small metadata beneath the TARIC description."""

    try:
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
    finally:
        set_lang("en")

    assert "Източници и решения" not in html
    assert "sec-classification-sources" not in html
    assert "Виж пълните правни източници" not in html
    assert "vibe-source-meta" in html
    assert "Източници: 1 ОТИ, 1 TARIC" in html
    assert html.index("vibe-taric-description") < html.index("vibe-source-meta")


def test_developer_log_is_hidden_for_standard_users() -> None:
    """Lineage details should not be rendered without an admin/developer role."""

    html = to_xml(
        ClassificationState(
            {
                "classification": {
                    "taric_code": "8471300000",
                    "description": "Portable computer",
                    "confidence": "high",
                    "model_id": "gemini-3.1-flash-lite",
                    "prompt_sha": "abc123",
                    "correlation_id": "corr-123",
                }
            }
        )
    )

    assert "vibe-developer-logs" not in html
    assert "Developer Logs" not in html
    assert "Prompt SHA" not in html
    assert "Correlation ID" not in html


def test_developer_log_is_available_for_admin_or_developer_roles() -> None:
    """Admin/developer render payloads should retain the support lineage panel."""

    html = to_xml(
        ClassificationState(
            {
                "user_roles": ["customs_agent", "developer"],
                "classification": {
                    "taric_code": "8471300000",
                    "description": "Portable computer",
                    "confidence": "high",
                    "model_id": "gemini-3.1-flash-lite",
                    "prompt_sha": "abc123",
                    "correlation_id": "corr-123",
                },
            }
        )
    )

    assert "vibe-developer-logs" in html
    assert "Developer Logs" in html
    assert "Prompt SHA" in html
    assert "Correlation ID" in html


def test_developer_log_is_hidden_for_all_standard_chat_panels() -> None:
    """Origin and valuation panels should also hide lineage from standard users."""

    origin_html = to_xml(
        OriginState(
            {
                "origin": {
                    "hs_code": "8471.30",
                    "agreement": "EU-Japan EPA",
                    "status": "likely_qualifies",
                    "confidence": "high",
                    "explanation": "Origin supported.",
                    "model_id": "gpt-5-mini",
                    "prompt_sha": "abc123def456",
                    "correlation_id": "sess-origin",
                }
            }
        )
    )
    valuation_html = to_xml(
        ValuationState(
            {
                "valuation": {
                    "valuation_method": "Transaction Value (Article 70)",
                    "customs_value": 8925.0,
                    "duty_rate": 0.0,
                    "duty_amount": 0.0,
                    "breakdown": {"steps": []},
                    "model_id": "gpt-5-mini",
                    "prompt_sha": "abc123def456",
                    "correlation_id": "sess-valuation",
                }
            }
        )
    )

    assert "vibe-developer-logs" not in origin_html
    assert "Prompt SHA" not in origin_html
    assert "vibe-developer-logs" not in valuation_html
    assert "Prompt SHA" not in valuation_html


def test_chat_focus_ring_uses_design_system_action_blue() -> None:
    """Accordion and debug summary focus should use the polished blue ring."""

    block = _css_block(".vibe-accordion-header:focus-visible")

    assert "outline: none !important;" in block
    assert "box-shadow: 0 0 0 2px #2563EB !important;" in block
    assert "border-radius: 4px !important;" in block
