import asyncio
from datetime import date
from unittest.mock import AsyncMock, patch

import pytest

from customs_assistant.core.models import ConfidenceLevel, InvoiceAnalysis, Item
from customs_assistant.core.models import ValuationResult as CoreValuationResult
from customs_assistant.valuation.models import ValuationInput


@pytest.mark.asyncio
async def test_valuation_prompts_for_origin():
    with patch('customs_assistant.core.session.TARICClassifier') as MockClassifier, \
         patch('customs_assistant.core.session.ECJSearchEngine') as MockECJ, \
         patch('customs_assistant.core.session.OriginService') as MockOriginService, \
         patch('customs_assistant.core.session.ValuationService') as MockValuationService:

        # Configure mocks
        MockOriginService.return_value.engine = AsyncMock()
        mock_valuation_instance = MockValuationService.return_value
        mock_valuation_instance.orchestrator = AsyncMock()

        mock_valuation_instance.analyze_invoice = AsyncMock(return_value=InvoiceAnalysis(
            base_price=1000,
            currency="EUR",
            missing_fields=[],
            confidence=ConfidenceLevel.HIGH
        ))

        mock_valuation_instance.collect_missing_data = AsyncMock(return_value=ValuationInput(
            base_price=1000,
            currency="EUR",
            invoice_date=date.today()
        ))

        mock_valuation_instance.calculate = AsyncMock(return_value=CoreValuationResult(
            transaction_value=1000,
            currency="EUR",
            customs_value=1000,
            valuation_method="Method A",
            notes=[],
            duty_rate=0,
            duty_amount=0
        ))

        from customs_assistant.core.session import CustomsAssistant, SessionStage

        assistant = CustomsAssistant()
        session_id = assistant.create_session()
        session = assistant.get_session(session_id)

        # Simulate transition to Valuation
        session.stage = SessionStage.VALUATION
        # session.item is needed
        session.item = Item(description="Test Product", language="en")
        # Ensure country_of_origin is None
        session.item.country_of_origin = None

        # Set invoice value in context to avoid formatting error
        session.conversation_context.invoice_value = 1000.0
        session.conversation_context.currency = "EUR"

        # Simulate user message in Valuation stage (invoice provided)
        response = await assistant.process_message(session_id, "Here is the invoice for 1000 EUR")

        # Check if prompted for origin
        print(f"Response message:\n{response.message}")
        assert "I need to know the **Country of Origin**" in response.message, "Should prompt for origin"

        # Simulate user providing the origin
        response = await assistant.process_message(session_id, "The goods are from China")

        # Now it should complete valuation with CN as origin
        print(f"Second Response message:\n{response.message}")

        # Verify result contains the provided origin
        # Note: session.item.country_of_origin should be 'CN'
        assert session.item.country_of_origin == "CN", "Origin should be set to CN"
        assert "**Source:** CN" in response.message or "**Source:** China" in response.message, "Should use provided origin"

if __name__ == "__main__":
    try:
        asyncio.run(test_valuation_prompts_for_origin())
        print("Test PASSED")
    except AssertionError as e:
        print(f"Test FAILED: {e}")
    except Exception as e:
        import traceback
        traceback.print_exc()
        print(f"Test ERROR: {e}")
