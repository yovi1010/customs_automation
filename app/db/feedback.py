"""
User feedback persistence for per-result thumbs-up/down widget.

Schema: user_feedback (id, session_id, decision_id, decision_type, sentiment, comment, created_at)
"""

import datetime
import logging
from typing import Optional

from fasthtml.common import database

logger = logging.getLogger(__name__)

FEEDBACK_DB_PATH = "data/chat_history.db"

_db = database(FEEDBACK_DB_PATH)
feedback = _db.t.user_feedback

if feedback not in _db.t:
    feedback.create(
        id=int,
        session_id=str,
        decision_id=str,
        decision_type=str,
        sentiment=str,
        comment=str,
        created_at=str,
        pk="id",
    )
else:
    cols = [c.name for c in feedback.columns]
    if "comment" not in cols:
        _db.execute("ALTER TABLE user_feedback ADD COLUMN comment TEXT DEFAULT ''")


def insert_feedback(
    session_id: str,
    decision_id: str,
    decision_type: str,
    sentiment: str,
    comment: str = "",
) -> dict:
    """Persist a single feedback entry.

    Args:
        session_id: The chat session identifier.
        decision_id: Unique identifier for the classification/origin/valuation result.
        decision_type: One of 'classification', 'origin', 'valuation'.
        sentiment: 'up' or 'down'.
        comment: Optional free-text comment.

    Returns:
        The inserted row as a dict.
    """
    row = feedback.insert(
        session_id=session_id,
        decision_id=decision_id,
        decision_type=decision_type,
        sentiment=sentiment,
        comment=comment,
        created_at=datetime.datetime.now().isoformat(),
    )
    logger.info(
        "Feedback recorded: session=%s decision=%s type=%s sentiment=%s",
        session_id,
        decision_id,
        decision_type,
        sentiment,
    )
    return row


def get_feedback(
    decision_id: Optional[str] = None,
    decision_type: Optional[str] = None,
    session_id: Optional[str] = None,
    limit: int = 100,
) -> list[dict]:
    """Query feedback entries with optional filters.

    Args:
        decision_id: Filter by specific decision.
        decision_type: Filter by type ('classification', 'origin', 'valuation').
        session_id: Filter by session.
        limit: Maximum rows to return.

    Returns:
        List of feedback rows as dicts, newest first.
    """
    clauses: list[str] = []
    params: list[str] = []

    if decision_id:
        clauses.append("decision_id = ?")
        params.append(decision_id)
    if decision_type:
        clauses.append("decision_type = ?")
        params.append(decision_type)
    if session_id:
        clauses.append("session_id = ?")
        params.append(session_id)

    where = " AND ".join(clauses) if clauses else "1=1"
    return list(feedback.rows_where(where, params, order_by="id DESC", limit=limit))


def get_feedback_stats() -> list[dict]:
    """Return aggregated feedback counts grouped by decision_type and sentiment.

    Returns:
        List of dicts with keys: decision_type, sentiment, count.
    """
    rows = _db.execute(
        "SELECT decision_type, sentiment, COUNT(*) as cnt "
        "FROM user_feedback GROUP BY decision_type, sentiment "
        "ORDER BY decision_type, sentiment"
    ).fetchall()
    return [
        {"decision_type": r[0], "sentiment": r[1], "count": r[2]}
        for r in rows
    ]