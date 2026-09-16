"""Tests for the focused landing workflow chooser."""

from fasthtml.core import to_xml
from starlette.testclient import TestClient

from app.i18n import set_lang
from app.pages.landing.routes import render_landing


def _render_landing_html() -> str:
    """Render the landing page in English for deterministic assertions."""

    set_lang("en")
    html = to_xml(render_landing())
    set_lang("bg")
    return html


def test_landing_renders_two_primary_workflow_cards() -> None:
    """Landing should focus on the chat and batch start paths."""

    html = _render_landing_html()

    assert "Choose your workflow" in html
    assert "Import" in html
    assert "Export" in html
    assert "Guided Classification" in html
    assert "Batch document review" in html
    assert "Start Classification" in html
    assert "Begin Batch Review" in html
    assert "Import optimized" in html
    assert "Export mode coming soon" in html
    assert 'href="/chat"' in html
    assert 'href="/batch"' in html
    assert "Operations Dashboard" not in html
    assert "CHAT" not in html
    assert "BATCH" not in html
    assert "Get started" not in html
    assert "Start work" not in html
    assert "Begin a single investigation in chat or move straight into document-based batch review." not in html
    assert "AI draft only" not in html
    assert 'class="start-work-arrow-icon"' in html
    assert "bi-arrow-right" not in html


def test_landing_offers_a_secondary_operations_board_path() -> None:
    """Landing should leave operations monitoring to global navigation."""

    html = _render_landing_html()

    assert "Operations board" not in html
    assert "It may be empty until investigations or batch reviews have been recorded." not in html
    assert 'href="/operations"' not in html


def test_global_nav_hides_operations_and_shows_new_session_in_workflows(monkeypatch) -> None:
    """Global chrome omits Operations and exposes New Session in both workflows."""

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")

    from app.main import app

    with TestClient(app) as client:
        landing = client.get("/")
        chat = client.get("/chat")
        batch = client.get("/batch")

    assert landing.status_code == 200
    assert chat.status_code == 200
    assert batch.status_code == 200
    assert 'href="/operations"' not in landing.text
    assert 'href="/operations"' not in chat.text
    assert 'href="/operations"' not in batch.text
    assert 'id="session-stage"' not in landing.text
    assert "btn-origin-badge" not in landing.text
    assert "Нова Сесия" not in landing.text
    assert "New Session" not in landing.text
    assert ("Нова Сесия" in chat.text) or ("New Session" in chat.text)
    assert ("Нова Сесия" in batch.text) or ("New Session" in batch.text)
