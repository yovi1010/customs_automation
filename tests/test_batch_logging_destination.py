"""Runtime log destination, rotation, and extraction-count contracts."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from typing import TYPE_CHECKING

import pytest

from customs_assistant.core.config import reset_config
from customs_assistant.core.log_safety import log_safe_event
from customs_assistant.core.logging_config import setup_logging
from customs_assistant.observability.metrics import (
    MetricsRegistry,
    record_batch_extraction_boundary_counts,
    record_batch_safety_event,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


@pytest.fixture
def restore_root_logging() -> Iterator[None]:
    """Restore root handlers after tests that reconfigure process logging."""

    root = logging.getLogger()
    previous_handlers = list(root.handlers)
    previous_level = root.level
    yield
    for handler in root.handlers:
        handler.close()
    root.handlers[:] = previous_handlers
    root.setLevel(previous_level)
    reset_config()


def test_setup_logging_honors_configured_absolute_directory_and_rotation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    restore_root_logging: None,
) -> None:
    """Configured logs use an absolute rotating destination with bounded retention."""

    configured_dir = tmp_path / "configured-logs"
    monkeypatch.setenv("CUSTOMS_LOG_DIR", str(configured_dir))
    monkeypatch.setenv("CUSTOMS_LOG_MAX_BYTES", "1024")
    monkeypatch.setenv("CUSTOMS_LOG_BACKUP_COUNT", "2")
    reset_config()

    log_path = setup_logging(log_level="INFO")
    file_handler = next(
        handler
        for handler in logging.getLogger().handlers
        if isinstance(handler, RotatingFileHandler)
    )
    for _ in range(80):
        log_safe_event(
            logging.getLogger("test.rotation"),
            logging.INFO,
            "test.rotation_event",
            metrics={"provider_rows": 2, "normalized_lines": 2},
        )
    file_handler.flush()

    assert log_path.is_absolute()
    assert log_path.parent == configured_dir.resolve()
    assert file_handler.maxBytes == 1024
    assert file_handler.backupCount == 2
    assert 1 <= len(list(configured_dir.glob(f"{log_path.name}*"))) <= 3


def test_extraction_boundary_metrics_expose_loss_without_document_content(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Boundary metrics expose dropped rows using counts only."""

    registry = MetricsRegistry()
    caplog.set_level(logging.INFO, logger="customs_assistant.observability")

    payload = record_batch_extraction_boundary_counts(
        provider_rows=2,
        observations=1,
        candidates=1,
        draft_rows=1,
        approved_rows=1,
        normalized_lines=0,
        registry=registry,
    )

    assert payload["provider_to_observation_dropped_rows"] == 1
    assert payload["approved_to_normalized_dropped_rows"] == 1
    snapshot = registry.snapshot()
    assert snapshot.counters["batch.extraction.provider_rows"] == 2
    assert snapshot.counters["batch.extraction.provider_to_observation_dropped_rows"] == 1
    assert "batch.extraction_boundary_counts" in caplog.text
    assert "provider_rows" in caplog.text


@pytest.mark.parametrize(
    "event_name",
    ["draft_conflict", "stale_decision_commit", "decision_without_approval"],
)
def test_batch_safety_event_counters_are_allowlisted(event_name: str) -> None:
    """Review and decision safety counters accept only known event names."""

    registry = MetricsRegistry()

    assert record_batch_safety_event(event_name, registry=registry) == 1
    assert registry.snapshot().counters[f"batch.safety.{event_name}"] == 1


def test_batch_safety_event_rejects_unbounded_labels() -> None:
    """Caller-controlled labels cannot create unbounded or sensitive metrics."""

    with pytest.raises(ValueError, match="unsupported batch safety event"):
        record_batch_safety_event("customer-name")
