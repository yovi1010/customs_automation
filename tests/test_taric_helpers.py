import pytest
import logging
from unittest.mock import MagicMock, patch
from customs_assistant.app.pages.shared.taric_helpers import get_taric_hierarchy

def test_missing_descriptions_fallback(caplog):
    # Mock context engine with minimal data so lookup fails
    mock_engine = MagicMock()
    mock_engine.hs_data = []  # No data loaded

    with patch('customs_assistant.app.pages.shared.taric_helpers.get_context_engine', return_value=mock_engine), \
         patch('pathlib.Path.exists', return_value=False):
        # Use a sample code
        with caplog.at_level(logging.WARNING):
            hierarchy = get_taric_hierarchy("9999990000")

        # Check specific levels for expected fallback behavior
        chapter = next(level for level in hierarchy if level['level'] == 'Chapter')
        heading = next(level for level in hierarchy if level['level'] == 'Heading')

        # Verify new fallback behavior
        assert chapter['description'] == "(description unavailable for 99)"
        assert heading['description'] == "(description unavailable for 9999)"

        # Verify warnings were logged
        assert "Missing description for chapter 99" in caplog.text
        assert "Missing description for heading 9999" in caplog.text


from dash import html
from customs_assistant.core.models import ClassificationResult, ConfidenceLevel, Alternative
from customs_assistant.app.pages.shared.taric_helpers import render_classification_details, render_alternatives

def test_render_alternatives():
    alternatives = [
        Alternative(code="1234567890", description="Alt 1", reason_rejected="Reason 1"),
        Alternative(code="0987654321", description="Alt 2", reason_rejected="Reason 2")
    ]
    component = render_alternatives(alternatives)
    assert component is not None
    assert getattr(component, "children", None) is not None
    assert len(component.children) == 2
    items_div = component.children[1]
    assert len(items_div.children) == 2


def test_render_classification_details():
    alternatives = [
        Alternative(code="1234567890", description="Alt 1", reason_rejected="Reason 1")
    ]
    result = ClassificationResult(
        taric_code="8471300000",
        taric_code_formatted="8471.30.00.00",
        description="Laptops",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Because it is a laptop.",
        alternatives=alternatives,
        legal_notes_used=["Note 1"]
    )

    component = render_classification_details(result)
    assert component is not None
    assert getattr(component, "children", None) is not None
