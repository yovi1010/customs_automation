"""Optimistic concurrency tests for packet review commands."""

from datetime import UTC, datetime

import pytest

from customs_assistant.batch.document_intelligence.review_commands import (
    PacketReviewCommand,
    PacketReviewCommandLog,
    ReviewCommandType,
    ReviewRevisionConflict,
)


def _correction(command_id: str, expected_revision: int, value: str) -> PacketReviewCommand:
    return PacketReviewCommand(
        command_id=command_id,
        idempotency_key=command_id,
        command_type=ReviewCommandType.CORRECT_FACT,
        actor_id="reviewer",
        occurred_at=datetime(2026, 7, 11, tzinfo=UTC),
        expected_revision=expected_revision,
        reason="Source checked.",
        target_id="invoice.currency",
        after_value=value,
        observation_ids=["obs-1"],
    )


def test_stale_reviewer_update_conflicts_without_lost_update() -> None:
    log = PacketReviewCommandLog(base_artifact_sha256="a" * 64)
    updated = log.append(_correction("cmd-1", 0, "EUR"))

    with pytest.raises(ReviewRevisionConflict) as caught:
        updated.append(_correction("cmd-2", 0, "USD"))

    assert caught.value.expected_revision == 0
    assert caught.value.current_revision == 1
    assert updated.materialize().values["invoice.currency"] == "EUR"
