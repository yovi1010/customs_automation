"""In-memory counters and duration timers for local observability."""

from __future__ import annotations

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
