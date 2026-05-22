from app.pages.landing.routes import render_landing
from app.pages.sprint.routes import (
    SPRINT_SESSION_KEY,
    SPRINT_TASKS,
    SprintStatus,
    render_sprint_login,
    render_sprint_page,
    sprint_is_authorized,
    sprint_owner_password,
    verify_sprint_password,
)


def test_render_sprint_page_contains_board_sections():
    """The sprint page should render the tracker header and board lanes."""

    html = str(render_sprint_page())

    assert "Sprint Tracker" in html
    assert "Keep one clear view of what we are building" in html
    assert "Blocked" in html
    assert "Backlog" in html
    assert "In Progress" in html
    assert "Review" in html
    assert "Done" in html


def test_render_sprint_page_contains_seed_tasks():
    """The sprint page should render the current seed tickets."""

    html = str(render_sprint_page())

    for task in SPRINT_TASKS:
        assert task.ticket_id in html
        assert task.title in html
        assert task.status.value in html


def test_sprint_task_status_distribution_is_stable():
    """The completed sprint should not leave tickets outside the done lane."""

    unfinished = [task for task in SPRINT_TASKS if task.status is not SprintStatus.DONE]

    assert unfinished == []


def test_sprint_page_contains_outstanding_content_tickets():
    """The board should seed the current TARIC and Origin follow-up work."""

    html = str(render_sprint_page())

    expected_titles = [
        "Load full TARIC baseline database export",
        "Create TARIC daily delta downloader",
        "Replay TARIC baseline plus deltas",
        "Build optional Origin vector index",
        "Expand official origin treaty coverage",
    ]
    for title in expected_titles:
        assert title in html


def test_sprint_page_contains_declaration_flow_and_observability_tickets():
    """The board should seed the declaration workflow and remote observability work."""

    html = str(render_sprint_page())

    expected_titles = [
        "Ideal flow step 1: declaration document intake",
        "Ideal flow step 2: shipment fact extraction",
        "Ideal flow step 3: normalize declaration line items",
        "Ideal flow step 4: classify lines with reviewer workbench",
        "Ideal flow step 5: enrich lines with TARIC measures",
        "Ideal flow step 6: origin preference determination",
        "Ideal flow step 7: valuation and duty worksheet",
        "Ideal flow step 8: declaration completeness resolver",
        "Ideal flow step 9: human approval and exception queue",
        "Ideal flow step 10: declaration-ready export",
        "Ideal flow step 11: filing handoff adapters",
        "Competitive positioning pilot package",
        "Observability module foundation",
        "Step-level telemetry for declaration workflow",
        "Remote operations dashboard and alerts",
    ]
    for title in expected_titles:
        assert title in html


def test_sprint_login_renders_owner_password_gate():
    """The sprint board should have an owner-only password gate."""

    html = str(render_sprint_login(invalid=True))

    assert "Owner sprint board" in html
    assert "Owner password" in html
    assert "Invalid password" in html
    assert "/sprint/login" in html


def test_sprint_auth_uses_dedicated_password_before_admin_password(monkeypatch):
    """Sprint auth should prefer a dedicated owner password."""

    monkeypatch.setenv("CUSTOMS_ADMIN_PASSWORD", "admin-secret")
    monkeypatch.setenv("CUSTOMS_SPRINT_PASSWORD", "owner-secret")

    assert sprint_owner_password() == "owner-secret"
    assert verify_sprint_password("owner-secret") is True
    assert verify_sprint_password("admin-secret") is False


def test_sprint_auth_falls_back_to_admin_password(monkeypatch):
    """Admin password may enable the board when no dedicated value is set."""

    monkeypatch.delenv("CUSTOMS_SPRINT_PASSWORD", raising=False)
    monkeypatch.setenv("CUSTOMS_ADMIN_PASSWORD", "admin-secret")

    assert sprint_owner_password() == "admin-secret"
    assert verify_sprint_password("admin-secret") is True


def test_sprint_session_authorization_accepts_sprint_or_admin_auth():
    """Authenticated owner/admin sessions may view the sprint board."""

    assert sprint_is_authorized({SPRINT_SESSION_KEY: True}) is True
    assert sprint_is_authorized({"admin_auth": True}) is True
    assert sprint_is_authorized({}) is False


def test_landing_page_does_not_publicly_link_sprint_board():
    """The owner-only sprint board should not be advertised to normal users."""

    html = str(render_landing())

    assert "Sprint board" not in html
    assert 'href="/sprint"' not in html
