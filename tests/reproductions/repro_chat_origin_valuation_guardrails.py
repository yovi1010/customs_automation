"""Reproduce chat Origin/Valuation guardrail regressions."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.chat.fasthtml_routes import ChatMessage, ClassificationState
from customs_assistant.core.conversation import ConversationHandler
from customs_assistant.core.mock_llm_provider import MockLLMProvider
from customs_assistant.core.models import (
    ClassificationResult,
    ConfidenceLevel,
    InvoiceAnalysis,
    Item,
    SessionStage,
    SessionState,
)
from customs_assistant.valuation.prompts import MISSING_DATA_EXTRACTION_PROMPT
from customs_assistant.valuation.orchestrator import ValuationOrchestrator


def setup_function() -> None:
    """Run reproduction assertions against English UI copy."""
    set_lang("en")


def _classification() -> ClassificationResult:
    """Return a minimal laptop classification for carryover tests."""
    return ClassificationResult(
        taric_code="8471300000",
        taric_code_formatted="8471.30.00.00",
        description="Portable automatic data-processing machines",
        confidence=ConfidenceLevel.HIGH,
        reasoning="GIR 1 applies.",
    )


class _NoopContextExtractor:
    """Context extractor test double."""

    def extract_context(self, session: SessionState, message: str) -> None:
        """Leave session context unchanged."""


class _UnexpectedOriginEngine:
    """Origin engine that fails if called before required country facts exist."""

    async def determine_origin(self, request: object) -> object:
        """Fail the reproduction if the guardrail lets execution reach the engine."""
        raise AssertionError("Origin engine should not run without country context.")


class _MissingValuationOrchestrator:
    """Valuation orchestrator test double that reports missing invoice facts."""

    async def analyze_invoice(
        self,
        invoice_text: str,
        language: str = "en",
    ) -> InvoiceAnalysis:
        """Return missing invoice facts for a TARIC-only valuation request."""
        return InvoiceAnalysis(
            missing_fields=["Total Invoice Value", "Currency", "Invoice Date"],
            confidence=ConfidenceLevel.LOW,
        )

    async def generate_clarification_question(
        self,
        analysis: InvoiceAnalysis,
        context_summary: str = "",
        language: str = "en",
    ) -> str:
        """Return the deterministic clarification prompt expected by the UI."""
        return "Please provide the invoice value, currency, and invoice date."


class _StrictCalculator:
    """Calculator test double that should not be reached in a blocked valuation flow."""

    def __init__(self) -> None:
        self.currency_service = SimpleNamespace()
        self.calculate = AsyncMock()


def _handler() -> ConversationHandler:
    """Build a handler whose classifier uses the real mock provider type."""
    return ConversationHandler(
        classifier=SimpleNamespace(llm=MockLLMProvider()),
        ecj_search=SimpleNamespace(),
        origin_engine=_UnexpectedOriginEngine(),
        valuation_orchestrator=_MissingValuationOrchestrator(),
        context_extractor=_NoopContextExtractor(),
        response_formatter=SimpleNamespace(),
    )


def test_medium_confidence_uses_one_warning_card_without_confidence_pill() -> None:
    """Medium-confidence classification should render exactly one warning state."""
    html = to_xml(
        ClassificationState(
            {
                "classification": {
                    "taric_code": "8471300000",
                    "taric_code_formatted": "8471.30.00.00",
                    "description": "Portable automatic data-processing machines",
                    "confidence": "medium",
                    "reasoning": "Precedents are split.",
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

    assert html.count('class="vibe-confidence-alert"') == 1
    assert "Medium Confidence" in html
    assert "Similar BTI precedents point to different candidate codes." in html
    assert "vibe-provisional-banner" not in html
    assert "MEDIUM CONFIDENCE" not in html
    assert "classification-warning-panel" not in html


def test_origin_module_response_with_carried_classification_is_text_not_result_card() -> None:
    """Origin chat turns must not render the classification card from carried context."""
    html = to_xml(
        ChatMessage(
            {
                "id": 10,
                "role": "assistant",
                "module": "origin",
                "content": (
                    "Understood. I can use TARIC code 8471.30.00.00. "
                    "Please provide the country of origin or manufacturing location."
                ),
                "data": json.dumps(
                    {
                        "stage": "origin",
                        "message": "",
                        "classification": {
                            "taric_code": "8471300000",
                            "taric_code_formatted": "8471.30.00.00",
                            "description": "Portable automatic data-processing machines",
                            "confidence": "high",
                            "reasoning": "GIR 1 applies.",
                        },
                    }
                ),
            }
        )
    )

    assert "Classification Complete" not in html
    assert "vibe-taric-chat-card" not in html
    assert "Please provide the country of origin" in html


@pytest.mark.asyncio
async def test_mock_origin_carryover_asks_for_country_instead_of_demo_result() -> None:
    """Mock mode must not invent EU-Japan origin data from a TARIC-only carryover."""
    session = SessionState(session_id="guard-origin", stage=SessionStage.ORIGIN)
    session.classification = _classification()
    session.item = Item(description="Laptop", taric_code="8471300000")

    response = await _handler().handle_origin(
        session,
        "Check preferential origin for TARIC code 8471.30.00.00",
    )

    assert response.origin is None
    assert response.needs_input is True
    prompt = response.input_prompt or response.message
    assert "understood" in prompt.lower()
    assert "8471.30.00.00" in prompt
    assert "country" in prompt.lower()
    assert "Preferential origin confirmed" not in response.message


@pytest.mark.asyncio
async def test_mock_valuation_carryover_asks_for_invoice_value_instead_of_demo_result() -> None:
    """Mock mode must not invent valuation totals from a TARIC-only carryover."""
    session = SessionState(session_id="guard-valuation", stage=SessionStage.VALUATION)
    session.classification = _classification()
    session.item = Item(description="Laptop", taric_code="8471300000")

    response = await _handler().handle_valuation(
        session,
        "Calculate customs value for TARIC code 8471.30.00.00",
    )

    assert response.valuation is None
    assert response.needs_input is True
    assert "invoice value" in response.message.lower()
    assert "€8,925.00" not in response.message


@pytest.mark.asyncio
async def test_mock_invoice_analysis_does_not_default_taric_only_financials() -> None:
    """Mock invoice analysis must keep TARIC-only valuation requests incomplete."""
    orchestrator = ValuationOrchestrator(llm_provider=MockLLMProvider())

    analysis = await orchestrator.analyze_invoice(
        "Calculate customs value for TARIC code 8471.30.00.00"
    )

    assert analysis.base_price is None
    assert analysis.currency is None
    assert analysis.detected_additions == {}
    assert analysis.detected_deductions == {}
    assert "Total Invoice Value" in analysis.missing_fields
    assert "Currency" in analysis.missing_fields
    assert "Invoice Date" in analysis.missing_fields


@pytest.mark.asyncio
async def test_mock_supporting_document_context_has_no_demo_trade_lane() -> None:
    """Mock supporting-doc extraction must not inject Japan/EU demo context."""
    provider = MockLLMProvider()

    raw = await provider.generate(
        "Extract supporting documents as JSON with origin_certificates and freight_to_eu_border.",
        json_mode=True,
    )
    payload = json.loads(raw)
    serialized = json.dumps(payload)

    assert payload["origin_certificates"] == []
    assert payload["supplier_declarations"] == []
    assert payload["shipping_route"] is None
    assert payload["freight_to_eu_border"] is None
    assert payload["insurance_cost"] is None
    for forbidden in ("Tokyo", "Rotterdam", "Osaka", "EU-Japan", "8500", "JP-REX"):
        assert forbidden not in serialized


@pytest.mark.asyncio
async def test_mock_missing_data_prompt_uses_missing_data_branch() -> None:
    """Missing-data extraction should not be intercepted by relationship assessment."""
    provider = MockLLMProvider()

    raw = await provider.generate(
        MISSING_DATA_EXTRACTION_PROMPT.format(
            user_response="The invoice value is 1000 EUR and freight is 50 EUR."
        ),
        json_mode=True,
    )
    payload = json.loads(raw)

    assert payload["base_price"] == 1000.0
    assert payload["currency"] == "EUR"
    assert payload["detected_additions"]["transport_to_border"] == 50.0


@pytest.mark.asyncio
async def test_valuation_chat_blocks_when_freight_and_insurance_are_missing() -> None:
    """Valuation chat should ask for explicit freight and insurance instead of estimating them."""
    calculator = _StrictCalculator()
    orchestrator = ValuationOrchestrator(
        calculator=calculator,
        historical_repo=SimpleNamespace(),
        duty_service=SimpleNamespace(),
        llm_provider=MockLLMProvider(),
    )
    handler = ConversationHandler(
        classifier=SimpleNamespace(llm=MockLLMProvider()),
        ecj_search=SimpleNamespace(),
        origin_engine=SimpleNamespace(),
        valuation_orchestrator=orchestrator,
        context_extractor=_NoopContextExtractor(),
        response_formatter=SimpleNamespace(),
    )

    session = SessionState(session_id="guard-valuation-strict", stage=SessionStage.VALUATION)
    session.classification = _classification()
    session.item = Item(
        description="Widget",
        taric_code="8471300000",
        country_of_origin="CN",
    )
    session.invoice_analysis = InvoiceAnalysis(
        base_price=1000.0,
        currency="EUR",
        invoice_date="2024-01-15",
        incoterm="EXW",
        confidence=ConfidenceLevel.HIGH,
    )

    response = await handler.handle_valuation(
        session,
        "The invoice value is 1000 EUR.",
    )

    assert response.needs_input is True
    assert response.valuation is None
    assert "freight" in response.message.lower() or "insurance" in response.message.lower()
    assert calculator.calculate.await_count == 0
