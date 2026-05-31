import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from customs_assistant.core.models import ClassificationResult, ConfidenceLevel


@pytest.mark.asyncio
async def test_item_taric_code_populated():
    with patch('customs_assistant.core.session.TARICClassifier') as MockClassifier, \
         patch('customs_assistant.core.session.ECJSearchEngine') as MockECJ, \
         patch('customs_assistant.core.session.OriginService') as MockOriginService, \
         patch('customs_assistant.core.session.ValuationService') as MockValuationService:

        # Configure mocks
        mock_classifier_instance = MockClassifier.return_value
        mock_ecj_instance = MockECJ.return_value
        MockOriginService.return_value.engine = AsyncMock()
        MockValuationService.return_value.orchestrator = AsyncMock()

        mock_classifier_instance.classify = AsyncMock(return_value=ClassificationResult(
            taric_code="8471300000",
            taric_code_formatted="8471.30.00.00",
            description="Test Laptop",
            confidence=ConfidenceLevel.HIGH,
            reasoning="Because it is a laptop.",
            alternatives=[],
            needs_clarification=False
        ))

        mock_ecj_instance.search = AsyncMock(return_value=[])

        from customs_assistant.core.session import CustomsAssistant

        assistant = CustomsAssistant()
        session_id = assistant.create_session()
        session = assistant.get_session(session_id)

        # Simulate user message
        await assistant.process_message(session_id, "I have a laptop")

        # Check if item.taric_code is populated
        print(f"Session item taric_code: {session.item.taric_code}")
        assert session.item.taric_code == "8471300000", "Item TARIC code should be populated after classification"

if __name__ == "__main__":
    try:
        asyncio.run(test_item_taric_code_populated())
        print("Test PASSED")
    except AssertionError as e:
        print(f"Test FAILED: {e}")
    except Exception as e:
        import traceback
        traceback.print_exc()
        print(f"Test ERROR: {e}")
