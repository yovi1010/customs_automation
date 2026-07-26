"""Typed, local-only release manifest validation for retained MISV artifacts."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import date, datetime  # noqa: TC003 - Pydantic resolves at runtime
from enum import StrEnum
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal, Self
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from customs_assistant.misv.bg415a.business_rules import REQUIRED_BG415A_RULE_FAMILIES
from customs_assistant.misv.bg415a.workbook_catalog import (
    load_bg415a_workbook_catalog,
    workbook_coverage_sha256,
)

REQUIRED_MISV_RELEASE_ARTIFACT_FAMILIES = {
    "root_xsd": frozenset({"bg415a-xsd", "xsd-bg415a"}),
    "release_archive": frozenset({"release-archive"}),
    "business_rules_workbook": frozenset({"business-rules-workbook"}),
    "workbook_coverage_catalog": frozenset({"workbook-coverage-catalog"}),
    "wsdl": frozenset({"wsdl"}),
    "release_notes": frozenset({"release-notes"}),
}


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _is_normalized_archive_relative_path(value: str) -> bool:
    """Return whether a member path is portable, normalized, and archive-relative."""

    posix_path = PurePosixPath(value)
    windows_path = PureWindowsPath(value)
    return (
        value not in {"", "."}
        and "\\" not in value
        and not posix_path.is_absolute()
        and not windows_path.drive
        and ".." not in posix_path.parts
        and value == posix_path.as_posix()
    )


class ArtifactAvailability(StrEnum):
    AVAILABLE = "available"
    REFERENCED = "referenced"
    FINGERPRINTED_UNRETAINED = "fingerprinted_unretained"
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
    external_reference: str | None = None
    source_inventory_member_path: str | None = None
    retention_policy_id: str | None = None
    retention_status: Literal["approved", "not_checked"] = "not_checked"

    @model_validator(mode="after")
    def validate_availability(self) -> Self:
        if self.source_inventory_member_path is not None and not _is_normalized_archive_relative_path(
            self.source_inventory_member_path
        ):
            raise ValueError("source inventory member paths must be normalized archive-relative paths")
        if self.availability is ArtifactAvailability.AVAILABLE:
            if not self.relative_path or not self.sha256 or self.source_status != "inspected":
                raise ValueError("available artifact requires an inspected path and checksum")
            if self.external_reference or self.retention_policy_id or self.retention_status != "not_checked":
                raise ValueError("locally available artifact cannot claim external retention")
            path = Path(self.relative_path)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError("artifact path must remain within the release root")
        elif self.availability is ArtifactAvailability.REFERENCED:
            if (
                self.relative_path is not None
                or not self.sha256
                or self.source_status != "inspected"
                or not self.external_reference
                or not self.retention_policy_id
                or self.retention_status != "approved"
                or self.reason is not None
            ):
                raise ValueError("referenced artifact requires a checksum and approved retention reference")
        elif self.availability is ArtifactAvailability.FINGERPRINTED_UNRETAINED:
            if (
                self.relative_path is not None
                or not self.sha256
                or self.source_status != "inspected"
                or not self.external_reference
                or self.retention_policy_id is not None
                or self.retention_status != "not_checked"
                or not self.reason
            ):
                raise ValueError(
                    "fingerprinted artifact requires an inspected checksum and explicit unretained source"
                )
        elif (
            self.relative_path is not None
            or self.sha256 is not None
            or self.external_reference is not None
            or self.source_inventory_member_path is not None
            or self.retention_policy_id is not None
            or self.retention_status != "not_checked"
        ):
            raise ValueError("unavailable or not-checked artifact cannot claim a stored file")
        elif self.source_status != "not_checked" or not self.reason:
            raise ValueError("unavailable artifact requires an explicit not_checked reason")
        return self


class MisvSourceInventoryMember(_Model):
    """One exact member of the owner-supplied release archive."""

    path: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: int = Field(ge=0)

    @model_validator(mode="after")
    def validate_path(self) -> Self:
        if not _is_normalized_archive_relative_path(self.path):
            raise ValueError("source inventory paths must be normalized archive-relative paths")
        return self


class MisvSourceInventory(_Model):
    """Content-addressed metadata for an inspected, uncommitted MISV archive."""

    schema_version: str = "misv_source_inventory.v1"
    inventory_id: str
    release_id: str
    archive_filename: str
    archive_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    inspected_at: datetime
    member_count: int = Field(ge=1)
    xsd_member_count: int = Field(ge=1)
    members: tuple[MisvSourceInventoryMember, ...]

    @model_validator(mode="after")
    def validate_members(self) -> Self:
        ordered = tuple(sorted(self.members, key=lambda member: member.path.casefold()))
        paths = [member.path.casefold() for member in ordered]
        if len(paths) != len(set(paths)):
            raise ValueError("source inventory member paths must be unique")
        if self.member_count != len(ordered):
            raise ValueError("source inventory member count does not match members")
        if self.xsd_member_count != sum(member.path.casefold().endswith(".xsd") for member in ordered):
            raise ValueError("source inventory XSD count does not match members")
        object.__setattr__(self, "members", ordered)
        return self


class MisvReleaseManifest(_Model):
    """Deterministic metadata for one locally inspected MISV release."""

    schema_version: str = "misv_release_manifest.v1"
    release_id: str
    misv_version: str
    effective_date: date | None = None
    release_date: date | None = None
    release_date_source: str | None = None
    inspected_at: datetime
    source_reference: str
    source_channel: str
    archive_filename: str
    archive_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    authority_status: Literal[
        "authoritative_verified",
        "owner_attested_official",
        "publisher_claimed",
        "local_unverified",
    ]
    effective_date_status: Literal["verified", "not_checked"] = "not_checked"
    storage_rights_status: Literal["approved_subset", "not_checked"] = "not_checked"
    specialist_approval_status: Literal["approved", "not_checked"] = "not_checked"
    source_inventory_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    workbook_coverage_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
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
        if (self.release_date is None) != (self.release_date_source is None):
            raise ValueError("release date requires an exact source reference")
        object.__setattr__(self, "artifacts", tuple(sorted(self.artifacts, key=lambda item: item.artifact_id)))
        return self


class ManifestVerificationIssue(_Model):
    artifact_id: str
    code: Literal[
        "missing_artifact",
        "checksum_mismatch",
        "source_inventory_mismatch",
        "workbook_coverage_mismatch",
        "archive_digest_mismatch",
    ]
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
    accepted_fixture_count: int = Field(default=0, ge=0)
    rejected_fixture_count: int = Field(default=0, ge=0)
    fixture_corpus_id: str | None = None
    fixture_corpus_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    covered_rule_families: tuple[str, ...] = ()
    rule_coverage_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    passed: bool

    @model_validator(mode="after")
    def validate_result(self) -> Self:
        fixture_coverage = True
        if self.gate_id == "fixtures":
            fixture_coverage = (
                self.accepted_fixture_count > 0
                and self.rejected_fixture_count > 0
                and self.checked_count >= self.accepted_fixture_count + self.rejected_fixture_count
                and bool(self.fixture_corpus_id)
                and self.fixture_corpus_sha256 is not None
            )
        elif (
            self.accepted_fixture_count
            or self.rejected_fixture_count
            or self.fixture_corpus_id is not None
            or self.fixture_corpus_sha256 is not None
        ):
            raise ValueError("fixture corpus evidence is only valid for the fixtures gate")

        conformance_coverage = True
        if self.gate_id == "conformance":
            conformance_coverage = set(REQUIRED_BG415A_RULE_FAMILIES) <= set(
                self.covered_rule_families
            ) and self.checked_count >= len(REQUIRED_BG415A_RULE_FAMILIES) and self.rule_coverage_sha256 is not None
        elif self.covered_rule_families or self.rule_coverage_sha256 is not None:
            raise ValueError("rule-family coverage is only valid for the conformance gate")

        expected = (
            self.checked_count > 0
            and self.failed_count == 0
            and self.blocking_not_checked_count == 0
            and fixture_coverage
            and conformance_coverage
        )
        if self.passed != expected:
            raise ValueError("promotion gate pass state does not match its counts")
        object.__setattr__(self, "covered_rule_families", tuple(sorted(set(self.covered_rule_families))))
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
    specialist_jurisdiction: Literal["BG", "not_checked"] = "not_checked"
    specialist_rule_coverage_status: Literal["approved", "not_checked"] = "not_checked"
    approved_manifest_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    approved_rule_coverage_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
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
    conformance_gate = supplied.get("conformance")
    approved_coverage = (
        conformance_gate.report.rule_coverage_sha256 if conformance_gate is not None else None
    )
    specialist_bound = (
        bool(evidence.specialist_approval_id)
        and evidence.approved_manifest_sha256 == manifest_digest
        and evidence.approved_rule_coverage_sha256 == approved_coverage
        and evidence.approved_rule_coverage_sha256 == manifest.workbook_coverage_sha256
        and approved_coverage is not None
    )
    gates.update(
        {
            "specialist": specialist_bound and manifest.specialist_approval_status == "approved",
            "specialist_jurisdiction": evidence.specialist_jurisdiction == "BG",
            "specialist_rule_coverage": evidence.specialist_rule_coverage_status == "approved",
            "manifest_specialist_status": manifest.specialist_approval_status == "approved",
            "effective_date": manifest.effective_date_status == "verified",
            "authority": manifest.authority_status == "authoritative_verified",
            "required_artifacts": _required_release_artifacts_ready(manifest),
            "retention": _required_release_retention_ready(manifest),
            "workbook_coverage_binding": (
                manifest.workbook_coverage_sha256 is not None
                and approved_coverage == manifest.workbook_coverage_sha256
            ),
        }
    )
    failed = tuple(name for name, passed in gates.items() if not passed)
    return ReleasePromotionDecision(
        release_id=manifest.release_id,
        can_activate=not failed,
        failed_gates=failed,
        rollback_release_id=evidence.rollback_release_id,
    )


def _required_release_artifacts_ready(manifest: MisvReleaseManifest) -> bool:
    return all(
        any(
            artifact.artifact_id in artifact_ids
            and artifact.availability in {ArtifactAvailability.AVAILABLE, ArtifactAvailability.REFERENCED}
            and artifact.source_status == "inspected"
            and artifact.sha256 is not None
            for artifact in manifest.artifacts
        )
        for artifact_ids in REQUIRED_MISV_RELEASE_ARTIFACT_FAMILIES.values()
    )


def _required_release_retention_ready(manifest: MisvReleaseManifest) -> bool:
    if manifest.storage_rights_status != "approved_subset":
        return False
    for artifact_ids in REQUIRED_MISV_RELEASE_ARTIFACT_FAMILIES.values():
        retained = next(
            (
                artifact
                for artifact in manifest.artifacts
                if artifact.artifact_id in artifact_ids
                and artifact.availability in {ArtifactAvailability.AVAILABLE, ArtifactAvailability.REFERENCED}
            ),
            None,
        )
        if retained is None:
            return False
        if retained.availability is ArtifactAvailability.REFERENCED and (
            retained.retention_status != "approved"
            or not retained.retention_policy_id
            or not retained.external_reference
        ):
            return False
    return True


def load_misv_release_manifest(path: str | Path) -> MisvReleaseManifest:
    """Load a manifest deterministically without network or authority inference."""

    return MisvReleaseManifest.model_validate_json(Path(path).read_text(encoding="utf-8"))


def _matches_pinned_artifact_checksum(path: Path, expected_sha256: str) -> bool:
    """Accept a pinned JSON artifact after a checkout-only CRLF conversion."""

    payload = path.read_bytes()
    if hashlib.sha256(payload).hexdigest() == expected_sha256:
        return True
    if path.suffix.casefold() != ".json":
        return False
    return hashlib.sha256(payload.replace(b"\r\n", b"\n")).hexdigest() == expected_sha256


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
        if not _matches_pinned_artifact_checksum(path, artifact.sha256):
            issues.append(
                ManifestVerificationIssue(
                    artifact_id=artifact.artifact_id,
                    code="checksum_mismatch",
                    message="Pinned local artifact checksum does not match.",
                )
            )
    archive_artifact = next(
        (artifact for artifact in manifest.artifacts if artifact.artifact_id == "release-archive"),
        None,
    )
    if archive_artifact is not None and archive_artifact.sha256 != manifest.archive_sha256:
        issues.append(
            ManifestVerificationIssue(
                artifact_id="release-archive",
                code="archive_digest_mismatch",
                message="Release archive artifact does not match the manifest archive checksum.",
            )
        )
    coverage_artifact = next(
        (
            artifact
            for artifact in manifest.artifacts
            if artifact.artifact_id == "workbook-coverage-catalog"
        ),
        None,
    )
    if manifest.workbook_coverage_sha256 is not None:
        if (
            coverage_artifact is None
            or coverage_artifact.availability is not ArtifactAvailability.AVAILABLE
            or coverage_artifact.relative_path is None
        ):
            issues.append(
                ManifestVerificationIssue(
                    artifact_id="workbook-coverage-catalog",
                    code="workbook_coverage_mismatch",
                    message="Selected release workbook coverage catalog is not locally available.",
                )
            )
        else:
            coverage_path = (root / coverage_artifact.relative_path).resolve()
            try:
                coverage_catalog = load_bg415a_workbook_catalog(coverage_path)
            except (OSError, ValueError):
                coverage_catalog = None
            if (
                coverage_catalog is None
                or workbook_coverage_sha256(coverage_catalog)
                != manifest.workbook_coverage_sha256
                or coverage_catalog.misv_release_id != manifest.release_id
            ):
                issues.append(
                    ManifestVerificationIssue(
                        artifact_id="workbook-coverage-catalog",
                        code="workbook_coverage_mismatch",
                        message="Workbook coverage is not bound to the selected MISV release.",
                    )
                )
    if manifest.source_inventory_sha256 is not None:
        inventory_artifact = next(
            (artifact for artifact in manifest.artifacts if artifact.artifact_id == "source-inventory"),
            None,
        )
        if (
            inventory_artifact is None
            or inventory_artifact.availability is not ArtifactAvailability.AVAILABLE
            or inventory_artifact.relative_path is None
        ):
            issues.append(
                ManifestVerificationIssue(
                    artifact_id="source-inventory",
                    code="source_inventory_mismatch",
                    message="Pinned source inventory is not locally available.",
                )
            )
        else:
            inventory_path = (root / inventory_artifact.relative_path).resolve()
            try:
                inventory = load_misv_source_inventory(inventory_path)
            except (OSError, ValueError):
                inventory = None
            if (
                inventory is None
                or misv_source_inventory_sha256(inventory) != manifest.source_inventory_sha256
                or inventory.release_id != manifest.release_id
                or inventory.archive_filename != manifest.archive_filename
                or inventory.archive_sha256 != manifest.archive_sha256
            ):
                issues.append(
                    ManifestVerificationIssue(
                        artifact_id="source-inventory",
                        code="source_inventory_mismatch",
                        message="Source inventory is not bound to the exact release manifest.",
                    )
                )
            else:
                members = {member.path: member for member in inventory.members}
                for artifact in manifest.artifacts:
                    member_path = artifact.source_inventory_member_path
                    if member_path is None:
                        continue
                    member = members.get(member_path)
                    if member is None or member.sha256 != artifact.sha256:
                        issues.append(
                            ManifestVerificationIssue(
                                artifact_id=artifact.artifact_id,
                                code="source_inventory_mismatch",
                                message="Artifact fingerprint does not match the source inventory.",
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


def load_misv_source_inventory(path: str | Path) -> MisvSourceInventory:
    """Load exact release-archive member metadata without retaining raw source files."""

    return MisvSourceInventory.model_validate_json(Path(path).read_text(encoding="utf-8"))


def misv_source_inventory_sha256(inventory: MisvSourceInventory) -> str:
    """Return the canonical content address of one source inventory."""

    payload = json.dumps(
        inventory.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


__all__ = [
    "REQUIRED_MISV_RELEASE_ARTIFACT_FAMILIES",
    "ArtifactAvailability",
    "ManifestVerificationIssue",
    "ManifestVerificationResult",
    "MisvArtifactRecord",
    "MisvReleaseActivationStore",
    "MisvReleaseManifest",
    "MisvSourceInventory",
    "MisvSourceInventoryMember",
    "PromotionGateRecord",
    "PromotionGateReport",
    "ReleaseActivationEvent",
    "ReleasePromotionDecision",
    "ReleasePromotionEvidence",
    "evaluate_release_promotion",
    "load_misv_release_manifest",
    "load_misv_source_inventory",
    "misv_release_manifest_sha256",
    "misv_source_inventory_sha256",
    "verify_misv_release_manifest",
]
