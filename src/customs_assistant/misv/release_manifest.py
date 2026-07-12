"""Typed, local-only release manifest validation for retained MISV artifacts."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import date, datetime  # noqa: TC003 - Pydantic resolves at runtime
from enum import StrEnum
from pathlib import Path
from typing import Literal, Self
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ArtifactAvailability(StrEnum):
    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"
    NOT_CHECKED = "not_checked"


class MisvArtifactRecord(_Model):
    """One retained or explicitly unavailable release artifact."""

    artifact_id: str
    relative_path: str | None = None
    availability: ArtifactAvailability
    sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    source_status: Literal["inspected", "not_checked"]
    reason: str | None = None

    @model_validator(mode="after")
    def validate_availability(self) -> Self:
        if self.availability is ArtifactAvailability.AVAILABLE:
            if not self.relative_path or not self.sha256 or self.source_status != "inspected":
                raise ValueError("available artifact requires an inspected path and checksum")
            path = Path(self.relative_path)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError("artifact path must remain within the release root")
        elif self.relative_path is not None or self.sha256 is not None:
            raise ValueError("unavailable or not-checked artifact cannot claim a stored file")
        elif self.source_status != "not_checked" or not self.reason:
            raise ValueError("unavailable artifact requires an explicit not_checked reason")
        return self


class MisvReleaseManifest(_Model):
    """Deterministic metadata for one locally inspected MISV release."""

    schema_version: str = "misv_release_manifest.v1"
    release_id: str
    misv_version: str
    effective_date: date | None = None
    inspected_at: datetime
    source_reference: str
    source_channel: str
    archive_filename: str
    archive_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    authority_status: Literal["authoritative_verified", "publisher_claimed", "local_unverified"]
    effective_date_status: Literal["verified", "not_checked"] = "not_checked"
    storage_rights_status: Literal["approved_subset", "not_checked"] = "not_checked"
    specialist_approval_status: Literal["approved", "not_checked"] = "not_checked"
    artifacts: tuple[MisvArtifactRecord, ...]
    supersedes_release_id: str | None = None

    @model_validator(mode="after")
    def validate_release(self) -> Self:
        if self.supersedes_release_id == self.release_id:
            raise ValueError("release cannot supersede itself")
        ids = [item.artifact_id for item in self.artifacts]
        if len(ids) != len(set(ids)):
            raise ValueError("artifact IDs must be unique")
        if (self.effective_date is None) != (self.effective_date_status == "not_checked"):
            raise ValueError("effective date and its verification status must agree")
        object.__setattr__(self, "artifacts", tuple(sorted(self.artifacts, key=lambda item: item.artifact_id)))
        return self


class ManifestVerificationIssue(_Model):
    artifact_id: str
    code: Literal["missing_artifact", "checksum_mismatch"]
    message: str


class ManifestVerificationResult(_Model):
    release_id: str
    valid: bool
    issues: tuple[ManifestVerificationIssue, ...] = ()


class PromotionGateReport(_Model):
    """Typed, manifest-bound output of an independently versioned gate runner."""

    gate_id: Literal["schema", "fixtures", "corpus", "conformance"]
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    runner_id: str
    runner_version: str
    checked_at: datetime
    checked_count: int = Field(ge=0)
    failed_count: int = Field(ge=0)
    blocking_not_checked_count: int = Field(ge=0)
    passed: bool

    @model_validator(mode="after")
    def validate_result(self) -> Self:
        expected = self.checked_count > 0 and self.failed_count == 0 and self.blocking_not_checked_count == 0
        if self.passed != expected:
            raise ValueError("promotion gate pass state does not match its counts")
        return self


class PromotionGateRecord(_Model):
    """Content-addressed persisted gate report."""

    gate_id: Literal["schema", "fixtures", "corpus", "conformance"]
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    report_json: str
    report_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @classmethod
    def from_report(cls, report: PromotionGateReport) -> Self:
        payload = report.model_dump_json()
        return cls(
            gate_id=report.gate_id,
            manifest_sha256=report.manifest_sha256,
            report_json=payload,
            report_sha256=hashlib.sha256(payload.encode()).hexdigest(),
        )

    @model_validator(mode="after")
    def validate_report(self) -> Self:
        report = PromotionGateReport.model_validate_json(self.report_json)
        if (
            hashlib.sha256(self.report_json.encode()).hexdigest() != self.report_sha256
            or report.gate_id != self.gate_id
            or report.manifest_sha256 != self.manifest_sha256
        ):
            raise ValueError("promotion gate record is not bound to its report")
        return self

    @property
    def report(self) -> PromotionGateReport:
        return PromotionGateReport.model_validate_json(self.report_json)


class ReleasePromotionEvidence(_Model):
    """Immutable evidence required to promote or roll back a MISV release."""

    gates: tuple[PromotionGateRecord, ...]
    specialist_approval_id: str
    rollback_release_id: str | None = None

    @model_validator(mode="after")
    def unique_gates(self) -> Self:
        ids = [gate.gate_id for gate in self.gates]
        if len(ids) != len(set(ids)):
            raise ValueError("promotion gate IDs must be unique")
        object.__setattr__(self, "gates", tuple(sorted(self.gates, key=lambda gate: gate.gate_id)))
        return self


class ReleasePromotionDecision(_Model):
    """Fail-closed release activation decision."""

    release_id: str
    can_activate: bool
    failed_gates: tuple[str, ...]
    rollback_release_id: str | None = None


class ReleaseActivationEvent(_Model):
    """Append-only activation or rollback event for one exact manifest digest."""

    event_id: str
    release_id: str
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    manifest_json: str
    artifact_root: str
    action: Literal["activate", "rollback"]
    prior_release_id: str | None = None
    actor_id: str
    occurred_at: datetime
    conformance_report_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def validate_manifest_binding(self) -> Self:
        manifest = MisvReleaseManifest.model_validate_json(self.manifest_json)
        if manifest.release_id != self.release_id or misv_release_manifest_sha256(manifest) != self.manifest_sha256:
            raise ValueError("activation event is not bound to its release manifest")
        return self


class MisvReleaseActivationStore:
    """Durable append-only active-release pointer with fail-closed promotion."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS release_activation_events(
                event_id TEXT PRIMARY KEY, release_id TEXT NOT NULL,
                manifest_sha256 TEXT NOT NULL, payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS active_misv_release(
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), event_id TEXT NOT NULL
            );
            """)

    def activate(
        self,
        *,
        manifest: MisvReleaseManifest,
        evidence: ReleasePromotionEvidence,
        artifact_root: str | Path,
        actor_id: str,
        occurred_at: datetime,
        action: Literal["activate", "rollback"] = "activate",
    ) -> ReleaseActivationEvent:
        """Atomically activate an exact release only after every gate passes."""

        verification = verify_misv_release_manifest(manifest, artifact_root=artifact_root)
        decision = evaluate_release_promotion(manifest, evidence)
        if not verification.valid or not decision.can_activate:
            failed = decision.failed_gates + (("manifest_verification",) if not verification.valid else ())
            raise ValueError(f"MISV release promotion is blocked: {failed}")
        prior = self.active_event()
        digest = misv_release_manifest_sha256(manifest)
        if action == "rollback":
            if evidence.rollback_release_id != manifest.release_id:
                raise ValueError("rollback target must match the evidence target")
            historical = next(
                (
                    event
                    for event in self.events()
                    if event.release_id == manifest.release_id and event.manifest_sha256 == digest
                ),
                None,
            )
            if historical is None:
                raise ValueError("rollback target is not an exact previously activated release")
        event = ReleaseActivationEvent(
            event_id=f"misv-release:{manifest.release_id}:{digest[:12]}:{action}:{uuid4().hex}",
            release_id=manifest.release_id,
            manifest_sha256=digest,
            manifest_json=manifest.model_dump_json(),
            artifact_root=str(Path(artifact_root).resolve()),
            action=action,
            prior_release_id=prior.release_id if prior else None,
            actor_id=actor_id,
            occurred_at=occurred_at,
            conformance_report_sha256=next(
                gate.report_sha256 for gate in evidence.gates if gate.gate_id == "conformance"
            ),
        )
        with sqlite3.connect(self.path) as db:
            db.execute(
                "INSERT INTO release_activation_events VALUES(?,?,?,?)",
                (event.event_id, event.release_id, event.manifest_sha256, event.model_dump_json()),
            )
            db.execute(
                "INSERT INTO active_misv_release(singleton,event_id) VALUES(1,?) "
                "ON CONFLICT(singleton) DO UPDATE SET event_id=excluded.event_id",
                (event.event_id,),
            )
        return event

    def active_event(self) -> ReleaseActivationEvent | None:
        """Return the current exact activation event."""

        with sqlite3.connect(self.path) as db:
            row = db.execute(
                "SELECT e.payload FROM active_misv_release a "
                "JOIN release_activation_events e ON e.event_id=a.event_id WHERE a.singleton=1"
            ).fetchone()
        return ReleaseActivationEvent.model_validate_json(row[0]) if row else None

    def events(self) -> tuple[ReleaseActivationEvent, ...]:
        """Return immutable activation history in insertion order."""

        with sqlite3.connect(self.path) as db:
            rows = db.execute("SELECT payload FROM release_activation_events ORDER BY rowid").fetchall()
        return tuple(ReleaseActivationEvent.model_validate_json(row[0]) for row in rows)


def evaluate_release_promotion(
    manifest: MisvReleaseManifest, evidence: ReleasePromotionEvidence
) -> ReleasePromotionDecision:
    """Require checksum, schema, corpus, conformance, and specialist gates."""

    manifest_digest = misv_release_manifest_sha256(manifest)
    supplied = {gate.gate_id: gate for gate in evidence.gates}
    gates = {
        gate_id: gate_id in supplied
        and supplied[gate_id].report.passed
        and supplied[gate_id].manifest_sha256 == manifest_digest
        for gate_id in ("schema", "fixtures", "corpus", "conformance")
    }
    gates.update(
        {
            "specialist": bool(evidence.specialist_approval_id),
            "manifest_specialist_status": manifest.specialist_approval_status == "approved",
            "effective_date": manifest.effective_date_status == "verified",
            "authority": manifest.authority_status == "authoritative_verified",
        }
    )
    failed = tuple(name for name, passed in gates.items() if not passed)
    return ReleasePromotionDecision(
        release_id=manifest.release_id,
        can_activate=not failed,
        failed_gates=failed,
        rollback_release_id=evidence.rollback_release_id,
    )


def load_misv_release_manifest(path: str | Path) -> MisvReleaseManifest:
    """Load a manifest deterministically without network or authority inference."""

    return MisvReleaseManifest.model_validate_json(Path(path).read_text(encoding="utf-8"))


def verify_misv_release_manifest(
    manifest: MisvReleaseManifest, *, artifact_root: str | Path
) -> ManifestVerificationResult:
    """Verify every locally available artifact against its pinned SHA-256."""

    root = Path(artifact_root).resolve()
    issues: list[ManifestVerificationIssue] = []
    for artifact in manifest.artifacts:
        if artifact.availability is not ArtifactAvailability.AVAILABLE:
            continue
        path = (root / str(artifact.relative_path)).resolve()
        if root not in path.parents or not path.is_file():
            issues.append(
                ManifestVerificationIssue(
                    artifact_id=artifact.artifact_id,
                    code="missing_artifact",
                    message="Pinned local artifact is missing.",
                )
            )
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != artifact.sha256:
            issues.append(
                ManifestVerificationIssue(
                    artifact_id=artifact.artifact_id,
                    code="checksum_mismatch",
                    message="Pinned local artifact checksum does not match.",
                )
            )
    return ManifestVerificationResult(
        release_id=manifest.release_id,
        valid=not issues,
        issues=tuple(sorted(issues, key=lambda item: (item.artifact_id, item.code))),
    )


def misv_release_manifest_sha256(manifest: MisvReleaseManifest) -> str:
    """Return the content address of a canonical release manifest."""

    payload = json.dumps(
        manifest.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


__all__ = [
    "ArtifactAvailability",
    "ManifestVerificationIssue",
    "ManifestVerificationResult",
    "MisvArtifactRecord",
    "MisvReleaseActivationStore",
    "MisvReleaseManifest",
    "PromotionGateRecord",
    "PromotionGateReport",
    "ReleaseActivationEvent",
    "ReleasePromotionDecision",
    "ReleasePromotionEvidence",
    "evaluate_release_promotion",
    "load_misv_release_manifest",
    "misv_release_manifest_sha256",
    "verify_misv_release_manifest",
]
