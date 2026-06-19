"""Reproduce Origin chat country corrections, loop guards, and evidence uploads."""

from __future__ import annotations

import asyncio
import io
import zipfile
from unittest.mock import AsyncMock, MagicMock

import pytest
from fasthtml.core import to_xml
from starlette.datastructures import UploadFile

from app.i18n import set_lang
from app.main import _build_chat_origin_evidence_upload, _validate_chat_uploads
from app.pages.chat.fasthtml_routes import OriginState
from app.uploads import UploadValidationError, validate_upload
from customs_assistant.core.conversation import OriginConversationHandler
from customs_assistant.core.models import (
    ClassificationResult,
    ConfidenceLevel,
    OriginEvidence,
    OriginEvidenceBundle,
    OriginEvidenceDraft,
    OriginFlowResult,
    OriginResult,
    OriginSubStage,
    PendingOriginEvidence,
    SessionStage,
    SessionState,
    ValuationResult,
)


def _run(coro):
    """Run an async coroutine in reproduction tests."""

    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _classification() -> ClassificationResult:
    """Return a minimal classification for Origin chat tests."""

    return ClassificationResult(
        taric_code="6403911110",
        taric_code_formatted="6403.91.11.10",
        description="Leather footwear",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Test classification.",
    )


def _session(substage: OriginSubStage = OriginSubStage.DETERMINE) -> SessionState:
    """Return an Origin session with stale downstream state."""

    session = SessionState(session_id="origin-chat-fix", stage=SessionStage.ORIGIN)
    session.classification = _classification()
    session.origin_substage = substage
    session.origin = OriginResult(
        hs_code="640391",
        agreement="No agreement",
        status="likely_does_not_qualify",
        confidence=ConfidenceLevel.LOW,
        explanation="Stale Denmark result.",
    )
    session.valuation = ValuationResult(
        transaction_value=100,
        currency="EUR",
        customs_value=100,
        duty_rate=5,
        duty_amount=5,
        total_landed_cost=105,
    )
    session.conversation_context.trade_direction = "import"
    session.conversation_context.source_country = "From Denmark"
    session.conversation_context.target_market = "From Denmark"
    session.conversation_context.proof_of_origin_available = False
    return session


def _docx_bytes(text: str) -> bytes:
    """Build a minimal DOCX package containing document text."""

    document_xml = (
        "<?xml version='1.0' encoding='UTF-8' standalone='yes'?>"
        "<w:document xmlns:w='http://schemas.openxmlformats.org/wordprocessingml/2006/main'>"
        "<w:body><w:p><w:r><w:t>"
        f"{text}"
        "</w:t></w:r></w:p></w:body></w:document>"
    )
    content_types = (
        "<?xml version='1.0' encoding='UTF-8'?>"
        "<Types xmlns='http://schemas.openxmlformats.org/package/2006/content-types'>"
        "<Default Extension='rels' ContentType='application/vnd.openxmlformats-package.relationships+xml'/>"
        "<Default Extension='xml' ContentType='application/xml'/>"
        "<Override PartName='/word/document.xml' "
        "ContentType='application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml'/>"
        "</Types>"
    )
    relationships = (
        "<?xml version='1.0' encoding='UTF-8'?>"
        "<Relationships xmlns='http://schemas.openxmlformats.org/package/2006/relationships'>"
        "<Relationship Id='rId1' "
        "Type='http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument' "
        "Target='word/document.xml'/>"
        "</Relationships>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", relationships)
        archive.writestr("word/document.xml", document_xml)
    return buffer.getvalue()


@pytest.mark.asyncio
async def test_denmark_to_turkey_correction_updates_partner_and_clears_stale_valuation() -> None:
    """A natural correction should replace stale country assumptions."""

    engine = MagicMock()
    engine.determine_origin = AsyncMock(
        return_value=OriginFlowResult(
            status="requires_more_info",
            trade_direction="import",
            agreement="EU-Turkey customs union",
            next_field="proof_of_origin_available",
            next_question="Do you hold proof of origin?",
        )
    )
    handler = OriginConversationHandler(engine)
    session = _session()

    await handler.handle_turn(session, "I got confused. They are from Turkey.")

    request = engine.determine_origin.await_args.args[0]
    assert request.partner_country == "Turkey"
    assert session.conversation_context.source_country == "Turkey"
    assert session.conversation_context.target_market == "Turkey"
    assert session.conversation_context.proof_of_origin_available is None
    assert session.valuation is None


@pytest.mark.asyncio
async def test_japan_transit_answer_sets_direct_transport_false_once() -> None:
    """Transit wording should set direct_transport=False and ask for route evidence."""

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
    session = _session(OriginSubStage.ASK_DIRECT_TRANSPORT)
    session.conversation_context.source_country = "Japan"
    session.conversation_context.target_market = "Japan"
    session.conversation_context.proof_of_origin_available = True

    response = await handler.handle_turn(
        session,
        "No, first they travelled to Ukraine, and from there to Europe.",
    )

    request = engine.determine_origin.await_args.args[0]
    assert request.direct_transport is False
    assert session.conversation_context.direct_transport is False
    assert session.origin_substage == OriginSubStage.ASK_DIRECT_TRANSPORT
    assert response.origin is None
    assert "non-manipulation evidence" in (response.input_prompt or "")
    assert "single or through transport document" in (response.input_prompt or "")
    assert "cannot claim preferential origin" not in response.message


@pytest.mark.asyncio
async def test_short_yes_variant_advances_proof_prompt() -> None:
    """A short yes typo should be accepted as proof availability."""

    engine = MagicMock()
    engine.determine_origin = AsyncMock(
        return_value=OriginFlowResult(
            status="direct_transport_required",
            trade_direction="import",
            agreement="CETA (EU-Canada)",
            next_field="direct_transport",
            next_question="Did the goods travel directly from Canada to the EU?",
        )
    )
    handler = OriginConversationHandler(engine)
    session = _session(OriginSubStage.ASK_PROOF)
    session.conversation_context.source_country = "Canada"
    session.conversation_context.target_market = "Canada"
    session.conversation_context.proof_of_origin_available = None

    response = await handler.handle_turn(session, "ye")

    request = engine.determine_origin.await_args.args[0]
    assert request.proof_of_origin_available is True
    assert session.conversation_context.proof_of_origin_available is True
    assert "directly from canada" in (response.input_prompt or "").lower()
    assert "proofs of origin available" not in (response.input_prompt or "").lower()


def test_first_proof_prompt_uses_suggested_action_buttons() -> None:
    """The first proof prompt should keep answer options in quick replies."""

    handler = OriginConversationHandler(MagicMock())
    session = _session(OriginSubStage.ASK_PROOF)

    response = handler._map_result_to_response(
        session,
        OriginFlowResult(
            status="proof_required",
            trade_direction="import",
            agreement="CETA (EU-Canada)",
            accepted_proofs=["origin_declaration", "statement_on_invoice"],
        ),
    )

    prompt = response.input_prompt or ""
    assert "I've identified **CETA (EU-Canada)** for this route." in prompt
    assert "Do you have Origin Declaration or Statement on Invoice available" in prompt
    assert "Accepted proofs" not in prompt
    assert "origin_declaration" not in prompt
    assert "statement_on_invoice" not in prompt
    assert "Please answer" not in prompt
    assert "upload the proof document" not in prompt
    assert [action.label for action in response.suggested_actions] == [
        "Yes (Proof Available)",
        "No (No Proof)",
        "No more information",
    ]


def test_bulgarian_first_proof_prompt_uses_localized_actions() -> None:
    """Bulgarian proof prompts should keep answer options in quick replies."""

    handler = OriginConversationHandler(MagicMock())
    session = _session(OriginSubStage.ASK_PROOF)
    session.language = "bg"

    response = handler._map_result_to_response(
        session,
        OriginFlowResult(
            status="proof_required",
            trade_direction="import",
            agreement="CETA (EU-Canada)",
            accepted_proofs=["origin_declaration", "statement_on_invoice"],
        ),
    )

    prompt = response.input_prompt or ""
    assert "Разполагате ли" in prompt
    assert "Декларация за произход" in prompt
    assert "Декларация върху фактура" in prompt
    assert "origin_declaration" not in prompt
    assert "statement_on_invoice" not in prompt
    assert "Моля, отговорете" not in prompt
    assert "качете документа" not in prompt
    assert "Please answer" not in prompt
    assert [action.label for action in response.suggested_actions] == [
        "Да (Има доказателство)",
        "Не (Няма доказателство)",
        "Няма повече информация",
    ]


@pytest.mark.asyncio
async def test_directly_from_partner_sets_direct_transport_true() -> None:
    """Direct route wording should satisfy the direct-transport prompt."""

    engine = MagicMock()
    engine.determine_origin = AsyncMock(
        return_value=OriginFlowResult(
            status="preferential",
            trade_direction="import",
            agreement="EU-Turkey Customs Union",
            explanation="Direct transport is confirmed.",
        )
    )
    handler = OriginConversationHandler(engine)
    session = _session(OriginSubStage.ASK_DIRECT_TRANSPORT)
    session.conversation_context.source_country = "Turkey"
    session.conversation_context.target_market = "Turkey"
    session.conversation_context.proof_of_origin_available = True

    await handler.handle_turn(session, "Directly from Turkey")

    request = engine.determine_origin.await_args.args[0]
    assert request.partner_country == "Turkey"
    assert request.direct_transport is True
    assert session.conversation_context.direct_transport is True


def test_first_direct_transport_prompt_uses_suggested_actions() -> None:
    """The first transport prompt should move options into quick replies."""

    handler = OriginConversationHandler(MagicMock())
    session = _session(OriginSubStage.ASK_DIRECT_TRANSPORT)

    response = handler._map_result_to_response(
        session,
        OriginFlowResult(
            status="direct_transport_required",
            trade_direction="import",
            agreement="CETA (EU-Canada)",
            next_field="direct_transport",
            next_question="Did the goods travel directly from Canada to the EU?",
        ),
    )

    prompt = response.input_prompt or ""
    assert "Did the goods travel directly from Canada to the EU" in prompt
    assert "yes/direct transport" not in prompt
    assert "no/via transit" not in prompt
    assert "customs-control certificate" not in prompt
    assert [action.label for action in response.suggested_actions] == [
        "Yes (Direct Transport)",
        "No (Via Transit)",
        "No more information",
    ]


def test_bulgarian_first_direct_transport_prompt_uses_localized_actions() -> None:
    """Bulgarian transport prompts should expose localized quick replies."""

    handler = OriginConversationHandler(MagicMock())
    session = _session(OriginSubStage.ASK_DIRECT_TRANSPORT)
    session.language = "bg"

    response = handler._map_result_to_response(
        session,
        OriginFlowResult(
            status="direct_transport_required",
            trade_direction="import",
            agreement="CETA (EU-Canada)",
            next_field="direct_transport",
            next_question="Пътуваха ли стоките директно от Канада до ЕС?",
        ),
    )

    prompt = response.input_prompt or ""
    assert "да/директен транспорт" not in prompt
    assert "не/през транзит" not in prompt
    assert "удостоверение за митнически контрол" not in prompt
    assert "Please answer" not in prompt
    assert [action.label for action in response.suggested_actions] == [
        "Да (Директен транспорт)",
        "Не (През транзит)",
        "Няма повече информация",
    ]


def test_bulgarian_affirmative_replies_with_negated_side_clauses_parse_true() -> None:
    """Bulgarian yes/direct answers should survive unrelated negated clauses."""

    handler = OriginConversationHandler(MagicMock())

    assert (
        handler._parse_bool_answer(
            handler._normalize_origin_intent(
                "Да, имам доказателство за произход, но не е качено."
            )
        )
        is True
    )
    assert (
        handler._parse_direct_transport_answer(
            "Да, директен транспорт, не през транзит."
        )
        is True
    )
    assert handler._parse_direct_transport_answer("Не, през транзит.") is False


@pytest.mark.asyncio
async def test_directly_alone_sets_direct_transport_true() -> None:
    """A one-word direct route answer should satisfy the transport prompt."""

    engine = MagicMock()
    engine.determine_origin = AsyncMock(
        return_value=OriginFlowResult(
            status="preferential",
            trade_direction="import",
            agreement="CETA (EU-Canada)",
            explanation="Direct transport is confirmed.",
        )
    )
    handler = OriginConversationHandler(engine)
    session = _session(OriginSubStage.ASK_DIRECT_TRANSPORT)
    session.conversation_context.source_country = "Canada"
    session.conversation_context.target_market = "Canada"
    session.conversation_context.proof_of_origin_available = True

    await handler.handle_turn(session, "Directly")

    request = engine.determine_origin.await_args.args[0]
    assert request.direct_transport is True
    assert session.conversation_context.direct_transport is True


@pytest.mark.asyncio
async def test_repeated_direct_transport_prompt_closes_as_review_required() -> None:
    """The same unanswered Origin prompt should terminate instead of looping."""

    engine = MagicMock()
    engine.determine_origin = AsyncMock(
        return_value=OriginFlowResult(
            status="direct_transport_required",
            trade_direction="import",
            agreement="EU-Japan EPA",
            next_field="direct_transport",
            next_question="Did the goods travel directly from Japan to the EU?",
        )
    )
    handler = OriginConversationHandler(engine)
    session = _session(OriginSubStage.ASK_DIRECT_TRANSPORT)
    session.conversation_context.source_country = "Japan"
    session.conversation_context.target_market = "Japan"
    session.conversation_context.proof_of_origin_available = True

    first = await handler.handle_turn(session, "I am not sure.")
    second = await handler.handle_turn(session, "I am not sure.")
    third = await handler.handle_turn(session, "I am not sure.")

    assert first.needs_input is True
    assert "please answer" not in (second.input_prompt or "").lower()
    assert "whether the shipment was direct" in (second.input_prompt or "").lower()
    assert third.origin is not None
    assert third.origin.status == "likely_does_not_qualify"
    assert third.origin.finality == "requires_review"
    assert third.origin.preference_eligible is False
    assert "non-preferential treatment" in third.message.lower()


@pytest.mark.asyncio
async def test_origin_docx_upload_creates_pending_draft_without_auto_apply() -> None:
    """Uploaded Origin evidence should be draft-only until user confirmation."""

    content = _docx_bytes(
        "Statement on origin. Country of origin: Japan. "
        "Goods transported directly under customs control."
    )
    upload = validate_upload("origin-proof.docx", content)
    pending = await _build_chat_origin_evidence_upload([upload])
    assert pending.draft.filenames == ["origin-proof.docx"]
    assert pending.draft.extracted_text_chars > 0

    engine = MagicMock()
    engine.determine_origin = AsyncMock(
        return_value=OriginFlowResult(
            status="direct_transport_required",
            trade_direction="import",
            agreement="EU-Japan EPA",
            next_field="direct_transport",
            next_question="Did the goods travel directly from Japan to the EU?",
        )
    )
    handler = OriginConversationHandler(engine)
    session = _session(OriginSubStage.ASK_PROOF)
    session.pending_origin_evidence = pending

    response = await handler.handle_turn(session, "Uploaded origin evidence: origin-proof.docx")

    assert response.origin_evidence_draft is not None
    assert session.conversation_context.proof_of_origin_available is False
    engine.determine_origin.assert_not_awaited()


@pytest.mark.asyncio
async def test_origin_pending_evidence_confirmation_applies_draft() -> None:
    """Confirmed pending evidence should merge into the Origin context."""

    evidence = OriginEvidenceBundle(
        proofs=[
            OriginEvidence(
                evidence_type="statement_on_origin",
                status="present",
                value="Statement on origin",
            )
        ],
        direct_transport=OriginEvidence(
            evidence_type="non_alteration",
            status="present",
            value="Customs control certificate",
        ),
    )
    pending = PendingOriginEvidence(
        draft=OriginEvidenceDraft(
            filenames=["proof.docx"],
            summary_lines=["Proof of origin detected: Statement on origin"],
            claimed_origin_country="Japan",
            proof_type="statement_on_origin",
            direct_transport_evidence=["Customs control certificate"],
        ),
        evidence=evidence,
    )
    engine = MagicMock()
    engine.determine_origin = AsyncMock(
        return_value=OriginFlowResult(
            status="preferential",
            trade_direction="import",
            agreement="EU-Japan EPA",
            explanation="Preferential origin is supported.",
        )
    )
    handler = OriginConversationHandler(engine)
    session = _session(OriginSubStage.ASK_PROOF)
    session.pending_origin_evidence = pending

    await handler.handle_turn(session, "apply evidence")

    request = engine.determine_origin.await_args.args[0]
    assert request.partner_country == "Japan"
    assert request.proof_of_origin_available is True
    assert request.proof_of_origin_type == "statement_on_origin"
    assert request.evidence is not None
    assert request.evidence.direct_transport is not None


@pytest.mark.asyncio
async def test_empty_origin_evidence_draft_cannot_be_applied() -> None:
    """Irrelevant uploads should not be applicable Origin evidence."""

    pending = PendingOriginEvidence(
        draft=OriginEvidenceDraft(
            filenames=["random-invoice.png"],
            summary_lines=["No structured origin facts were confidently extracted."],
        ),
        evidence=OriginEvidenceBundle(review_required=True),
    )
    engine = MagicMock()
    engine.determine_origin = AsyncMock(
        return_value=OriginFlowResult(
            status="requires_more_info",
            trade_direction="import",
            agreement="EU-Turkey Customs Union",
            next_field="origin_evidence",
            next_question="Provide the missing origin evidence.",
        )
    )
    handler = OriginConversationHandler(engine)
    session = _session(OriginSubStage.ASK_BOM)
    session.pending_origin_evidence = pending
    session.conversation_context.source_country = "Turkey"
    session.conversation_context.target_market = "Turkey"

    notice = await handler.handle_turn(
        session,
        "Uploaded origin evidence: random-invoice.png",
    )
    applied = await handler.handle_turn(session, "apply evidence")
    acknowledged = await handler.handle_turn(session, "ok")

    assert "Origin Evidence Not Recognized" in notice.message
    assert "apply evidence" not in notice.message.lower()
    assert "Origin Evidence Not Applied" in applied.message
    assert session.pending_origin_evidence is None
    assert session.conversation_context.origin_evidence.review_required is False
    assert session.conversation_context.bill_of_materials is None
    assert acknowledged.needs_input is True
    assert session.conversation_context.bill_of_materials is None
    engine.determine_origin.assert_awaited_once()


@pytest.mark.asyncio
async def test_bulgarian_empty_origin_evidence_draft_is_not_applicable() -> None:
    """Bulgarian empty-upload handling should be localized and non-applicable."""

    pending = PendingOriginEvidence(
        draft=OriginEvidenceDraft(
            filenames=["random-invoice.png"],
            summary_lines=["No structured origin facts were confidently extracted."],
        ),
        evidence=OriginEvidenceBundle(review_required=True),
    )
    engine = MagicMock()
    engine.determine_origin = AsyncMock()
    handler = OriginConversationHandler(engine)
    session = _session(OriginSubStage.ASK_BOM)
    session.language = "bg"
    session.pending_origin_evidence = pending
    session.conversation_context.source_country = "Turkey"
    session.conversation_context.target_market = "Turkey"

    notice = await handler.handle_turn(
        session,
        "Uploaded origin evidence: random-invoice.png",
    )
    ignored = await handler.handle_turn(session, "игнорирай доказателство")

    assert "Доказателството за произход не е разпознато" in notice.message
    assert "Не бяха извлечени надеждни структурирани факти за произход." in notice.message
    assert "apply evidence" not in notice.message
    assert "игнорирай доказателство" in notice.message
    assert "Игнорирах каченото доказателство за произход" in ignored.message
    assert session.pending_origin_evidence is None
    engine.determine_origin.assert_not_awaited()


@pytest.mark.asyncio
async def test_what_now_after_ignored_upload_does_not_become_bom() -> None:
    """Meta follow-ups at the evidence step should not be stored as BOM facts."""

    engine = MagicMock()
    engine.determine_origin = AsyncMock()
    handler = OriginConversationHandler(engine)
    session = _session(OriginSubStage.ASK_BOM)
    session.conversation_context.source_country = "Canada"
    session.conversation_context.target_market = "Canada"
    session.conversation_context.proof_of_origin_available = True
    session.conversation_context.direct_transport = True

    response = await handler.handle_turn(session, "What now?")

    assert response.needs_input is True
    assert "BOM" in (response.input_prompt or response.message)
    assert session.conversation_context.bill_of_materials is None
    engine.determine_origin.assert_not_awaited()


def test_origin_upload_validation_accepts_docs_only_on_origin_tab() -> None:
    """Origin can accept DOCX evidence while Classification remains image-only."""

    docx_upload = validate_upload("proof.docx", _docx_bytes("Statement on origin."))
    pdf_upload = validate_upload(
        "proof.pdf",
        b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n",
    )
    png_upload = validate_upload(
        "proof.png",
        (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01"
            b"\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
            b"\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01"
            b"\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
        ),
    )

    accepted = _run(
        _validate_chat_uploads(
            [
                UploadFile(filename=docx_upload.filename, file=io.BytesIO(docx_upload.content)),
                UploadFile(filename=pdf_upload.filename, file=io.BytesIO(pdf_upload.content)),
                UploadFile(filename=png_upload.filename, file=io.BytesIO(png_upload.content)),
            ],
            "origin",
        )
    )
    assert [upload.filename for upload in accepted] == [
        "proof.docx",
        "proof.pdf",
        "proof.png",
    ]

    with pytest.raises(
        UploadValidationError,
        match="Classification chat accepts image uploads only",
    ):
        _run(
            _validate_chat_uploads(
                [UploadFile(filename=docx_upload.filename, file=io.BytesIO(docx_upload.content))],
                "classification",
            )
        )


def test_origin_pending_panel_renders_assumptions_prompt_and_draft() -> None:
    """The right panel should render pending Origin state instead of blank content."""

    set_lang("en")
    html = to_xml(
        OriginState(
            {
                "input_prompt": "Apply or ignore the uploaded origin evidence?",
                "origin_assumptions": [
                    "Trade direction: import",
                    "Partner/origin country: Japan",
                ],
                "origin_evidence_draft": {
                    "filenames": ["proof.docx"],
                    "summary_lines": ["Proof of origin detected: Statement on origin"],
                    "warnings": ["BOM was not found."],
                },
            }
        )
    ).lower()

    assert "origin in progress" in html
    assert "current assumptions" in html
    assert "partner/origin country: japan" in html
    assert "pending question" in html
    assert "uploaded evidence draft" in html
    assert "proof.docx" in html


def test_origin_pending_panel_renders_bulgarian_labels() -> None:
    """Pending Origin panel labels should follow the active UI language."""

    set_lang("bg")
    try:
        html = to_xml(
            OriginState(
                {
                    "input_prompt": "Качете друг документ за произход.",
                    "origin_assumptions": [
                        "Посока на търговията: внос",
                        "Партньорска държава/държава на произход: Канада",
                    ],
                    "origin_evidence_draft": {
                        "filenames": ["proof.docx"],
                        "summary_lines": [
                            "Не бяха извлечени структурирани факти за произход."
                        ],
                        "warnings": ["BOM не беше намерен."],
                    },
                }
            )
        ).lower()
    finally:
        set_lang("en")

    assert "произходът е в процес" in html
    assert "текущи допускания" in html
    assert "чакащ въпрос" in html
    assert "чернова от качено доказателство" in html
    assert "бележки за преглед" in html
    assert "origin in progress" not in html
