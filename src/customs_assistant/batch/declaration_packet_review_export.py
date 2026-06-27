"""Stable packet-review export DTO for workbook and audit handoff."""

from __future__ import annotations

from collections.abc import Sequence  # noqa: TC003
from datetime import datetime  # noqa: TC003
from typing import TypeVar

from pydantic import BaseModel, Field, field_validator

from customs_assistant.batch.declaration_group_classification import (
    DeclarationGroupTaricDownstreamStatus,
    DeclarationGroupTaricEnrichmentStatus,
    DeclarationGroupTaricManualOverride,
)
from customs_assistant.batch.declaration_group_classification_summary import (  # noqa: TC001
    GroupClassificationReviewQuestion,
    GroupClassificationSummary,
)
from customs_assistant.batch.declaration_line_grouping import (
    DeclarationLineGroupingCodeSource,
    DeclarationLineReviewGroup,
)
from customs_assistant.batch.document_intelligence.review_summary import (  # noqa: TC001
    PacketReviewIssueCard,
    PacketReviewIssueSectionSummary,
    PacketReviewSummary,
)

DECLARATION_PACKET_REVIEW_EXPORT_SCHEMA_VERSION = "T302.declaration_packet_review_export.v1"

_ModelT = TypeVar("_ModelT", bound=BaseModel)

_GROUP_CODE_SOURCE_ORDER = {
    DeclarationLineGroupingCodeSource.SELECTED_TARIC: 0,
    DeclarationLineGroupingCodeSource.PRINTED_DOCUMENT_CODE: 1,
    DeclarationLineGroupingCodeSource.NO_CODE: 2,
}


class DeclarationPacketReviewAuditMetadata(BaseModel):
    """Audit metadata attached to a packet-review export.

    Args:
        schema_version: Stable schema identifier for the audit metadata block.
        source: System or workflow that produced the export.
        source_id: Optional source object identifier, such as a job snapshot ID.
        workflow: Workflow stage represented by the export.
        correlation_id: Optional correlation or trace identifier.
        fixture_id: Optional synthetic fixture identifier used by tests or QA.
        notes: Reviewer-facing audit notes.
        attributes: Extra string-only audit attributes safe for export.
    """

    schema_version: str = DECLARATION_PACKET_REVIEW_EXPORT_SCHEMA_VERSION
    source: str = "declaration_packet_review"
    source_id: str | None = None
    workflow: str = "packet_review_export"
    correlation_id: str | None = None
    fixture_id: str | None = None
    notes: list[str] = Field(default_factory=list)
    attributes: dict[str, str] = Field(default_factory=dict)


class DeclarationPacketReviewExport(BaseModel):
    """Stable packet-review export DTO for workbook and audit generation.

    Args:
        schema_version: Stable export schema identifier.
        job_id: Batch job identifier.
        shipment_id: Shipment, declaration, or packet identifier.
        generated_at: Caller-supplied timestamp used for deterministic output.
        packet_summary: Packet review summary produced from validation.
        validation_issues: Validation issue cards copied for export sheets.
        validation_issue_sections: Validation issue cards grouped by checklist section.
        line_groups: Deterministic tariff candidate line groups.
        group_classification_summaries: Classification summaries for each line group.
        reviewer_questions: Flattened reviewer questions from group summaries.
        manual_taric_overrides: Manual TARIC override decisions with audit fields.
        taric_ntm_statuses: Group-level TARIC/NTM enrichment statuses.
        export_warnings: Non-blocking warnings for workbook/audit consumers.
        audit_metadata: Audit metadata for export provenance.
    """

    schema_version: str = DECLARATION_PACKET_REVIEW_EXPORT_SCHEMA_VERSION
    job_id: str
    shipment_id: str
    generated_at: datetime
    packet_summary: PacketReviewSummary
    validation_issues: list[PacketReviewIssueCard] = Field(default_factory=list)
    validation_issue_sections: list[PacketReviewIssueSectionSummary] = Field(default_factory=list)
    line_groups: list[DeclarationLineReviewGroup] = Field(default_factory=list)
    group_classification_summaries: list[GroupClassificationSummary] = Field(default_factory=list)
    reviewer_questions: list[GroupClassificationReviewQuestion] = Field(default_factory=list)
    manual_taric_overrides: list[DeclarationGroupTaricManualOverride] = Field(default_factory=list)
    taric_ntm_statuses: list[DeclarationGroupTaricEnrichmentStatus] = Field(default_factory=list)
    export_warnings: list[str] = Field(default_factory=list)
    audit_metadata: DeclarationPacketReviewAuditMetadata = Field(
        default_factory=DeclarationPacketReviewAuditMetadata
    )

    @field_validator("job_id", "shipment_id")
    @classmethod
    def _required_text_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("packet-review export identifiers must not be blank")
        return stripped


def build_declaration_packet_review_export(
    *,
    job_id: str,
    shipment_id: str,
    generated_at: datetime,
    packet_summary: PacketReviewSummary,
    line_groups: Sequence[DeclarationLineReviewGroup] | None = None,
    group_classification_summaries: Sequence[GroupClassificationSummary] | None = None,
    manual_taric_overrides: Sequence[DeclarationGroupTaricManualOverride] | None = None,
    taric_ntm_statuses: Sequence[DeclarationGroupTaricEnrichmentStatus] | None = None,
    export_warnings: Sequence[str] | None = None,
    audit_metadata: DeclarationPacketReviewAuditMetadata | None = None,
) -> DeclarationPacketReviewExport:
    """Build a deterministic packet-review export DTO from workflow outputs.

    Args:
        job_id: Batch job identifier.
        shipment_id: Shipment, declaration, or packet identifier.
        generated_at: Caller-supplied timestamp for deterministic output.
        packet_summary: Packet review summary produced from validation.
        line_groups: Declaration line groups to preserve for review/export.
        group_classification_summaries: Group classification summaries.
        manual_taric_overrides: Manual TARIC override audit records.
        taric_ntm_statuses: Group-level TARIC/NTM enrichment statuses.
        export_warnings: Non-blocking export warnings.
        audit_metadata: Optional audit metadata; a default block is used when omitted.

    Returns:
        Packet-review export DTO suitable for workbook and audit serialization.
    """

    sorted_groups = _copy_models(sorted(line_groups or [], key=_line_group_sort_key))
    group_order = {group.group_id: index for index, group in enumerate(sorted_groups)}
    sorted_summaries = _copy_models(
        sorted(
            group_classification_summaries or [],
            key=lambda summary: _group_related_sort_key(summary.group_id, group_order),
        )
    )
    sorted_overrides = _copy_models(
        sorted(
            manual_taric_overrides or [],
            key=lambda override: _manual_override_sort_key(override, group_order),
        )
    )
    sorted_statuses = _copy_models(
        sorted(
            taric_ntm_statuses or [],
            key=lambda status: _taric_status_sort_key(status, group_order),
        )
    )
    packet_summary_copy = packet_summary.model_copy(deep=True)

    return DeclarationPacketReviewExport(
        job_id=job_id,
        shipment_id=shipment_id,
        generated_at=generated_at,
        packet_summary=packet_summary_copy,
        validation_issues=_copy_models(packet_summary_copy.issues),
        validation_issue_sections=_copy_models(packet_summary_copy.issue_sections),
        line_groups=sorted_groups,
        group_classification_summaries=sorted_summaries,
        reviewer_questions=[
            question.model_copy(deep=True)
            for summary in sorted_summaries
            for question in summary.review_questions
        ],
        manual_taric_overrides=sorted_overrides,
        taric_ntm_statuses=sorted_statuses,
        export_warnings=list(export_warnings or []),
        audit_metadata=(
            audit_metadata.model_copy(deep=True)
            if audit_metadata is not None
            else DeclarationPacketReviewAuditMetadata()
        ),
    )


def _copy_models(values: Sequence[_ModelT]) -> list[_ModelT]:
    """Return deep Pydantic copies so callers cannot mutate the DTO by alias."""

    return [value.model_copy(deep=True) for value in values]


def _line_group_sort_key(group: DeclarationLineReviewGroup) -> tuple[int, str, str, str]:
    return (
        _GROUP_CODE_SOURCE_ORDER[group.grouping_code_source],
        group.grouping_code or "",
        group.normalized_description_family,
        group.group_id,
    )


def _group_related_sort_key(group_id: str, group_order: dict[str, int]) -> tuple[int, str]:
    return (group_order.get(group_id, 10_000), group_id)


def _manual_override_sort_key(
    override: DeclarationGroupTaricManualOverride,
    group_order: dict[str, int],
) -> tuple[int, str, str, str]:
    return (
        group_order.get(override.group_id, 10_000),
        override.group_id,
        override.decided_at.isoformat(),
        override.taric_code,
    )


def _taric_status_sort_key(
    status: DeclarationGroupTaricEnrichmentStatus,
    group_order: dict[str, int],
) -> tuple[int, str, int, str]:
    return (
        group_order.get(status.group_id, 10_000),
        status.group_id,
        _taric_status_order(status.status),
        ",".join(status.member_line_ids),
    )


def _taric_status_order(status: DeclarationGroupTaricDownstreamStatus) -> int:
    return {
        DeclarationGroupTaricDownstreamStatus.BLOCKED: 0,
        DeclarationGroupTaricDownstreamStatus.NEEDS_REVIEW: 1,
        DeclarationGroupTaricDownstreamStatus.NOT_CHECKED: 2,
        DeclarationGroupTaricDownstreamStatus.CHECKED_NO_ISSUES: 3,
    }[status]
