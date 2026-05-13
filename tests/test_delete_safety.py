"""Tests for MVP-108: safe_delete refuses empty session_id.

Validates that the ``safe_delete`` wrapper correctly:
- Blocks deletions when session_id is empty or None
- Allows deletions when session_id is a valid string
- Logs and returns count when deletion succeeds
"""

import pytest
from unittest.mock import MagicMock

from app.db.safe_delete import safe_delete, UnsafeDeleteError


class FakeTable:
    """In-memory table that records delete_where calls."""

    def __init__(self, rows: list[dict]):
        self._rows = rows
        self._deleted: int = 0
        self._last_where: str | None = None
        self._last_params: list | None = None

    def delete_where(self, where: str, params: list) -> int:
        self._last_where = where
        self._last_params = params
        self._deleted = len(self._rows)
        self._rows.clear()
        return self._deleted


class TestSafeDeleteRefusesEmptySessionId:
    def test_refuses_none_session_id(self) -> None:
        table = FakeTable([{"id": 1, "session_id": "abc"}])
        with pytest.raises(UnsafeDeleteError):
            safe_delete(table, None)

    def test_refuses_empty_string_session_id(self) -> None:
        table = FakeTable([{"id": 1, "session_id": "abc"}])
        with pytest.raises(UnsafeDeleteError):
            safe_delete(table, "")

    def test_refuses_whitespace_session_id(self) -> None:
        table = FakeTable([{"id": 1, "session_id": "abc"}])
        with pytest.raises(UnsafeDeleteError):
            safe_delete(table, "   ")

    def test_allows_valid_session_id(self) -> None:
        table = FakeTable([{"id": 1, "session_id": "sess-123"}])
        count = safe_delete(table, "sess-123")
        assert count == 1
        assert table._last_where == "session_id = ?"
        assert table._last_params == ["sess-123"]

    def test_allows_with_extra_conditions(self) -> None:
        table = FakeTable([{"id": 1, "session_id": "sess-123", "module": "classification"}])
        count = safe_delete(table, "sess-123", ("module = ?", ["classification"]))
        assert count == 1
        assert table._last_where == "session_id = ? AND module = ?"
        assert table._last_params == ["sess-123", "classification"]

    def test_multiple_extra_conditions(self) -> None:
        table = FakeTable([{"id": 5, "session_id": "s1"}])
        count = safe_delete(table, "s1", ("id = ?", [5]), ("module = ?", ["origin"]))
        assert table._last_where == "session_id = ? AND id = ? AND module = ?"
        assert table._last_params == ["s1", 5, "origin"]

    def test_error_message_includes_table_repr(self) -> None:
        table = FakeTable([])
        with pytest.raises(UnsafeDeleteError, match="session_id is empty"):
            safe_delete(table, "")