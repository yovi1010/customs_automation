"""
Tests for BTI date-range filtering (CLS-005).

Tests the min_issue_date parameter for BTI search methods.
"""

import pytest
from datetime import date, timedelta
from unittest.mock import MagicMock, patch
from customs_assistant.classification.bti_search import BTISearchEngine


class TestBTIDateFilter:
    """Test date-range filtering for BTI search."""

    def test_default_date_filter_applied(self):
        """Test that default 5-year date filter is applied when min_issue_date not specified."""
        engine = BTISearchEngine()
        engine.db = MagicMock()

        # Mock the database response - return some results so the loop doesn't continue
        mock_cursor = MagicMock()
        mock_cursor.fetchall.return_value = [("REF", "DE", "8501", "Motor", "", "motor", "2024-01-01", None, "VALID", "EN", "Berlin", "2024-01-01")]
        engine.db.conn.execute = mock_cursor

        # Call without min_issue_date (should use default 5 years)
        engine.search_by_code("8501", only_valid=True)

        # Check the query was called with date filter
        call_args = engine.db.conn.execute.call_args
        query = call_args[0][0]
        params = call_args[0][1]

        assert "AND DATE_OF_ISSUE >= ?" in query
        # Second param should be the date (first is code pattern)
        date_param = params[1]
        # Should be approximately 5 years ago (string comparison)
        expected_date = (date.today() - timedelta(days=5 * 365)).strftime("%Y-%m-%d")
        assert abs(int(date_param.split("-")[0]) - int(expected_date.split("-")[0])) <= 1

    def test_custom_min_issue_date(self):
        """Test that custom min_issue_date is used when specified."""
        engine = BTISearchEngine()
        engine.db = MagicMock()

        mock_cursor = MagicMock()
        mock_cursor.fetchall.return_value = []
        engine.db.conn.execute = mock_cursor

        # Call with custom date
        engine.search_by_code("8501", only_valid=True, min_issue_date="2015-01-01")

        call_args = engine.db.conn.execute.call_args
        query = call_args[0][0]
        params = call_args[0][1]

        assert "DATE_OF_ISSUE >= ?" in query
        assert "2015-01-01" in params

    def test_none_disables_date_filter(self):
        """Test that min_issue_date=None disables date filtering."""
        engine = BTISearchEngine()
        engine.db = MagicMock()

        mock_cursor = MagicMock()
        mock_cursor.fetchall.return_value = [("REF", "DE", "8501", "Motor", "", "motor", "2024-01-01", None, "VALID", "EN", "Berlin", "2024-01-01")]
        engine.db.conn.execute = mock_cursor

        # Call with None to disable filter
        engine.search_by_code("8501", only_valid=True, min_issue_date=None)

        call_args = engine.db.conn.execute.call_args
        query = call_args[0][0]
        params = call_args[0][1]

        # DATE_OF_ISSUE should not appear in WHERE clause (only in SELECT)
        assert "AND DATE_OF_ISSUE" not in query
        # Should only have code pattern and limit params
        assert len(params) == 2  # ["8501%", limit]

    def test_search_by_keywords_default_filter(self):
        """Test that search_by_keywords also applies default date filter."""
        engine = BTISearchEngine()
        engine.db = MagicMock()

        mock_cursor = MagicMock()
        mock_cursor.fetchall.return_value = []
        engine.db.conn.execute = mock_cursor

        # Call without min_issue_date
        engine.search_by_keywords(["motor"], only_valid=True)

        call_args = engine.db.conn.execute.call_args
        query = call_args[0][0]

        assert "DATE_OF_ISSUE >= ?" in query

    def test_search_by_keywords_custom_date(self):
        """Test search_by_keywords with custom min_issue_date."""
        engine = BTISearchEngine()
        engine.db = MagicMock()

        mock_cursor = MagicMock()
        mock_cursor.fetchall.return_value = []
        engine.db.conn.execute = mock_cursor

        # Call with custom date
        engine.search_by_keywords(["motor"], only_valid=True, min_issue_date="2020-06-15")

        call_args = engine.db.conn.execute.call_args
        query = call_args[0][0]
        params = call_args[0][1]

        assert "DATE_OF_ISSUE >= ?" in query
        assert "2020-06-15" in params

    def test_search_by_keywords_none_disables_filter(self):
        """Test search_by_keywords with None disables date filter."""
        engine = BTISearchEngine()
        engine.db = MagicMock()

        mock_cursor = MagicMock()
        mock_cursor.fetchall.return_value = [("REF", "DE", "8501", "Motor", "", "motor", "2024-01-01", None, "VALID", "EN", "Berlin", "2024-01-01")]
        engine.db.conn.execute = mock_cursor

        # Call with None
        engine.search_by_keywords(["motor"], only_valid=True, min_issue_date=None)

        call_args = engine.db.conn.execute.call_args
        query = call_args[0][0]

        # DATE_OF_ISSUE should not appear in WHERE clause (only in SELECT)
        assert "AND DATE_OF_ISSUE" not in query

    def test_resolve_min_date_auto(self):
        """Test _resolve_min_date with 'auto' returns date 5 years ago."""
        engine = BTISearchEngine()

        result = engine._resolve_min_date("auto")

        expected = (date.today() - timedelta(days=5 * 365)).strftime("%Y-%m-%d")
        assert result == expected

    def test_resolve_min_date_none(self):
        """Test _resolve_min_date with None returns None."""
        engine = BTISearchEngine()

        result = engine._resolve_min_date(None)

        assert result is None

    def test_resolve_min_date_custom_string(self):
        """Test _resolve_min_date with custom date string returns it unchanged."""
        engine = BTISearchEngine()

        result = engine._resolve_min_date("2018-03-22")

        assert result == "2018-03-22"


class TestBTIDateFilterIntegration:
    """Integration tests with mock BTI data."""

    @pytest.fixture
    def mock_bti_row(self):
        """Create a mock BTI row tuple."""
        return (
            "DE-2024-001",  # bti_reference
            "DE",  # issuing_country
            "8501",  # nomenclature_code
            "Electric motor",  # description_of_goods
            "Based on heading 8501",  # classification_justification
            "motor, electric",  # keywords
            "2024-01-15",  # start_date
            None,  # end_date
            "VALID",  # status
            "EN",  # language
            "Berlin",  # place_of_issue
            "2024-01-15"  # date_of_issue
        )

    def test_default_filter_excludes_old_bti(self, mock_bti_row):
        """Test that default filter is applied (query structure verification)."""
        engine = BTISearchEngine()
        engine.db = MagicMock()

        # Mock to return results - execute returns cursor, cursor has fetchall
        mock_cursor = MagicMock()
        mock_cursor.fetchall.return_value = [mock_bti_row]
        engine.db.conn.execute.return_value = mock_cursor

        results = engine.search_by_code("8501", only_valid=True)

        # Should get the BTI from the mock
        assert len(results) == 1
        assert results[0].bti_reference == "DE-2024-001"

        # Verify the date filter was applied in the query
        call_args = engine.db.conn.execute.call_args
        assert "AND DATE_OF_ISSUE >= ?" in call_args[0][0]

    def test_none_filter_includes_all_bti(self, mock_bti_row):
        """Test that min_issue_date=None disables date filtering."""
        engine = BTISearchEngine()
        engine.db = MagicMock()

        # Mock to return results
        mock_cursor = MagicMock()
        mock_cursor.fetchall.return_value = [mock_bti_row]
        engine.db.conn.execute.return_value = mock_cursor

        results = engine.search_by_code("8501", only_valid=True, min_issue_date=None)

        assert len(results) == 1
        assert results[0].bti_reference == "DE-2024-001"

        # Verify no date filter was applied
        call_args = engine.db.conn.execute.call_args
        assert "AND DATE_OF_ISSUE" not in call_args[0][0]
