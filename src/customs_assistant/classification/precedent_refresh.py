"""Typed refresh contracts for BTI and ECJ precedent data."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from customs_assistant.core.config import CustomsConfig, get_config
from customs_assistant.core.log_safety import log_safe_event

logger = logging.getLogger(__name__)

BTI_DAILY_PUBLICATIONS_URL = "https://ec.europa.eu/taxation_customs/dds2/ebti/daily_publications.jsp?Lang=en"
BTI_REFRESH_PLAN_ID = "precedent-refresh:bti-daily-publications"
ECJ_REFRESH_PLAN_ID = "precedent-refresh:ecj-local-index"


class PrecedentSource(StrEnum):
    """Supported classification precedent source families."""

    BTI = "bti"
    ECJ = "ecj"


class PrecedentRefreshCadence(StrEnum):
    """Documented refresh cadence for a precedent source."""

    DAILY = "daily"
    MONTHLY = "monthly"
    MANUAL = "manual"


class PrecedentRefreshRunStatus(StrEnum):
    """Outcome of a precedent refresh attempt."""

    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"
    SKIPPED = "skipped"


class PrecedentFreshnessState(StrEnum):
    """Runtime freshness state for a precedent source."""

    FRESH = "fresh"
    DUE = "due"
    STALE = "stale"
    MISSING = "missing"
    FAILED = "failed"


class PrecedentRefreshPlan(BaseModel):
    """Documented refresh schedule for a precedent source.

    Args:
        plan_id: Stable identifier for the refresh plan.
        source: Precedent source family.
        source_label: Reviewer-facing source label.
        cadence: Documented refresh cadence.
        max_age_hours: Maximum age before the source becomes due for refresh.
        stale_after_hours: Maximum age before the source becomes stale.
        schedule_utc: Intended UTC schedule in ``HH:MM`` format.
        source_reference: Official source URL or system reference.
        local_artifact_path: Runtime manifest or index metadata path.
        refresh_command: Operator command that performs the refresh.
        enabled: Whether the plan is expected to run in production.
        notes: Operational notes for schedulers and auditors.

    Returns:
        A validated immutable refresh plan.

    Raises:
        pydantic.ValidationError: If identifiers are blank or age thresholds are invalid.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    plan_id: str
    source: PrecedentSource
    source_label: str
    cadence: PrecedentRefreshCadence
    max_age_hours: int = Field(gt=0)
    stale_after_hours: int = Field(gt=0)
    schedule_utc: str = Field(pattern=r"^\d{2}:\d{2}$")
    source_reference: str
    local_artifact_path: str | None = None
    refresh_command: tuple[str, ...] = Field(default_factory=tuple)
    enabled: bool = True
    notes: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("plan_id", "source_label", "source_reference", "schedule_utc")
    @classmethod
    def _required_text_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("refresh plan text fields must not be blank")
        return stripped

    @field_validator("refresh_command", "notes")
    @classmethod
    def _normalise_text_tuple(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for value in values:
            stripped = value.strip()
            if not stripped or stripped in seen:
                continue
            cleaned.append(stripped)
            seen.add(stripped)
        return tuple(cleaned)

    @model_validator(mode="after")
    def _validate_thresholds(self) -> Self:
        if self.stale_after_hours < self.max_age_hours:
            raise ValueError("stale_after_hours must be greater than or equal to max_age_hours")
        return self


class PrecedentRefreshRun(BaseModel):
    """Result of one precedent refresh or local artifact capture.

    Args:
        plan_id: Refresh plan identifier.
        source: Precedent source family.
        status: Refresh outcome.
        started_at: UTC timestamp when the refresh started.
        completed_at: UTC timestamp when the refresh completed.
        latest_source_published_at: Latest source publication timestamp observed.
        artifact_path: Local artifact path captured or inspected.
        artifact_checksum: SHA-256 checksum when available.
        content_version: Runtime source content version.
        record_count: Number of records represented by the artifact.
        message: Reviewer-facing outcome message.

    Returns:
        A validated immutable refresh run.

    Raises:
        pydantic.ValidationError: If identifiers are blank or timestamps are inconsistent.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    plan_id: str
    source: PrecedentSource
    status: PrecedentRefreshRunStatus
    started_at: datetime
    completed_at: datetime
    latest_source_published_at: datetime | None = None
    artifact_path: str | None = None
    artifact_checksum: str | None = Field(default=None, pattern=r"^[a-fA-F0-9]{64}$")
    content_version: str = ""
    record_count: int = Field(default=0, ge=0)
    message: str = ""

    @field_validator("plan_id")
    @classmethod
    def _plan_id_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("refresh run plan_id must not be blank")
        return stripped

    @field_validator("content_version", "message")
    @classmethod
    def _strip_optional_text(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def _validate_timestamps(self) -> Self:
        if self.completed_at < self.started_at:
            raise ValueError("completed_at must not be before started_at")
        return self


class PrecedentFreshnessIndicator(BaseModel):
    """Runtime and audit freshness indicator for a precedent source.

    Args:
        plan_id: Refresh plan identifier.
        source: Precedent source family.
        source_label: Reviewer-facing source label.
        state: Freshness state.
        as_of: UTC timestamp when freshness was evaluated.
        last_successful_refresh_at: Last successful refresh completion timestamp.
        latest_source_published_at: Latest source publication timestamp observed.
        next_refresh_due_at: Timestamp when another refresh is expected.
        max_age_hours: Maximum age before the source becomes due for refresh.
        age_hours: Whole hours since the last successful refresh.
        artifact_path: Local artifact path used at runtime.
        content_version: Runtime source content version.
        record_count: Number of records represented by the artifact.
        message: Reviewer-facing freshness message.

    Returns:
        A validated immutable freshness indicator.

    Raises:
        pydantic.ValidationError: If identifiers are blank or numeric bounds fail.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    plan_id: str
    source: PrecedentSource
    source_label: str
    state: PrecedentFreshnessState
    as_of: datetime
    last_successful_refresh_at: datetime | None = None
    latest_source_published_at: datetime | None = None
    next_refresh_due_at: datetime | None = None
    max_age_hours: int = Field(gt=0)
    age_hours: int | None = Field(default=None, ge=0)
    artifact_path: str | None = None
    content_version: str = ""
    record_count: int = Field(default=0, ge=0)
    message: str = ""

    @field_validator("plan_id", "source_label")
    @classmethod
    def _required_text_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("freshness indicator text fields must not be blank")
        return stripped

    @field_validator("content_version", "message")
    @classmethod
    def _strip_optional_text(cls, value: str) -> str:
        return value.strip()

    def audit_note(self) -> str:
        """Return a compact audit-export note.

        Returns:
            Human-readable freshness note for audit exports.

        Raises:
            None.
        """

        last_refresh = (
            self.last_successful_refresh_at.date().isoformat()
            if self.last_successful_refresh_at is not None
            else "not available"
        )
        detail = f"{self.source_label}: {self.state.value}; last refresh {last_refresh}"
        if self.content_version:
            detail = f"{detail}; version {self.content_version}"
        if self.message:
            detail = f"{detail}; {self.message}"
        return detail


class PrecedentRefreshStatus(BaseModel):
    """Plan, last run, and freshness for one precedent source.

    Args:
        plan: Documented refresh plan.
        last_run: Last known refresh run for the source.
        freshness: Runtime freshness indicator.

    Returns:
        A validated immutable source refresh status.

    Raises:
        pydantic.ValidationError: If supplied models are invalid.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    plan: PrecedentRefreshPlan
    last_run: PrecedentRefreshRun | None = None
    freshness: PrecedentFreshnessIndicator


class PrecedentRefreshSummary(BaseModel):
    """Runtime freshness summary for BTI and ECJ precedent sources.

    Args:
        generated_at: UTC timestamp when the summary was built.
        statuses: Source refresh statuses.

    Returns:
        A validated immutable summary.

    Raises:
        pydantic.ValidationError: If supplied statuses are invalid.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    generated_at: datetime
    statuses: tuple[PrecedentRefreshStatus, ...] = Field(default_factory=tuple)

    def overall_state(self) -> PrecedentFreshnessState:
        """Return the highest-severity freshness state.

        Returns:
            Aggregate freshness state across all sources.

        Raises:
            None.
        """

        severity_order = {
            PrecedentFreshnessState.FRESH: 0,
            PrecedentFreshnessState.DUE: 1,
            PrecedentFreshnessState.STALE: 2,
            PrecedentFreshnessState.MISSING: 3,
            PrecedentFreshnessState.FAILED: 4,
        }
        if not self.statuses:
            return PrecedentFreshnessState.MISSING
        return max((status.freshness.state for status in self.statuses), key=severity_order.__getitem__)

    def audit_notes(self) -> tuple[str, ...]:
        """Return audit-export notes for every source.

        Returns:
            Tuple of human-readable freshness notes.

        Raises:
            None.
        """

        return tuple(status.freshness.audit_note() for status in self.statuses)


class BTIDailyPublicationRecord(BaseModel):
    """BTI daily publication manifest row used for runtime freshness.

    Args:
        publication_date: Source publication timestamp text.
        publication_file: Official publication filename.
        captured_path: Local captured artifact path.
        sha256: Captured artifact checksum.
        fetched_at: UTC timestamp when the artifact was fetched.
        status: Capture status.

    Returns:
        A validated manifest row.

    Raises:
        pydantic.ValidationError: If supplied field values are invalid.
    """

    model_config = ConfigDict(extra="ignore")

    publication_date: str = ""
    publication_file: str = ""
    captured_path: str | None = None
    sha256: str | None = Field(default=None, pattern=r"^[a-fA-F0-9]{64}$")
    fetched_at: datetime | None = None
    status: str = ""


class BTIDailyPublicationManifest(BaseModel):
    """BTI daily publication manifest used for runtime freshness.

    Args:
        generated_at: UTC manifest generation timestamp.
        sources: Captured BTI publication records.

    Returns:
        A validated manifest.

    Raises:
        pydantic.ValidationError: If supplied field values are invalid.
    """

    model_config = ConfigDict(extra="ignore")

    generated_at: datetime | None = None
    sources: list[BTIDailyPublicationRecord] = Field(default_factory=list)


class ECJLocalIndexMetadata(BaseModel):
    """ECJ local index metadata used for runtime freshness.

    Args:
        created_at: UTC timestamp when the index was written.
        num_cases: Number of ECJ cases in the local index.
        embedding_model: Embedding model used for the index.

    Returns:
        A validated metadata record.

    Raises:
        pydantic.ValidationError: If supplied field values are invalid.
    """

    model_config = ConfigDict(extra="ignore")

    created_at: datetime | None = None
    num_cases: int = Field(default=0, ge=0)
    embedding_model: str = ""


class PrecedentRefreshAdapter(Protocol):
    """Async adapter interface for external precedent refresh jobs."""

    async def refresh(self, plan: PrecedentRefreshPlan) -> PrecedentRefreshRun:
        """Run one external refresh job.

        Args:
            plan: Refresh plan to execute.

        Returns:
            Refresh run produced by the adapter.

        Raises:
            Exception: Adapter implementations may raise on unrecoverable failures.
        """


def build_default_precedent_refresh_plans(config: CustomsConfig | None = None) -> tuple[PrecedentRefreshPlan, ...]:
    """Build default BTI and ECJ refresh plans from centralized configuration.

    Args:
        config: Optional configuration object. Defaults to ``get_config()``.

    Returns:
        Tuple containing the BTI daily and ECJ local-index refresh plans.

    Raises:
        pydantic.ValidationError: If configured paths produce invalid plans.
    """

    active_config = config or get_config()
    data_path = Path(active_config.data_path)
    bti_manifest_path = data_path / "bti" / "bti_daily_publications_manifest.json"
    ecj_metadata_path = data_path / "ecj_index" / "ecj_metadata.json"
    return (
        PrecedentRefreshPlan(
            plan_id=BTI_REFRESH_PLAN_ID,
            source=PrecedentSource.BTI,
            source_label="BTI daily publications",
            cadence=PrecedentRefreshCadence.DAILY,
            max_age_hours=24,
            stale_after_hours=48,
            schedule_utc="02:00",
            source_reference=BTI_DAILY_PUBLICATIONS_URL,
            local_artifact_path=str(bti_manifest_path),
            refresh_command=(
                "python",
                "setup_bti_database.py",
                "--csv-dir",
                str(bti_manifest_path.parent),
                "--force-reload",
            ),
            notes=("Capture official EBTI daily publication ZIPs before loading BTI search data.",),
        ),
        PrecedentRefreshPlan(
            plan_id=ECJ_REFRESH_PLAN_ID,
            source=PrecedentSource.ECJ,
            source_label="ECJ local index",
            cadence=PrecedentRefreshCadence.MONTHLY,
            max_age_hours=24 * 31,
            stale_after_hours=24 * 62,
            schedule_utc="03:00",
            source_reference="EUR-Lex SPARQL customs case index",
            local_artifact_path=str(ecj_metadata_path),
            refresh_command=("python", "setup_ecj_index.py", "--update"),
            notes=("Rebuild or incrementally update the local customs-ruling vector index.",),
        ),
    )


async def run_precedent_refresh_plan(
    plan: PrecedentRefreshPlan,
    adapter: PrecedentRefreshAdapter,
    *,
    as_of: datetime | None = None,
) -> PrecedentRefreshStatus:
    """Execute one refresh plan through an async adapter and return safe status.

    Args:
        plan: Refresh plan to execute.
        adapter: Async adapter that owns external I/O.
        as_of: Optional freshness evaluation timestamp.

    Returns:
        Refresh status. Adapter exceptions are captured as failed runs.

    Raises:
        pydantic.ValidationError: If the adapter returns invalid run data.
    """

    started_at = _normalise_datetime(as_of or datetime.now(UTC))
    try:
        run = await adapter.refresh(plan)
    except Exception as exc:
        log_safe_event(
            logger,
            logging.WARNING,
            "classification.precedent_refresh_failed",
            content=plan.plan_id,
            error=exc,
        )
        run = PrecedentRefreshRun(
            plan_id=plan.plan_id,
            source=plan.source,
            status=PrecedentRefreshRunStatus.FAILED,
            started_at=started_at,
            completed_at=started_at,
            message=f"{type(exc).__name__}: {exc}",
        )
    return build_precedent_refresh_status(plan, run, as_of=as_of)


def build_precedent_refresh_status(
    plan: PrecedentRefreshPlan,
    last_run: PrecedentRefreshRun | None,
    *,
    as_of: datetime | None = None,
) -> PrecedentRefreshStatus:
    """Build runtime freshness for one source from its latest run.

    Args:
        plan: Refresh plan.
        last_run: Last known run, if any.
        as_of: Optional freshness evaluation timestamp.

    Returns:
        Source refresh status with typed freshness indicator.

    Raises:
        pydantic.ValidationError: If composed status values are invalid.
    """

    evaluated_at = _normalise_datetime(as_of or datetime.now(UTC))
    freshness = _build_freshness_indicator(plan, last_run, evaluated_at)
    return PrecedentRefreshStatus(plan=plan, last_run=last_run, freshness=freshness)


def build_precedent_refresh_summary(
    statuses: tuple[PrecedentRefreshStatus, ...],
    *,
    generated_at: datetime | None = None,
) -> PrecedentRefreshSummary:
    """Build an aggregate runtime freshness summary.

    Args:
        statuses: Source refresh statuses to include.
        generated_at: Optional summary timestamp.

    Returns:
        Freshness summary.

    Raises:
        pydantic.ValidationError: If supplied statuses are invalid.
    """

    return PrecedentRefreshSummary(
        generated_at=_normalise_datetime(generated_at or datetime.now(UTC)),
        statuses=statuses,
    )


async def load_runtime_precedent_refresh_summary(
    plans: tuple[PrecedentRefreshPlan, ...] | None = None,
    *,
    as_of: datetime | None = None,
) -> PrecedentRefreshSummary:
    """Load runtime freshness from local BTI and ECJ artifacts.

    Args:
        plans: Optional plans to inspect. Defaults to configured BTI and ECJ plans.
        as_of: Optional freshness evaluation timestamp.

    Returns:
        Freshness summary for all supplied plans.

    Raises:
        pydantic.ValidationError: If local artifacts contain invalid metadata.
    """

    active_plans = plans or build_default_precedent_refresh_plans()
    statuses: list[PrecedentRefreshStatus] = []
    for plan in active_plans:
        run = await load_precedent_refresh_run_from_artifact(plan)
        statuses.append(build_precedent_refresh_status(plan, run, as_of=as_of))
    return build_precedent_refresh_summary(tuple(statuses), generated_at=as_of)


async def load_precedent_refresh_run_from_artifact(
    plan: PrecedentRefreshPlan,
) -> PrecedentRefreshRun | None:
    """Load the last refresh run from a configured local artifact.

    Args:
        plan: Refresh plan with ``local_artifact_path`` set.

    Returns:
        Last known refresh run, or ``None`` when the artifact is absent or unsupported.

    Raises:
        pydantic.ValidationError: If local artifact metadata is malformed.
    """

    if plan.local_artifact_path is None:
        return None
    artifact_path = Path(plan.local_artifact_path)
    if not artifact_path.exists():
        return None
    payload_text = await asyncio.to_thread(artifact_path.read_text, encoding="utf-8")
    payload = json.loads(payload_text)
    if plan.source is PrecedentSource.BTI:
        return _bti_manifest_to_run(plan, BTIDailyPublicationManifest.model_validate(payload))
    if plan.source is PrecedentSource.ECJ:
        return _ecj_metadata_to_run(plan, ECJLocalIndexMetadata.model_validate(payload))
    return None


def _build_freshness_indicator(
    plan: PrecedentRefreshPlan,
    last_run: PrecedentRefreshRun | None,
    as_of: datetime,
) -> PrecedentFreshnessIndicator:
    if last_run is None:
        return PrecedentFreshnessIndicator(
            plan_id=plan.plan_id,
            source=plan.source,
            source_label=plan.source_label,
            state=PrecedentFreshnessState.MISSING,
            as_of=as_of,
            max_age_hours=plan.max_age_hours,
            message="No local refresh artifact was found.",
        )
    successful = last_run.status in {PrecedentRefreshRunStatus.SUCCEEDED, PrecedentRefreshRunStatus.PARTIAL}
    if not successful:
        return PrecedentFreshnessIndicator(
            plan_id=plan.plan_id,
            source=plan.source,
            source_label=plan.source_label,
            state=PrecedentFreshnessState.FAILED,
            as_of=as_of,
            max_age_hours=plan.max_age_hours,
            artifact_path=last_run.artifact_path,
            content_version=last_run.content_version,
            record_count=last_run.record_count,
            message=last_run.message or "Last refresh did not complete successfully.",
        )

    age_delta = as_of - _normalise_datetime(last_run.completed_at)
    age_hours = max(0, int(age_delta.total_seconds() // 3600))
    next_refresh_due_at = _normalise_datetime(last_run.completed_at) + timedelta(hours=plan.max_age_hours)
    state = PrecedentFreshnessState.FRESH
    message = "Source is within the documented freshness window."
    if age_hours > plan.stale_after_hours:
        state = PrecedentFreshnessState.STALE
        message = "Source is older than the documented stale threshold."
    elif age_hours > plan.max_age_hours:
        state = PrecedentFreshnessState.DUE
        message = "Source is due for refresh."

    return PrecedentFreshnessIndicator(
        plan_id=plan.plan_id,
        source=plan.source,
        source_label=plan.source_label,
        state=state,
        as_of=as_of,
        last_successful_refresh_at=last_run.completed_at,
        latest_source_published_at=last_run.latest_source_published_at,
        next_refresh_due_at=next_refresh_due_at,
        max_age_hours=plan.max_age_hours,
        age_hours=age_hours,
        artifact_path=last_run.artifact_path,
        content_version=last_run.content_version,
        record_count=last_run.record_count,
        message=message,
    )


def _bti_manifest_to_run(
    plan: PrecedentRefreshPlan,
    manifest: BTIDailyPublicationManifest,
) -> PrecedentRefreshRun:
    completed_at = _normalise_datetime(manifest.generated_at or datetime.now(UTC))
    successful_sources = [
        source for source in manifest.sources if source.status in {"downloaded", "existing"} and source.captured_path
    ]
    latest_source = _latest_bti_source(successful_sources)
    status = PrecedentRefreshRunStatus.SUCCEEDED
    message = "BTI daily publication manifest loaded."
    if not successful_sources:
        status = PrecedentRefreshRunStatus.SKIPPED
        message = "BTI daily publication manifest has no captured publications."
    return PrecedentRefreshRun(
        plan_id=plan.plan_id,
        source=plan.source,
        status=status,
        started_at=completed_at,
        completed_at=completed_at,
        latest_source_published_at=_parse_bti_publication_datetime(latest_source.publication_date)
        if latest_source is not None
        else None,
        artifact_path=latest_source.captured_path if latest_source is not None else plan.local_artifact_path,
        artifact_checksum=latest_source.sha256 if latest_source is not None else None,
        content_version=latest_source.publication_file if latest_source is not None else "",
        record_count=len(successful_sources),
        message=message,
    )


def _ecj_metadata_to_run(
    plan: PrecedentRefreshPlan,
    metadata: ECJLocalIndexMetadata,
) -> PrecedentRefreshRun:
    completed_at = _normalise_datetime(metadata.created_at or datetime.now(UTC))
    status = PrecedentRefreshRunStatus.SUCCEEDED
    message = "ECJ local index metadata loaded."
    if metadata.num_cases == 0:
        status = PrecedentRefreshRunStatus.SKIPPED
        message = "ECJ local index metadata has no cases."
    return PrecedentRefreshRun(
        plan_id=plan.plan_id,
        source=plan.source,
        status=status,
        started_at=completed_at,
        completed_at=completed_at,
        artifact_path=plan.local_artifact_path,
        content_version=metadata.embedding_model,
        record_count=metadata.num_cases,
        message=message,
    )


def _latest_bti_source(
    sources: list[BTIDailyPublicationRecord],
) -> BTIDailyPublicationRecord | None:
    if not sources:
        return None
    return max(
        sources,
        key=lambda source: (
            _parse_bti_publication_datetime(source.publication_date) or datetime.min.replace(tzinfo=UTC),
            source.publication_file,
        ),
    )


def _parse_bti_publication_datetime(value: str) -> datetime | None:
    stripped = value.strip()
    if not stripped:
        return None
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            parsed = datetime.strptime(stripped, fmt)
        except ValueError:
            continue
        return _normalise_datetime(parsed)
    return None


def _normalise_datetime(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
