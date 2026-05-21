from app.pages.sprint.routes import SPRINT_TASKS, SprintStatus, render_sprint_page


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
    """The seed sprint should track unfinished and blocked work."""

    blocked = [task for task in SPRINT_TASKS if task.status is SprintStatus.BLOCKED]
    unfinished = [task for task in SPRINT_TASKS if task.status is not SprintStatus.DONE]

    assert blocked
    assert unfinished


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
