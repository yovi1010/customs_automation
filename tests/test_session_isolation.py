"""MVP-101: Session-scoped data isolation tests.

Verify that two browsers (different session cookies) cannot see
each other's data, even on the same DB.
"""

import sys
from pathlib import Path

import pytest

ROOT_DIR = Path(__file__).parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


@pytest.fixture
def isolated_db(tmp_path):
    """Create isolated DB tables for each test to avoid cross-contamination."""
    from fasthtml.common import database

    db_path = tmp_path / "chat_history_test.db"
    db = database(str(db_path))
    msgs = db.t.messages
    if msgs not in db.t:
        msgs.create(
            id=int,
            role=str,
            content=str,
            timestamp=str,
            data=str,
            image_base64=str,
            module=str,
            session_id=str,
            pk="id",
        )
    return db, msgs


def test_clear_in_session_a_does_not_touch_session_b(isolated_db):
    """Two browsers with different session cookies: clearing A leaves B intact."""
    db, msgs = isolated_db

    session_a = "aaa-111-bbb"
    session_b = "222-ccc-333"

    msgs.insert(role="user", content="Hello A", timestamp="10:00:00", session_id=session_a)
    msgs.insert(role="user", content="Hello B", timestamp="10:01:00", session_id=session_b)
    msgs.insert(role="assistant", content="welcome", timestamp="10:02:00", session_id=session_a)
    msgs.insert(role="assistant", content="welcome", timestamp="10:03:00", session_id=session_b)

    # Verify both sessions have 2 messages each
    a_msgs = list(msgs.rows_where("session_id = ?", [session_a]))
    b_msgs = list(msgs.rows_where("session_id = ?", [session_b]))
    assert len(a_msgs) == 2
    assert len(b_msgs) == 2

    # Clear only session A
    msgs.delete_where("session_id = ?", [session_a])

    # Session B should still have all messages
    a_after = list(msgs.rows_where("session_id = ?", [session_a]))
    b_after = list(msgs.rows_where("session_id = ?", [session_b]))
    assert len(a_after) == 0
    assert len(b_after) == 2


def test_messages_insert_has_session_id(isolated_db):
    """Verify that inserted messages carry the session_id field."""
    db, msgs = isolated_db

    session_id = "test-session-xyz"
    msgs.insert(
        role="user",
        content="test message",
        timestamp="12:00:00",
        session_id=session_id,
    )

    results = list(msgs.rows_where("session_id = ?", [session_id]))
    assert len(results) == 1
    assert results[0]["session_id"] == session_id
    assert results[0]["content"] == "test message"


def test_different_sessions_cannot_see_each_other_messages(isolated_db):
    """Messages from one session are invisible to another session's query."""
    db, msgs = isolated_db

    session_a = "session-alpha"
    session_b = "session-beta"

    msgs.insert(role="user", content="Alpha msg 1", timestamp="10:00:00", session_id=session_a)
    msgs.insert(role="user", content="Alpha msg 2", timestamp="10:01:00", session_id=session_a)
    msgs.insert(role="user", content="Beta msg 1", timestamp="10:02:00", session_id=session_b)

    a_msgs = list(msgs.rows_where("session_id = ?", [session_a]))
    b_msgs = list(msgs.rows_where("session_id = ?", [session_b]))

    assert len(a_msgs) == 2
    assert all(m["session_id"] == session_a for m in a_msgs)
    assert len(b_msgs) == 1
    assert all(m["session_id"] == session_b for m in b_msgs)


def test_batch_files_session_isolation(tmp_path):
    """Verify batch_files table is also isolated by session_id."""
    from fasthtml.common import database

    db_path = tmp_path / "batch_files_test.db"
    db = database(str(db_path))
    bf = db.t.batch_files
    if bf not in db.t:
        bf.create(
            id=int,
            filename=str,
            content=bytes,
            is_primary=bool,
            session_id=str,
            pk="id",
        )

    session_a = "batch-session-a"
    session_b = "batch-session-b"

    bf.insert(filename="invoice_a.pdf", content=b"pdf-a", is_primary=True, session_id=session_a)
    bf.insert(filename="invoice_b.pdf", content=b"pdf-b", is_primary=True, session_id=session_b)

    # Clear session A's files
    bf.delete_where("session_id = ?", [session_a])

    a_files = list(bf.rows_where("session_id = ?", [session_a]))
    b_files = list(bf.rows_where("session_id = ?", [session_b]))

    assert len(a_files) == 0
    assert len(b_files) == 1
    assert b_files[0]["filename"] == "invoice_b.pdf"


def test_legacy_session_id_backfill(isolated_db):
    """Rows inserted without session_id should get 'legacy' backfill during migration."""
    db, msgs = isolated_db

    # Insert a row without session_id (simulating pre-migration data)
    db.execute("INSERT INTO messages (role, content, timestamp) VALUES (?, ?, ?)",
               ["assistant", "welcome", "19:00:00"])

    # Verify it was inserted
    raw = list(msgs())
    assert len(raw) == 1

    # Simulate the migration backfill
    cols = [c.name for c in msgs.columns]
    if "session_id" not in cols:
        db.execute("ALTER TABLE messages ADD COLUMN session_id TEXT")
    db.execute("UPDATE messages SET session_id = 'legacy' WHERE session_id IS NULL")

    legacy = list(msgs.rows_where("session_id = ?", ["legacy"]))
    assert len(legacy) == 1
    assert legacy[0]["content"] == "welcome"
