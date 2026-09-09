"""Immutable reviewed packet snapshots and deterministic artifact invalidation."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime  # noqa: TC003 - resolved by Pydantic at runtime
from enum import StrEnum
from typing import Literal, Self, TypeVar

from pydantic import BaseModel, ConfigDict, Field, model_validator

from customs_assistant.batch.document_intelligence.entity_graph import (  # noqa: TC001
    ChargeAllocationResult,
    EntityConflict,
    EntityGraphLink,
    GraphEntity,
)
from customs_assistant.batch.document_intelligence.review_commands import ReviewedGoodsRow  # noqa: TC001
from customs_assistant.batch.line_set_integrity import LineSetSnapshot  # noqa: TC001


class _SnapshotModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


_Key = TypeVar("_Key")
_Value = TypeVar("_Value")


class _FrozenDict(dict[_Key, _Value]):
    """Dictionary-compatible immutable mapping for persisted snapshot contracts."""

    def _immutable(self, *_args: object, **_kwargs: object) -> None:
        raise TypeError("reviewed snapshot mappings are immutable")

    __setitem__ = _immutable  # type: ignore[assignment]
    __delitem__ = _immutable  # type: ignore[assignment]
    clear = _immutable  # type: ignore[assignment]
    pop = _immutable  # type: ignore[assignment]
    popitem = _immutable  # type: ignore[assignment]
    setdefault = _immutable  # type: ignore[assignment]
    update = _immutable  # type: ignore[assignment]

    def __copy__(self) -> _FrozenDict[_Key, _Value]:
        return self

    def __deepcopy__(self, _memo: dict[int, object]) -> _FrozenDict[_Key, _Value]:
        return self


def _frozen_mapping(values: dict[_Key, _Value]) -> _FrozenDict[_Key, _Value]:
    return _FrozenDict(values)


class SnapshotIssue(_SnapshotModel):
    """Review issue captured exactly as it existed at one packet revision."""

    issue_id: str
    severity: Literal["warning", "blocking"]
    resolved: bool = False


class ReviewedDocumentRole(_SnapshotModel):
    """Document type bound to an immutable upload or segment identifier."""

    document_id: str = Field(min_length=1)
    document_type: str = Field(min_length=1)


class ReviewedDocumentInclusionDecision(_SnapshotModel):
    """Latest reviewer inclusion decision for one immutable document or segment."""

    schema_version: Literal["reviewed_document_inclusion.v1"] = "reviewed_document_inclusion.v1"
    document_id: str = Field(min_length=1)
    included: bool
    actor_id: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    command_id: str = Field(min_length=1)


class OriginUnknownDecision(_SnapshotModel):
    """An explicit packet-default origin decision without a country value."""

    schema_version: Literal["origin_unknown_decision.v1"] = "origin_unknown_decision.v1"
    field_key: Literal["country.origin_country"] = "country.origin_country"
    scope: Literal["packet_default"] = "packet_default"
    actor_id: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    command_id: str = Field(min_length=1)


class ReviewedOcrExcludedRow(_SnapshotModel):
    """One reviewer-excluded candidate bound to immutable OCR observations."""

    line_id: str = Field(min_length=1)
    source_candidate_id: str = Field(min_length=1)
    observation_ids: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_observations(self) -> Self:
        """Reject ambiguous duplicate source observations."""

        if len(self.observation_ids) != len(set(self.observation_ids)):
            raise ValueError("excluded OCR row observation IDs must be unique")
        return self


class ReviewedOcrDraftProjection(_SnapshotModel):
    """Source-bound projection of one exact durable OCR review draft revision."""

    schema_version: Literal["reviewed_ocr_draft_projection.v1"] = (
        "reviewed_ocr_draft_projection.v1"
    )
    draft_id: str = Field(min_length=1)
    draft_revision: int = Field(ge=0)
    document_id: str = Field(min_length=1)
    base_artifact_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    included_source_candidate_ids: tuple[str, ...] = ()
    excluded_rows: tuple[ReviewedOcrExcludedRow, ...] = ()
    reviewed_values: dict[str, str] = Field(default_factory=dict)
    confirmed_field_keys: tuple[str, ...] = ()
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def validate_projection(self) -> Self:
        """Reject ambiguous dispositions and a forged projection digest."""

        included = self.included_source_candidate_ids
        excluded = tuple(item.source_candidate_id for item in self.excluded_rows)
        if len(included) != len(set(included)) or len(excluded) != len(set(excluded)):
            raise ValueError("OCR review candidate dispositions must be unique")
        if set(included) & set(excluded):
            raise ValueError("OCR review candidates cannot be included and excluded")
        if len(self.confirmed_field_keys) != len(set(self.confirmed_field_keys)):
            raise ValueError("OCR review confirmed field keys must be unique")
        if any(not key for key in self.reviewed_values):
            raise ValueError("OCR review value keys must be non-empty")
        if self.content_sha256 != _reviewed_ocr_projection_hash(self):
            raise ValueError("OCR review projection content hash mismatch")
        object.__setattr__(self, "reviewed_values", _frozen_mapping(self.reviewed_values))
        return self

    @classmethod
    def build(
        cls,
        *,
        draft_id: str,
        draft_revision: int,
        document_id: str,
        base_artifact_id: str,
        included_source_candidate_ids: tuple[str, ...],
        excluded_rows: tuple[ReviewedOcrExcludedRow, ...],
        reviewed_values: dict[str, str],
        confirmed_field_keys: tuple[str, ...],
    ) -> Self:
        """Build a deterministic projection digest from reviewer dispositions."""

        provisional = cls.model_construct(
            schema_version="reviewed_ocr_draft_projection.v1",
            draft_id=draft_id,
            draft_revision=draft_revision,
            document_id=document_id,
            base_artifact_id=base_artifact_id,
            included_source_candidate_ids=included_source_candidate_ids,
            excluded_rows=excluded_rows,
            reviewed_values=dict(sorted(reviewed_values.items())),
            confirmed_field_keys=confirmed_field_keys,
            content_sha256="0" * 64,
        )
        return cls.model_validate(
            provisional.model_copy(
                update={"content_sha256": _reviewed_ocr_projection_hash(provisional)}
            )
        )


class ReviewedPacketSnapshot(_SnapshotModel):
    """Immutable, content-addressed projection of reviewed packet evidence."""

    schema_version: Literal[
        "reviewed_packet_snapshot.v1",
        "reviewed_packet_snapshot.v2",
        "reviewed_packet_snapshot.v3",
        "reviewed_packet_snapshot.v4",
        "reviewed_packet_snapshot.v5",
    ] = "reviewed_packet_snapshot.v1"
    snapshot_id: str
    packet_id: str
    owner_id: str
    revision: int = Field(ge=0)
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    base_artifact_hashes: dict[str, str]
    command_log_position: int = Field(ge=0)
    reviewed_values: dict[str, str] = Field(default_factory=dict)
    reviewed_rows: tuple[ReviewedGoodsRow, ...] = ()
    line_set_snapshot: LineSetSnapshot | None = None
    reviewed_entities: tuple[GraphEntity, ...] = ()
    reviewed_links: tuple[EntityGraphLink, ...] = ()
    reviewed_charge_allocations: tuple[ChargeAllocationResult, ...] = ()
    reviewed_conflicts: tuple[EntityConflict, ...] = ()
    reviewed_conflict_field_keys: tuple[str, ...] = ()
    reviewed_document_roles: tuple[ReviewedDocumentRole, ...] = ()
    reviewed_document_inclusions: tuple[ReviewedDocumentInclusionDecision, ...] = ()
    reviewed_missing_information: tuple[str, ...] = ()
    reviewed_ocr_draft: ReviewedOcrDraftProjection | None = None
    origin_unknown_decision: OriginUnknownDecision | None = None
    issues: tuple[SnapshotIssue, ...] = ()
    schema_versions: dict[str, str] = Field(default_factory=dict)
    actor_id: str
    created_at: datetime

    @model_validator(mode="after")
    def validate_content_hash(self) -> Self:
        if self.schema_version == "reviewed_packet_snapshot.v1" and self.reviewed_charge_allocations:
            raise ValueError("reviewed_packet_snapshot.v1 cannot contain reviewed charge allocations")
        if self.schema_version == "reviewed_packet_snapshot.v1" and (
            self.reviewed_entities
            or self.reviewed_conflicts
            or self.reviewed_conflict_field_keys
            or self.reviewed_document_roles
            or self.reviewed_document_inclusions
            or self.reviewed_missing_information
        ):
            raise ValueError("reviewed_packet_snapshot.v1 cannot contain reviewed graph evidence")
        if self.reviewed_ocr_draft is not None and self.schema_version not in {
            "reviewed_packet_snapshot.v3",
            "reviewed_packet_snapshot.v4",
            "reviewed_packet_snapshot.v5",
        }:
            raise ValueError("reviewed OCR draft projections require snapshot schema v3")
        if (
            self.reviewed_document_inclusions
            and self.schema_version != "reviewed_packet_snapshot.v5"
        ):
            raise ValueError("reviewed document inclusion decisions require snapshot schema v5")
        inclusion_document_ids = [item.document_id for item in self.reviewed_document_inclusions]
        if len(inclusion_document_ids) != len(set(inclusion_document_ids)):
            raise ValueError("reviewed document inclusion decisions must have unique document IDs")
        if self.content_sha256 != _snapshot_content_hash(self):
            raise ValueError("snapshot content hash does not match reviewed content")
        object.__setattr__(self, "base_artifact_hashes", _frozen_mapping(self.base_artifact_hashes))
        object.__setattr__(self, "reviewed_values", _frozen_mapping(self.reviewed_values))
        object.__setattr__(self, "schema_versions", _frozen_mapping(self.schema_versions))
        return self

    @classmethod
    def build(
        cls,
        *,
        snapshot_id: str,
        packet_id: str,
        owner_id: str,
        revision: int,
        base_artifact_hashes: dict[str, str],
        command_log_position: int,
        reviewed_values: dict[str, str],
        actor_id: str,
        created_at: datetime,
        reviewed_rows: tuple[ReviewedGoodsRow, ...] = (),
        line_set_snapshot: LineSetSnapshot | None = None,
        reviewed_entities: tuple[GraphEntity, ...] = (),
        reviewed_links: tuple[EntityGraphLink, ...] = (),
        reviewed_charge_allocations: tuple[ChargeAllocationResult, ...] = (),
        reviewed_conflicts: tuple[EntityConflict, ...] = (),
        reviewed_conflict_field_keys: tuple[str, ...] = (),
        reviewed_document_roles: tuple[ReviewedDocumentRole, ...] = (),
        reviewed_document_inclusions: tuple[ReviewedDocumentInclusionDecision, ...] = (),
        reviewed_missing_information: tuple[str, ...] = (),
        reviewed_ocr_draft: ReviewedOcrDraftProjection | None = None,
        origin_unknown_decision: OriginUnknownDecision | None = None,
        issues: tuple[SnapshotIssue, ...] = (),
        schema_versions: dict[str, str] | None = None,
    ) -> Self:
        """Build a snapshot with a deterministic hash over substantive content."""

        versions = schema_versions or {}
        provisional = cls.model_construct(
            schema_version=(
                "reviewed_packet_snapshot.v5"
                if reviewed_document_inclusions
                else "reviewed_packet_snapshot.v4"
                if origin_unknown_decision is not None
                else "reviewed_packet_snapshot.v3"
                if reviewed_ocr_draft is not None
                else "reviewed_packet_snapshot.v2"
                if (
                    reviewed_entities
                    or reviewed_charge_allocations
                    or reviewed_conflicts
                    or reviewed_conflict_field_keys
                    or reviewed_document_roles
                    or reviewed_missing_information
                )
                else "reviewed_packet_snapshot.v1"
            ),
            snapshot_id=snapshot_id,
            packet_id=packet_id,
            owner_id=owner_id,
            revision=revision,
            content_sha256="0" * 64,
            base_artifact_hashes=dict(sorted(base_artifact_hashes.items())),
            command_log_position=command_log_position,
            reviewed_values=dict(sorted(reviewed_values.items())),
            reviewed_rows=tuple(sorted(reviewed_rows, key=lambda row: row.line_id)),
            line_set_snapshot=line_set_snapshot,
            reviewed_entities=tuple(sorted(reviewed_entities, key=lambda entity: entity.entity_id)),
            reviewed_links=tuple(sorted(reviewed_links, key=lambda link: link.link_id)),
            reviewed_charge_allocations=tuple(
                sorted(
                    reviewed_charge_allocations,
                    key=lambda allocation: (
                        allocation.charge_entity_id,
                        allocation.field_key,
                    ),
                )
            ),
            reviewed_conflicts=tuple(sorted(reviewed_conflicts, key=lambda conflict: conflict.conflict_id)),
            reviewed_conflict_field_keys=tuple(sorted(set(reviewed_conflict_field_keys))),
            reviewed_document_roles=tuple(
                sorted(
                    set(reviewed_document_roles),
                    key=lambda role: (role.document_id, role.document_type),
                )
            ),
            reviewed_document_inclusions=tuple(
                sorted(
                    reviewed_document_inclusions,
                    key=lambda decision: decision.document_id,
                )
            ),
            reviewed_missing_information=tuple(sorted(set(reviewed_missing_information))),
            reviewed_ocr_draft=reviewed_ocr_draft,
            origin_unknown_decision=origin_unknown_decision,
            issues=tuple(sorted(issues, key=lambda issue: issue.issue_id)),
            schema_versions=dict(sorted(versions.items())),
            actor_id=actor_id,
            created_at=created_at,
        )
        return cls.model_validate(
            provisional.model_copy(update={"content_sha256": _snapshot_content_hash(provisional)})
        )

    @property
    def unresolved_blocking_issue_ids(self) -> tuple[str, ...]:
        """Return stable IDs for unresolved blockers in deterministic order."""

        return tuple(item.issue_id for item in self.issues if item.severity == "blocking" and not item.resolved)


class ApprovedPacketSnapshot(_SnapshotModel):
    """Approval bound to an exact reviewed snapshot and content hash."""

    schema_version: str = "approved_packet_snapshot.v1"
    approval_id: str
    snapshot_id: str
    snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    packet_id: str
    owner_id: str
    actor_id: str
    scope: str = "packet"
    reason: str = Field(min_length=1)
    approved_at: datetime
    superseded: bool = False
    superseded_reason: str | None = None


class SnapshotAuditEvent(_SnapshotModel):
    """Attributable approval, reopen, or supersession event."""

    event_id: str
    action: Literal["approve", "reopen", "supersede"]
    snapshot_id: str
    actor_id: str
    reason: str
    occurred_at: datetime


class PacketSnapshotLedger(_SnapshotModel):
    """Append-only packet snapshot and approval history."""

    schema_version: str = "packet_snapshot_ledger.v1"
    packet_id: str
    owner_id: str
    snapshots: tuple[ReviewedPacketSnapshot, ...] = ()
    approvals: tuple[ApprovedPacketSnapshot, ...] = ()
    audit_events: tuple[SnapshotAuditEvent, ...] = ()

    @classmethod
    def empty(cls, *, packet_id: str, owner_id: str) -> Self:
        """Create an empty ledger for one owner-scoped packet."""

        return cls(packet_id=packet_id, owner_id=owner_id)

    @property
    def current_snapshot(self) -> ReviewedPacketSnapshot:
        """Return the latest immutable revision."""

        if not self.snapshots:
            raise ValueError("snapshot ledger is empty")
        return self.snapshots[-1]

    @property
    def active_approval(self) -> ApprovedPacketSnapshot | None:
        """Return the active approval for the current revision, if one exists."""

        if not self.snapshots:
            return None
        current = self.current_snapshot
        return next(
            (
                item
                for item in reversed(self.approvals)
                if not item.superseded
                and item.snapshot_id == current.snapshot_id
                and item.snapshot_sha256 == current.content_sha256
            ),
            None,
        )

    def add_snapshot(self, snapshot: ReviewedPacketSnapshot) -> Self:
        """Append the next revision and supersede prior active approvals."""

        self._authorize(snapshot.packet_id, snapshot.owner_id)
        expected_revision = len(self.snapshots)
        if snapshot.revision != expected_revision:
            raise ValueError(f"snapshot revision must be {expected_revision}")
        approvals = tuple(
            item.model_copy(update={"superseded": True, "superseded_reason": "new_packet_revision"})
            if not item.superseded
            else item
            for item in self.approvals
        )
        return self.model_copy(update={"snapshots": (*self.snapshots, snapshot), "approvals": approvals})

    def approve(
        self,
        *,
        snapshot_id: str,
        expected_sha256: str,
        actor_id: str,
        owner_id: str,
        reason: str,
        approved_at: datetime,
        scope: str = "packet",
    ) -> Self:
        """Approve only the current, unchanged, blocker-free revision."""

        self._authorize(self.packet_id, owner_id)
        snapshot = self.current_snapshot
        if snapshot.snapshot_id != snapshot_id or snapshot.content_sha256 != expected_sha256:
            raise ValueError("snapshot ID or hash changed")
        if snapshot.unresolved_blocking_issue_ids:
            raise ValueError("snapshot has unresolved blocking issues")
        if any(item.snapshot_id == snapshot_id and not item.superseded for item in self.approvals):
            raise ValueError("snapshot is already approved")
        approval = ApprovedPacketSnapshot(
            approval_id=f"approval:{snapshot_id}:{len(self.approvals)}",
            snapshot_id=snapshot_id,
            snapshot_sha256=expected_sha256,
            packet_id=self.packet_id,
            owner_id=self.owner_id,
            actor_id=actor_id,
            scope=scope,
            reason=reason,
            approved_at=approved_at,
        )
        event = SnapshotAuditEvent(
            event_id=f"audit:approve:{snapshot_id}:{len(self.audit_events)}",
            action="approve",
            snapshot_id=snapshot_id,
            actor_id=actor_id,
            reason=reason,
            occurred_at=approved_at,
        )
        return self.model_copy(
            update={"approvals": (*self.approvals, approval), "audit_events": (*self.audit_events, event)}
        )

    def reopen(
        self,
        *,
        snapshot_id: str,
        actor_id: str,
        owner_id: str,
        reason: str,
        reopened_at: datetime,
    ) -> Self:
        """Supersede an active approval and retain a reopen audit event."""

        self._authorize(self.packet_id, owner_id)
        found = False
        approvals: list[ApprovedPacketSnapshot] = []
        for item in self.approvals:
            if item.snapshot_id == snapshot_id and not item.superseded:
                found = True
                approvals.append(item.model_copy(update={"superseded": True, "superseded_reason": reason}))
            else:
                approvals.append(item)
        if not found:
            raise ValueError("snapshot has no active approval")
        event = SnapshotAuditEvent(
            event_id=f"audit:reopen:{snapshot_id}:{len(self.audit_events)}",
            action="reopen",
            snapshot_id=snapshot_id,
            actor_id=actor_id,
            reason=reason,
            occurred_at=reopened_at,
        )
        return self.model_copy(update={"approvals": tuple(approvals), "audit_events": (*self.audit_events, event)})

    def _authorize(self, packet_id: str, owner_id: str) -> None:
        if packet_id != self.packet_id or owner_id != self.owner_id:
            raise PermissionError("packet snapshot is not accessible")


class DerivedArtifactKind(StrEnum):
    DECLARATION_LINES = "declaration_lines"
    CLASSIFICATION = "classification"
    ORIGIN = "origin"
    VALUATION = "valuation"
    TARIC_NTM = "taric_ntm"
    DUTY = "duty"
    READINESS = "readiness"
    XML = "xml"


class DerivedArtifact(_SnapshotModel):
    """Versioned downstream result bound to exact reviewed input."""

    artifact_id: str
    kind: DerivedArtifactKind
    input_snapshot_id: str
    input_snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    dependency_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    algorithm_version: str
    config_version: str = "default"
    stale: bool = False
    stale_reason: str | None = None

    def is_current(self, *, snapshot_id: str, snapshot_sha256: str, dependency_sha256: str | None = None) -> bool:
        """Return whether this artifact is safe for current workflow use."""

        return (
            not self.stale
            and self.input_snapshot_id == snapshot_id
            and self.input_snapshot_sha256 == snapshot_sha256
            and (dependency_sha256 is None or self.dependency_sha256 == dependency_sha256)
        )


class InvalidationResult(_SnapshotModel):
    """Deterministic stale/current partition after reviewed input changes."""

    changed_field_keys: tuple[str, ...]
    stale_artifacts: tuple[DerivedArtifact, ...]
    reusable_artifacts: tuple[DerivedArtifact, ...]


_DEPENDENCIES: dict[str, frozenset[DerivedArtifactKind]] = {
    "document.": frozenset(set(DerivedArtifactKind)),
    "goods.description": frozenset(
        {
            DerivedArtifactKind.DECLARATION_LINES,
            DerivedArtifactKind.CLASSIFICATION,
            DerivedArtifactKind.TARIC_NTM,
            DerivedArtifactKind.DUTY,
            DerivedArtifactKind.READINESS,
            DerivedArtifactKind.XML,
        }
    ),
    "goods.identity": frozenset(set(DerivedArtifactKind)),
    "goods.amount": frozenset(
        {
            DerivedArtifactKind.DECLARATION_LINES,
            DerivedArtifactKind.VALUATION,
            DerivedArtifactKind.DUTY,
            DerivedArtifactKind.READINESS,
            DerivedArtifactKind.XML,
        }
    ),
    "origin.": frozenset(
        {
            DerivedArtifactKind.ORIGIN,
            DerivedArtifactKind.TARIC_NTM,
            DerivedArtifactKind.DUTY,
            DerivedArtifactKind.READINESS,
            DerivedArtifactKind.XML,
        }
    ),
    "valuation.": frozenset(
        {
            DerivedArtifactKind.VALUATION,
            DerivedArtifactKind.DUTY,
            DerivedArtifactKind.READINESS,
            DerivedArtifactKind.XML,
        }
    ),
    "invoice.price": frozenset(
        {
            DerivedArtifactKind.VALUATION,
            DerivedArtifactKind.DUTY,
            DerivedArtifactKind.READINESS,
            DerivedArtifactKind.XML,
        }
    ),
    "invoice.goods_value": frozenset(
        {
            DerivedArtifactKind.VALUATION,
            DerivedArtifactKind.DUTY,
            DerivedArtifactKind.READINESS,
            DerivedArtifactKind.XML,
        }
    ),
    "invoice.total_amount": frozenset(
        {
            DerivedArtifactKind.VALUATION,
            DerivedArtifactKind.DUTY,
            DerivedArtifactKind.READINESS,
            DerivedArtifactKind.XML,
        }
    ),
    "currency.transaction_currency": frozenset(
        {
            DerivedArtifactKind.VALUATION,
            DerivedArtifactKind.DUTY,
            DerivedArtifactKind.READINESS,
            DerivedArtifactKind.XML,
        }
    ),
    "invoice.incoterm": frozenset(
        {
            DerivedArtifactKind.VALUATION,
            DerivedArtifactKind.DUTY,
            DerivedArtifactKind.READINESS,
            DerivedArtifactKind.XML,
        }
    ),
    "incoterm.code": frozenset(
        {
            DerivedArtifactKind.VALUATION,
            DerivedArtifactKind.DUTY,
            DerivedArtifactKind.READINESS,
            DerivedArtifactKind.XML,
        }
    ),
    "country.origin_country": frozenset(
        {
            DerivedArtifactKind.ORIGIN,
            DerivedArtifactKind.TARIC_NTM,
            DerivedArtifactKind.DUTY,
            DerivedArtifactKind.READINESS,
            DerivedArtifactKind.XML,
        }
    ),
    "link.classification": frozenset(
        {
            DerivedArtifactKind.CLASSIFICATION,
            DerivedArtifactKind.TARIC_NTM,
            DerivedArtifactKind.DUTY,
            DerivedArtifactKind.READINESS,
            DerivedArtifactKind.XML,
        }
    ),
    "link.origin": frozenset(
        {
            DerivedArtifactKind.ORIGIN,
            DerivedArtifactKind.TARIC_NTM,
            DerivedArtifactKind.DUTY,
            DerivedArtifactKind.READINESS,
            DerivedArtifactKind.XML,
        }
    ),
    "link.valuation": frozenset(
        {
            DerivedArtifactKind.VALUATION,
            DerivedArtifactKind.DUTY,
            DerivedArtifactKind.READINESS,
            DerivedArtifactKind.XML,
        }
    ),
    "link.transport": frozenset(
        {
            DerivedArtifactKind.DECLARATION_LINES,
            DerivedArtifactKind.VALUATION,
            DerivedArtifactKind.DUTY,
            DerivedArtifactKind.READINESS,
            DerivedArtifactKind.XML,
        }
    ),
    "link.movement": frozenset(
        {
            DerivedArtifactKind.ORIGIN,
            DerivedArtifactKind.TARIC_NTM,
            DerivedArtifactKind.DUTY,
            DerivedArtifactKind.READINESS,
            DerivedArtifactKind.XML,
        }
    ),
    "link.review_only": frozenset({DerivedArtifactKind.READINESS, DerivedArtifactKind.XML}),
    "link.legacy": frozenset(set(DerivedArtifactKind)),
    "allocation.": frozenset(
        {
            DerivedArtifactKind.VALUATION,
            DerivedArtifactKind.DUTY,
            DerivedArtifactKind.READINESS,
            DerivedArtifactKind.XML,
        }
    ),
    "entity.": frozenset(set(DerivedArtifactKind)),
    "conflict.": frozenset(set(DerivedArtifactKind)),
    "issue.": frozenset({DerivedArtifactKind.READINESS, DerivedArtifactKind.XML}),
    "regulatory.": frozenset(
        {
            DerivedArtifactKind.TARIC_NTM,
            DerivedArtifactKind.DUTY,
            DerivedArtifactKind.READINESS,
            DerivedArtifactKind.XML,
        }
    ),
}


def compute_invalidation(changed_field_keys: set[str], artifacts: tuple[DerivedArtifact, ...]) -> InvalidationResult:
    """Mark only artifacts whose deterministic dependency inputs changed."""

    affected: set[DerivedArtifactKind] = set()
    for field_key in changed_field_keys:
        for prefix, kinds in _DEPENDENCIES.items():
            if field_key.startswith(prefix):
                affected.update(kinds)
    stale: list[DerivedArtifact] = []
    reusable: list[DerivedArtifact] = []
    reason = "reviewed_inputs_changed:" + ",".join(sorted(changed_field_keys))
    for artifact in sorted(artifacts, key=lambda item: (item.kind.value, item.artifact_id)):
        if artifact.kind in affected:
            stale.append(artifact.model_copy(update={"stale": True, "stale_reason": reason}))
        else:
            reusable.append(artifact)
    return InvalidationResult(
        changed_field_keys=tuple(sorted(changed_field_keys)),
        stale_artifacts=tuple(stale),
        reusable_artifacts=tuple(reusable),
    )


def current_artifact(
    kind: DerivedArtifactKind,
    *,
    ledger: PacketSnapshotLedger,
    artifacts: tuple[DerivedArtifact, ...],
    dependency_sha256: str | None = None,
) -> DerivedArtifact | None:
    """Return only an artifact bound to the active approved packet revision."""

    approval = ledger.active_approval
    if approval is None:
        return None
    matches = [
        item
        for item in artifacts
        if item.kind == kind
        and item.is_current(
            snapshot_id=approval.snapshot_id,
            snapshot_sha256=approval.snapshot_sha256,
            dependency_sha256=dependency_sha256,
        )
    ]
    if not matches:
        return None
    return sorted(matches, key=lambda item: item.artifact_id)[-1]


def invalidate_for_snapshot_change(
    previous: ReviewedPacketSnapshot,
    current: ReviewedPacketSnapshot,
    artifacts: tuple[DerivedArtifact, ...],
) -> InvalidationResult:
    """Compare immutable revisions and stale only affected derived artifacts."""

    if previous.packet_id != current.packet_id or previous.owner_id != current.owner_id:
        raise PermissionError("snapshots do not belong to the same owner-scoped packet")
    changed = {
        key
        for key in set(previous.reviewed_values) | set(current.reviewed_values)
        if previous.reviewed_values.get(key) != current.reviewed_values.get(key)
    }
    if previous.base_artifact_hashes != current.base_artifact_hashes:
        changed.add("document.base_artifacts")
    previous_rows = {item.line_id: item for item in previous.reviewed_rows}
    current_rows = {item.line_id: item for item in current.reviewed_rows}
    if set(previous_rows) != set(current_rows):
        changed.add("goods.identity")
    for line_id in set(previous_rows) & set(current_rows):
        before = previous_rows[line_id]
        after = current_rows[line_id]
        if before.description != after.description or before.observation_ids != after.observation_ids:
            changed.add("goods.description")
        if (
            before.quantity != after.quantity
            or before.unit != after.unit
            or before.unit_price != after.unit_price
            or before.line_value != after.line_value
            or before.currency != after.currency
        ):
            changed.add("goods.amount")
        if before.origin_country != after.origin_country:
            changed.add("origin.evidence")
    if previous.reviewed_links != current.reviewed_links:
        changed.update(_changed_link_field_keys(previous.reviewed_links, current.reviewed_links))
    if previous.reviewed_entities != current.reviewed_entities:
        changed.add("entity.graph")
    if previous.reviewed_charge_allocations != current.reviewed_charge_allocations:
        changed.add("allocation.graph")
    if (
        previous.reviewed_conflicts != current.reviewed_conflicts
        or previous.reviewed_conflict_field_keys != current.reviewed_conflict_field_keys
    ):
        changed.add("conflict.graph")
    if previous.reviewed_document_roles != current.reviewed_document_roles:
        changed.add("document.roles")
    if previous.reviewed_document_inclusions != current.reviewed_document_inclusions:
        changed.add("document.inclusion")
    if previous.reviewed_missing_information != current.reviewed_missing_information:
        changed.add("document.missing_information")
    if previous.reviewed_ocr_draft != current.reviewed_ocr_draft:
        changed.add("document.base_artifacts")
    if previous.origin_unknown_decision != current.origin_unknown_decision:
        changed.add("origin.evidence")
    if previous.line_set_snapshot != current.line_set_snapshot:
        changed.add("goods.identity")
    if previous.issues != current.issues:
        changed.add("issue.gate")
    return compute_invalidation(changed, artifacts)


def _snapshot_content_hash(snapshot: ReviewedPacketSnapshot) -> str:
    payload: dict[str, object] = {
        "schema_version": snapshot.schema_version,
        "packet_id": snapshot.packet_id,
        "owner_id": snapshot.owner_id,
        "revision": snapshot.revision,
        "base_artifact_hashes": dict(sorted(snapshot.base_artifact_hashes.items())),
        "command_log_position": snapshot.command_log_position,
        "reviewed_values": dict(sorted(snapshot.reviewed_values.items())),
        "reviewed_rows": [
            item.model_dump(mode="json") for item in sorted(snapshot.reviewed_rows, key=lambda row: row.line_id)
        ],
        "reviewed_links": [
            item.model_dump(mode="json") for item in sorted(snapshot.reviewed_links, key=lambda link: link.link_id)
        ],
        "issues": [item.model_dump(mode="json") for item in sorted(snapshot.issues, key=lambda issue: issue.issue_id)],
        "schema_versions": dict(sorted(snapshot.schema_versions.items())),
    }
    if snapshot.line_set_snapshot is not None:
        payload["line_set_snapshot"] = snapshot.line_set_snapshot.model_dump(mode="json")
    if snapshot.reviewed_entities:
        payload["reviewed_entities"] = [
            item.model_dump(mode="json")
            for item in sorted(
                snapshot.reviewed_entities,
                key=lambda entity: entity.entity_id,
            )
        ]
    if snapshot.reviewed_charge_allocations:
        payload["reviewed_charge_allocations"] = [
            item.model_dump(mode="json")
            for item in sorted(
                snapshot.reviewed_charge_allocations,
                key=lambda allocation: (
                    allocation.charge_entity_id,
                    allocation.field_key,
                ),
            )
        ]
    if snapshot.reviewed_conflicts:
        payload["reviewed_conflicts"] = [
            item.model_dump(mode="json")
            for item in sorted(
                snapshot.reviewed_conflicts,
                key=lambda conflict: conflict.conflict_id,
            )
        ]
    if snapshot.reviewed_conflict_field_keys:
        payload["reviewed_conflict_field_keys"] = sorted(set(snapshot.reviewed_conflict_field_keys))
    if snapshot.reviewed_document_roles:
        payload["reviewed_document_roles"] = [
            item.model_dump(mode="json")
            for item in sorted(
                snapshot.reviewed_document_roles,
                key=lambda role: (role.document_id, role.document_type),
            )
        ]
    if snapshot.reviewed_document_inclusions:
        payload["reviewed_document_inclusions"] = [
            item.model_dump(mode="json")
            for item in sorted(
                snapshot.reviewed_document_inclusions,
                key=lambda decision: decision.document_id,
            )
        ]
    if snapshot.reviewed_missing_information:
        payload["reviewed_missing_information"] = sorted(set(snapshot.reviewed_missing_information))
    if snapshot.reviewed_ocr_draft is not None:
        payload["reviewed_ocr_draft"] = snapshot.reviewed_ocr_draft.model_dump(mode="json")
    if snapshot.origin_unknown_decision is not None:
        payload["origin_unknown_decision"] = snapshot.origin_unknown_decision.model_dump(
            mode="json"
        )
    return _sha256(payload)


def _reviewed_ocr_projection_hash(projection: ReviewedOcrDraftProjection) -> str:
    """Return the content digest for one OCR review projection."""

    return _sha256(
        projection.model_dump(
            mode="json",
            exclude={"content_sha256"},
        )
    )


def _changed_link_field_keys(
    previous: tuple[EntityGraphLink, ...],
    current: tuple[EntityGraphLink, ...],
) -> set[str]:
    """Return domain-scoped invalidation keys for materially changed links."""

    previous_by_id = {item.link_id: item for item in previous}
    current_by_id = {item.link_id: item for item in current}
    supported = {
        "classification",
        "origin",
        "valuation",
        "transport",
        "movement",
        "review_only",
    }
    changed: set[str] = set()
    for link_id in set(previous_by_id) | set(current_by_id):
        before = previous_by_id.get(link_id)
        after = current_by_id.get(link_id)
        if before == after:
            continue
        uses = {use for link in (before, after) if link is not None for use in link.usable_for}
        if not uses or uses - supported:
            changed.add("link.legacy")
            continue
        changed.update(f"link.{use}" for use in uses)
    return changed


def _sha256(payload: dict[str, object]) -> str:
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()
