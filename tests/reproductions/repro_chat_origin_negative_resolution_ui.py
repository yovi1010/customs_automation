"""Reproduce Origin chat UX loops and markdown/attachment rendering gaps."""

from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fasthtml.core import to_xml

from app.pages.chat.fasthtml_routes import ChatMessage, OriginState
from customs_assistant.core.conversation import OriginConversationHandler
from customs_assistant.core.models import (
    ClassificationResult,
    ConfidenceLevel,
    OriginEvidenceBundle,
    OriginEvidenceDraft,
    OriginFlowResult,
    OriginSubStage,
    PendingOriginEvidence,
    SessionStage,
    SessionState,
)

ROOT = Path(__file__).resolve().parents[2]
CUSTOM_CSS = ROOT / "app" / "assets" / "custom.css"


def _css_block(css: str, selector: str) -> str:
    match = re.search(rf"(?ms)^{re.escape(selector)} \{{(?P<body>.*?)^\}}", css)
    assert match is not None, f"{selector} block not found"
    return match.group("body")


def _classification() -> ClassificationResult:
    return ClassificationResult(
        taric_code="6403911110",
        taric_code_formatted="6403.91.11.10",
        description="Leather footwear",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Test classification.",
    )


def _origin_session(substage: OriginSubStage) -> SessionState:
    session = SessionState(session_id="origin-negative-resolution", stage=SessionStage.ORIGIN)
    session.classification = _classification()
    session.origin_substage = substage
    session.conversation_context.trade_direction = "import"
    session.conversation_context.source_country = "Japan"
    session.conversation_context.target_market = "Japan"
    session.conversation_context.trade_agreement = "EU-Japan EPA"
    session.conversation_context.proof_of_origin_available = True
    return session


def test_assistant_markdown_headers_and_bold_render_in_chat_bubble() -> None:
    """Assistant markdown should render instead of leaking raw `##` or `**`."""

    html = to_xml(
        ChatMessage(
            {
                "id": 101,
                "role": "assistant",
                "content": "## Origin Evidence Not Recognized\n\nUse **yes** to continue.",
                "data": None,
            }
        )
    )

    assert "<h2" in html
    assert "Origin Evidence Not Recognized</h2>" in html
    assert "<strong>yes</strong>" in html
    assert "## Origin Evidence" not in html
    assert "**yes**" not in html


def test_origin_pending_panel_uses_markdown_and_pending_summary() -> None:
    """The side panel should use concise summary copy and render markdown."""

    html = to_xml(
        OriginState(
            {
                "input_prompt": "I need whether the goods moved directly from Japan to the EU.",
                "pending_question_summary": "Provide **non-manipulation evidence** for the transit route.",
                "origin_assumptions": [
                    "Agreement: **EU-Japan Economic Partnership Agreement**",
                    "Proof held: **yes**",
                ],
            },
            include_header=False,
        )
    )

    assert "I need whether" not in html
    assert "<strong>non-manipulation evidence</strong>" in html
    assert "<strong>EU-Japan Economic Partnership Agreement</strong>" in html
    assert "<strong>yes</strong>" in html
    assert "**EU-Japan" not in html


def test_uploaded_origin_evidence_renders_as_attachment_card() -> None:
    """Upload messages should look like attachments, not typed raw text."""

    html = to_xml(
        ChatMessage(
            {
                "id": 102,
                "role": "user",
                "content": "Uploaded origin evidence: faktura.png, transport.pdf",
                "data": None,
            }
        )
    )

    assert "vibe-attachment-card" in html
    assert "bi-paperclip" in html
    assert "faktura.png" in html
    assert "transport.pdf" in html
    assert "Uploaded origin evidence:" not in html


def test_chat_bubble_markdown_attachment_and_progress_badge_css_contract() -> None:
    """Chat CSS should match the requested DESIGN.md refinements."""

    css = CUSTOM_CSS.read_text(encoding="utf-8")
    assistant = _css_block(css, ".vibe-assistant-bubble")
    user = _css_block(css, ".vibe-user-bubble")
    h2 = _css_block(css, ".vibe-bubble h2")
    attachment = _css_block(css, ".vibe-attachment-card")
    badge = _css_block(css, ".vibe-origin-progress-badge")

    assert "max-width: 85% !important;" in assistant
    assert "max-width: 85% !important;" in user
    assert "background-color: #FFFFFF !important;" in assistant
    assert "border: 1px solid #E2E8F0 !important;" in assistant
    assert "border-radius: 8px !important;" in assistant
    assert "padding: 16px !important;" in assistant
    assert "font-size: 16px !important;" in h2
    assert "font-weight: 600 !important;" in h2
    assert "color: #0F172A !important;" in h2
    assert "letter-spacing: -0.01em !important;" in h2
    assert "background: #FFFFFF !important;" in attachment
    assert "border: 1px solid #E2E8F0 !important;" in attachment
    assert "border-radius: 6px !important;" in attachment
    assert "background-color: #FEF9C3 !important;" in badge
    assert "color: #854D0E !important;" in badge
    assert "font-weight: 500 !important;" in badge
    assert "font-size: 12px !important;" in badge
    assert "border-radius: 6px !important;" in badge
    assert "padding: 4px 8px !important;" in badge


@pytest.mark.asyncio
async def test_no_via_transit_offers_non_preferential_resolution() -> None:
    """A negative transport answer should conclude instead of asking again."""

    engine = MagicMock()
    engine.determine_origin = AsyncMock(
        return_value=OriginFlowResult(
            status="requires_more_info",
            trade_direction="import",
            agreement="EU-Japan EPA",
            next_field="direct_transport_or_non_manipulation",
            next_question="Provide non-manipulation evidence.",
        )
    )
    handler = OriginConversationHandler(engine)
    session = _origin_session(OriginSubStage.ASK_DIRECT_TRANSPORT)

    response = await handler.handle_turn(session, "No, it went via transit.")

    assert session.origin_substage == OriginSubStage.CONFIRM_NON_PREFERENTIAL
    assert response.origin is not None
    assert response.origin.status == "likely_does_not_qualify"
    assert response.needs_input is True
    assert "cannot claim preferential origin" in response.message
    assert "Shall I finalize" in (response.input_prompt or "")
    assert response.pending_question_summary == "Confirm non-preferential finalization."
    assert "Provide non-manipulation evidence." not in (response.input_prompt or "")


@pytest.mark.asyncio
async def test_bad_transport_upload_offers_non_preferential_resolution() -> None:
    """Bad mandatory evidence extraction should not send the user back into the loop."""

    engine = MagicMock()
    engine.determine_origin = AsyncMock()
    handler = OriginConversationHandler(engine)
    session = _origin_session(OriginSubStage.ASK_DIRECT_TRANSPORT)
    session.conversation_context.direct_transport = False
    session.pending_origin_evidence = PendingOriginEvidence(
        draft=OriginEvidenceDraft(
            filenames=["faktura.png"],
            summary_lines=["No structured origin facts were confidently extracted."],
        ),
        evidence=OriginEvidenceBundle(review_required=True),
    )

    response = await handler.handle_turn(session, "Uploaded origin evidence: faktura.png")

    assert "Origin Evidence Not Recognized" in response.message
    assert "cannot claim preferential origin" in response.message
    assert response.pending_question_summary == "Confirm non-preferential finalization."
    assert session.pending_origin_evidence is None
    engine.determine_origin.assert_not_awaited()


@pytest.mark.asyncio
async def test_continue_during_negative_resolution_does_not_loop() -> None:
    """Meta follow-ups after a dead end should keep the conclusion, not repeat evidence prompts."""

    engine = MagicMock()
    engine.determine_origin = AsyncMock()
    handler = OriginConversationHandler(engine)
    session = _origin_session(OriginSubStage.CONFIRM_NON_PREFERENTIAL)

    response = await handler.handle_turn(session, "Continue")

    assert response.needs_input is True
    assert "Shall I finalize" in (response.input_prompt or "")
    assert "Provide non-manipulation evidence" not in response.message
    assert response.pending_question_summary == "Confirm non-preferential finalization."


@pytest.mark.asyncio
async def test_confirm_negative_resolution_transitions_to_valuation() -> None:
    """Confirming the dead end should finalize non-preferential origin."""

    engine = MagicMock()
    engine.determine_origin = AsyncMock()
    handler = OriginConversationHandler(engine)
    session = _origin_session(OriginSubStage.CONFIRM_NON_PREFERENTIAL)

    response = await handler.handle_turn(session, "Yes, finalize it.")

    assert response.stage == SessionStage.VALUATION
    assert response.origin is not None
    assert response.origin.status == "likely_does_not_qualify"
    assert "Assessment finalized as Non-Preferential Origin." in response.message
    assert "You can view the summary on the right" in response.message
    assert "Valuation" in response.message
    assert "Based on the lack of non-manipulation evidence" not in response.message
    assert "❌" not in response.message
