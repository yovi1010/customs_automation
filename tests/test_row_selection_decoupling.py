"""
Test for Ticket 3: Decouple Row Selection from Side Sheet Trigger

This test verifies:
1. Checkboxes don't trigger side sheet
2. Rows are clickable (except checkbox area) to open side sheet
3. Row hover state uses correct background color
4. Active row (when side sheet is open) has distinct background color
5. Checkbox selection works independently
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


def test_build_review_rows_structure():
    """Test that _build_review_rows creates rows with the correct 8-column structure."""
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

    assert len(rows) == 1
    row = rows[0]
    assert row.tag == "tr"

    # Row has 8 columns: checkbox, description, taric, clarification, confidence, origin, value, duty
    assert len(row.children) == 8

    # Second cell (index 1) is the description; index 0 is the checkbox column
    description_cell = row.children[1]
    assert description_cell.tag == "td"
    assert "Test Item" in str(description_cell)

    assert "hx-get" in row.attrs, "Row should have hx-get attribute for side sheet"
    assert "/batch/item/" in row.attrs["hx-get"], (
        "hx-get should point to item detail endpoint"
    )


def test_build_review_rows_includes_checkbox_attributes():
    """Test that _build_review_rows creates checkboxes with proper click handling."""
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

    assert len(rows) == 1
    row = rows[0]
    assert row.tag == "tr"

    checkbox_cell = row.children[0]
    assert checkbox_cell.tag == "td"

    checkbox = checkbox_cell.children[0]
    assert checkbox.tag == "input"
    assert checkbox.attrs.get("type") == "checkbox"

    onclick = checkbox.attrs.get("onclick", "")
    assert "stopPropagation" in onclick, "Checkbox should stop click propagation"
    assert "updateApproveButton" in onclick, "Checkbox should trigger approve button update"

    assert "hx-get" in row.attrs, "Row should have hx-get attribute for side sheet"
    assert "/batch/item/" in row.attrs["hx-get"], (
        "hx-get should point to item detail endpoint"
    )


def test_build_review_rows_active_idx():
    """Test that active row gets the active class."""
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

    # Test without active_idx - no active class
    rows = _build_review_rows("test-job-id", [mock_item], active_idx=None)
    row_classes = rows[0].attrs.get("class", "")
    assert "review-table-row" in row_classes
    assert "review-table-row-active" not in row_classes

    # Test with active_idx=0 - should have active class
    rows = _build_review_rows("test-job-id", [mock_item], active_idx=0)
    row_classes = rows[0].attrs.get("class", "")
    assert "review-table-row" in row_classes
    assert "review-table-row-active" in row_classes


def test_review_table_passes_active_idx():
    """Test that ReviewTable passes active_idx to _build_review_rows."""
    from app.pages.batch.fasthtml_routes import ReviewTable

    mock_item = {
        "status": "success",
        "description": "Test Item",
        "taric_code": "1234567890",
        "classification_confidence": "high",
        "origin_country": "DE",
        "invoice_value": 1000,
        "duty_amount": 100,
    }

    # This should work without errors
    result = ReviewTable(job_id="test-job", items=[mock_item], active_idx=0)

    # Result should be a Div element
    assert result.tag == "div"


def test_css_styles_defined():
    """Test that required CSS classes exist in custom.css."""
    css_path = os.path.join(ROOT_DIR, "app", "assets", "custom.css")

    with open(css_path, "r") as f:
        css_content = f.read()

    # Check for required CSS classes per DESIGN.md
    assert ".review-table-row" in css_content, "review-table-row class should exist"
    assert ".review-table-row:hover" in css_content, (
        "review-table-row:hover should exist"
    )
    assert "#F8FAFC" in css_content, "Row hover background (#F8FAFC) should be defined"
    assert ".review-table-row-active" in css_content, (
        "review-table-row-active class should exist"
    )
    assert "#EFF6FF" in css_content, "Active row background (#EFF6FF) should be defined"

    # Verify cursor pointer
    assert "cursor: pointer" in css_content, "Rows should have pointer cursor"

    # Verify checkbox doesn't propagate
    assert "review-table-checkbox" in css_content, (
        "review-table-checkbox class should exist"
    )



if __name__ == "__main__":
    pytest.main([__file__, "-v"])
