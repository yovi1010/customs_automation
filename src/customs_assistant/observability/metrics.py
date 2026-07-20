"""In-memory counters and duration timers for local observability."""

from __future__ import annotations

import logging
import time
from collections import defaultdict
from typing import TYPE_CHECKING

from customs_assistant.observability.models import MetricSnapshot

if TYPE_CHECKING:
    from types import TracebackType


class MetricsRegistry:
    """Small in-memory metrics registry for local and test deployments.

    The registry is intentionally process-local. Remote exporters can consume
    snapshots later without changing call sites.
    """

    def __init__(self) -> None:
        """Initialize an empty metrics registry."""

        self._counters: dict[str, int] = defaultdict(int)
        self._durations_ms: dict[str, list[float]] = defaultdict(list)

    def increment(self, name: str, amount: int = 1) -> int:
        """Increment a counter.

        Args:
            name: Counter name.
            amount: Positive increment amount.

        Returns:
            Updated counter value.

        Raises:
            ValueError: If ``name`` is empty or ``amount`` is negative.
        """

        if not name.strip():
            raise ValueError("metric name is required")
        if amount < 0:
            raise ValueError("amount must be non-negative")
        self._counters[name] += amount
        return self._counters[name]

    def observe_duration(self, name: str, duration_ms: float) -> None:
        """Record a duration observation.

        Args:
            name: Duration metric name.
            duration_ms: Duration in milliseconds.

        Raises:
            ValueError: If the name is empty or duration is negative.
        """

        if not name.strip():
            raise ValueError("metric name is required")
        if duration_ms < 0:
            raise ValueError("duration_ms must be non-negative")
        self._durations_ms[name].append(duration_ms)

    def timer(self, name: str) -> DurationTimer:
        """Create a duration timer for a metric.

        Args:
            name: Duration metric name.

        Returns:
            A context-manager timer that records elapsed milliseconds.
        """

        return DurationTimer(name=name, registry=self)

    def snapshot(self) -> MetricSnapshot:
        """Return a point-in-time metrics snapshot.

        Returns:
            Counter and duration observations.
        """

        return MetricSnapshot(
            counters=dict(self._counters),
            durations_ms={key: list(value) for key, value in self._durations_ms.items()},
        )

    def reset(self) -> None:
        """Clear all metric observations.

        Returns:
            None.
        """

        self._counters.clear()
        self._durations_ms.clear()


class DurationTimer:
    """Context manager that records elapsed milliseconds.

    Args:
        name: Duration metric name.
        registry: Registry that receives the observation.
    """

    def __init__(self, *, name: str, registry: MetricsRegistry) -> None:
        """Initialize a timer.

        Args:
            name: Duration metric name.
            registry: Registry that receives the observation.
        """

        self.name = name
        self.registry = registry
        self.started_at: float | None = None
        self.elapsed_ms: float | None = None

    def __enter__(self) -> DurationTimer:
        """Start timing.

        Returns:
            The running timer.
        """

        self.started_at = time.perf_counter()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool:
        """Stop timing and record the observation.

        Args:
            exc_type: Exception type raised by the wrapped block.
            exc_value: Exception value raised by the wrapped block.
            traceback: Traceback raised by the wrapped block.

        Returns:
            ``False`` so exceptions propagate normally.
        """

        if self.started_at is None:
            return False
        self.elapsed_ms = (time.perf_counter() - self.started_at) * 1000
        self.registry.observe_duration(self.name, self.elapsed_ms)
        return False


metrics_registry = MetricsRegistry()


def record_batch_extraction_boundary_counts(
    *,
    provider_rows: int,
    observations: int,
    candidates: int,
    draft_rows: int,
    approved_rows: int,
    normalized_lines: int,
    registry: MetricsRegistry = metrics_registry,
) -> dict[str, int]:
    """Record PII-safe counts across the document extraction handoff.

    Args:
        provider_rows: Material source rows reported by OCR.
        observations: Source observations created from those rows.
        candidates: Machine extraction candidates retained for review.
        draft_rows: Typed rows exposed in the current review draft.
        approved_rows: Rows in the active approved snapshot.
        normalized_lines: Declaration lines produced from that snapshot.
        registry: Metrics destination, injectable for tests.

    Returns:
        The exact count payload recorded, including dropped-row counters.

    Raises:
        ValueError: If any boundary count is negative.
    """

    from customs_assistant.core.log_safety import log_safe_event

    counts = {
        "provider_rows": provider_rows,
        "observations": observations,
        "candidates": candidates,
        "draft_rows": draft_rows,
        "approved_rows": approved_rows,
        "normalized_lines": normalized_lines,
    }
    if any(value < 0 for value in counts.values()):
        raise ValueError("extraction boundary counts must be non-negative")
    counts["provider_to_observation_dropped_rows"] = max(
        provider_rows - observations,
        0,
    )
    counts["approved_to_normalized_dropped_rows"] = max(
        approved_rows - normalized_lines,
        0,
    )
    for name, value in counts.items():
        registry.increment(f"batch.extraction.{name}", value)
    log_safe_event(
        logging.getLogger("customs_assistant.observability"),
        logging.INFO,
        "batch.extraction_boundary_counts",
        metrics=counts,
    )
    return counts


def record_batch_safety_event(
    event_name: str,
    *,
    registry: MetricsRegistry = metrics_registry,
) -> int:
    """Record one allowlisted review/decision safety event."""

    from customs_assistant.core.log_safety import log_safe_event

    allowed_events = {
        "draft_conflict",
        "stale_decision_commit",
        "decision_without_approval",
    }
    if event_name not in allowed_events:
        raise ValueError(f"unsupported batch safety event: {event_name!r}")
    value = registry.increment(f"batch.safety.{event_name}")
    log_safe_event(
        logging.getLogger("customs_assistant.observability"),
        logging.WARNING,
        f"batch.{event_name}",
        metrics={"count": 1},
    )
    return value
