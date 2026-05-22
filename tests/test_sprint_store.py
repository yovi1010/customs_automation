"""Tests for SPR-005 JSON-backed sprint ticket persistence."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from app.pages.sprint.models import SprintStatus, SprintTask
from app.pages.sprint.routes import SPRINT_GOAL, SPRINT_TASKS, SPRINT_TITLE
from app.pages.sprint.store import (
    SPRINT_STORE_SCHEMA_VERSION,
    SPRINT_TASKS_PATH,
    load_sprint_store,
    load_sprint_tasks,
    write_sprint_store,
)


def test_checked_in_sprint_json_store_matches_runtime_board() -> None:
    """Runtime sprint tasks are loaded from the checked-in JSON store."""

    store = load_sprint_store(SPRINT_TASKS_PATH)

    assert store.schema_version == SPRINT_STORE_SCHEMA_VERSION
    assert store.title == SPRINT_TITLE
    assert store.goal == SPRINT_GOAL
    assert [task.ticket_id for task in store.tasks] == [task.ticket_id for task in SPRINT_TASKS]
    assert len(store.tasks) >= 60


def test_sprint_store_round_trips_task_updates(tmp_path) -> None:
    """App-editable task state can be persisted and loaded outside source code."""

    task = SprintTask(
        ticket_id="SPR-999",
        title="Fixture task",
        status=SprintStatus.READY,
        owner="Codex",
        description="Fixture description.",
        notes="Fixture note.",
        branch="ticket-SPR-999",
    )
    path = tmp_path / "sprint_tasks.json"

    written = write_sprint_store(path, title="Fixture board", goal="Persist tickets.", tasks=[task])
    loaded = load_sprint_store(path)

    assert written == loaded
    assert loaded.tasks[0].status is SprintStatus.READY
    assert load_sprint_tasks(path=path) == [task]


def test_sprint_tasks_fall_back_when_json_store_is_absent(tmp_path) -> None:
    """The board remains renderable when a deployment has not created a JSON store yet."""

    fallback = [
        SprintTask(
            ticket_id="SPR-1000",
            title="Fallback task",
            status=SprintStatus.BACKLOG,
        )
    ]

    assert load_sprint_tasks(path=tmp_path / "missing.json", fallback_tasks=fallback) == fallback


def test_sprint_store_rejects_unknown_schema(tmp_path) -> None:
    """Existing JSON stores must match the supported schema version."""

    path = tmp_path / "sprint_tasks.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": "future",
                "title": "Broken",
                "goal": "Broken",
                "tasks": [],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValidationError, match="unsupported sprint store schema"):
        load_sprint_store(path)


def test_sprint_store_requires_valid_task_status(tmp_path) -> None:
    """Persisted task statuses are validated before rendering."""

    path = tmp_path / "sprint_tasks.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": SPRINT_STORE_SCHEMA_VERSION,
                "title": "Broken",
                "goal": "Broken",
                "tasks": [
                    {
                        "ticket_id": "SPR-1001",
                        "title": "Broken task",
                        "status": "Almost Done",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValidationError):
        load_sprint_store(path)
