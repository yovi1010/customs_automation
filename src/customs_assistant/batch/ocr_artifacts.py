"""Canonical OCR layout artifact construction and immutable persistence."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel

from customs_assistant.batch.ocr_quality import OcrLayoutArtifact, OcrPageLayout

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


class OcrArtifactReference(BaseModel):
    """Stable reference to one persisted OCR layout artifact."""

    artifact_id: str
    source_sha256: str
    schema_version: str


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
    updated = artifact.model_copy(
        deep=True,
        update={
            "schema_version": "2.0",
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
    """Combine per-page artifacts without flattening their layout structures."""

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
            "combined_page_artifacts": [artifact.artifact_id for artifact in artifacts],
            "page_count": len(pages),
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
        """Persist an artifact once and reject identity/content mismatches."""

        expected_id = artifact_content_hash(artifact)
        if artifact.artifact_id != expected_id:
            raise ValueError("artifact_id does not match OCR artifact content hash")
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / f"{artifact.artifact_id}.json"
        serialized = artifact.model_dump_json(indent=2)
        if path.exists():
            existing = self.load(artifact.artifact_id)
            if existing != artifact:
                raise ValueError("immutable OCR artifact already exists with different content")
        else:
            temporary = path.with_suffix(f"{path.suffix}.tmp")
            temporary.write_text(serialized, encoding="utf-8")
            os.replace(temporary, path)
        return OcrArtifactReference(
            artifact_id=artifact.artifact_id,
            source_sha256=artifact.source_sha256,
            schema_version=artifact.schema_version,
        )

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
