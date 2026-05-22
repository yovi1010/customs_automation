"""Filing handoff adapter contracts for declaration export packages."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from customs_assistant.core.approval import (
    ApprovalActor,
    ApprovalDecision,
    ApprovalRecord,
    ApprovalState,
    ApprovalTargetType,
    ReviewerRole,
)

if TYPE_CHECKING:
    from customs_assistant.batch.declaration_export import (
        DeclarationExportFile,
        DeclarationExportPackage,
    )

FILING_HANDOFF_SCHEMA_VERSION = "SPR-061.filing_handoff.v1"


class FilingHandoffChannel(StrEnum):
    """Supported filing handoff channel families."""

    BROKER_SOFTWARE = "broker_software"
    CUSTOMS_DECLARATION_SYSTEM = "customs_declaration_system"
    ERP_EXPORT = "erp_export"
    NATIONAL_API = "national_api"
    MANUAL = "manual"


class FilingHandoffIntent(StrEnum):
    """Operational intent for a handoff payload."""

    BROKER_REVIEW = "broker_review"
    DIRECT_FILING = "direct_filing"
    STATUS_SYNC = "status_sync"


class FilingHandoffStatus(StrEnum):
    """Lifecycle states imported from broker or customs filing systems."""

    PREPARED = "prepared"
    SENT_TO_BROKER = "sent_to_broker"
    SENT_TO_CUSTOMS = "sent_to_customs"
    COMMENTS_RECEIVED = "comments_received"
    CORRECTION_REQUESTED = "correction_requested"
    READY_TO_FILE = "ready_to_file"
    FILED = "filed"
    REJECTED = "rejected"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"


class FilingCorrectionStatus(StrEnum):
    """Resolution status for broker or customs correction requests."""

    OPEN = "open"
    RESOLVED = "resolved"
    WAIVED = "waived"


class FilingHandoffFileReference(BaseModel):
    """File reference exposed to a filing handoff adapter.

    Args:
        path: Relative package path for the exported file.
        content_type: MIME-like content type.
        size_bytes: File size in bytes.
        sha256: SHA-256 checksum of the file content.
        required: Whether the target adapter requires this file.

    Raises:
        pydantic.ValidationError: If identifying file fields are blank.
    """

    model_config = ConfigDict(frozen=True)

    path: str
    content_type: str
    size_bytes: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    required: bool = False

    @field_validator("path", "content_type")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("handoff file fields must not be blank")
        return stripped

    @classmethod
    def from_export_file(
        cls,
        export_file: DeclarationExportFile,
        *,
        required: bool = False,
    ) -> FilingHandoffFileReference:
        """Build an adapter file reference from declaration export metadata.

        Args:
            export_file: File metadata from a declaration export package.
            required: Whether the target adapter requires the file.

        Returns:
            Filing handoff file reference with checksum and size metadata.
        """

        return cls(
            path=export_file.path,
            content_type=export_file.content_type,
            size_bytes=export_file.size_bytes,
            sha256=export_file.sha256,
            required=required,
        )


class FilingHandoffAdapterCapability(BaseModel):
    """Capability contract for one broker, ERP, customs, or API adapter.

    Args:
        adapter_id: Stable adapter identifier.
        channel: Filing channel family.
        display_name: Human-readable adapter name.
        supports_package_upload: Whether adapter can receive package files.
        supports_status_import: Whether adapter can import external statuses.
        supports_broker_comments: Whether adapter can sync broker comments.
        supports_correction_loop: Whether adapter can sync correction requests.
        supports_filed_reference_import: Whether adapter can store filed refs.
        required_file_paths: Package file paths required by this adapter.
        notes: Reviewer-facing implementation notes.

    Raises:
        pydantic.ValidationError: If identifiers or required paths are invalid.
    """

    model_config = ConfigDict(frozen=True)

    adapter_id: str
    channel: FilingHandoffChannel
    display_name: str
    supports_package_upload: bool = True
    supports_status_import: bool = True
    supports_broker_comments: bool = True
    supports_correction_loop: bool = True
    supports_filed_reference_import: bool = True
    required_file_paths: tuple[str, ...] = Field(default_factory=tuple)
    notes: str = ""

    @field_validator("adapter_id", "display_name")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("adapter identifiers must not be blank")
        return stripped

    @field_validator("required_file_paths")
    @classmethod
    def _clean_required_file_paths(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(dict.fromkeys(value.strip() for value in values if value.strip()))


class FilingHandoffOutboundPayload(BaseModel):
    """Outbound package metadata prepared for a filing adapter.

    Args:
        schema_version: Filing handoff schema version.
        handoff_id: Stable handoff identifier.
        declaration_id: Declaration or shipment identifier.
        channel: Handoff channel family.
        adapter_id: Target adapter identifier.
        recipient: Broker, system, or filing endpoint label.
        intent: Operational intent for this payload.
        prepared_at: UTC timestamp when the payload was prepared.
        can_file: Whether the package is ready for direct filing.
        files: Export package file references.
        blockers: Filing blockers or unresolved assumptions.
        evidence_dossier_refs: Evidence dossier references included by path.

    Raises:
        pydantic.ValidationError: If direct filing is requested while blocked.
    """

    schema_version: str = FILING_HANDOFF_SCHEMA_VERSION
    handoff_id: str
    declaration_id: str
    channel: FilingHandoffChannel
    adapter_id: str
    recipient: str
    intent: FilingHandoffIntent
    prepared_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    can_file: bool
    files: tuple[FilingHandoffFileReference, ...] = Field(default_factory=tuple)
    blockers: tuple[str, ...] = Field(default_factory=tuple)
    evidence_dossier_refs: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("handoff_id", "declaration_id", "adapter_id", "recipient")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("handoff payload identifiers must not be blank")
        return stripped

    @field_validator("blockers", "evidence_dossier_refs")
    @classmethod
    def _clean_string_tuple(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(dict.fromkeys(value.strip() for value in values if value.strip()))

    @model_validator(mode="after")
    def _validate_direct_filing_readiness(self) -> Self:
        if self.intent is FilingHandoffIntent.DIRECT_FILING and not self.can_file:
            raise ValueError("direct filing handoff requires a fileable declaration package")
        return self


class FilingHandoffComment(BaseModel):
    """Comment imported from a broker or filing system.

    Args:
        comment_id: Stable external or generated comment identifier.
        author: Source actor label.
        body: Comment text.
        source_system: Originating adapter or external system.
        created_at: UTC timestamp when the comment was created.

    Raises:
        pydantic.ValidationError: If required text fields are blank.
    """

    model_config = ConfigDict(frozen=True)

    comment_id: str
    author: str
    body: str
    source_system: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_validator("comment_id", "author", "body", "source_system")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("handoff comment fields must not be blank")
        return stripped


class FilingCorrectionRequest(BaseModel):
    """Correction request imported from a broker or customs filing flow.

    Args:
        correction_id: Stable correction identifier.
        field_id: EUCDM or internal field identifier needing correction.
        reason: Reviewer-facing correction reason.
        requested_by: External actor or system requesting the correction.
        status: Current correction resolution status.
        created_at: UTC timestamp when the correction was opened.

    Raises:
        pydantic.ValidationError: If required correction fields are blank.
    """

    model_config = ConfigDict(frozen=True)

    correction_id: str
    field_id: str
    reason: str
    requested_by: str
    status: FilingCorrectionStatus = FilingCorrectionStatus.OPEN
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_validator("correction_id", "field_id", "reason", "requested_by")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("correction request fields must not be blank")
        return stripped


class FilingHandoffStatusUpdate(BaseModel):
    """Imported filing status update from an adapter boundary.

    Args:
        status: Imported filing lifecycle status.
        source_system: Adapter or external system that produced the update.
        external_reference: External handoff, broker, or submission reference.
        raw_status: Raw external status label.
        comments: Broker or filing comments imported with the update.
        correction_requests: Correction requests imported with the update.
        filed_reference: Official or broker filing reference once filed.
        rejection_reason: Reason supplied for rejected or blocked statuses.
        received_at: UTC timestamp when the update was received.

    Raises:
        pydantic.ValidationError: If state-specific metadata is missing.
    """

    status: FilingHandoffStatus
    source_system: str
    external_reference: str | None = None
    raw_status: str = ""
    comments: tuple[FilingHandoffComment, ...] = Field(default_factory=tuple)
    correction_requests: tuple[FilingCorrectionRequest, ...] = Field(default_factory=tuple)
    filed_reference: str | None = None
    rejection_reason: str = ""
    received_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_validator("source_system")
    @classmethod
    def _source_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("source_system must not be blank")
        return stripped

    @field_validator("external_reference", "filed_reference")
    @classmethod
    def _clean_optional_string(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None

    @model_validator(mode="after")
    def _validate_status_metadata(self) -> Self:
        if self.status is FilingHandoffStatus.FILED and not self.filed_reference:
            raise ValueError("filed status updates require filed_reference")
        if (
            self.status in {FilingHandoffStatus.REJECTED, FilingHandoffStatus.BLOCKED}
            and not self.rejection_reason.strip()
            and not self.comments
        ):
            raise ValueError("rejected or blocked handoff updates require a reason or comment")
        if self.status is FilingHandoffStatus.CORRECTION_REQUESTED and not self.correction_requests:
            raise ValueError("correction-requested updates require correction requests")
        return self


class FilingHandoffRecord(BaseModel):
    """Current filing handoff state and imported adapter history.

    Args:
        handoff_id: Stable handoff identifier.
        declaration_id: Declaration or shipment identifier.
        channel: Handoff channel family.
        adapter_id: Target adapter identifier.
        recipient: Broker, system, or filing endpoint label.
        status: Current handoff lifecycle status.
        payload: Original outbound handoff payload.
        external_reference: External broker or submission reference.
        comments: Imported broker or filing comments.
        correction_requests: Imported correction requests.
        filed_reference: Official or broker filed reference.
        rejection_reason: Rejection or blocked reason.
        approval_record: Approval record generated once filing is complete.
        updated_at: UTC timestamp for the current state.
    """

    handoff_id: str
    declaration_id: str
    channel: FilingHandoffChannel
    adapter_id: str
    recipient: str
    status: FilingHandoffStatus = FilingHandoffStatus.PREPARED
    payload: FilingHandoffOutboundPayload
    external_reference: str | None = None
    comments: tuple[FilingHandoffComment, ...] = Field(default_factory=tuple)
    correction_requests: tuple[FilingCorrectionRequest, ...] = Field(default_factory=tuple)
    filed_reference: str | None = None
    rejection_reason: str = ""
    approval_record: ApprovalRecord | None = None
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_validator("handoff_id", "declaration_id", "adapter_id", "recipient")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("handoff record identifiers must not be blank")
        return stripped

    @model_validator(mode="after")
    def _validate_record_identity(self) -> Self:
        if self.payload.handoff_id != self.handoff_id:
            raise ValueError("payload handoff_id must match handoff record")
        if self.payload.declaration_id != self.declaration_id:
            raise ValueError("payload declaration_id must match handoff record")
        if self.status is FilingHandoffStatus.FILED and not self.filed_reference:
            raise ValueError("filed handoff records require filed_reference")
        return self


def build_filing_handoff_payload(
    *,
    package: DeclarationExportPackage,
    capability: FilingHandoffAdapterCapability,
    recipient: str,
    intent: FilingHandoffIntent = FilingHandoffIntent.BROKER_REVIEW,
    handoff_id: str | None = None,
) -> FilingHandoffOutboundPayload:
    """Build an outbound filing handoff payload from a declaration export package.

    Args:
        package: Declaration-ready export package from SPR-060.
        capability: Adapter capability contract for the target system.
        recipient: Broker, system, or endpoint receiving the handoff.
        intent: Operational handoff intent.
        handoff_id: Optional stable handoff identifier.

    Returns:
        Validated outbound filing handoff payload.

    Raises:
        ValueError: If direct filing is requested for a blocked package.
        pydantic.ValidationError: If payload fields are invalid.
    """

    required_paths = set(capability.required_file_paths)
    package_paths = {export_file.path for export_file in package.manifest.files}
    missing_paths = sorted(required_paths - package_paths)
    blockers = _handoff_blockers(package, missing_paths)
    can_file = package.manifest.can_file and not missing_paths
    if intent is FilingHandoffIntent.DIRECT_FILING and not can_file:
        raise ValueError("direct filing handoff requires a fileable declaration package")
    file_refs = tuple(
        FilingHandoffFileReference.from_export_file(
            export_file,
            required=export_file.path in required_paths,
        )
        for export_file in package.manifest.files
    )
    return FilingHandoffOutboundPayload(
        handoff_id=handoff_id or _default_handoff_id(package.manifest.declaration_id, capability),
        declaration_id=package.manifest.declaration_id,
        channel=capability.channel,
        adapter_id=capability.adapter_id,
        recipient=recipient,
        intent=intent,
        can_file=can_file,
        files=file_refs,
        blockers=tuple(blockers),
        evidence_dossier_refs=_evidence_dossier_refs(package),
    )


def prepare_filing_handoff_record(payload: FilingHandoffOutboundPayload) -> FilingHandoffRecord:
    """Create an initial filing handoff record for an outbound payload.

    Args:
        payload: Outbound filing handoff payload to track.

    Returns:
        Filing handoff record in the prepared state.
    """

    return FilingHandoffRecord(
        handoff_id=payload.handoff_id,
        declaration_id=payload.declaration_id,
        channel=payload.channel,
        adapter_id=payload.adapter_id,
        recipient=payload.recipient,
        payload=payload,
    )


def apply_filing_handoff_update(
    record: FilingHandoffRecord,
    update: FilingHandoffStatusUpdate,
    *,
    actor_id: str = "filing-handoff-adapter",
) -> FilingHandoffRecord:
    """Apply an imported status, comment, correction, or filed-reference update.

    Args:
        record: Existing filing handoff record.
        update: Imported adapter status update.
        actor_id: Actor identifier used for filed approval records.

    Returns:
        Updated filing handoff record with merged imported history.

    Raises:
        ValueError: If a filed update cannot create an approval record.
    """

    comments = _merge_comments(record.comments, update.comments)
    correction_requests = _merge_correction_requests(
        record.correction_requests,
        update.correction_requests,
    )
    filed_reference = update.filed_reference or record.filed_reference
    updated_record = record.model_copy(
        update={
            "status": update.status,
            "external_reference": update.external_reference or record.external_reference,
            "comments": comments,
            "correction_requests": correction_requests,
            "filed_reference": filed_reference,
            "rejection_reason": update.rejection_reason.strip() or record.rejection_reason,
            "updated_at": update.received_at,
        }
    )
    if update.status is FilingHandoffStatus.FILED:
        approval_record = build_filing_handoff_approval_record(
            updated_record,
            actor_id=actor_id,
            decided_at=update.received_at,
        )
        updated_record = updated_record.model_copy(update={"approval_record": approval_record})
    return FilingHandoffRecord.model_validate(updated_record)


def build_filing_handoff_approval_record(
    record: FilingHandoffRecord,
    *,
    actor_id: str,
    decided_at: datetime | None = None,
) -> ApprovalRecord:
    """Build an approval record that stores the final filed reference.

    Args:
        record: Filing handoff record with a filed reference.
        actor_id: Filer or adapter actor identifier.
        decided_at: Optional decision timestamp.

    Returns:
        Approval record targeting the filing handoff.

    Raises:
        ValueError: If the handoff has no filed reference.
        pydantic.ValidationError: If approval controls reject the decision.
    """

    if not record.filed_reference:
        raise ValueError("filed handoff approval records require filed_reference")
    final_decided_at = decided_at or record.updated_at
    reviewed_decision = ApprovalDecision(
        decision_id=f"{record.handoff_id}:reviewed",
        target_id=record.handoff_id,
        target_type=ApprovalTargetType.FILING_HANDOFF,
        state=ApprovalState.REVIEWED,
        actor=ApprovalActor(actor_id=actor_id, role=ReviewerRole.COMPLIANCE_MANAGER),
        reason="Filing handoff package and adapter status reviewed.",
        decided_at=final_decided_at,
    )
    approved_decision = ApprovalDecision(
        decision_id=f"{record.handoff_id}:approved",
        target_id=record.handoff_id,
        target_type=ApprovalTargetType.FILING_HANDOFF,
        state=ApprovalState.APPROVED,
        actor=ApprovalActor(actor_id=actor_id, role=ReviewerRole.DECLARATION_APPROVER),
        reason="Filing handoff approved for filed-reference capture.",
        decided_at=final_decided_at,
    )
    filed_decision = ApprovalDecision(
        decision_id=f"{record.handoff_id}:filed",
        target_id=record.handoff_id,
        target_type=ApprovalTargetType.FILING_HANDOFF,
        state=ApprovalState.FILED,
        actor=ApprovalActor(actor_id=actor_id, role=ReviewerRole.FILER),
        reason="Filing reference imported from handoff adapter.",
        filed_reference=record.filed_reference,
        decided_at=final_decided_at,
    )
    return ApprovalRecord(
        target_id=record.handoff_id,
        target_type=ApprovalTargetType.FILING_HANDOFF,
        current_state=ApprovalState.FILED,
        decisions=(reviewed_decision, approved_decision, filed_decision),
    )


def _handoff_blockers(
    package: DeclarationExportPackage,
    missing_paths: list[str],
) -> list[str]:
    blockers: list[str] = []
    blockers.extend(f"Missing required package file: {path}" for path in missing_paths)
    blockers.extend(
        assumption.reason or assumption.label
        for assumption in package.evidence_dossier.unresolved_assumptions
    )
    if not package.manifest.can_file and not blockers:
        blockers.append("Declaration export package is not fileable.")
    return _dedupe(blockers)


def _evidence_dossier_refs(package: DeclarationExportPackage) -> tuple[str, ...]:
    refs = [
        export_file.path
        for export_file in package.manifest.files
        if export_file.path in {"audit.json", "evidence_dossier.json", "eucdm_field_map.json"}
    ]
    refs.extend(package.evidence_dossier.audit_pack_ids)
    return tuple(_dedupe(refs))


def _default_handoff_id(
    declaration_id: str,
    capability: FilingHandoffAdapterCapability,
) -> str:
    return f"handoff:{declaration_id}:{capability.channel.value}:{capability.adapter_id}"


def _merge_comments(
    existing: tuple[FilingHandoffComment, ...],
    incoming: tuple[FilingHandoffComment, ...],
) -> tuple[FilingHandoffComment, ...]:
    merged: dict[str, FilingHandoffComment] = {comment.comment_id: comment for comment in existing}
    merged.update({comment.comment_id: comment for comment in incoming})
    return tuple(merged.values())


def _merge_correction_requests(
    existing: tuple[FilingCorrectionRequest, ...],
    incoming: tuple[FilingCorrectionRequest, ...],
) -> tuple[FilingCorrectionRequest, ...]:
    merged: dict[str, FilingCorrectionRequest] = {
        request.correction_id: request for request in existing
    }
    merged.update({request.correction_id: request for request in incoming})
    return tuple(merged.values())


def _dedupe(values: list[str]) -> list[str]:
    results: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = value.strip()
        if not text or text in seen:
            continue
        seen.add(text)
        results.append(text)
    return results
