"""Idempotent retry tests for packet review commands."""

from datetime import UTC, datetime

import pytest

from customs_assistant.batch.document_intelligence.review_commands import (
    PacketReviewCommand,
    PacketReviewCommandLog,
    ReviewCommandType,
)


def test_retry_creates_one_command_and_effect() -> None:
    command = PacketReviewCommand(
        command_id="cmd-1",
        idempotency_key="request-1",
        command_type=ReviewCommandType.CORRECT_FACT,
        actor_id="reviewer",
        occurred_at=datetime(2026, 7, 11, tzinfo=UTC),
        expected_revision=0,
        reason="Source checked.",
        target_id="invoice.currency",
        after_value="EUR",
        observation_ids=["obs-1"],
    )
    log = PacketReviewCommandLog(base_artifact_sha256="a" * 64).append(command)

    retried = log.append(command)

    assert retried is log
    assert len(retried.commands) == 1
    assert retried.materialize().revision == 1


def test_reused_idempotency_key_with_different_payload_is_rejected() -> None:
    base = PacketReviewCommand(
        command_id="cmd-1",
        idempotency_key="request-1",
        command_type=ReviewCommandType.CORRECT_FACT,
        actor_id="reviewer",
        occurred_at=datetime(2026, 7, 11, tzinfo=UTC),
        expected_revision=0,
        reason="Source checked.",
        target_id="invoice.currency",
        after_value="EUR",
        observation_ids=["obs-1"],
    )
    changed = base.model_copy(update={"command_id": "cmd-2", "after_value": "USD"})
    log = PacketReviewCommandLog(base_artifact_sha256="a" * 64).append(base)

    with pytest.raises(ValueError, match="idempotency"):
        log.append(changed)
