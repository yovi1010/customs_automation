"""Reproduce Valuation chat carryover and document-intake behavior."""

from __future__ import annotations

import io
import json
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fasthtml.core import to_xml

from app.i18n import set_lang
from app.main import _build_chat_valuation_document_upload
from app.main import _chat_error_response_data
from app.pages.chat.fasthtml_routes import (
    CarryoverInlinePrompt,
    ChatMessage,
    ErrorState,
    ValuationState,
    render_chat_page,
)
from app.uploads import validate_upload
from customs_assistant.core.conversation import ConversationHandler
from customs_assistant.core.models import (
    ClassificationResult,
    ConfidenceLevel,
    InvoiceAnalysis,
    Item,
    PendingValuationDocuments,
    SessionStage,
    SessionState,
    SharedShipmentDocument,
    SharedShipmentDocumentContext,
    ValuationResult,
)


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


def _classification() -> ClassificationResult:
    """Return a stable classification result for Valuation carryover tests."""

    return ClassificationResult(
        taric_code="8471300000",
        taric_code_formatted="8471.30.00.00",
        description="Laptop computer",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Fixture classification.",
    )


def _handler() -> ConversationHandler:
    """Return a handler whose valuation path can be tested without LLM calls."""

    return ConversationHandler(
        classifier=SimpleNamespace(),
        ecj_search=SimpleNamespace(),
        origin_engine=SimpleNamespace(),
        valuation_orchestrator=SimpleNamespace(),
        context_extractor=SimpleNamespace(extract_context=lambda *_args, **_kwargs: None),
        response_formatter=SimpleNamespace(),
    )


def _valuation_result(amount: Decimal = Decimal("1000")) -> ValuationResult:
    """Return a stable valuation result for chat revision tests."""

    return ValuationResult(
        transaction_value=amount,
        currency="EUR",
        customs_value=amount,
        valuation_method="Transaction Value (Article 70)",
        duty_rate=Decimal("0"),
        duty_amount=Decimal("0"),
        total_landed_cost=amount,
        confidence=ConfidenceLevel.HIGH,
    )


def _valuation_revision_handler(orchestrator: MagicMock) -> ConversationHandler:
    """Return a handler wired to a mocked valuation orchestrator."""

    return ConversationHandler(
        classifier=MagicMock(),
        ecj_search=MagicMock(),
        origin_engine=MagicMock(),
        valuation_orchestrator=orchestrator,
        context_extractor=MagicMock(),
        response_formatter=MagicMock(),
    )


def _valuation_session(language: str = "en") -> SessionState:
    """Return a session with classification and shared document context."""

    session = SessionState(
        session_id=f"valuation-carryover-{language}",
        language=language,
        stage=SessionStage.VALUATION,
    )
    session.classification = _classification()
    session.item = Item(
        description="Laptop computer",
        taric_code="8471300000",
        country_of_origin="JP",
        language=language,
    )
    session.shared_document_context = SharedShipmentDocumentContext(
        documents=[
            SharedShipmentDocument(
                filename="file_1.pdf",
                document_type="commercial_invoice",
                document_type_label="Commercial invoice",
                role="primary_goods_invoice",
                source_module="classification",
                source_type="ocr",
            ),
            SharedShipmentDocument(
                filename="file_2.png",
                document_type="freight_invoice",
                document_type_label="Freight/transport invoice",
                role="supporting_transport",
                source_module="origin",
                source_type="ocr",
            ),
        ],
        source_text=(
            "--- file_1.pdf ---\nCommercial Invoice INV-1 total 1000 EUR CIF Hamburg\n\n"
            "--- file_2.png ---\nFreight invoice transport Japan to Hamburg 120 EUR"
        ),
    )
    return session


def _revision_session_without_invoice_date() -> SessionState:
    """Return a Valuation session awaiting a corrected invoice date."""

    session = SessionState(
        session_id="valuation-revision-date",
        language="en",
        stage=SessionStage.VALUATION,
    )
    session.classification = _classification()
    session.item = Item(
        description="Laptop computer",
        taric_code="8471300000",
    )
    session.invoice_analysis = InvoiceAnalysis(
        base_price=1000.0,
        currency="EUR",
        invoice_date=None,
        incoterm=None,
        missing_fields=["Invoice Date", "Incoterm"],
        confidence=ConfidenceLevel.MEDIUM,
    )
    session.valuation = ValuationResult(
        transaction_value=Decimal("1000"),
        currency="EUR",
        customs_value=Decimal("0"),
        valuation_method="Requires More Information",
        finality="requires_input",
        confidence=ConfidenceLevel.LOW,
    )
    return session


@pytest.mark.asyncio
async def test_valuation_carryover_acknowledges_documents_and_asks_for_supporting_evidence() -> None:
    """Valuation should acknowledge documents without repeating TARIC preambles."""

    response = await _handler().handle_valuation(
        _valuation_session(),
        "Calculate customs value for TARIC code 8471300000",
    )

    assert "I can use TARIC code" not in response.message
    assert "8471300000" not in response.message
    assert "`file_1.pdf`" in response.message
    assert "`file_2.png`" in response.message
    assert "commercial invoice" in response.message.lower()
    assert "freight/transport invoice" in response.message.lower()
    assert "insurance" in response.message.lower()
    assert "Do you have more supporting documents" in response.message
    assert [action.id for action in response.suggested_actions] == [
        "valuation_use_documents",
        "valuation_upload_more",
        "valuation_start_fresh",
    ]


@pytest.mark.asyncio
async def test_bulgarian_valuation_carryover_uses_localized_actions() -> None:
    """Bulgarian Valuation carryover should stay localized."""

    response = await _handler().handle_valuation(
        _valuation_session(language="bg"),
        "Изчисли митническа стойност за ТАРИК 8471300000",
    )

    assert "Мога да използвам ТАРИК" not in response.message
    assert "Вече качихте" in response.message
    assert "търговска фактура" in response.message
    assert "фактура за транспорт" in response.message
    assert "застрахователни документи" in response.message
    assert [action.label for action in response.suggested_actions] == [
        "Използвай качените документи",
        "Ще кача още документи",
        "Нов старт",
    ]


@pytest.mark.asyncio
async def test_valuation_carryover_without_documents_prompts_for_uploads() -> None:
    """TARIC-only Valuation carryover should not analyze fake invoice data."""

    session = SessionState(session_id="valuation-no-docs", stage=SessionStage.VALUATION)
    session.classification = _classification()
    session.item = Item(description="Laptop computer", taric_code="8471300000")

    response = await _handler().handle_valuation(
        session,
        "Calculate customs value for TARIC code 8471300000",
    )

    assert session.invoice_analysis is None
    assert "I do not see uploaded documents" in response.message
    assert "insurance documents" in response.message
    assert [action.id for action in response.suggested_actions] == [
        "valuation_upload_more",
        "valuation_start_fresh",
    ]


@pytest.mark.asyncio
async def test_captioned_valuation_upload_still_uses_pending_document_text() -> None:
    """A typed upload caption should not bypass the extracted document text."""

    session = _valuation_session()
    session.shared_document_context = SharedShipmentDocumentContext()
    session.pending_valuation_documents = PendingValuationDocuments(
        filenames=["invoice.docx"],
        documents=[
            SharedShipmentDocument(
                filename="invoice.docx",
                document_type="commercial_invoice",
                document_type_label="Commercial invoice",
                role="primary_goods_invoice",
                source_module="valuation",
                source_type="docx",
            )
        ],
        source_text="--- invoice.docx ---\nCommercial Invoice total 1000 EUR",
    )

    response = await _handler().handle_valuation(
        session,
        "Here is the invoice.\n\nUploaded valuation documents: invoice.docx",
    )

    assert session.invoice_analysis is None
    assert "`invoice.docx`" in response.message
    assert "commercial invoice" in response.message.lower()
    assert [action.id for action in response.suggested_actions] == [
        "valuation_use_documents",
        "valuation_upload_more",
        "valuation_start_fresh",
    ]


@pytest.mark.asyncio
async def test_start_fresh_valuation_clears_only_valuation_documents() -> None:
    """Fresh Valuation should clear Valuation evidence while preserving other modules."""

    session = _valuation_session()
    session.shared_document_context.documents.append(
        SharedShipmentDocument(
            filename="valuation_invoice.pdf",
            document_type="commercial_invoice",
            document_type_label="Commercial invoice",
            role="primary_goods_invoice",
            source_module="valuation",
            source_type="ocr",
        )
    )
    session.shared_document_context.source_text += (
        "\n\n--- valuation_invoice.pdf ---\nCommercial invoice for old valuation."
    )
    session.pending_valuation_documents = PendingValuationDocuments(
        filenames=["file_1.pdf"],
        documents=list(session.shared_document_context.documents),
        source_text=session.shared_document_context.source_text,
    )

    response = await _handler().handle_valuation(session, "Start fresh valuation")

    assert response.needs_input is True
    assert session.pending_valuation_documents is None
    filenames = [document.filename for document in session.shared_document_context.documents]
    assert filenames == ["file_1.pdf", "file_2.png"]
    assert "valuation_invoice.pdf" not in session.shared_document_context.source_text
    assert "file_1.pdf" in session.shared_document_context.source_text
    assert "commercial invoice" in response.message.lower()


@pytest.mark.asyncio
async def test_valuation_document_mismatch_warns_before_analysis() -> None:
    """Valuation should pause when invoice goods conflict with active classification."""

    session = SessionState(
        session_id="valuation-mismatch",
        language="en",
        stage=SessionStage.VALUATION,
    )
    session.classification = ClassificationResult(
        taric_code="8507600090",
        taric_code_formatted="8507.60.00.90",
        description="Lithium batteries",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Fixture classification.",
    )
    session.item = Item(
        description="Lithium batteries",
        taric_code="8507600090",
        country_of_origin="JP",
    )
    session.pending_valuation_documents = PendingValuationDocuments(
        filenames=["cars_invoice.pdf"],
        documents=[
            SharedShipmentDocument(
                filename="cars_invoice.pdf",
                document_type="commercial_invoice",
                document_type_label="Commercial invoice",
                role="primary_goods_invoice",
                source_module="valuation",
                source_type="ocr",
            )
        ],
        source_text="--- cars_invoice.pdf ---\nCommercial invoice for used cars.",
        goods_descriptions=["Used Cars"],
    )

    response = await _handler().handle_valuation(
        session,
        "Use the uploaded documents for valuation",
    )

    assert "Warning:" in response.message
    assert "Used Cars" in response.message
    assert "Lithium batteries" in response.message
    assert "8507600090" in response.message
    assert [action.id for action in response.suggested_actions] == [
        "valuation_continue_mismatch",
        "valuation_upload_correct",
        "valuation_start_fresh",
    ]


@pytest.mark.asyncio
async def test_valuation_revision_missing_date_returns_prompt_instead_of_error() -> None:
    """A partial Valuation correction should not let structural ValueError escape."""

    orchestrator = MagicMock()
    orchestrator._create_valuation_input.return_value = None
    orchestrator._try_parse_date.return_value = None
    orchestrator.calculate = AsyncMock(return_value=_valuation_result())
    session = _revision_session_without_invoice_date()
    session.item.country_of_origin = "Japan"

    response = await _valuation_revision_handler(orchestrator).handle_valuation(
        session,
        "The Incoterm is CIF.",
    )

    assert response.needs_input is True
    assert "invoice date" in response.message.lower()
    orchestrator.calculate.assert_not_awaited()


@pytest.mark.asyncio
async def test_valuation_revision_accepts_natural_invoice_date_and_country() -> None:
    """Natural date and country facts should merge before recalculation."""

    orchestrator = MagicMock()
    orchestrator._create_valuation_input.return_value = None
    orchestrator._try_parse_date.return_value = None
    orchestrator.calculate = AsyncMock(return_value=_valuation_result())
    session = _revision_session_without_invoice_date()

    response = await _valuation_revision_handler(orchestrator).handle_valuation(
        session,
        "1. Invoice date 24th of May, 2026. 2. CIF incoterm. 3. Country of Origin is Japan",
    )

    assert response.valuation is not None
    assert "Valuation Revised" in response.message
    assert session.invoice_analysis.invoice_date == "2026-05-24"
    assert session.invoice_analysis.incoterm == "CIF"
    assert session.item.country_of_origin == "Japan"
    val_input = orchestrator.calculate.await_args.args[0]
    assert val_input.invoice_date == date(2026, 5, 24)
    assert val_input.incoterm == "CIF"


@pytest.mark.asyncio
async def test_valuation_revision_extracts_multiple_entities_and_named_place() -> None:
    """A single correction turn should update every provided Valuation fact."""

    orchestrator = MagicMock()
    orchestrator._create_valuation_input.return_value = None
    orchestrator._try_parse_date.return_value = None
    orchestrator.calculate = AsyncMock(return_value=_valuation_result())
    session = _revision_session_without_invoice_date()

    response = await _valuation_revision_handler(orchestrator).handle_valuation(
        session,
        (
            "Invoice date = 24/05/2026. Incoterm = CIF, "
            "Country of Origin = Japan. Destination port is Burgas."
        ),
    )

    assert response.valuation is not None
    assert "REQUIRES_MORE_INFO" not in response.message
    assert "BLOCKED" not in response.message
    assert "incoterm_named_place" not in response.message
    assert session.invoice_analysis.invoice_date == "2026-05-24"
    assert session.invoice_analysis.incoterm == "CIF"
    assert session.invoice_analysis.incoterm_named_place == "Burgas"
    assert session.item.country_of_origin == "Japan"
    val_input = orchestrator.calculate.await_args.args[0]
    assert val_input.invoice_date == date(2026, 5, 24)
    assert val_input.incoterm == "CIF"
    assert val_input.incoterm_named_place == "Burgas"


@pytest.mark.asyncio
async def test_valuation_revision_clears_country_and_commercial_level_missing_fields() -> None:
    """Accepted valuation facts should clear stale Draft Valuation missing chips."""

    orchestrator = MagicMock()
    orchestrator._create_valuation_input.return_value = None
    orchestrator._try_parse_date.return_value = None
    orchestrator.calculate = AsyncMock(return_value=_valuation_result())
    session = _revision_session_without_invoice_date()
    session.item.country_of_origin = None
    session.invoice_analysis = session.invoice_analysis.model_copy(
        update={
            "invoice_date": "2026-05-24",
            "incoterm": "CIF",
            "incoterm_named_place": "Burgas",
            "missing_fields": ["Country of origin", "Commercial Level"],
        }
    )

    response = await _valuation_revision_handler(orchestrator).handle_valuation(
        session,
        "Canada is the country of origin, retailer sale",
    )

    assert response.valuation is not None
    assert session.item.country_of_origin == "Canada"
    assert session.invoice_analysis.commercial_level == "retail"
    assert session.invoice_analysis.missing_fields == []


@pytest.mark.asyncio
async def test_valuation_structural_blocker_reply_is_humanized() -> None:
    """Chat replies should not expose raw valuation status codes or field keys."""

    orchestrator = MagicMock()
    orchestrator._create_valuation_input.return_value = None
    orchestrator._try_parse_date.return_value = None
    orchestrator.calculate = AsyncMock(
        side_effect=ValueError(
            "BLOCKED: The valuation flow still needs explicit incoterm_named_place "
            "before a filing-ready customs value can be calculated."
        )
    )
    session = _revision_session_without_invoice_date()
    session.item.country_of_origin = "Japan"

    response = await _valuation_revision_handler(orchestrator).handle_valuation(
        session,
        "Invoice date = 24/05/2026. Incoterm = CIF.",
    )

    assert response.needs_input is True
    assert "destination port or place" in response.message.lower()
    assert "REQUIRES_MORE_INFO" not in response.message
    assert "BLOCKED" not in response.message
    assert "incoterm_named_place" not in response.message


@pytest.mark.asyncio
async def test_bulgarian_valuation_revision_accepts_natural_invoice_date_and_country() -> None:
    """Bulgarian natural date and origin facts should merge before recalculation."""

    orchestrator = MagicMock()
    orchestrator._create_valuation_input.return_value = None
    orchestrator._try_parse_date.return_value = None
    orchestrator.calculate = AsyncMock(return_value=_valuation_result())
    session = _revision_session_without_invoice_date()
    session.language = "bg"

    response = await _valuation_revision_handler(orchestrator).handle_valuation(
        session,
        "Дата на фактурата 24 май 2026. Incoterm CIF. Държава на произход е Япония",
    )

    assert response.valuation is not None
    assert session.invoice_analysis.invoice_date == "2026-05-24"
    assert session.item.country_of_origin == "Япония"
    val_input = orchestrator.calculate.await_args.args[0]
    assert val_input.invoice_date == date(2026, 5, 24)


def test_valuation_carryover_prompt_renders_uploaded_document_list() -> None:
    """The inline prompt should show carried-over Valuation document filenames."""

    set_lang("en")
    html = to_xml(
        CarryoverInlinePrompt(
            tab="valuation",
            taric="8471300000",
            documents=[
                {
                    "filename": "file_1.pdf",
                    "document_type": "commercial_invoice",
                    "document_type_label": "Commercial invoice",
                    "role": "primary_goods_invoice",
                },
                {
                    "filename": "file_2.png",
                    "document_type": "freight_invoice",
                    "document_type_label": "Freight/transport invoice",
                    "role": "supporting_transport",
                },
            ],
        )
    )

    assert "I can also carry over these uploaded documents" in html
    assert "file_1.pdf" in html
    assert "Commercial invoice" in html
    assert "file_2.png" in html
    assert "Freight/transport invoice" in html


def test_bulgarian_valuation_carryover_prompt_localizes_documents() -> None:
    """The inline carryover prompt should localize document labels in Bulgarian."""

    try:
        set_lang("bg")
        html = to_xml(
            CarryoverInlinePrompt(
                tab="valuation",
                taric="8471300000",
                documents=[
                    {
                        "filename": "file_1.pdf",
                        "document_type": "commercial_invoice",
                        "document_type_label": "Commercial invoice",
                        "role": "primary_goods_invoice",
                    },
                    {
                        "filename": "file_2.png",
                        "document_type": "freight_invoice",
                        "document_type_label": "Freight/transport invoice",
                        "role": "supporting_transport",
                    },
                ],
            )
        )
    finally:
        set_lang("en")

    assert "Мога да пренеса и тези качени документи" in html
    assert "Търговска фактура" in html
    assert "Фактура за транспорт" in html
    assert "Commercial invoice" not in html
    assert "I can also carry over" not in html


def test_bulgarian_chat_script_uses_localized_carryover_commands() -> None:
    """Inline carryover buttons should submit Bulgarian chat commands."""

    try:
        set_lang("bg")
        html = to_xml(render_chat_page())
    finally:
        set_lang("en")

    assert "Провери преференциален произход за ТАРИК код " in html
    assert "Изчисли митническа стойност за ТАРИК код " in html


def test_bulgarian_error_actions_use_localized_labels_and_messages() -> None:
    """Recoverable error actions should remain Bulgarian in chat and panel UI."""

    try:
        set_lang("bg")
        payload = json.loads(_chat_error_response_data(module="valuation", retry_message="Retry"))
        panel_html = to_xml(
            ErrorState(
                "Датата на фактурата не можа да бъде разпозната. (Код на грешка: abc123)",
                "abc123",
                module="valuation",
            )
        )
    finally:
        set_lang("en")

    assert [action["label"] for action in payload["suggested_actions"]] == [
        "Опитай отново",
        "Започни отначало",
    ]
    assert payload["suggested_actions"][0]["message"] == "Опитай отново"
    assert payload["suggested_actions"][1]["message"] == "Започни нова митническа стойност"
    assert "Нужно е действие" in panel_html
    assert "Опитай отново" in panel_html
    assert "Започни отначало" in panel_html
    assert "Start fresh" not in panel_html


@pytest.mark.asyncio
async def test_bulgarian_origin_carryover_command_starts_origin_flow() -> None:
    """Localized Origin carryover commands should be recognized as start intent."""

    session = SessionState(
        session_id="bg-origin-carryover",
        language="bg",
        stage=SessionStage.ORIGIN,
    )
    session.classification = _classification()
    session.item = Item(description="Laptop computer", taric_code="8471300000", language="bg")

    response = await _handler().handle_origin(
        session,
        "Провери преференциален произход за ТАРИК код 8471300000",
    )

    assert response.input_prompt is not None
    assert "Ще използвам ТАРИК код 8471300000" in response.input_prompt
    assert "What country" not in response.input_prompt


def test_valuation_state_renders_requires_input_result_without_breakdown() -> None:
    """The Valuation panel should not crash when more input is still needed."""

    html = to_xml(
        ValuationState(
            {
                "classification": {"taric_code": "8471300000"},
                "valuation": {
                    "valuation_method": "Requires More Information",
                    "customs_value": 0,
                    "duty_rate": None,
                    "duty_amount": None,
                    "breakdown": None,
                    "finality": "requires_input",
                    "missing_information": ["invoice amount", "currency"],
                    "calculation_blockers": [
                        "invoice amount is required",
                        "invoice currency is required",
                    ],
                },
            },
            include_header=False,
        )
    )

    assert "Requires More Information" in html
    assert "invoice amount" in html
    assert "invoice currency" in html


def test_valuation_state_renders_session_evidence_and_draft_ledger() -> None:
    """The Valuation panel should show uploaded evidence and partial invoice facts."""

    html = to_xml(
        ValuationState(
            {
                "session_documents": [
                    {
                        "filename": "file_1.pdf",
                        "document_type": "commercial_invoice",
                        "document_type_label": "Commercial invoice",
                        "role": "primary_goods_invoice",
                        "source_module": "classification",
                        "source_type": "ocr",
                    },
                    {
                        "filename": "valuation_invoice.pdf",
                        "document_type": "commercial_invoice",
                        "document_type_label": "Commercial invoice",
                        "role": "primary_goods_invoice",
                        "source_module": "valuation",
                        "source_type": "mistral_ocr",
                    },
                ],
                "invoice_analysis": {
                    "base_price": 10000,
                    "currency": "EUR",
                    "invoice_date": "2026-05-24",
                    "incoterm": "CIF",
                    "detected_additions": {"insurance": 500},
                    "missing_fields": ["Freight cost"],
                },
            },
            include_header=False,
        )
    )

    assert "Session Evidence" in html
    assert "Classification Docs" in html
    assert "Valuation Docs" in html
    assert "file_1.pdf" in html
    assert "valuation_invoice.pdf" in html
    assert "MISTRAL_OCR" not in html
    assert "Extracted" in html
    assert "Draft Valuation" in html
    assert "10,000.00 EUR" in html
    assert "500.00 EUR" in html
    assert "Customs Value" in html
    assert "Pending" in html
    assert "Freight cost" in html


def test_valuation_panel_polish_styles_follow_design_system() -> None:
    """Valuation panel polish should follow muted meta and contained-summary rules."""

    styles = Path("app/assets/custom.css").read_text(encoding="utf-8")

    assert ".vibe-draft-ledger-label" in styles
    assert "font-weight: 500 !important;" in styles
    assert ".vibe-draft-missing-chip" in styles
    assert "border: 1px solid #854D0E !important;" in styles
    assert "border-radius: 4px !important;" in styles
    assert ".vibe-duty-summary-box" in styles
    assert "background-color: #F8FAFC !important;" in styles
    assert ".vibe-valuation-label" in styles
    assert "font-family: var(--font-sans) !important;" in styles
    assert "color: #0F172A !important;" in styles


def test_valuation_cascade_hides_inactive_manual_missing_requirements() -> None:
    """Inactive Method D/E/F inputs should not show critical missing badges."""

    html = to_xml(
        ValuationState(
            {
                "valuation": {
                    "valuation_method": "Transaction Value (Article 70)",
                    "customs_value": 1000,
                    "duty_rate": 0,
                    "duty_amount": 0,
                    "finality": "final",
                    "cascade_review": {
                        "methods": [
                            {
                                "method_code": "A",
                                "method_name": "Transaction Value",
                                "status": "selected",
                                "article": "UCC Article 70",
                            },
                        ],
                        "manual_inputs": [
                            {
                                "method_code": "D",
                                "label": "Method D - Deductive Value",
                                "provided": False,
                                "required_fields": [
                                    {
                                        "key": "eu_resale_data",
                                        "label": "EU resale table",
                                        "status": "missing",
                                        "note": "Method D requires a resale table.",
                                    },
                                ],
                            }
                        ],
                    },
                },
            },
            include_header=False,
        )
    )

    assert "Method D - Deductive Value" in html
    assert "EU resale table" not in html
    assert "Missing" not in html


def test_valuation_audit_trail_conversion_step_shows_subtotal_not_zero() -> None:
    """Informational conversion rows should not imply a zero-value adjustment."""

    html = to_xml(
        ValuationState(
            {
                "valuation": {
                    "valuation_method": "Method A - Transaction Value",
                    "customs_value": 6086.14,
                    "currency": "EUR",
                    "finality": "final",
                    "breakdown": {
                        "steps": [
                            {
                                "label": "Currency conversion (CAD -> EUR @ 1.4952)",
                                "category": "info",
                                "eur_amount": 0,
                                "running_total": 6086.14,
                            }
                        ]
                    },
                },
            },
            include_header=False,
        )
    )

    assert "Currency conversion (CAD -&gt; EUR @ 1.4952)" in html
    assert "€0.00" not in html
    assert "€6,086.14" in html
    assert "vibe-audit-trail-table-wrap" in html


def test_valuation_sources_mark_ecb_and_taric_as_official_sources() -> None:
    """ECB and TARIC citation cards should not display unknown legal weight."""

    html = to_xml(
        ValuationState(
            {
                "classification": {"taric_code": "8507600090"},
                "valuation": {
                    "valuation_method": "Method A - Transaction Value",
                    "customs_value": 6086.14,
                    "currency": "EUR",
                    "exchange_rate_used": "1.4952",
                    "duty_rate": 0,
                    "duty_amount": 0,
                    "finality": "final",
                },
            },
            include_header=False,
        )
    )

    assert "Currency conversion" in html
    assert "TARIC duty and measures" in html
    assert "Official Source" in html
    assert "Unknown Weight" not in html


def test_user_upload_message_renders_attachment_card_not_raw_marker() -> None:
    """Sent upload messages should render the global attachment card component."""

    html = to_xml(
        ChatMessage(
            {
                "id": 11,
                "role": "user",
                "content": "Uploaded valuation documents: inv_1.pdf",
                "data": (
                    '{"stage":"valuation","attachments":[{"filename":"inv_1.pdf"}]}'
                ),
            }
        )
    )

    assert "vibe-attachment-card" in html
    assert "inv_1.pdf" in html
    assert "Uploaded valuation documents" not in html


def test_error_state_uses_critical_styling_and_retry_actions() -> None:
    """Chat errors should render critical UI with Retry and Start fresh actions."""

    msg_html = to_xml(
        ChatMessage(
            {
                "id": 12,
                "role": "assistant",
                "content": "Could not parse the invoice date. (Error code: abc123)",
                "data": (
                    '{"stage":"valuation","error":true,'
                    '"suggested_actions":[{"id":"retry","label":"Retry",'
                    '"message":"Retry","target_tab":"valuation"}]}'
                ),
            },
            show_suggested_actions=True,
        )
    )
    panel_html = to_xml(
        ErrorState(
            "Could not parse the invoice date. (Error code: abc123)",
            "abc123",
            module="valuation",
            retry_message="Invoice date is 24 May 2026",
        )
    )

    assert "vibe-error-bubble" in msg_html
    assert "Retry" in msg_html
    assert "vibe-critical-error-card" in panel_html
    assert "vibe-error-action-primary" in panel_html
    assert "Start fresh" in panel_html


@pytest.mark.asyncio
async def test_valuation_docx_upload_reuses_batch_document_intelligence() -> None:
    """Valuation chat uploads should identify invoice and transport documents."""

    commercial = validate_upload(
        "file_1.docx",
        _docx_bytes(
            "Commercial Invoice\nInvoice No: INV-1\nInvoice Date: 2026-05-01\n"
            "Product Description Laptop computer Quantity 1 Unit Price 1000 EUR Total 1000 EUR"
        ),
    )
    freight = validate_upload(
        "file_2.docx",
        _docx_bytes(
            "Freight Invoice\nTransport invoice no TR-1\nRoute Japan to Hamburg\n"
            "Freight charges 120 EUR"
        ),
    )

    pending = await _build_chat_valuation_document_upload([commercial, freight])

    detected = {document.filename: document.document_type for document in pending.documents}
    assert detected["file_1.docx"] == "commercial_invoice"
    assert detected["file_2.docx"] == "freight_invoice"
    assert "Commercial Invoice" in pending.source_text
    assert "Freight Invoice" in pending.source_text
    assert "Laptop computer" in pending.goods_descriptions
