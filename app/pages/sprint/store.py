"""JSON persistence helpers for the sprint board."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Final

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.pages.sprint.models import SprintTask  # noqa: TC001

SPRINT_STORE_SCHEMA_VERSION: Final[str] = "SPR-005.sprint_store.v1"
SPRINT_TASKS_PATH: Final[Path] = Path(__file__).with_name("sprint_tasks.json")


class SprintTaskStore(BaseModel):
    """Persisted sprint-board task store.

    Args:
        schema_version: Store schema identifier.
        title: Board title.
        goal: Sprint goal shown by the UI.
        tasks: Persisted sprint tickets.
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: str = SPRINT_STORE_SCHEMA_VERSION
    title: str
    goal: str
    tasks: list[SprintTask] = Field(default_factory=list)

    @field_validator("schema_version")
    @classmethod
    def _supported_schema(cls, value: str) -> str:
        if value != SPRINT_STORE_SCHEMA_VERSION:
            raise ValueError(f"unsupported sprint store schema: {value}")
        return value


def load_sprint_store(path: str | Path = SPRINT_TASKS_PATH) -> SprintTaskStore:
    """Load and validate a sprint task store from JSON.

    Args:
        path: JSON store path.

    Returns:
        Validated sprint task store.

    Raises:
        FileNotFoundError: If the store does not exist.
        json.JSONDecodeError: If the store is not valid JSON.
        pydantic.ValidationError: If the payload does not match the schema.
    """

    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    return SprintTaskStore.model_validate(payload)


def load_sprint_tasks(
    *,
    path: str | Path = SPRINT_TASKS_PATH,
    fallback_tasks: list[SprintTask] | None = None,
) -> list[SprintTask]:
    """Load sprint tasks from JSON, falling back to static seed tasks.

    Args:
        path: JSON store path.
        fallback_tasks: Static seed tasks used when no JSON store exists.

    Returns:
        Validated sprint tasks from the JSON store, or fallback tasks.

    Raises:
        json.JSONDecodeError: If an existing store is not valid JSON.
        pydantic.ValidationError: If an existing store does not match the schema.
    """

    store_path = Path(path)
    if store_path.exists():
        return load_sprint_store(store_path).tasks
    return list(fallback_tasks or [])


def write_sprint_store(
    path: str | Path,
    *,
    title: str,
    goal: str,
    tasks: list[SprintTask],
) -> SprintTaskStore:
    """Write sprint tasks to a JSON store.

    Args:
        path: JSON store path to write.
        title: Board title.
        goal: Sprint goal.
        tasks: Sprint tasks to persist.

    Returns:
        The validated store that was written.

    Raises:
        OSError: If the path cannot be written.
        pydantic.ValidationError: If the generated store is invalid.
    """

    store = SprintTaskStore(title=title, goal=goal, tasks=tasks)
    store_path = Path(path)
    store_path.parent.mkdir(parents=True, exist_ok=True)
    store_path.write_text(
        store.model_dump_json(indent=2) + "\n",
        encoding="utf-8",
    )
    return store
