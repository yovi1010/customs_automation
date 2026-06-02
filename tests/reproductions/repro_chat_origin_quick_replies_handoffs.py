"""Reproduce Origin chat quick-reply and handoff UX gaps."""

from __future__ import annotations

import json
import re
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.chat.fasthtml_routes import (
    ChatMessage,
    OriginState,
    SuggestedActionDock,
)
from customs_assistant.core.conversation import OriginConversationHandler
from customs_assistant.core.models import (
    ClassificationResult,
    ConfidenceLevel,
    OriginEvidence,
    OriginEvidenceBundle,
    OriginEvidenceDraft,
    OriginResult,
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
    session = SessionState(session_id="origin-quick-replies", stage=SessionStage.ORIGIN)
    session.classification = _classification()
    session.origin_substage = substage
    session.conversation_context.trade_direction = "import"
    session.conversation_context.source_country = "Japan"
    session.conversation_context.target_market = "Japan"
    session.conversation_context.trade_agreement = "EU-Japan EPA"
    session.conversation_context.proof_of_origin_available = True
    return session


def test_quick_reply_pill_css_contract() -> None:
    """Suggested actions should render as compact quick-reply pills."""

    css = CUSTOM_CSS.read_text(encoding="utf-8")
    block = _css_block(css, ".vibe-suggested-action")
    hover = _css_block(css, ".vibe-suggested-action:hover")

    assert "background: #FFFFFF !important;" in block
    assert "border: 1px solid #CBD5E1 !important;" in block
    assert "color: #2563EB !important;" in block
    assert "border-radius: 999px !important;" in block
    assert "padding: 6px 16px !important;" in block
    assert "font-size: 13px !important;" in block
    assert "cursor: pointer !important;" in block
    assert "transition: all 0.2s" in block
    assert "background: #EFF6FF !important;" in hover
    assert "border-color: #2563EB !important;" in hover


def test_user_attachment_card_shows_filename_and_extension_meta() -> None:
    """Uploaded files should look like structured attachment cards."""

    html = to_xml(
        ChatMessage(
            {
                "id": 201,
                "role": "user",
                "content": "Uploaded origin evidence: faktura.png",
                "data": None,
            }
        )
    )
    css = CUSTOM_CSS.read_text(encoding="utf-8")
    card = _css_block(css, ".vibe-attachment-card")
    name = _css_block(css, ".vibe-attachment-name")
    meta = _css_block(css, ".vibe-attachment-meta")

    assert "vibe-attachment-card" in html
    assert "bi-paperclip" in html
    assert "faktura.png" in html
    assert "PNG" in html
    assert "Uploaded origin evidence:" not in html
    assert "background: #FFFFFF !important;" in card
    assert "border: 1px solid #2563EB !important;" in card
    assert "border-radius: 6px !important;" in card
    assert "padding: 8px 12px !important;" in card
    assert "display: flex !important;" in card
    assert "align-items: center !important;" in card
    assert "gap: 8px !important;" in card
    assert "color: #0F172A !important;" in name
    assert "font-size: 14px !important;" in name
    assert "font-weight: 500 !important;" in name
    assert "color: #64748B !important;" in meta
    assert "font-size: 12px !important;" in meta


@pytest.mark.asyncio
async def test_ignored_origin_evidence_hands_off_with_quick_replies() -> None:
    """Ignoring an upload should ask what to do next and expose quick replies."""

    engine = MagicMock()
    engine.determine_origin = AsyncMock()
    handler = OriginConversationHandler(engine)
    session = _origin_session(OriginSubStage.ASK_BOM)
    session.pending_origin_evidence = PendingOriginEvidence(
        draft=OriginEvidenceDraft(
            filenames=["supplier-note.pdf"],
            summary_lines=["Proof type detected: statement on origin."],
        ),
        evidence=OriginEvidenceBundle(
            proofs=[
                OriginEvidence(
                    evidence_type="statement_on_origin",
                    status="needs_review",
                    value="Statement on origin",
                )
            ]
        ),
    )

    response = await handler.handle_turn(session, "ignore evidence")

    assert "I ignored the uploaded origin evidence" in response.message
    assert "Would you like to try uploading a different document" in response.message
    assert "conclude the assessment without preferential origin" in response.message
    assert response.pending_question_summary == "Choose the next origin step."
    assert [action.label for action in response.suggested_actions] == [
        "Try another upload",
        "No more information",
    ]
    assert [action.message for action in response.suggested_actions] == [
        "Try another upload",
        "I do not have more information",
    ]
    engine.determine_origin.assert_not_awaited()


@pytest.mark.asyncio
async def test_origin_evidence_confirmation_has_clickable_apply_ignore_replies() -> None:
    """Pending usable evidence should expose apply/ignore quick replies."""

    engine = MagicMock()
    engine.determine_origin = AsyncMock()
    handler = OriginConversationHandler(engine)
    session = _origin_session(OriginSubStage.ASK_BOM)
    session.pending_origin_evidence = PendingOriginEvidence(
        draft=OriginEvidenceDraft(
            filenames=["supplier-note.pdf"],
            summary_lines=["Proof type detected: statement on origin."],
        ),
        evidence=OriginEvidenceBundle(
            proofs=[
                OriginEvidence(
                    evidence_type="statement_on_origin",
                    status="needs_review",
                    value="Statement on origin",
                )
            ]
        ),
    )

    response = await handler.handle_turn(
        session,
        "Uploaded origin evidence: supplier-note.pdf",
    )

    assert [action.label for action in response.suggested_actions] == [
        "Apply evidence",
        "Ignore evidence",
    ]
    assert [action.message for action in response.suggested_actions] == [
        "apply evidence",
        "ignore evidence",
    ]
    engine.determine_origin.assert_not_awaited()


@pytest.mark.asyncio
async def test_try_another_upload_quick_reply_does_not_become_bom() -> None:
    """The retry-upload quick reply should not be stored as BOM content."""

    engine = MagicMock()
    engine.determine_origin = AsyncMock()
    handler = OriginConversationHandler(engine)
    session = _origin_session(OriginSubStage.ASK_BOM)

    response = await handler.handle_turn(session, "Try another upload")

    assert response.needs_input is True
    assert "upload a different origin document" in response.message.lower()
    assert session.conversation_context.bill_of_materials is None
    assert [action.message for action in response.suggested_actions] == [
        "I do not have more information"
    ]
    engine.determine_origin.assert_not_awaited()


@pytest.mark.asyncio
async def test_try_another_upload_clears_pending_evidence_confirmation() -> None:
    """Retrying upload while evidence is pending should clear the stale draft."""

    engine = MagicMock()
    engine.determine_origin = AsyncMock()
    handler = OriginConversationHandler(engine)
    session = _origin_session(OriginSubStage.ASK_BOM)
    session.pending_origin_evidence = PendingOriginEvidence(
        draft=OriginEvidenceDraft(
            filenames=["supplier-note.pdf"],
            summary_lines=["Proof type detected: statement on origin."],
        ),
        evidence=OriginEvidenceBundle(
            proofs=[
                OriginEvidence(
                    evidence_type="statement_on_origin",
                    status="needs_review",
                    value="Statement on origin",
                )
            ]
        ),
    )

    response = await handler.handle_turn(session, "Try another upload")

    assert session.pending_origin_evidence is None
    assert "upload a different origin document" in response.message.lower()
    assert "Confirm Origin Evidence" not in response.message
    engine.determine_origin.assert_not_awaited()


def test_quick_replies_render_only_in_bottom_dock() -> None:
    """Assistant suggested actions should render above the composer, not in bubbles."""

    data = {
        "suggested_actions": [
            {
                "id": "try_another_upload",
                "label": "Try another upload",
                "target_tab": "origin",
                "message": "Try another upload",
            },
            {
                "id": "origin_no_more_information",
                "label": "No more information",
                "target_tab": "origin",
                "message": "I do not have more information",
            },
        ]
    }
    bubble_html = to_xml(
        ChatMessage(
            {
                "id": 202,
                "role": "assistant",
                "content": "Choose the next step.",
                "data": json.dumps(data),
            }
        )
    )
    dock_html = to_xml(SuggestedActionDock(data))

    assert "vibe-suggested-actions" not in bubble_html
    assert "Try another upload" not in bubble_html
    assert "No more information" not in bubble_html
    assert "vibe-suggested-actions" in dock_html
    assert "vibe-quick-reply-dock" in dock_html
    assert "Try another upload" in dock_html
    assert "No more information" in dock_html
    assert "vibeSendSuggestedAction" in dock_html


def test_origin_panel_humanizes_snake_case_proof_names() -> None:
    """Right-panel proof cards should never expose backend enum names."""

    set_lang("en")
    origin = OriginResult(
        hs_code="8507600000",
        agreement="EU-Japan Economic Partnership Agreement",
        status="likely_does_not_qualify",
        confidence=ConfidenceLevel.HIGH,
        explanation="No proof of origin available.",
        proof_of_origin={
            "accepted_proofs": ["origin_declaration", "statement_on_invoice"],
        },
    )

    html = to_xml(OriginState({"origin": origin.model_dump()}, include_header=False))

    assert "origin_declaration" not in html
    assert "statement_on_invoice" not in html
    assert "Origin Declaration" in html
    assert "Statement on Invoice" in html


def test_requires_more_info_origin_panel_is_concise_and_badge_is_readable() -> None:
    """Right panel should show factual summary, not duplicate chat prose."""

    set_lang("en")
    origin = OriginResult(
        hs_code="6403911110",
        agreement="EU-Japan EPA",
        status="requires_more_info",
        confidence=ConfidenceLevel.LOW,
        explanation=(
            "Preferential origin cannot be determined from the information currently "
            "available for Japan. Missing evidence: BOM, HS codes of inputs."
        ),
        missing_information=[
            "BOM with component origin and value breakdown",
            "HS codes of non-originating inputs",
        ],
    )

    html = to_xml(OriginState({"origin": origin.model_dump()}, include_header=False))

    assert "Requires more information" in html
    assert "? REQUIRES MORE INFORMATION" not in html
    assert "Preferential origin cannot be determined from the information currently" not in html
    assert "Status: Requires more information" in html
    assert "Missing: BOM with component origin and value breakdown; HS codes of non-originating inputs" in html
