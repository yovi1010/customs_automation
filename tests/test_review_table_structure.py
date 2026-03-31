import sys
import os
import pytest
from unittest.mock import MagicMock, patch

# Add src to python path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '../src')))

# Mock modules to avoid dependencies
sys.modules['customs_assistant.core.session'] = MagicMock()
sys.modules['customs_assistant.core.session'].CustomsAssistant = MagicMock()

sys.modules['customs_assistant.app.app_factory'] = MagicMock()
mock_app = MagicMock()
mock_app.callback = lambda *args, **kwargs: lambda func: func
sys.modules['customs_assistant.app.app_factory'].app = mock_app

sys.modules['customs_assistant.app.pages.batch._state'] = MagicMock()

# Mock other potential heavy dependencies if they are imported at top level
sys.modules['customs_assistant.core.llm_providers'] = MagicMock()
sys.modules['dotenv'] = MagicMock()

# Now import the modules under test
from dash import html
import dash_ag_grid as dag
from customs_assistant.app.components.review_table import create_review_table
from customs_assistant.app.pages.batch.callbacks_bulk import toggle_bulk_toolbar

def test_create_review_table_structure():
    # Mock i18n.t to return the key or string
    with patch('customs_assistant.app.components.review_table.t', side_effect=lambda x: x):
        layout = create_review_table()

        children = layout.children

        # Find AG Grid
        ag_grid = next((c for c in children if isinstance(c, dag.AgGrid)), None)
        assert ag_grid is not None, "AG Grid component not found"

        # Check columnDefs
        col_defs = ag_grid.columnDefs
        assert len(col_defs) > 0
        first_col = col_defs[0]

        # Check if the first column is the line number column
        assert first_col.get("field") == "line_number", "First column should be 'line_number'"
        assert first_col.get("pinned") == "left"

        # Find selection hint
        selection_hint = next((c for c in children if hasattr(c, 'id') and c.id == 'selection-hint'), None)
        assert selection_hint is not None, "Selection hint div not found"

        # Verify hint text - recursing a bit into children structure
        # selection_hint children: html.Small([...])
        small = selection_hint.children
        assert isinstance(small, html.Small)
        # small children: [html.I(...), "Tip: ..."]
        hint_text_found = False
        for child in small.children:
            if isinstance(child, str) and "Tip: Click a row to view details" in child:
                hint_text_found = True
                break
        assert hint_text_found, "Hint text not found in selection-hint"

def test_toggle_bulk_toolbar_logic():
    # The new logic enables/disables buttons inside the single toolbar depending on selection
    # Returns: ({"display": "flex"}, "X items", {"display": "none"}, True, True, True) if selected
    # Or: ({"display": "flex"}, "0 items", {"display": "block"}, True, True, True) if none selected

    # Test with no selection
    res = toggle_bulk_toolbar(None)
    assert res[0] == {"display": "flex"}
    assert res[1] == "0 items"
    assert res[2] == {"display": "block"}
    # Verify buttons are disabled
    assert res[3] is True
    assert res[4] is True
    assert res[5] is True

    # Test with empty selection
    res = toggle_bulk_toolbar([])
    assert res[0] == {"display": "flex"}
    assert res[1] == "0 items"
    assert res[2] == {"display": "block"}
    assert res[3] is True

    # Test with 1 item
    res = toggle_bulk_toolbar([{"line_number": 1}])
    assert res[0] == {"display": "flex"}
    assert res[1] == "1 items"
    assert res[2] == {"display": "none"}
    # Verify buttons are enabled
    assert res[3] is False
    assert res[4] is False
    assert res[5] is False

    # Test with 2 items
    res = toggle_bulk_toolbar([{"line_number": 1}, {"line_number": 2}])
    assert res[0] == {"display": "flex"}
    assert res[1] == "2 items"
    assert res[2] == {"display": "none"}
    assert res[3] is False

if __name__ == "__main__":
    sys.exit(pytest.main([__file__]))
