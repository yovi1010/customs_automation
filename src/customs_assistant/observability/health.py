"""Health probe registry for remote operations checks."""

from __future__ import annotations

from datetime import UTC, datetime

from customs_assistant.core.config import get_config
from customs_assistant.observability.models import HealthProbeResult, HealthStatus
from customs_assistant.observability.redaction import redact_mapping


class HealthRegistry:
    """Process-local registry of health probe results."""

    def __init__(self) -> None:
        """Initialize an empty health registry."""

        self._results: dict[str, HealthProbeResult] = {}

    def record(
        self,
        name: str,
        status: HealthStatus,
        *,
        message: str = "",
        metadata: dict[str, object] | None = None,
    ) -> HealthProbeResult:
        """Record a health probe result.

        Args:
            name: Stable probe name.
            status: Probe health status.
            message: Human-readable diagnostic summary.
            metadata: Optional metadata to redact before storing.

        Returns:
            The recorded probe result.

        Raises:
            ValueError: If ``name`` is empty.
        """

        if not name.strip():
            raise ValueError("probe name is required")
        result = HealthProbeResult(
            name=name,
            status=status,
            message=message,
            metadata=redact_mapping(metadata) if metadata is not None else {},
        )
        self._results[name] = result
        return result

    def get(self, name: str) -> HealthProbeResult | None:
        """Return one recorded health probe.

        Args:
            name: Stable probe name.

        Returns:
            The recorded probe result, or ``None``.
        """

        return self._results.get(name)

    def snapshot(self) -> list[HealthProbeResult]:
        """Return all recorded probe results.

        Returns:
            Probe results sorted by name.
        """

        return [self._results[name] for name in sorted(self._results)]

    def overall_status(self) -> HealthStatus:
        """Calculate overall health from recorded probes and freshness.

        Returns:
            Worst current probe status, or ``UNKNOWN`` when no probes exist.
        """

        if not self._results:
            return HealthStatus.UNKNOWN

        stale_seconds = get_config().observability_health_stale_seconds
        now = datetime.now(UTC)
        statuses: list[HealthStatus] = []
        for result in self._results.values():
            age_seconds = (now - result.checked_at).total_seconds()
            if age_seconds > stale_seconds:
                statuses.append(HealthStatus.DEGRADED)
            statuses.append(result.status)
        if HealthStatus.FAILING in statuses:
            return HealthStatus.FAILING
        if HealthStatus.DEGRADED in statuses:
            return HealthStatus.DEGRADED
        if HealthStatus.UNKNOWN in statuses:
            return HealthStatus.UNKNOWN
        return HealthStatus.OK

    def reset(self) -> None:
        """Clear recorded health probe results.

        Returns:
            None.
        """

        self._results.clear()


health_registry = HealthRegistry()
