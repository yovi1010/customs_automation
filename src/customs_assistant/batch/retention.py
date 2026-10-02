"""Coordinated retention for raw packet sources and durable batch jobs."""

from __future__ import annotations

import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Protocol

from pydantic import BaseModel

from customs_assistant.batch.orchestration import (
    BatchJobDeletionReason,
    BatchJobRepository,
    UnreadableBatchJobError,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from customs_assistant.batch.models import BatchJob


class RawRetentionRecord(Protocol):
    """Content-free source metadata required by the retention service."""

    file_id: int
    owner_id: str
    tenant_id: str
    checksum_sha256: str
    created_at: datetime
    last_accessed_at: datetime
    legal_hold: bool
    retention_protected: bool


class PurgeOutboxRecord(Protocol):
    """Durable derivative-purge work exposed by the raw repository."""

    purge_id: str
    owner_id: str
    tenant_id: str
    file_ids: tuple[int, ...]
    source_sha256: tuple[str, ...]
    clear_owner_scope: bool


class DeletionIntentRecord(Protocol):
    """Durable exact-root deletion work owned by the raw coordinator."""

    intent_id: str
    owner_id: str
    tenant_id: str
    file_ids: tuple[int, ...]
    job_ids: tuple[str, ...]
    reason: object
    expires_before: datetime | None


class RawArtifactRepository(Protocol):
    """Raw upload repository operations required for coordinated retention."""

    def retention_inventory(
        self,
        *,
        owner_id: str | None = None,
        tenant_id: str | None = None,
    ) -> tuple[RawRetentionRecord, ...]: ...

    def link_to_job(
        self,
        session_id: str,
        row_id: int,
        job_id: str,
        *,
        tenant_id: str = "default",
        retention_protected: bool = False,
    ) -> bool: ...

    def linked_job_ids(
        self,
        session_id: str,
        row_id: int,
        *,
        tenant_id: str = "default",
    ) -> tuple[str, ...]: ...

    def file_ids_for_job(
        self,
        job_id: str,
        *,
        owner_id: str,
        tenant_id: str = "default",
    ) -> tuple[int, ...]: ...

    def set_job_retention_protected(
        self,
        job_id: str,
        *,
        protected: bool,
    ) -> int: ...

    def unlink_job(self, job_id: str) -> int: ...

    def delete_files_for_owner(
        self,
        session_id: str,
        file_ids: tuple[int, ...],
        *,
        tenant_id: str = "default",
        reason: object,
        expires_before: datetime | None = None,
    ) -> int: ...

    def touch_owner(
        self,
        session_id: str,
        *,
        tenant_id: str = "default",
        accessed_at: datetime | None = None,
    ) -> int: ...

    def touch_files_for_owner(
        self,
        session_id: str,
        file_ids: tuple[int, ...],
        *,
        tenant_id: str = "default",
        accessed_at: datetime | None = None,
    ) -> int: ...

    def pending_purges(
        self,
        *,
        owner_id: str | None = None,
        tenant_id: str | None = None,
    ) -> tuple[PurgeOutboxRecord, ...]: ...

    def enqueue_owner_purge(
        self,
        *,
        owner_id: str,
        tenant_id: str,
        reason: object,
    ) -> str: ...

    def mark_purge_completed(self, purge_id: str) -> bool: ...

    def mark_purge_failed(self, purge_id: str, *, error_class: str) -> bool: ...

    def prepare_deletion_intent(
        self,
        intent_id: str,
        *,
        owner_id: str,
        tenant_id: str,
        file_ids: tuple[int, ...],
        job_ids: tuple[str, ...],
        reason: object,
    ) -> DeletionIntentRecord: ...

    def pending_deletion_intents(
        self,
        *,
        owner_id: str | None = None,
        tenant_id: str | None = None,
    ) -> tuple[DeletionIntentRecord, ...]: ...

    def mark_deletion_intent_completed(self, intent_id: str) -> bool: ...

    def abort_deletion_intent(self, intent_id: str) -> bool: ...

    def mark_deletion_intent_failed(
        self,
        intent_id: str,
        *,
        error_class: str,
    ) -> bool: ...

    def deletion_intent_state(self, intent_id: str) -> str | None: ...


class RetentionArtifactPurgeRequest(BaseModel):
    """Content-free request to purge runtime and filesystem derivatives."""

    owner_id: str
    tenant_id: str
    file_ids: tuple[int, ...] = ()
    source_sha256: tuple[str, ...] = ()
    clear_owner_scope: bool = False


class RetentionWorkCancellationRequest(BaseModel):
    """Content-free request to cancel active work before root deletion."""

    owner_id: str
    tenant_id: str
    job_ids: tuple[str, ...] = ()


class BatchRetentionResult(BaseModel):
    """Auditable outcome of one coordinated retention operation."""

    owner_id: str
    tenant_id: str
    deleted_file_ids: tuple[int, ...] = ()
    deleted_job_ids: tuple[str, ...] = ()
    retained_for_protection: bool = False
    purge_pending: bool = False
    work_pending: bool = False

    @property
    def deleted_count(self) -> int:
        """Return the number of deleted raw and derived root records."""

        return len(self.deleted_file_ids) + len(self.deleted_job_ids)


@dataclass
class _RetentionComponent:
    """Connected raw-file/job graph that shares access and hold state."""

    owner_id: str
    tenant_id: str
    raw_records: list[RawRetentionRecord] = field(default_factory=list)
    jobs: list[BatchJob] = field(default_factory=list)
    missing_job_refs: set[str] = field(default_factory=set)


class BatchRetentionService:
    """Apply one TTL, legal-hold, deletion, and purge policy to BATCH."""

    def __init__(
        self,
        *,
        raw_repository: RawArtifactRepository,
        job_repository: BatchJobRepository,
        ttl_minutes: int = 120,
        max_age_minutes: int = 0,
    ) -> None:
        """Initialize coordinated retention repositories and TTL."""

        if ttl_minutes <= 0:
            raise ValueError("ttl_minutes must be positive")
        self.raw_repository = raw_repository
        self.job_repository = job_repository
        self.ttl = timedelta(minutes=ttl_minutes)
        if max_age_minutes < 0:
            raise ValueError("max_age_minutes cannot be negative")
        self.max_age = timedelta(minutes=max_age_minutes) if max_age_minutes else None
        self._artifact_purger: (
            Callable[[RetentionArtifactPurgeRequest], None] | None
        ) = None
        self._work_canceller: (
            Callable[[RetentionWorkCancellationRequest], None] | None
        ) = None
        self._operation_lock = threading.RLock()
        self.drain_pending_deletions()

    def set_artifact_purger(
        self,
        purger: Callable[[RetentionArtifactPurgeRequest], None] | None,
    ) -> None:
        """Register the application purge callback and retry pending work."""

        self._artifact_purger = purger
        if purger is not None:
            self.drain_pending_purges()

    def set_work_canceller(
        self,
        canceller: Callable[[RetentionWorkCancellationRequest], None] | None,
    ) -> None:
        """Register cooperative cancellation invoked before retained roots delete."""

        self._work_canceller = canceller

    @contextmanager
    def coordinated_operation(self) -> Iterator[None]:
        """Serialize a cross-root mutation with retention and deletion work."""

        with self._operation_lock:
            yield

    def assert_owner_mutation_allowed(
        self,
        *,
        owner_id: str,
        tenant_id: str,
    ) -> None:
        """Reject new packet roots while owner deletion is being prepared."""

        if self.raw_repository.pending_deletion_intents(
            owner_id=owner_id,
            tenant_id=tenant_id,
        ):
            raise ValueError("owner deletion is already prepared")

    def link_owner_packet(
        self,
        *,
        owner_id: str,
        tenant_id: str,
        job_id: str,
        file_ids: tuple[int, ...] | None = None,
    ) -> int:
        """Idempotently link an exact confirmed source snapshot to a job."""

        with self._operation_lock:
            requested = set(file_ids) if file_ids is not None else None
            protected = self.job_repository.is_retention_protected(job_id)
            records = tuple(
                self.raw_repository.retention_inventory(
                    owner_id=owner_id,
                    tenant_id=tenant_id,
                )
            )
            if requested is not None and not requested.issubset(
                {record.file_id for record in records}
            ):
                return 0
            linked_ids: list[int] = []
            for record in records:
                if requested is not None and record.file_id not in requested:
                    continue
                if self.raw_repository.link_to_job(
                    owner_id,
                    record.file_id,
                    job_id,
                    tenant_id=tenant_id,
                    retention_protected=protected,
                ):
                    linked_ids.append(record.file_id)
            if linked_ids:
                self.raw_repository.touch_files_for_owner(
                    owner_id,
                    tuple(linked_ids),
                    tenant_id=tenant_id,
                )
            return len(linked_ids)

    def touch_sources(
        self,
        *,
        owner_id: str,
        tenant_id: str,
        accessed_at: datetime | None = None,
        file_ids: tuple[int, ...] | None = None,
    ) -> int:
        """Refresh raw-source access under the shared inactivity TTL."""

        with self._operation_lock:
            if file_ids is not None:
                return self.raw_repository.touch_files_for_owner(
                    owner_id,
                    file_ids,
                    tenant_id=tenant_id,
                    accessed_at=accessed_at,
                )
            return self.raw_repository.touch_owner(
                owner_id,
                tenant_id=tenant_id,
                accessed_at=accessed_at,
            )

    def touch_job_sources(
        self,
        *,
        owner_id: str,
        tenant_id: str,
        job_id: str,
        accessed_at: datetime | None = None,
    ) -> int:
        """Refresh only sources linked to the accessed durable job."""

        with self._operation_lock:
            file_ids = self.raw_repository.file_ids_for_job(
                job_id,
                owner_id=owner_id,
                tenant_id=tenant_id,
            )
            return self.touch_sources(
                owner_id=owner_id,
                tenant_id=tenant_id,
                accessed_at=accessed_at,
                file_ids=file_ids,
            )

    def touch_job(
        self,
        *,
        owner_id: str,
        tenant_id: str,
        job_id: str,
        accessed_at: datetime,
    ) -> BatchJob | None:
        """Atomically refresh a durable job and its exact raw source component."""

        with self._operation_lock:
            job = self.job_repository.touch_scoped(
                job_id,
                owner_id=owner_id,
                tenant_id=tenant_id,
                accessed_at=accessed_at,
            )
            if job is None:
                return None
            self.touch_job_sources(
                owner_id=owner_id,
                tenant_id=tenant_id,
                job_id=job_id,
                accessed_at=accessed_at,
            )
            return job

    def clear_owner(
        self,
        *,
        owner_id: str,
        tenant_id: str,
        reason: BatchJobDeletionReason = BatchJobDeletionReason.OWNER_REQUEST,
    ) -> BatchRetentionResult:
        """Delete unprotected owner components while retaining held components."""

        deletion_reason = BatchJobDeletionReason(reason)
        with self._operation_lock:
            self.drain_pending_deletions(
                owner_id=owner_id,
                tenant_id=tenant_id,
            )
            self.drain_pending_purges(owner_id=owner_id, tenant_id=tenant_id)
            components = self._components(owner_id=owner_id, tenant_id=tenant_id)
            deleted_files: list[int] = []
            deleted_jobs: list[str] = []
            retained = False
            work_pending = False
            for component in components:
                if self._component_protected(component):
                    retained = True
                    continue
                try:
                    intent = self._prepare_component_deletion(
                        component,
                        reason=deletion_reason,
                    )
                except ValueError:
                    work_pending = True
                    continue
                try:
                    self._cancel_work(component)
                except BaseException as exc:
                    self._abort_prepared_deletion(intent)
                    if isinstance(exc, TimeoutError):
                        work_pending = True
                        continue
                    raise
                component_files, component_jobs = self._apply_deletion_intent(intent)
                deleted_files.extend(component_files)
                deleted_jobs.extend(component_jobs)
            if deleted_jobs and not deleted_files:
                self.raw_repository.enqueue_owner_purge(
                    owner_id=owner_id,
                    tenant_id=tenant_id,
                    reason=deletion_reason.value,
                )
            pending = self.drain_pending_purges(
                owner_id=owner_id,
                tenant_id=tenant_id,
            )
            return BatchRetentionResult(
                owner_id=owner_id,
                tenant_id=tenant_id,
                deleted_file_ids=tuple(sorted(deleted_files)),
                deleted_job_ids=tuple(sorted(deleted_jobs)),
                retained_for_protection=retained,
                purge_pending=pending > 0,
                work_pending=work_pending,
            )

    def delete_file(
        self,
        *,
        owner_id: str,
        tenant_id: str,
        file_id: int,
    ) -> bool:
        """Delete one source and invalidate its exact unprotected derived jobs."""

        with self._operation_lock:
            component = next(
                (
                    item
                    for item in self._components(
                        owner_id=owner_id,
                        tenant_id=tenant_id,
                    )
                    if any(record.file_id == file_id for record in item.raw_records)
                ),
                None,
            )
            if component is None or self._component_protected(component):
                return False
            target = next(
                record for record in component.raw_records if record.file_id == file_id
            )
            try:
                intent = self._prepare_component_deletion(
                    component,
                    reason=BatchJobDeletionReason.OWNER_REQUEST,
                    file_ids=(target.file_id,),
                )
            except ValueError:
                return False
            try:
                self._cancel_work(component)
            except BaseException as exc:
                self._abort_prepared_deletion(intent)
                if isinstance(exc, TimeoutError):
                    return False
                raise
            deleted_files, deleted_jobs = self._apply_deletion_intent(intent)
            if deleted_jobs and not deleted_files:
                self.raw_repository.enqueue_owner_purge(
                    owner_id=owner_id,
                    tenant_id=tenant_id,
                    reason=BatchJobDeletionReason.OWNER_REQUEST.value,
                )
            self.drain_pending_purges(owner_id=owner_id, tenant_id=tenant_id)
            return deleted_files == (target.file_id,)

    def cleanup_expired(self, *, now: datetime | None = None) -> int:
        """Expire inactive connected packet components under the shared TTL."""

        current = _aware_utc(now or datetime.now(UTC))
        cutoff = current - self.ttl
        with self._operation_lock:
            self.drain_pending_deletions()
            self.drain_pending_purges()
            deleted = 0
            for component in self._components():
                access_times = [
                    _aware_utc(record.last_accessed_at)
                    for record in component.raw_records
                ] + [_aware_utc(job.last_accessed) for job in component.jobs]
                created_times = [_aware_utc(record.created_at) for record in component.raw_records]
                created_times += [_aware_utc(job.upload_timestamp) for job in component.jobs]
                absolute_expiry = bool(self.max_age and created_times
                    and min(created_times) <= current - self.max_age)
                if not absolute_expiry and (not access_times or max(access_times) >= cutoff):
                    continue
                if self._component_protected(component):
                    continue
                try:
                    intent = self._prepare_component_deletion(
                        component,
                        reason=BatchJobDeletionReason.RETENTION_EXPIRED,
                        # Access cannot extend the absolute upload deadline.
                        expires_before=None if absolute_expiry else cutoff,
                    )
                except ValueError:
                    continue
                try:
                    self._cancel_work(component)
                except BaseException as exc:
                    self._abort_prepared_deletion(intent)
                    if isinstance(exc, TimeoutError):
                        continue
                    raise
                deleted_files, deleted_jobs = self._apply_deletion_intent(intent)
                if deleted_jobs and not deleted_files:
                    self.raw_repository.enqueue_owner_purge(
                        owner_id=component.owner_id,
                        tenant_id=component.tenant_id,
                        reason=BatchJobDeletionReason.RETENTION_EXPIRED.value,
                    )
                deleted += len(deleted_files) + len(deleted_jobs)
            self.drain_pending_purges()
            return deleted

    def drain_pending_deletions(
        self,
        *,
        owner_id: str | None = None,
        tenant_id: str | None = None,
    ) -> int:
        """Retry prepared cross-store root deletions after interruption."""

        with self._operation_lock:
            for intent in self.raw_repository.pending_deletion_intents(
                owner_id=owner_id,
                tenant_id=tenant_id,
            ):
                self._apply_deletion_intent(intent)
            for intent_id in self.job_repository.pending_deletion_intent_ids():
                state = self.raw_repository.deletion_intent_state(intent_id)
                if state == "completed":
                    self.job_repository.complete_deletion_intent(intent_id)
                elif state == "aborted":
                    self.job_repository.abort_deletion_intent(intent_id)
            return len(
                self.raw_repository.pending_deletion_intents(
                    owner_id=owner_id,
                    tenant_id=tenant_id,
                )
            )

    def drain_pending_purges(
        self,
        *,
        owner_id: str | None = None,
        tenant_id: str | None = None,
    ) -> int:
        """Attempt every pending purge once and retain failures for retry."""

        pending = self.raw_repository.pending_purges(
            owner_id=owner_id,
            tenant_id=tenant_id,
        )
        if self._artifact_purger is None:
            return len(pending)
        for record in pending:
            try:
                self._artifact_purger(
                    RetentionArtifactPurgeRequest(
                        owner_id=record.owner_id,
                        tenant_id=record.tenant_id,
                        file_ids=record.file_ids,
                        source_sha256=record.source_sha256,
                        clear_owner_scope=record.clear_owner_scope,
                    )
                )
            except Exception as exc:
                self.raw_repository.mark_purge_failed(
                    record.purge_id,
                    error_class=type(exc).__name__,
                )
            else:
                self.raw_repository.mark_purge_completed(record.purge_id)
        return len(
            self.raw_repository.pending_purges(
                owner_id=owner_id,
                tenant_id=tenant_id,
            )
        )

    def _components(
        self,
        *,
        owner_id: str | None = None,
        tenant_id: str | None = None,
    ) -> list[_RetentionComponent]:
        raw_records = list(
            self.raw_repository.retention_inventory(
                owner_id=owner_id,
                tenant_id=tenant_id,
            )
        )
        jobs: list[BatchJob] = []
        for job_id in list(self.job_repository):
            try:
                job = self.job_repository[job_id]
            except (KeyError, UnreadableBatchJobError):
                continue
            if owner_id is not None and job.owner_id != owner_id:
                continue
            if tenant_id is not None and job.tenant_id != tenant_id:
                continue
            jobs.append(job)
        jobs_by_id = {job.job_id: job for job in jobs}
        parent: dict[tuple[str, str], tuple[str, str]] = {}

        def find(node: tuple[str, str]) -> tuple[str, str]:
            parent.setdefault(node, node)
            if parent[node] != node:
                parent[node] = find(parent[node])
            return parent[node]

        def union(left: tuple[str, str], right: tuple[str, str]) -> None:
            left_root = find(left)
            right_root = find(right)
            if left_root != right_root:
                parent[right_root] = left_root

        missing_by_file: dict[int, set[str]] = {}
        for job in jobs:
            find(("job", job.job_id))
        for record in raw_records:
            file_node = ("file", str(record.file_id))
            find(file_node)
            for job_id in self.raw_repository.linked_job_ids(
                record.owner_id,
                record.file_id,
                tenant_id=record.tenant_id,
            ):
                linked_job = jobs_by_id.get(job_id)
                if linked_job is None:
                    missing_by_file.setdefault(record.file_id, set()).add(job_id)
                    continue
                if (
                    linked_job.owner_id != record.owner_id
                    or linked_job.tenant_id != record.tenant_id
                ):
                    missing_by_file.setdefault(record.file_id, set()).add(job_id)
                    continue
                union(file_node, ("job", job_id))

        components: dict[tuple[str, str], _RetentionComponent] = {}
        for record in raw_records:
            root = find(("file", str(record.file_id)))
            component = components.setdefault(
                root,
                _RetentionComponent(record.owner_id, record.tenant_id),
            )
            component.raw_records.append(record)
            component.missing_job_refs.update(
                missing_by_file.get(record.file_id, set())
            )
        for job in jobs:
            root = find(("job", job.job_id))
            component = components.setdefault(
                root,
                _RetentionComponent(job.owner_id, job.tenant_id),
            )
            component.jobs.append(job)
        return sorted(
            components.values(),
            key=lambda component: (
                component.tenant_id,
                component.owner_id,
                tuple(record.file_id for record in component.raw_records),
                tuple(job.job_id for job in component.jobs),
            ),
        )

    def _component_protected(self, component: _RetentionComponent) -> bool:
        protected = any(record.legal_hold for record in component.raw_records)
        for job in component.jobs:
            job_protected = self.job_repository.is_retention_protected(job.job_id)
            self.raw_repository.set_job_retention_protected(
                job.job_id,
                protected=job_protected,
            )
            protected = protected or job_protected
        if component.missing_job_refs and any(
            record.retention_protected for record in component.raw_records
        ):
            protected = True
        return protected

    def _delete_component(
        self,
        component: _RetentionComponent,
        *,
        reason: BatchJobDeletionReason,
        file_ids: tuple[int, ...] | None = None,
        expires_before: datetime | None = None,
    ) -> tuple[tuple[int, ...], tuple[str, ...]]:
        intent = self._prepare_component_deletion(
            component,
            reason=reason,
            file_ids=file_ids,
            expires_before=expires_before,
        )
        return self._apply_deletion_intent(intent)

    def _prepare_component_deletion(
        self,
        component: _RetentionComponent,
        *,
        reason: BatchJobDeletionReason,
        file_ids: tuple[int, ...] | None = None,
        expires_before: datetime | None = None,
    ) -> DeletionIntentRecord:
        """Prepare and revalidate both roots without deleting either root."""

        requested_files = tuple(
            sorted(
                file_ids
                if file_ids is not None
                else (record.file_id for record in component.raw_records)
            )
        )
        job_ids = tuple(
            sorted(
                {job.job_id for job in component.jobs}
                | component.missing_job_refs
            )
        )
        intent_id = uuid.uuid4().hex
        intent = self.raw_repository.prepare_deletion_intent(
            intent_id,
            owner_id=component.owner_id,
            tenant_id=component.tenant_id,
            file_ids=requested_files,
            job_ids=job_ids,
            reason=reason.value,
            expires_before=expires_before,
        )
        try:
            self.job_repository.prepare_deletion_intent(
                intent_id,
                owner_id=component.owner_id,
                tenant_id=component.tenant_id,
                job_ids=job_ids,
                reason=reason,
                expires_before=expires_before,
            )
        except Exception:
            self.raw_repository.abort_deletion_intent(intent_id)
            raise
        return intent

    def _abort_prepared_deletion(self, intent: DeletionIntentRecord) -> None:
        """Release both mutation guards when cancellation cannot unwind work."""

        self.raw_repository.abort_deletion_intent(intent.intent_id)
        self.job_repository.abort_deletion_intent(intent.intent_id)

    def _apply_deletion_intent(
        self,
        intent: DeletionIntentRecord,
    ) -> tuple[tuple[int, ...], tuple[str, ...]]:
        """Idempotently apply both roots of one durable prepared deletion."""

        reason = BatchJobDeletionReason(str(intent.reason))
        try:
            self.job_repository.prepare_deletion_intent(
                intent.intent_id,
                owner_id=intent.owner_id,
                tenant_id=intent.tenant_id,
                job_ids=intent.job_ids,
                reason=reason,
                expires_before=intent.expires_before,
            )
        except ValueError:
            self.raw_repository.abort_deletion_intent(intent.intent_id)
            self.job_repository.abort_deletion_intent(intent.intent_id)
            return (), ()
        try:
            for job_id in intent.job_ids:
                self.job_repository.delete_job(
                    job_id,
                    reason=reason,
                    intent_id=intent.intent_id,
                )
                self.raw_repository.unlink_job(job_id)
            self.raw_repository.delete_files_for_owner(
                intent.owner_id,
                intent.file_ids,
                tenant_id=intent.tenant_id,
                reason=reason.value,
            )
            remaining_ids = {
                record.file_id
                for record in self.raw_repository.retention_inventory(
                    owner_id=intent.owner_id,
                    tenant_id=intent.tenant_id,
                )
            }
            if any(file_id in remaining_ids for file_id in intent.file_ids):
                raise RuntimeError("prepared raw roots were not deleted")
            self.raw_repository.mark_deletion_intent_completed(intent.intent_id)
            self.job_repository.complete_deletion_intent(intent.intent_id)
        except Exception as exc:
            self.raw_repository.mark_deletion_intent_failed(
                intent.intent_id,
                error_class=type(exc).__name__,
            )
            raise
        from customs_assistant.observability.journey import journey_context
        from customs_assistant.observability.logger import emit_event
        from customs_assistant.observability.models import TelemetryStatus
        for job_id in intent.job_ids or (None,):
            with journey_context(session_id=intent.owner_id, job_id=job_id):
                emit_event("batch.retention.deleted", status=TelemetryStatus.SUCCESS,
                           safe_details={"reason_code": reason.value, "file_count": len(intent.file_ids)})
        return intent.file_ids, intent.job_ids

    def _cancel_work(self, component: _RetentionComponent) -> None:
        if self._work_canceller is None:
            return
        self._work_canceller(
            RetentionWorkCancellationRequest(
                owner_id=component.owner_id,
                tenant_id=component.tenant_id,
                job_ids=tuple(job.job_id for job in component.jobs),
            )
        )


def _aware_utc(value: datetime) -> datetime:
    """Return a timezone-aware UTC timestamp for retention comparison."""

    return value.astimezone(UTC)
