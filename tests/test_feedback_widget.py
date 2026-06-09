"""
Tests for the per-result feedback widget (MVP-305).

Covers:
- Database persistence of feedback with decision_id
- Aggregated stats query
- FeedbackWidget component rendering
"""

import datetime
import os

import pytest

os.environ.setdefault("CUSTOMS_USE_MOCK_LLM", "true")


@pytest.fixture
def feedback_db(tmp_path):
    """Create a temporary feedback database for testing."""
    db_path = str(tmp_path / "test_feedback.db")
    from fasthtml.common import database

    db = database(db_path)
    t = db.t.user_feedback
    if t not in db.t:
        t.create(
            id=int,
            session_id=str,
            decision_id=str,
            decision_type=str,
            sentiment=str,
            comment=str,
            created_at=str,
            pk="id",
        )
    return db, t


def test_post_feedback_persists_with_decision_id(feedback_db):
    """Core test: feedback persists with a decision_id to the SQLite table."""
    _db, feedback = feedback_db

    feedback.insert(
        session_id="test-session-001",
        decision_id="8471300000",
        decision_type="classification",
        sentiment="up",
        comment="Very accurate classification",
        created_at=datetime.datetime.now().isoformat(),
    )

    rows = list(feedback.rows_where("session_id = ?", ["test-session-001"]))
    assert len(rows) == 1

    row = rows[0]
    assert row["decision_id"] == "8471300000"
    assert row["decision_type"] == "classification"
    assert row["sentiment"] == "up"
    assert row["comment"] == "Very accurate classification"
    assert row["session_id"] == "test-session-001"


def test_feedback_thumbs_down(feedback_db):
    """Thumbs-down feedback persists correctly."""
    _db, feedback = feedback_db

    feedback.insert(
        session_id="test-session-002",
        decision_id="0202305090",
        decision_type="origin",
        sentiment="down",
        comment="GSP graduated — origin result misleading",
        created_at=datetime.datetime.now().isoformat(),
    )

    rows = list(feedback.rows_where("decision_id = ?", ["0202305090"]))
    assert len(rows) == 1
    assert rows[0]["sentiment"] == "down"
    assert rows[0]["comment"] == "GSP graduated — origin result misleading"


def test_feedback_stats(feedback_db):
    """Aggregated stats by type and sentiment."""
    db, feedback = feedback_db

    for i, (dtype, sent) in enumerate([
        ("classification", "up"),
        ("classification", "up"),
        ("classification", "down"),
        ("origin", "up"),
        ("valuation", "down"),
    ]):
        feedback.insert(
            session_id=f"s-{i}",
            decision_id=f"dec-{i}",
            decision_type=dtype,
            sentiment=sent,
            comment="",
            created_at=datetime.datetime.now().isoformat(),
        )

    stats = db.execute(
        "SELECT decision_type, sentiment, COUNT(*) as cnt "
        "FROM user_feedback GROUP BY decision_type, sentiment "
        "ORDER BY decision_type, sentiment"
    ).fetchall()

    stats_map = {(r[0], r[1]): r[2] for r in stats}
    assert stats_map[("classification", "down")] == 1
    assert stats_map[("classification", "up")] == 2
    assert stats_map[("origin", "up")] == 1
    assert stats_map[("valuation", "down")] == 1


def test_feedback_widget_renders():
    """FeedbackWidget component produces valid HTML with decision_id and type."""
    from fastcore.xml import to_xml

    from app.pages.chat.fasthtml_routes import FeedbackWidget

    widget = FeedbackWidget(decision_id="8471300000", decision_type="classification")
    html = to_xml(widget)
    assert "8471300000" in html
    assert "classification" in html
    assert "bi-hand-thumbs-up-fill" in html
    assert "bi-hand-thumbs-down-fill" in html
    assert "vibeFeedback" in html


def test_feedback_widget_valuation():
    """FeedbackWidget works for valuation decision_type."""
    from fastcore.xml import to_xml

    from app.pages.chat.fasthtml_routes import FeedbackWidget

    widget = FeedbackWidget(decision_id="5000.0", decision_type="valuation")
    html = to_xml(widget)
    assert "valuation" in html
    assert "vibeFeedback" in html


def test_classification_state_feedback_uses_decision_id():
    """Classification result view should submit stable decision_id feedback."""
    from fastcore.xml import to_xml

    from app.pages.chat.fasthtml_routes import ClassificationState

    html = to_xml(ClassificationState({
        "classification": {
            "decision_id": "classification-abc123",
            "taric_code": "6109100000",
            "taric_code_formatted": "6109.10.00.00",
            "description": "Cotton T-shirt",
            "confidence": "high",
            "reasoning": "GIR 1.",
            "model_id": "gpt-5-mini",
            "prompt_sha": "abc123def456",
            "taric_version": "2026-01-01",
            "decided_at": "2026-05-18T09:00:00",
            "correlation_id": "sess-1",
        },
        "ecj_rulings": [],
    }))
    assert "classification-abc123" in html
    assert "Developer Logs" not in html
    assert "Decision Lineage" not in html


def test_origin_state_feedback_uses_decision_id_not_hs_code():
    """Origin feedback must not fall back to HS code grouping."""
    from fastcore.xml import to_xml

    from app.pages.chat.fasthtml_routes import OriginState

    html = to_xml(OriginState({
        "origin": {
            "decision_id": "origin-abc123",
            "hs_code": "8471.30",
            "agreement": "EU-Japan EPA",
            "status": "likely_qualifies",
            "confidence": "high",
            "explanation": "Origin supported.",
            "model_id": "gpt-5-mini",
            "prompt_sha": "abc123def456",
            "taric_version": "2026-01-01",
            "agreement_version": "content-v1",
            "decided_at": "2026-05-18T09:00:00",
            "correlation_id": "sess-1",
        }
    }))

    assert "origin-abc123" in html
    assert "vibeFeedback('8471.30','origin'" not in html
    assert "Decision ID" not in html


def test_valuation_state_feedback_uses_decision_id_not_customs_value():
    """Valuation feedback must not fall back to customs value grouping."""
    from fastcore.xml import to_xml

    from app.pages.chat.fasthtml_routes import ValuationState

    html = to_xml(ValuationState({
        "valuation": {
            "decision_id": "valuation-abc123",
            "valuation_method": "Transaction Value (Article 70)",
            "customs_value": 8925.0,
            "duty_rate": 0.0,
            "duty_amount": 0.0,
            "breakdown": {"steps": []},
            "model_id": "gpt-5-mini",
            "prompt_sha": "abc123def456",
            "taric_version": "2026-01-01",
            "decided_at": "2026-05-18T09:00:00",
            "correlation_id": "sess-1",
        }
    }))

    assert "valuation-abc123" in html
    assert "vibeFeedback('8925.0','valuation'" not in html
    assert "Decision ID" not in html


def test_insert_feedback_module_function(tmp_path):
    """Test the insert_feedback function from the db module."""
    db_path = str(tmp_path / "test_feedback2.db")

    from fasthtml.common import database

    import app.db.feedback as fb_mod

    test_db = database(db_path)
    test_table = test_db.t.user_feedback
    if test_table not in test_db.t:
        test_table.create(
            id=int,
            session_id=str,
            decision_id=str,
            decision_type=str,
            sentiment=str,
            comment=str,
            created_at=str,
            pk="id",
        )

    original_db = fb_mod._db
    original_table = fb_mod.feedback

    fb_mod._db = test_db
    fb_mod.feedback = test_table

    try:
        result = fb_mod.insert_feedback(
            session_id="sess-abc",
            decision_id="0202305090",
            decision_type="classification",
            sentiment="up",
            comment="Great result",
        )
        assert result["decision_id"] == "0202305090"
        assert result["sentiment"] == "up"
        assert result["comment"] == "Great result"
        assert result["decision_type"] == "classification"
    finally:
        fb_mod._db = original_db
        fb_mod.feedback = original_table
