"""Safe deletion utilities for FastLite tables.

Prevents accidental mass-deletion by requiring a non-empty ``session_id``
and at least one additional filter.  All ``delete_where`` calls in the
application **must** go through :func:`safe_delete` instead of calling
the table method directly.
"""

import logging
from typing import Any

logger = logging.getLogger(__name__)


class UnsafeDeleteError(RuntimeError):
    """Raised when a ``delete_where`` call is attempted without proper scoping."""


def safe_delete(
    table: Any,
    session_id: str | None,
    *extra_conditions: tuple[str, list[Any]],
) -> int:
    """Delete rows from *table* scoped to *session_id*.

    Args:
        table: A FastLite table object (e.g. ``db.t.messages``).
        session_id: The current session identifier.  **Must be a truthy
            string** — an empty or ``None`` value means the caller failed
            to obtain a session, and the delete is refused.
        *extra_conditions: Additional ``(where_clause, params)`` pairs
            that are ``AND``-ed to the session filter.  Each element is a
            2-tuple of ``(sql_fragment, params_list)``.

    Returns:
        The number of rows deleted.

    Raises:
        UnsafeDeleteError: If *session_id* is empty or ``None``.
    """
    if not session_id or not str(session_id).strip():
        raise UnsafeDeleteError(
            f"safe_delete refused on {table!r}: session_id is empty or None. "
            "This is a guard against accidental mass-deletion."
        )

    parts: list[str] = ["session_id = ?"]
    params: list[Any] = [session_id]

    for where_clause, where_params in extra_conditions:
        parts.append(where_clause)
        params.extend(where_params)

    full_where = " AND ".join(parts)
    db = table.db
    count_sql = f"SELECT COUNT(*) FROM [{table.name}] WHERE {full_where}"
    count_before = list(db.execute(count_sql, params))[0][0]
    table.delete_where(full_where, params)
    logger.info("safe_delete: %s rows deleted from %s where %s", count_before, table.name, full_where)
    return count_before
