"""
Test for Ticket 3 (UX Redesign): Clarification Needed Column Workflow

This test verifies:
1. _build_review_rows shows badge (icon + short label) when clarification is needed
2. _build_review_rows shows Resolved badge when resolved
3. _build_review_rows shows dash when no clarification
4. AG Grid column header is renamed to 'ACTION REQUIRED'
5. ItemDetailPanel still shows the full clarification text in the side sheet
"""

import sys
import os

# Add project root and src to python path
ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SRC_DIR = os.path.join(ROOT_DIR, "src")
sys.path.insert(0, ROOT_DIR)
sys.path.insert(0, SRC_DIR)

import pytest
from unittest.mock import MagicMock, patch

# Mock heavy dependencies before importing
sys.modules["customs_assistant.core.llm_providers"] = MagicMock()
sys.modules["dotenv"] = MagicMock()


def test_build_review_rows_clarification_badge():
    """Test that clarification needed shows badge with icon + label."""
    from app.pages.batch.fasthtml_routes import _build_review_rows

    mock_item = {
        "status": "success",
        "description": "Test Item",
        "taric_code": "1234567890",
        "clarification": "Does the vehicle retain internal combustion engine?",
        "classification_confidence": "medium",
        "origin_country": "DE",
        "invoice_value": 1000,
        "duty_amount": 100,
    }

    rows = _build_review_rows("test-job-id", [mock_item], active_idx=None)
    row = rows[0]
    # clarification is the 4th cell (index 3) after checkbox, description, taric
    clarification_cell = row.children[3]
    cell_html = str(clarification_cell)

    # Should contain the warning icon class
    assert "bi-exclamation-triangle-fill" in cell_html, "Should show warning icon"
    # Should contain short label text, NOT the full question text
    assert "Clarification Needed" in cell_html, "Should show short label"
    assert "Does the vehicle" not in cell_html, "Should NOT show full question text in table cell"
    # Should have the action-status badge CSS classes per DESIGN.md warning colors
    assert "vibe-batch-action-status-clarification" in cell_html, "Should have warning badge class"


def test_build_review_rows_resolved_badge():
    """Test that resolved items show resolved badge."""
    from app.pages.batch.fasthtml_routes import _build_review_rows

    mock_item = {
        "status": "success",
        "description": "Test Item",
        "taric_code": "1234567890",
        "clarification": "Does the vehicle retain internal combustion engine?",
        "resolution_status": "resolved",
        "classification_confidence": "medium",
        "origin_country": "DE",
        "invoice_value": 1000,
        "duty_amount": 100,
    }

    rows = _build_review_rows("test-job-id", [mock_item], active_idx=None)
    row = rows[0]
    clarification_cell = row.children[3]
    cell_html = str(clarification_cell)

    assert "bi-check-circle-fill" in cell_html, "Should show check icon for resolved"
    assert "Resolved" in cell_html, "Should show Resolved label"
    assert "Does the vehicle" not in cell_html, "Should NOT show full question text"


def test_build_review_rows_no_clarification():
    """Test that items without clarification show dash."""
    from app.pages.batch.fasthtml_routes import _build_review_rows

    mock_item = {
        "status": "success",
        "description": "Test Item",
        "taric_code": "1234567890",
        "clarification": None,
        "classification_confidence": "high",
        "origin_country": "DE",
        "invoice_value": 1000,
        "duty_amount": 100,
    }

    rows = _build_review_rows("test-job-id", [mock_item], active_idx=None)
    row = rows[0]
    clarification_cell = row.children[3]
    cell_html = str(clarification_cell)

    assert "—" in cell_html, "Should show dash when no clarification"
    assert "Clarification Needed" not in cell_html, "Should NOT show clarification label"


def test_ag_grid_header_renamed():
    """Test that AG Grid script contains ACTION REQUIRED header."""
    from app.pages.batch.fasthtml_routes import _build_review_grid_script

    mock_items = [
        {
            "status": "success",
            "description": "Test",
            "taric_code": "1234",
            "clarification": None,
            "classification_confidence": "high",
            "origin_country": "DE",
            "invoice_value": 100,
            "duty_amount": 10,
            "approved": False,
        }
    ]

    script = _build_review_grid_script("test-job", mock_items)
    assert "ACTION REQUIRED" in script, "AG Grid column header should be 'ACTION REQUIRED'"
    assert "CLARIFICATION NEEDED" not in script, "Old header name should be removed"


def test_item_detail_panel_shows_clarification_text():
    """Test that ItemDetailPanel still displays full clarification text in side sheet."""
    from app.pages.batch.fasthtml_routes import ItemDetailPanel
    from fasthtml.core import to_xml

    mock_item = {
        "status": "success",
        "description": "Test Item",
        "taric_code": "1234567890",
        "clarification": "Does the vehicle retain internal combustion engine?",
        "classification_confidence": "medium",
        "origin_country": "DE",
        "invoice_value": 1000,
        "duty_amount": 100,
    }

    panel = ItemDetailPanel("job-id", 0, mock_item)
    panel_html = to_xml(panel)

    # The full question text should still appear inside the detail panel
    assert "Does the vehicle retain internal combustion engine?" in panel_html, (
        "Full clarification text must appear in the item detail side sheet"
    )


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
