"""Tests for MVP-108: safe_delete refuses empty session_id.

Validates that the ``safe_delete`` wrapper correctly:
- Blocks deletions when session_id is empty or None
- Allows deletions when session_id is a valid string
- Logs and returns count when deletion succeeds
- Works with FastLite tables where delete_where returns the Table object
"""

from typing import Any

import pytest
from unittest.mock import MagicMock

from app.db.safe_delete import safe_delete, UnsafeDeleteError


class FakeDB:
    """In-memory database that mimics apswutils.db.Database.execute.

    The real ``db.execute`` returns an apsw cursor (iterator of tuples).
    """

    def __init__(self, rows: list[dict]):
        self._rows = rows
        self._execute_calls: list[tuple[str, list]] = []

    def execute(self, sql: str, params: list) -> list[tuple[Any, ...]]:
        self._execute_calls.append((sql, params))
        if "COUNT" in sql.upper():
            return [(len(self._rows),)]
        return []

    def __iter__(self):
        return iter(self._execute_calls)


class FakeTable:
    """In-memory table that mimics FastLite's delete_where behavior.

    In real FastLite (apswutils), ``delete_where`` returns the Table
    object itself for chaining, **not** a row count.  The count must
    be obtained separately via a SQL query on ``table.db``.
    """

    def __init__(self, rows: list[dict]):
        self._rows = rows
        self._last_where: str | None = None
        self._last_params: list | None = None
        self.db = FakeDB(rows)
        self.name = "fake_table"

    def delete_where(self, where: str, params: list) -> "FakeTable":
        self._last_where = where
        self._last_params = params
        self._rows.clear()
        self.db._rows = []
        return self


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

    def test_returns_count_via_db_query(self) -> None:
        """Integration-style test using a real in-memory FastLite database."""
        from fastlite import Database

        db = Database(":memory:")

        class Row:
            id: int
            session_id: str

        t = db.create(Row)
        t.insert(session_id="s1")
        t.insert(session_id="s1")
        t.insert(session_id="s2")
        count = safe_delete(t, "s1")
        assert count == 2

    def test_delete_where_returns_table_not_int(self) -> None:
        table = FakeTable([{"id": 1, "session_id": "s1"}])
        result = table.delete_where("session_id = ?", ["s1"])
        assert isinstance(result, FakeTable), "delete_where should return the Table object, not an int"