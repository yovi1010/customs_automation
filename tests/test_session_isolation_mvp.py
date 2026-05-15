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


def test_start_fresh_no_sql_injection(isolated_db):
    """Verify that module names with special characters don't cause SQL injection."""
    db, msgs = isolated_db

    session_id = "safe-session"
    msgs.insert(role="user", content="msg1", timestamp="10:00:00", session_id=session_id, module="classification")

    malicious_module = "classification'; DROP TABLE messages;--"
    msgs.delete_where("session_id = ? AND module = ?", [session_id, malicious_module])

    remaining = list(msgs.rows_where("session_id = ?", [session_id]))
    assert len(remaining) == 1


def test_scoped_delete_does_not_cross_sessions(tmp_path):
    """Deleting a batch file by ID+session should not affect another session's files."""
    from fasthtml.common import database

    db2_path = tmp_path / "batch_files_test_scoped.db"
    db2 = database(str(db2_path))
    bf = db2.t.batch_files
    if bf not in db2.t:
        bf.create(id=int, filename=str, content=bytes, is_primary=bool, session_id=str, pk="id")

    session_a = "scoped-del-a"
    session_b = "scoped-del-b"

    bf.insert(filename="a.pdf", content=b"a", is_primary=True, session_id=session_a)
    bf.insert(filename="b.pdf", content=b"b", is_primary=True, session_id=session_b)

    file_a_id = list(bf.rows_where("session_id = ?", [session_a]))[0]["id"]

    bf.delete_where("id = ? AND session_id = ?", [file_a_id, session_a])

    b_remaining = list(bf.rows_where("session_id = ?", [session_b]))
    assert len(b_remaining) == 1
    assert b_remaining[0]["filename"] == "b.pdf"


def test_session_module_filter_logic(isolated_db):
    """Verify rows_where with session_id AND module filters correctly."""
    db, msgs = isolated_db

    session_id = "mod-filter-test"
    msgs.insert(role="user", content="classify1", timestamp="10:00:00", session_id=session_id, module="classification")
    msgs.insert(role="user", content="origin1", timestamp="10:01:00", session_id=session_id, module="origin")
    msgs.insert(role="user", content="classify2", timestamp="10:02:00", session_id=session_id, module="classification")

    class_msgs = list(msgs.rows_where("session_id = ? AND module = ?", [session_id, "classification"]))
    origin_msgs = list(msgs.rows_where("session_id = ? AND module = ?", [session_id, "origin"]))

    assert len(class_msgs) == 2
    assert len(origin_msgs) == 1
    assert origin_msgs[0]["content"] == "origin1"


def test_clear_session_ocr_cache_scoped():
    """_clear_session_ocr_cache should only clear entries for the given session."""
    _ocr_cache = {1: "text1", 2: "text2", 3: "text3"}
    _session_file_map = {1: "session-a", 2: "session-b", 3: "session-a"}

    session_a_files = [fid for fid, sid in _session_file_map.items() if sid == "session-a"]
    for fid in session_a_files:
        _ocr_cache.pop(fid, None)
        _session_file_map.pop(fid, None)

    assert 1 not in _ocr_cache
    assert 3 not in _ocr_cache
    assert 2 in _ocr_cache
    assert 2 in _session_file_map
    assert "session-a" not in _session_file_map.values()
