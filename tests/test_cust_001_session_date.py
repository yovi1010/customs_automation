import pytest
import sys
import os
from unittest.mock import MagicMock, AsyncMock, patch
from datetime import date

# Ensure src is in path
sys.path.insert(0, os.path.abspath("src"))

# Mock engines to avoid initialization errors
with patch("customs_assistant.classification.classifier.TARICClassifier"), \
     patch("customs_assistant.classification.ecj_search.ECJSearchEngine"), \
     patch("customs_assistant.origin.engine.OriginEngine"), \
     patch("customs_assistant.valuation.orchestrator.ValuationOrchestrator"):

    from customs_assistant.core.session import CustomsAssistant, SessionStage
    from customs_assistant.core.models import ValuationResult

@pytest.mark.asyncio
async def test_session_date_import_fix():
    """
    Test that _run_valuation_calculation can be called without triggering a NameError for 'date'.
    This verifies that 'from datetime import date' is present in session.py.
    """

    with patch("customs_assistant.core.session.TARICClassifier"), \
         patch("customs_assistant.core.session.ECJSearchEngine"), \
         patch("customs_assistant.core.session.OriginEngine"), \
         patch("customs_assistant.core.session.ValuationOrchestrator") as MockOrch:

        mock_orch_instance = MockOrch.return_value
        mock_orch_instance.calculate = AsyncMock()

        # Return a valid Pydantic model to satisfy validation later
        mock_orch_instance.calculate.return_value = ValuationResult(
            transaction_value=100.0,
            currency="EUR",
            customs_value=100.0,
            valuation_method="Method A",
            duty_rate=0.0,
            duty_amount=0.0,
            total_landed_cost=100.0,
            notes=[]
        )

        assistant = CustomsAssistant()
        session_id = assistant.create_session()
        session = assistant.get_session(session_id)

        session.stage = SessionStage.VALUATION
        # Mock item
        session.item = MagicMock()
        session.item.country_of_origin = "CN"
        session.item.description = "Test Item"

        # Populate context to avoid other errors
        session.conversation_context.invoice_value = 1000.0
        session.conversation_context.currency = "EUR"

        # This call triggers date.today() internally if val_input is None
        try:
            await assistant.conversation_handler._run_valuation_calculation(session, val_input=None)
        except NameError as e:
            pytest.fail(f"NameError raised: {e} - likely missing 'from datetime import date'")
        except Exception as e:
            # We don't want to fail on unrelated errors if we can help it,
            # but getting here means we passed the NameError point.
            # However, for a clean test, we should aim for success.
            # If it fails with something else, it might obscure the test result.
            raise e
