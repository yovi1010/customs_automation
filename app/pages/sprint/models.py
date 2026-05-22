"""Typed sprint-board contracts."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field


class SprintStatus(StrEnum):
    """Sprint workflow states shown on the board."""

    BLOCKED = "Blocked"
    BACKLOG = "Backlog"
    READY = "Ready"
    IN_PROGRESS = "In Progress"
    REVIEW = "Review"
    DONE = "Done"


class SprintTask(BaseModel):
    """A single sprint ticket displayed on the tracker board.

    Args:
        ticket_id: Stable sprint ticket identifier.
        title: Short ticket title.
        status: Current sprint workflow state.
        owner: Ticket owner or assignee.
        description: Implementation scope or acceptance criteria.
        notes: Short implementation note.
        branch: Associated branch or PR hint.
    """

    ticket_id: str = Field(description="Stable sprint ticket identifier.")
    title: str = Field(description="Short ticket title.")
    status: SprintStatus = Field(description="Current sprint status.")
    owner: str = Field(default="Codex", description="Ticket owner or assignee.")
    description: str = Field(default="", description="Implementation scope or acceptance criteria.")
    notes: str = Field(default="", description="Short implementation note.")
    branch: str = Field(default="", description="Associated branch or PR hint.")
