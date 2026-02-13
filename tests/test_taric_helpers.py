import pytest
import logging
from unittest.mock import MagicMock, patch
from customs_assistant.app.pages.shared.taric_helpers import get_taric_hierarchy

def test_missing_descriptions_fallback(caplog):
    # Mock context engine with minimal data so lookup fails
    mock_engine = MagicMock()
    mock_engine.hs_data = []  # No data loaded

    with patch('customs_assistant.app.pages.shared.taric_helpers.get_context_engine', return_value=mock_engine):
        # Use a sample code
        with caplog.at_level(logging.WARNING):
            hierarchy = get_taric_hierarchy("8471300000")

        # Check specific levels for expected fallback behavior
        chapter = next(level for level in hierarchy if level['level'] == 'Chapter')
        heading = next(level for level in hierarchy if level['level'] == 'Heading')

        # Verify new fallback behavior
        assert chapter['description'] == "(description unavailable for 84)"
        assert heading['description'] == "(description unavailable for 8471)"

        # Verify warnings were logged
        assert "Missing description for chapter 84" in caplog.text
        assert "Missing description for heading 8471" in caplog.text
