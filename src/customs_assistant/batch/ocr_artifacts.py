"""Canonical OCR layout artifact construction and immutable persistence."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import socket
import sys
import threading
import time
import uuid
from contextlib import ExitStack, contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from customs_assistant.batch.document_intelligence.review_commands import ReviewedGoodsRow  # noqa: TC001
from customs_assistant.batch.ocr_quality import OcrLayoutArtifact, OcrPageLayout

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

logger = logging.getLogger(__name__)
_RECLAIM_GUARDS_LOCK = threading.Lock()
_RECLAIM_THREAD_GUARDS: dict[str, threading.Lock] = {}


class OcrArtifactReference(BaseModel):
    """Stable reference to one persisted OCR layout artifact."""

    artifact_id: str
    source_sha256: str
    schema_version: str
    document_id: str = ""


class OcrReviewDraftReference(BaseModel):
    """Stable owner-row reference to a review draft and its immutable OCR base."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["ocr_review_draft_reference.v1"] = (
        "ocr_review_draft_reference.v1"
    )
    draft_id: str = Field(min_length=1)
    document_id: str = Field(min_length=1)
    base_artifact_id: str = Field(pattern=r"^[0-9a-f]{64}$")


class OcrReviewDraft(BaseModel):
    """Durable reviewer edits bound to one immutable OCR artifact revision."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["ocr_review_draft.v1"] = "ocr_review_draft.v1"
    draft_id: str = Field(min_length=1)
    prior_draft_id: str | None = None
    document_id: str = Field(min_length=1)
    base_artifact_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    base_artifact_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    revision: int = Field(ge=0)
    scalar_corrections: dict[str, str] = Field(default_factory=dict)
    reviewed_rows: tuple[ReviewedGoodsRow, ...] = ()
    excluded_line_ids: tuple[str, ...] = ()
    confirmed_field_keys: tuple[str, ...] = ()

    @model_validator(mode="after")
    def validate_review_identity(self) -> Self:
        """Reject ambiguous row and review-state identities."""

        if any(not key for key in self.scalar_corrections):
            raise ValueError("scalar correction keys must be non-empty")
        row_ids = [row.line_id for row in self.reviewed_rows]
        if len(row_ids) != len(set(row_ids)):
            raise ValueError("reviewed row line_ids must be unique")
        if any(not line_id for line_id in self.excluded_line_ids):
            raise ValueError("excluded line IDs must be non-empty")
        if len(self.excluded_line_ids) != len(set(self.excluded_line_ids)):
            raise ValueError("excluded line IDs must be unique")
        if any(not field_key for field_key in self.confirmed_field_keys):
            raise ValueError("confirmed field keys must be non-empty")
        if len(self.confirmed_field_keys) != len(set(self.confirmed_field_keys)):
            raise ValueError("confirmed field keys must be unique")
        return self


class OcrReviewDraftRevisionConflict(RuntimeError):
    """Raised when an OCR review draft save uses a stale revision."""

    def __init__(self, expected_revision: int | None, current_revision: int | None) -> None:
        expected = "none" if expected_revision is None else str(expected_revision)
        current = "none" if current_revision is None else str(current_revision)
        super().__init__(f"stale OCR review draft revision: expected {expected}, current {current}")
        self.expected_revision = expected_revision
        self.current_revision = current_revision


class OcrReviewDraftBindingError(ValueError):
    """Raised when a review draft cannot bind to immutable OCR evidence."""


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def ocr_artifact_document_id(artifact: OcrLayoutArtifact) -> str:
    """Return a stable document identity for current or legacy OCR artifacts."""

    document_id = artifact.document_id.strip()
    if document_id:
        return document_id
    if _SHA256_RE.fullmatch(artifact.source_sha256):
        return f"ocr-source:{artifact.source_sha256}"
    if _SHA256_RE.fullmatch(artifact.artifact_id):
        return f"ocr-artifact:{artifact.artifact_id}"
    raise OcrReviewDraftBindingError(
        "OCR artifact has no recoverable immutable document identity"
    )


def _content_payload(artifact: OcrLayoutArtifact) -> dict[str, object]:
    """Return fields covered by the artifact's content address."""

    payload = artifact.model_dump(mode="json")
    payload.pop("artifact_id", None)
    payload.pop("created_at", None)
    payload.pop("run_id", None)
    return payload


def artifact_content_hash(artifact: OcrLayoutArtifact) -> str:
    """Return the SHA-256 content address for an artifact."""

    encoded = json.dumps(
        _content_payload(artifact),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def canonicalize_layout_artifact(
    artifact: OcrLayoutArtifact,
    *,
    source_content: bytes,
    run_id: str,
    provider_config_version: str = "",
    created_at: datetime | None = None,
) -> OcrLayoutArtifact:
    """Return a versioned, source-bound, content-addressed artifact."""

    source_sha256 = hashlib.sha256(source_content).hexdigest()
    timestamp = (created_at or datetime.now(UTC)).isoformat()
    document_id = artifact.document_id.strip() or f"ocr-source:{source_sha256}"
    updated = artifact.model_copy(
        deep=True,
        update={
            "schema_version": "2.0",
            "document_id": document_id,
            "run_id": run_id,
            "source_sha256": source_sha256,
            "provider_config_version": provider_config_version,
            "created_at": timestamp,
            "artifact_id": "",
        },
    )
    updated = OcrLayoutArtifact.model_validate(updated.model_dump(mode="python"))
    return updated.model_copy(update={"artifact_id": artifact_content_hash(updated)})


def combine_layout_artifacts(
    artifacts: Sequence[OcrLayoutArtifact],
    *,
    source_content: bytes,
    run_id: str,
    provider_config_version: str = "",
    normalized_text: str | None = None,
) -> OcrLayoutArtifact:
    """Combine per-page artifacts without flattening their layout structures.

    Args:
        artifacts: Ordered source artifacts whose page structures are retained.
        source_content: Original document bytes used to bind the combined result.
        run_id: OCR run identifier retained for audit metadata.
        provider_config_version: Routing/provider configuration version.
        normalized_text: Optional selected preview text when routing chose a
            representation other than the provider artifact's raw text.

    Returns:
        Content-addressed combined OCR layout artifact.

    Raises:
        ValueError: If no source artifacts are supplied.
    """

    if not artifacts:
        raise ValueError("at least one OCR layout artifact is required")
    pages: list[OcrPageLayout] = []
    warnings: list[str] = []
    text_parts: list[str] = []
    for artifact in artifacts:
        pages.extend(page.model_copy(deep=True) for page in artifact.pages)
        text_parts.append(artifact.normalized_text)
        for warning in artifact.extraction_warnings:
            if warning not in warnings:
                warnings.append(warning)
    combined = OcrLayoutArtifact(
        document_id=artifacts[0].document_id,
        provider=artifacts[0].provider,
        source=artifacts[0].source,
        normalized_text=(
            normalized_text
            if normalized_text is not None
            else "\n\n".join(part for part in text_parts if part)
        ),
        pages=pages,
        provider_metadata={
            **artifacts[0].provider_metadata,
            "combined_page_artifacts": [artifact.artifact_id for artifact in artifacts],
            "page_count": len(pages),
            "provider_page_metadata": [
                artifact.provider_metadata for artifact in artifacts
            ],
        },
        raw_provider_payload={
            "provider_page_payloads": [
                artifact.raw_provider_payload for artifact in artifacts
            ]
        },
        confidence=min((artifact.confidence for artifact in artifacts), default=0.0),
        extraction_warnings=warnings,
    )
    return canonicalize_layout_artifact(
        combined,
        source_content=source_content,
        run_id=run_id,
        provider_config_version=provider_config_version,
    )


class OcrArtifactStore:
    """Filesystem store with immutable content-addressed OCR artifacts."""

    def __init__(self, root: str | Path) -> None:
        """Initialize a store rooted at a caller-owned directory."""

        self.root = Path(root)

    def save(self, artifact: OcrLayoutArtifact) -> OcrArtifactReference:
        """Atomically publish content once and reuse equivalent artifacts."""

        expected_id = artifact_content_hash(artifact)
        if artifact.artifact_id != expected_id:
            raise ValueError("artifact_id does not match OCR artifact content hash")
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / f"{artifact.artifact_id}.json"
        serialized = artifact.model_dump_json(indent=2)
        if path.exists():
            self._assert_equivalent_content(artifact)
        else:
            temporary = path.with_name(
                f"{path.stem}.{uuid.uuid4().hex}{path.suffix}.tmp"
            )
            try:
                temporary.write_text(serialized, encoding="utf-8")
                try:
                    os.link(temporary, path)
                except FileExistsError:
                    self._assert_equivalent_content(artifact)
            finally:
                with suppress(FileNotFoundError):
                    temporary.unlink()
        return OcrArtifactReference(
            artifact_id=artifact.artifact_id,
            source_sha256=artifact.source_sha256,
            schema_version=artifact.schema_version,
            document_id=ocr_artifact_document_id(artifact),
        )

    def _assert_equivalent_content(self, artifact: OcrLayoutArtifact) -> None:
        existing = self.load(artifact.artifact_id)
        if _content_payload(existing) != _content_payload(artifact):
            raise ValueError("immutable OCR artifact already exists with different content")

    def load(self, artifact_id: str) -> OcrLayoutArtifact:
        """Load and integrity-check one persisted artifact."""

        path = self.root / f"{artifact_id}.json"
        artifact = self.load_payload(json.loads(path.read_text(encoding="utf-8")))
        if artifact.artifact_id != artifact_id or artifact_content_hash(artifact) != artifact_id:
            raise ValueError("persisted OCR artifact content hash mismatch")
        return artifact

    def load_payload(self, payload: Mapping[str, object]) -> OcrLayoutArtifact:
        """Load current or legacy persisted OCR layout shapes."""

        migrated = dict(payload)
        migrated.setdefault("schema_version", "2.0")
        migrated.setdefault("artifact_id", "")
        migrated.setdefault("run_id", "legacy-cache-load")
        migrated.setdefault("source_sha256", "")
        migrated.setdefault("provider_config_version", "legacy")
        migrated.setdefault("created_at", "")
        artifact = OcrLayoutArtifact.model_validate(migrated)
        if not artifact.artifact_id:
            artifact = artifact.model_copy(update={"artifact_id": artifact_content_hash(artifact)})
        return artifact

    def find_by_source_sha256(
        self,
        source_sha256: str,
        *,
        provider_config_version: str | None = None,
    ) -> OcrLayoutArtifact | None:
        """Return the newest valid artifact for a source hash and routing version."""

        if not self.root.exists():
            return None
        matches: list[tuple[str, OcrLayoutArtifact]] = []
        for path in self.root.glob("*.json"):
            try:
                artifact = self.load(path.stem)
            except (OSError, ValueError, json.JSONDecodeError):
                continue
            if artifact.source_sha256 == source_sha256 and (
                provider_config_version is None
                or artifact.provider_config_version == provider_config_version
            ):
                matches.append((artifact.created_at, artifact))
        return max(matches, key=lambda item: item[0])[1] if matches else None

    def delete_by_source_sha256(self, source_sha256: str) -> int:
        """Delete persisted artifacts derived from one exact source digest."""

        if not source_sha256 or not self.root.exists():
            return 0
        removed = 0
        for path in (*self.root.glob("*.json"), *self.root.glob("*.tmp")):
            try:
                artifact = self.load_payload(
                    json.loads(path.read_text(encoding="utf-8"))
                )
            except (OSError, ValueError, json.JSONDecodeError):
                continue
            if artifact.source_sha256 != source_sha256:
                continue
            try:
                path.unlink()
            except FileNotFoundError:
                continue
            removed += 1
        return removed

    def cleanup_stale_temporary_files(self, *, cutoff: datetime) -> int:
        """Delete abandoned atomic-write files older than an aware cutoff."""

        if cutoff.tzinfo is None:
            cutoff = cutoff.replace(tzinfo=UTC)
        else:
            cutoff = cutoff.astimezone(UTC)
        if not self.root.exists():
            return 0
        removed = 0
        for path in self.root.glob("*.tmp"):
            try:
                modified_at = datetime.fromtimestamp(path.stat().st_mtime, UTC)
                if modified_at >= cutoff:
                    continue
                path.unlink()
            except FileNotFoundError:
                continue
            removed += 1
        return removed


class OcrReviewDraftStore:
    """Atomic filesystem persistence for revisioned OCR review drafts."""

    def __init__(
        self,
        root: str | Path,
        *,
        artifact_store: OcrArtifactStore,
        lock_timeout_seconds: float = 5.0,
        lock_stale_seconds: float = 300.0,
    ) -> None:
        """Initialize a draft store bound to its immutable OCR artifact store."""

        self.root = Path(root)
        self.artifact_store = artifact_store
        self.lock_timeout_seconds = lock_timeout_seconds
        self.lock_stale_seconds = lock_stale_seconds

    def save(
        self,
        draft: OcrReviewDraft,
        *,
        expected_revision: int | None,
    ) -> OcrReviewDraft:
        """Create or replace a draft only when its persisted revision matches."""

        return self.save_many(((draft, expected_revision),))[0]

    def save_many(
        self,
        drafts: Sequence[tuple[OcrReviewDraft, int | None]],
    ) -> tuple[OcrReviewDraft, ...]:
        """Save multiple drafts after every compare-and-swap check succeeds.

        Locks are acquired in deterministic path order. No draft file is replaced
        until all revisions and immutable artifact bindings have been validated.
        """

        if not drafts:
            return ()
        by_path: dict[Path, tuple[OcrReviewDraft, int | None]] = {}
        bound_drafts: list[OcrReviewDraft] = []
        for submitted_draft, expected_revision in drafts:
            draft = self._bind_source_sha256(submitted_draft)
            bound_drafts.append(draft)
            path = self._path(draft.draft_id)
            if path in by_path:
                raise ValueError(f"duplicate OCR review draft in one save: {draft.draft_id}")
            by_path[path] = (draft, expected_revision)

        self.root.mkdir(parents=True, exist_ok=True)
        ordered = sorted(by_path.items(), key=lambda item: str(item[0]))
        temporary_paths: list[Path] = []
        with ExitStack() as locks:
            for path, _operation in ordered:
                locks.enter_context(
                    _exclusive_file_lock(
                        path.with_suffix(".lock"),
                        timeout_seconds=self.lock_timeout_seconds,
                        stale_seconds=self.lock_stale_seconds,
                    )
                )
            for path, (draft, expected_revision) in ordered:
                current = self._load_path(path, expected_draft_id=draft.draft_id)
                current_revision = current.revision if current is not None else None
                if expected_revision != current_revision:
                    raise OcrReviewDraftRevisionConflict(
                        expected_revision,
                        current_revision,
                    )
                required_revision = 0 if current is None else current.revision + 1
                if draft.revision != required_revision:
                    raise OcrReviewDraftRevisionConflict(draft.revision, required_revision)
                if current is not None and (
                    draft.document_id != current.document_id
                    or draft.base_artifact_id != current.base_artifact_id
                    or draft.base_artifact_sha256 != current.base_artifact_sha256
                    or (
                        current.source_sha256 is not None
                        and draft.source_sha256 != current.source_sha256
                    )
                ):
                    raise ValueError("OCR review draft source binding is immutable")
                self._validate_artifact_binding(draft)
            try:
                for path, (draft, _expected_revision) in ordered:
                    temporary = path.with_suffix(".json.tmp")
                    temporary.write_text(draft.model_dump_json(indent=2), encoding="utf-8")
                    temporary_paths.append(temporary)
                for path, _operation in ordered:
                    os.replace(path.with_suffix(".json.tmp"), path)
            finally:
                for temporary in temporary_paths:
                    with suppress(FileNotFoundError):
                        temporary.unlink()
        return tuple(bound_drafts)

    def load(self, draft_id: str) -> OcrReviewDraft:
        """Load a draft and verify that its immutable base artifact still matches."""

        draft = self._load_path(self._path(draft_id), expected_draft_id=draft_id)
        if draft is None:
            raise FileNotFoundError(f"OCR review draft not found: {draft_id}")
        self._validate_artifact_binding(draft)
        return draft

    def delete_by_source_sha256(self, source_sha256: str) -> int:
        """Delete drafts whose immutable base artifact came from one source."""

        if not source_sha256 or not self.root.exists():
            return 0
        removed = 0
        paths = sorted(
            (*self.root.glob("*.json"), *self.root.glob("*.json.tmp")),
            key=str,
        )
        for path in paths:
            try:
                draft = self._load_path(path, expected_draft_id="")
            except (OSError, ValueError, json.JSONDecodeError):
                continue
            if draft is None or not self._matches_source(draft, source_sha256):
                continue
            with _exclusive_file_lock(
                self._path(draft.draft_id).with_suffix(".lock"),
                timeout_seconds=self.lock_timeout_seconds,
                stale_seconds=self.lock_stale_seconds,
            ):
                try:
                    current = self._load_path(path, expected_draft_id="")
                except (OSError, ValueError, json.JSONDecodeError):
                    continue
                if current is None or not self._matches_source(current, source_sha256):
                    continue
                try:
                    path.unlink()
                except FileNotFoundError:
                    continue
                removed += 1
        return removed

    def _bind_source_sha256(self, draft: OcrReviewDraft) -> OcrReviewDraft:
        """Return a draft carrying the source digest from its immutable artifact."""

        artifact = self.artifact_store.load(draft.base_artifact_id)
        if draft.source_sha256 is not None:
            if draft.source_sha256 != artifact.source_sha256:
                raise ValueError("OCR review draft source hash does not match base artifact")
            return draft
        return draft.model_copy(update={"source_sha256": artifact.source_sha256})

    def _matches_source(self, draft: OcrReviewDraft, source_sha256: str) -> bool:
        if draft.source_sha256 is not None:
            return draft.source_sha256 == source_sha256
        try:
            artifact = self.artifact_store.load(draft.base_artifact_id)
        except (OSError, ValueError, json.JSONDecodeError):
            return False
        return artifact.source_sha256 == source_sha256

    def _load_path(
        self,
        path: Path,
        *,
        expected_draft_id: str,
    ) -> OcrReviewDraft | None:
        if not path.exists():
            return None
        draft = OcrReviewDraft.model_validate_json(path.read_text(encoding="utf-8"))
        if expected_draft_id and draft.draft_id != expected_draft_id:
            raise ValueError("persisted OCR review draft identity mismatch")
        return draft

    def _validate_artifact_binding(self, draft: OcrReviewDraft) -> None:
        artifact = self.artifact_store.load(draft.base_artifact_id)
        if ocr_artifact_document_id(artifact) != draft.document_id:
            raise OcrReviewDraftBindingError(
                "OCR review draft document does not match its base artifact"
            )
        if artifact_content_hash(artifact) != draft.base_artifact_sha256:
            raise ValueError("OCR review draft base artifact hash does not match")
        if (
            draft.source_sha256 is not None
            and artifact.source_sha256 != draft.source_sha256
        ):
            raise ValueError("OCR review draft source hash does not match base artifact")

    def _path(self, draft_id: str) -> Path:
        if not draft_id:
            raise ValueError("draft_id must be non-empty")
        safe_id = hashlib.sha256(draft_id.encode("utf-8")).hexdigest()
        return self.root / f"{safe_id}.json"


@contextmanager
def _exclusive_file_lock(
    path: Path,
    *,
    timeout_seconds: float,
    stale_seconds: float = 300.0,
) -> Iterator[None]:
    """Serialize draft compare-and-swap writes across worker processes."""

    deadline = time.monotonic() + timeout_seconds
    descriptor: int | None = None
    owner_token = uuid.uuid4().hex
    metadata = json.dumps(
        {
            "created_at": time.time(),
            "host": socket.gethostname(),
            "owner_token": owner_token,
            "pid": os.getpid(),
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    while descriptor is None:
        try:
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(descriptor, metadata)
                os.fsync(descriptor)
            except OSError:
                os.close(descriptor)
                descriptor = None
                with suppress(FileNotFoundError):
                    path.unlink()
                raise
        except FileExistsError:
            if _reclaim_stale_lock(path, stale_seconds=stale_seconds):
                continue
            if time.monotonic() >= deadline:
                raise TimeoutError(f"timed out waiting for OCR review draft lock: {path.name}") from None
            time.sleep(0.01)
        except PermissionError:
            # Windows can report a transient sharing violation while another
            # contender atomically renames or removes the same lock marker.
            if time.monotonic() >= deadline:
                raise TimeoutError(f"timed out waiting for OCR review draft lock: {path.name}") from None
            time.sleep(0.01)
    try:
        yield
    finally:
        os.close(descriptor)
        _unlink_owned_lock(path, owner_token)


def _reclaim_stale_lock(path: Path, *, stale_seconds: float) -> bool:
    """Atomically quarantine and remove a stale lock whose owner is not live."""

    with _stale_reclaim_guard(path) as guard_acquired:
        if not guard_acquired:
            return False
        try:
            observed = path.read_bytes()
            age_seconds = max(0.0, time.time() - path.stat().st_mtime)
        except (FileNotFoundError, PermissionError):
            return False
        if age_seconds < stale_seconds:
            return False
        owner = _lock_metadata(observed)
        if owner is None and age_seconds < max(stale_seconds, 1.0):
            # O_EXCL creates the marker before its owner metadata is fully
            # written. A short conservative floor prevents another contender
            # from treating that in-flight marker as an orphan.
            return False
        if owner is not None and _lock_owner_may_be_live(owner):
            return False

        recovery = path.with_name(f"{path.name}.reclaim-{uuid.uuid4().hex}")
        try:
            os.replace(path, recovery)
        except (FileNotFoundError, PermissionError):
            return False
        try:
            if recovery.read_bytes() != observed:
                if not path.exists():
                    os.replace(recovery, path)
                return False
            logger.warning(
                "Reclaimed stale OCR review draft lock %s after %.3f seconds",
                path.name,
                age_seconds,
            )
            return True
        finally:
            with suppress(FileNotFoundError):
                recovery.unlink()


@contextmanager
def _stale_reclaim_guard(path: Path, *, blocking: bool = False) -> Iterator[bool]:
    """Hold a crash-released cross-process guard while reclaiming one lock."""

    guard_key = str(path.resolve(strict=False))
    with _RECLAIM_GUARDS_LOCK:
        thread_guard = _RECLAIM_THREAD_GUARDS.setdefault(guard_key, threading.Lock())
    if not thread_guard.acquire(blocking=blocking):
        yield False
        return
    guard_path = path.with_name(f"{path.name}.reclaim-guard")
    descriptor: int | None = None
    acquired = False
    try:
        descriptor = os.open(guard_path, os.O_CREAT | os.O_RDWR)
        if os.fstat(descriptor).st_size == 0:
            os.write(descriptor, b"\0")
            os.fsync(descriptor)
        os.lseek(descriptor, 0, os.SEEK_SET)
        try:
            if sys.platform == "win32":
                import msvcrt

                mode = msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK
                msvcrt.locking(descriptor, mode, 1)
            else:
                import fcntl

                mode = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
                fcntl.flock(descriptor, mode)
        except OSError:
            yield False
            return
        acquired = True
        yield True
    finally:
        if acquired:
            os.lseek(descriptor, 0, os.SEEK_SET)
            with suppress(OSError):
                if sys.platform == "win32":
                    import msvcrt

                    msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(descriptor, fcntl.LOCK_UN)
        if descriptor is not None:
            os.close(descriptor)
        thread_guard.release()


def _lock_metadata(payload: bytes) -> dict[str, object] | None:
    try:
        parsed = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _lock_owner_may_be_live(metadata: Mapping[str, object]) -> bool:
    host = metadata.get("host")
    pid = metadata.get("pid")
    if host != socket.gethostname() or not isinstance(pid, int) or pid <= 0:
        return host is not None
    if sys.platform == "win32":
        return _windows_process_is_live(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _windows_process_is_live(pid: int) -> bool:
    """Check a Windows PID without sending a terminating control signal."""

    import ctypes

    process_query_limited_information = 0x1000
    handle = ctypes.windll.kernel32.OpenProcess(  # type: ignore[attr-defined]
        process_query_limited_information,
        False,
        pid,
    )
    if not handle:
        return False
    ctypes.windll.kernel32.CloseHandle(handle)  # type: ignore[attr-defined]
    return True


def _unlink_owned_lock(path: Path, owner_token: str) -> None:
    """Remove only the lock marker still carrying this owner's unique token."""

    with _stale_reclaim_guard(path, blocking=True):
        try:
            metadata = _lock_metadata(path.read_bytes())
        except FileNotFoundError:
            return
        if metadata is None or metadata.get("owner_token") != owner_token:
            return
        with suppress(FileNotFoundError):
            path.unlink()
