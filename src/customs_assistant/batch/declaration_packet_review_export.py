"""Stable packet-review export DTO for workbook and audit handoff."""

from __future__ import annotations

from collections.abc import Sequence  # noqa: TC003
from datetime import datetime  # noqa: TC003
from enum import StrEnum
from typing import TypeVar

from pydantic import BaseModel, Field, field_validator

from customs_assistant.batch.declaration_group_classification import (
    DeclarationGroupTaricDownstreamStatus,
    DeclarationGroupTaricEnrichmentStatus,
    DeclarationGroupTaricManualOverride,
)
from customs_assistant.batch.declaration_group_classification_summary import (
    GroupClassificationReviewQuestion,
    GroupClassificationSummary,
    GroupClassificationSummaryStatus,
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


class DeclarationPacketReviewAuditCompletenessStatus(StrEnum):
    """Overall audit completeness status for packet-review export data."""

    COMPLETE = "complete"
    WARNINGS = "warnings"
    INCOMPLETE = "incomplete"


class DeclarationPacketReviewAuditCompletenessSeverity(StrEnum):
    """Severity for one audit completeness finding."""

    WARNING = "warning"
    INCOMPLETE = "incomplete"


class DeclarationPacketReviewAuditCompletenessCategory(StrEnum):
    """Deterministic audit completeness finding category."""

    PROVENANCE = "provenance"
    VALIDATION_ISSUE_EVIDENCE = "validation_issue_evidence"
    CLASSIFICATION_EVIDENCE = "classification_evidence"
    REVIEWER_DECISION = "reviewer_decision"
    MANUAL_OVERRIDE_AUDIT = "manual_override_audit"
    TARIC_NTM_STATUS = "taric_ntm_status"
    EXPORT_WARNING = "export_warning"


class DeclarationPacketReviewAuditCompletenessFinding(BaseModel):
    """One export-safe audit completeness finding.

    Args:
        finding_id: Stable deterministic finding identifier.
        severity: Whether the finding is a warning or an incomplete audit gap.
        category: Audit area covered by the finding.
        message: Reviewer-facing explanation safe to include in exports.
        export_safe_message: Short export-safe summary for workbook/audit consumers.
        group_ids: Affected declaration line review group IDs.
        line_ids: Affected declaration line IDs.
        issue_ids: Affected packet validation issue IDs.
        field_keys: Affected export or validation field keys.
    """

    finding_id: str
    severity: DeclarationPacketReviewAuditCompletenessSeverity
    category: DeclarationPacketReviewAuditCompletenessCategory
    message: str
    export_safe_message: str
    group_ids: list[str] = Field(default_factory=list)
    line_ids: list[str] = Field(default_factory=list)
    issue_ids: list[str] = Field(default_factory=list)
    field_keys: list[str] = Field(default_factory=list)

    @field_validator("finding_id", "message", "export_safe_message")
    @classmethod
    def _required_text_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("audit completeness finding text fields must not be blank")
        return stripped

    @field_validator("group_ids", "line_ids", "issue_ids", "field_keys")
    @classmethod
    def _dedupe_text_list(cls, values: list[str]) -> list[str]:
        return _dedupe_text_values(values)


class DeclarationPacketReviewAuditCompletenessReport(BaseModel):
    """Audit completeness report for a packet-review export DTO.

    Args:
        status: Overall completeness status derived from findings.
        findings: Deterministically ordered audit completeness findings.
        warning_count: Number of warning findings.
        incomplete_count: Number of incomplete findings.
    """

    status: DeclarationPacketReviewAuditCompletenessStatus
    findings: list[DeclarationPacketReviewAuditCompletenessFinding] = Field(
        default_factory=list
    )
    warning_count: int = Field(default=0, ge=0)
    incomplete_count: int = Field(default=0, ge=0)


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


def check_declaration_packet_review_audit_completeness(
    packet_review_export: DeclarationPacketReviewExport,
) -> DeclarationPacketReviewAuditCompletenessReport:
    """Check packet-review export data for defensible audit completeness.

    Args:
        packet_review_export: Packet-review export DTO to inspect.

    Returns:
        Ordered report with export-safe warnings and incomplete audit gaps.
    """

    group_order = _group_order(packet_review_export.line_groups)
    findings: list[DeclarationPacketReviewAuditCompletenessFinding] = []
    findings.extend(_audit_provenance_findings(packet_review_export))
    findings.extend(_validation_issue_evidence_findings(packet_review_export))
    findings.extend(_classification_evidence_findings(packet_review_export, group_order))
    findings.extend(_reviewer_decision_findings(packet_review_export, group_order))
    findings.extend(_manual_override_audit_findings(packet_review_export, group_order))
    findings.extend(_taric_ntm_status_findings(packet_review_export, group_order))
    findings.extend(_export_warning_findings(packet_review_export))

    ordered_findings = sorted(findings, key=_audit_completeness_finding_sort_key)
    warning_count = sum(
        finding.severity is DeclarationPacketReviewAuditCompletenessSeverity.WARNING
        for finding in ordered_findings
    )
    incomplete_count = sum(
        finding.severity is DeclarationPacketReviewAuditCompletenessSeverity.INCOMPLETE
        for finding in ordered_findings
    )
    if incomplete_count:
        status = DeclarationPacketReviewAuditCompletenessStatus.INCOMPLETE
    elif warning_count:
        status = DeclarationPacketReviewAuditCompletenessStatus.WARNINGS
    else:
        status = DeclarationPacketReviewAuditCompletenessStatus.COMPLETE
    return DeclarationPacketReviewAuditCompletenessReport(
        status=status,
        findings=ordered_findings,
        warning_count=warning_count,
        incomplete_count=incomplete_count,
    )


def _copy_models(values: Sequence[_ModelT]) -> list[_ModelT]:
    """Return deep Pydantic copies so callers cannot mutate the DTO by alias."""

    return [value.model_copy(deep=True) for value in values]


def _audit_provenance_findings(
    packet_review_export: DeclarationPacketReviewExport,
) -> list[DeclarationPacketReviewAuditCompletenessFinding]:
    audit = packet_review_export.audit_metadata
    checks = [
        (
            "audit_metadata.source",
            audit.source,
            "Audit source is missing.",
            "Export provenance is missing the producing source.",
        ),
        (
            "audit_metadata.source_id",
            audit.source_id,
            "Audit source object identifier is missing.",
            "Export provenance does not identify the source object.",
        ),
        (
            "audit_metadata.workflow",
            audit.workflow,
            "Audit workflow is missing.",
            "Export provenance is missing the workflow name.",
        ),
        (
            "audit_metadata.correlation_id",
            audit.correlation_id,
            "Audit correlation identifier is missing.",
            "Export provenance is missing a correlation or trace identifier.",
        ),
    ]
    return [
        _audit_finding(
            finding_id=f"provenance:{field_key}",
            severity=DeclarationPacketReviewAuditCompletenessSeverity.WARNING,
            category=DeclarationPacketReviewAuditCompletenessCategory.PROVENANCE,
            message=message,
            export_safe_message=export_safe_message,
            field_keys=[field_key],
        )
        for field_key, value, message, export_safe_message in checks
        if not _has_text(value)
    ]


def _validation_issue_evidence_findings(
    packet_review_export: DeclarationPacketReviewExport,
) -> list[DeclarationPacketReviewAuditCompletenessFinding]:
    findings: list[DeclarationPacketReviewAuditCompletenessFinding] = []
    for issue in sorted(packet_review_export.validation_issues, key=_validation_issue_sort_key):
        if _has_text_values(issue.evidence_snippets):
            continue
        findings.append(
            _audit_finding(
                finding_id=f"validation_issue_evidence:{issue.issue_id}",
                severity=DeclarationPacketReviewAuditCompletenessSeverity.WARNING,
                category=(
                    DeclarationPacketReviewAuditCompletenessCategory.VALIDATION_ISSUE_EVIDENCE
                ),
                message=(
                    "Validation issue has no evidence snippet; reviewer should confirm "
                    "the source before relying on the issue."
                ),
                export_safe_message=(
                    "Validation issue has no evidence snippet and remains weak for audit."
                ),
                issue_ids=[issue.issue_id],
                field_keys=[issue.field_key],
            )
        )
    return findings


def _classification_evidence_findings(
    packet_review_export: DeclarationPacketReviewExport,
    group_order: dict[str, int],
) -> list[DeclarationPacketReviewAuditCompletenessFinding]:
    findings: list[DeclarationPacketReviewAuditCompletenessFinding] = []
    summaries_by_group = {
        summary.group_id: summary
        for summary in packet_review_export.group_classification_summaries
    }
    for group in sorted(packet_review_export.line_groups, key=_line_group_sort_key):
        if group.group_id in summaries_by_group:
            continue
        findings.append(
            _audit_finding(
                finding_id=f"classification_evidence:missing_summary:{group.group_id}",
                severity=DeclarationPacketReviewAuditCompletenessSeverity.WARNING,
                category=(
                    DeclarationPacketReviewAuditCompletenessCategory.CLASSIFICATION_EVIDENCE
                ),
                message=(
                    "Line group has no classification summary; classification has not "
                    "been evidenced for export review."
                ),
                export_safe_message=(
                    "Line group has no classification summary attached to the export."
                ),
                group_ids=[group.group_id],
                line_ids=group.line_ids,
                field_keys=["group_classification_summaries"],
            )
        )

    for summary in sorted(
        packet_review_export.group_classification_summaries,
        key=lambda item: _group_related_sort_key(item.group_id, group_order),
    ):
        if not _classification_summary_has_claim(summary):
            continue
        if _classification_summary_has_evidence(summary):
            continue
        findings.append(
            _audit_finding(
                finding_id=f"classification_evidence:{summary.group_id}",
                severity=DeclarationPacketReviewAuditCompletenessSeverity.WARNING,
                category=(
                    DeclarationPacketReviewAuditCompletenessCategory.CLASSIFICATION_EVIDENCE
                ),
                message=(
                    "Classification summary has no supporting evidence; selected or "
                    "candidate code should not be treated as fully defensible."
                ),
                export_safe_message=(
                    "Classification summary has no supporting evidence for audit."
                ),
                group_ids=[summary.group_id],
                line_ids=summary.member_line_ids,
                field_keys=["group_classification_summaries.top_candidates"],
            )
        )
        if (
            summary.status is GroupClassificationSummaryStatus.READY
            and summary.selected_candidate is None
        ):
            findings.append(
                _audit_finding(
                    finding_id=f"classification_evidence:ready_without_selection:{summary.group_id}",
                    severity=DeclarationPacketReviewAuditCompletenessSeverity.INCOMPLETE,
                    category=(
                        DeclarationPacketReviewAuditCompletenessCategory.CLASSIFICATION_EVIDENCE
                    ),
                    message=(
                        "Classification summary is marked ready without a selected "
                        "candidate; the export conclusion is incomplete."
                    ),
                    export_safe_message=(
                        "Classification summary is marked ready but has no selected candidate."
                    ),
                    group_ids=[summary.group_id],
                    line_ids=summary.member_line_ids,
                    field_keys=["group_classification_summaries.selected_candidate"],
                )
            )
    return findings


def _reviewer_decision_findings(
    packet_review_export: DeclarationPacketReviewExport,
    group_order: dict[str, int],
) -> list[DeclarationPacketReviewAuditCompletenessFinding]:
    override_group_ids = {
        override.group_id
        for override in packet_review_export.manual_taric_overrides
        if _has_text(override.group_id)
    }
    findings: list[DeclarationPacketReviewAuditCompletenessFinding] = []
    for summary in sorted(
        packet_review_export.group_classification_summaries,
        key=lambda item: _group_related_sort_key(item.group_id, group_order),
    ):
        if not summary.review_required and summary.status is GroupClassificationSummaryStatus.READY:
            continue
        if summary.group_id in override_group_ids:
            continue
        findings.append(
            _audit_finding(
                finding_id=f"reviewer_decision:classification:{summary.group_id}",
                severity=DeclarationPacketReviewAuditCompletenessSeverity.WARNING,
                category=DeclarationPacketReviewAuditCompletenessCategory.REVIEWER_DECISION,
                message=(
                    "Group classification still requires reviewer resolution and no "
                    "manual group decision is recorded in the packet-review export."
                ),
                export_safe_message=(
                    "Group classification requires reviewer resolution before reliance."
                ),
                group_ids=[summary.group_id],
                line_ids=summary.member_line_ids,
                field_keys=["group_classification_summaries.review_required"],
            )
        )
    return findings


def _manual_override_audit_findings(
    packet_review_export: DeclarationPacketReviewExport,
    group_order: dict[str, int],
) -> list[DeclarationPacketReviewAuditCompletenessFinding]:
    findings: list[DeclarationPacketReviewAuditCompletenessFinding] = []
    for override in sorted(
        packet_review_export.manual_taric_overrides,
        key=lambda item: _manual_override_audit_sort_key(item, group_order),
    ):
        group_ids = [override.group_id]
        line_ids = override.affected_member_line_ids
        if not _has_text(override.reviewer):
            findings.append(
                _audit_finding(
                    finding_id=f"manual_override_audit:missing_reviewer:{override.group_id}",
                    severity=DeclarationPacketReviewAuditCompletenessSeverity.INCOMPLETE,
                    category=(
                        DeclarationPacketReviewAuditCompletenessCategory.MANUAL_OVERRIDE_AUDIT
                    ),
                    message="Manual TARIC override is missing the reviewer identity.",
                    export_safe_message=(
                        "Manual TARIC override is missing the reviewer identity."
                    ),
                    group_ids=group_ids,
                    line_ids=line_ids,
                    field_keys=["manual_taric_overrides.reviewer"],
                )
            )
        if not _has_text(override.reason):
            findings.append(
                _audit_finding(
                    finding_id=f"manual_override_audit:missing_reason:{override.group_id}",
                    severity=DeclarationPacketReviewAuditCompletenessSeverity.INCOMPLETE,
                    category=(
                        DeclarationPacketReviewAuditCompletenessCategory.MANUAL_OVERRIDE_AUDIT
                    ),
                    message="Manual TARIC override is missing the reviewer reason.",
                    export_safe_message=(
                        "Manual TARIC override is missing the reviewer reason."
                    ),
                    group_ids=group_ids,
                    line_ids=line_ids,
                    field_keys=["manual_taric_overrides.reason"],
                )
            )
        if override.decided_at is None:
            findings.append(
                _audit_finding(
                    finding_id=f"manual_override_audit:missing_decided_at:{override.group_id}",
                    severity=DeclarationPacketReviewAuditCompletenessSeverity.INCOMPLETE,
                    category=(
                        DeclarationPacketReviewAuditCompletenessCategory.MANUAL_OVERRIDE_AUDIT
                    ),
                    message="Manual TARIC override is missing the decision timestamp.",
                    export_safe_message=(
                        "Manual TARIC override is missing the decision timestamp."
                    ),
                    group_ids=group_ids,
                    line_ids=line_ids,
                    field_keys=["manual_taric_overrides.decided_at"],
                )
            )
        if not _has_text_values(override.affected_member_line_ids):
            findings.append(
                _audit_finding(
                    finding_id=f"manual_override_audit:missing_affected_lines:{override.group_id}",
                    severity=DeclarationPacketReviewAuditCompletenessSeverity.INCOMPLETE,
                    category=(
                        DeclarationPacketReviewAuditCompletenessCategory.MANUAL_OVERRIDE_AUDIT
                    ),
                    message="Manual TARIC override has no affected member line IDs.",
                    export_safe_message=(
                        "Manual TARIC override has no affected member line IDs."
                    ),
                    group_ids=group_ids,
                    field_keys=["manual_taric_overrides.affected_member_line_ids"],
                )
            )
        if not override.original_candidate_references:
            findings.append(
                _audit_finding(
                    finding_id=f"manual_override_audit:missing_original_candidates:{override.group_id}",
                    severity=DeclarationPacketReviewAuditCompletenessSeverity.WARNING,
                    category=(
                        DeclarationPacketReviewAuditCompletenessCategory.MANUAL_OVERRIDE_AUDIT
                    ),
                    message=(
                        "Manual TARIC override does not preserve original candidate "
                        "references for comparison."
                    ),
                    export_safe_message=(
                        "Manual TARIC override lacks original candidate references."
                    ),
                    group_ids=group_ids,
                    line_ids=line_ids,
                    field_keys=["manual_taric_overrides.original_candidate_references"],
                )
            )
        if (
            override.downstream_taric_ntm_status
            is DeclarationGroupTaricDownstreamStatus.NOT_CHECKED
        ):
            findings.append(
                _audit_finding(
                    finding_id=f"taric_ntm_status:manual_override_not_checked:{override.group_id}",
                    severity=DeclarationPacketReviewAuditCompletenessSeverity.WARNING,
                    category=DeclarationPacketReviewAuditCompletenessCategory.TARIC_NTM_STATUS,
                    message=(
                        "Manual TARIC override leaves downstream TARIC/NTM status "
                        "not checked; enrichment should be rerun before relying on "
                        "measures or restrictions."
                    ),
                    export_safe_message=(
                        "Manual TARIC override leaves downstream TARIC/NTM not checked."
                    ),
                    group_ids=group_ids,
                    line_ids=line_ids,
                    field_keys=["manual_taric_overrides.downstream_taric_ntm_status"],
                )
            )
    return findings


def _taric_ntm_status_findings(
    packet_review_export: DeclarationPacketReviewExport,
    group_order: dict[str, int],
) -> list[DeclarationPacketReviewAuditCompletenessFinding]:
    findings: list[DeclarationPacketReviewAuditCompletenessFinding] = []
    statuses_by_group = {
        status.group_id: status
        for status in packet_review_export.taric_ntm_statuses
    }
    for group in sorted(packet_review_export.line_groups, key=_line_group_sort_key):
        if group.group_id in statuses_by_group:
            continue
        findings.append(
            _audit_finding(
                finding_id=f"taric_ntm_status:missing:{group.group_id}",
                severity=DeclarationPacketReviewAuditCompletenessSeverity.WARNING,
                category=DeclarationPacketReviewAuditCompletenessCategory.TARIC_NTM_STATUS,
                message="Line group has no TARIC/NTM status in the packet-review export.",
                export_safe_message=(
                    "Line group has no TARIC/NTM status attached to the export."
                ),
                group_ids=[group.group_id],
                line_ids=group.line_ids,
                field_keys=["taric_ntm_statuses"],
            )
        )

    for status in sorted(
        packet_review_export.taric_ntm_statuses,
        key=lambda item: _taric_status_sort_key(item, group_order),
    ):
        line_ids = status.member_line_ids or status.missing_line_ids
        if status.status is DeclarationGroupTaricDownstreamStatus.NOT_CHECKED:
            findings.append(
                _audit_finding(
                    finding_id=f"taric_ntm_status:not_checked:{status.group_id}",
                    severity=DeclarationPacketReviewAuditCompletenessSeverity.WARNING,
                    category=DeclarationPacketReviewAuditCompletenessCategory.TARIC_NTM_STATUS,
                    message=(
                        "TARIC/NTM enrichment is not checked for this group; "
                        "duties, measures, and restrictions remain weak."
                    ),
                    export_safe_message=(
                        "TARIC/NTM enrichment is not checked for this group."
                    ),
                    group_ids=[status.group_id],
                    line_ids=line_ids,
                    field_keys=["taric_ntm_statuses.status"],
                )
            )
            continue
        if status.status is DeclarationGroupTaricDownstreamStatus.BLOCKED:
            findings.append(
                _audit_finding(
                    finding_id=f"taric_ntm_status:blocked:{status.group_id}",
                    severity=DeclarationPacketReviewAuditCompletenessSeverity.INCOMPLETE,
                    category=DeclarationPacketReviewAuditCompletenessCategory.TARIC_NTM_STATUS,
                    message=(
                        "TARIC/NTM status is blocked and requires reviewer action "
                        "before relying on downstream measures."
                    ),
                    export_safe_message=(
                        "TARIC/NTM status is blocked and requires reviewer action."
                    ),
                    group_ids=[status.group_id],
                    line_ids=line_ids,
                    field_keys=["taric_ntm_statuses.status"],
                )
            )
            continue
        if status.status is DeclarationGroupTaricDownstreamStatus.NEEDS_REVIEW:
            findings.append(
                _audit_finding(
                    finding_id=f"taric_ntm_status:needs_review:{status.group_id}",
                    severity=DeclarationPacketReviewAuditCompletenessSeverity.WARNING,
                    category=DeclarationPacketReviewAuditCompletenessCategory.TARIC_NTM_STATUS,
                    message=(
                        "TARIC/NTM status requires reviewer resolution before "
                        "downstream measures are fully defensible."
                    ),
                    export_safe_message=(
                        "TARIC/NTM status requires reviewer resolution."
                    ),
                    group_ids=[status.group_id],
                    line_ids=line_ids,
                    field_keys=["taric_ntm_statuses.status"],
                )
            )
            continue
        if (
            status.status is DeclarationGroupTaricDownstreamStatus.CHECKED_NO_ISSUES
            and not status.line_enrichments
            and not _has_text_values(status.regulatory_summaries)
        ):
            findings.append(
                _audit_finding(
                    finding_id=f"taric_ntm_status:checked_without_evidence:{status.group_id}",
                    severity=DeclarationPacketReviewAuditCompletenessSeverity.WARNING,
                    category=DeclarationPacketReviewAuditCompletenessCategory.TARIC_NTM_STATUS,
                    message=(
                        "TARIC/NTM status is marked checked without line enrichment "
                        "or regulatory summary evidence."
                    ),
                    export_safe_message=(
                        "TARIC/NTM status is checked but lacks enrichment evidence."
                    ),
                    group_ids=[status.group_id],
                    line_ids=line_ids,
                    field_keys=["taric_ntm_statuses.line_enrichments"],
                )
            )
    return findings


def _export_warning_findings(
    packet_review_export: DeclarationPacketReviewExport,
) -> list[DeclarationPacketReviewAuditCompletenessFinding]:
    findings: list[DeclarationPacketReviewAuditCompletenessFinding] = []
    for index, warning in enumerate(
        sorted(_dedupe_text_values(packet_review_export.export_warnings)),
        start=1,
    ):
        findings.append(
            _audit_finding(
                finding_id=f"export_warning:{index}",
                severity=DeclarationPacketReviewAuditCompletenessSeverity.WARNING,
                category=DeclarationPacketReviewAuditCompletenessCategory.EXPORT_WARNING,
                message=f"Export warning is present: {warning}",
                export_safe_message=f"Export warning is present: {warning}",
                field_keys=["export_warnings"],
            )
        )
    return findings


def _classification_summary_has_claim(summary: GroupClassificationSummary) -> bool:
    return (
        summary.selected_candidate is not None
        or bool(summary.top_candidates)
        or summary.status is GroupClassificationSummaryStatus.READY
    )


def _classification_summary_has_evidence(summary: GroupClassificationSummary) -> bool:
    if _has_text_values(summary.bti_references) or _has_text_values(summary.ecj_references):
        return True
    candidates = list(summary.top_candidates)
    if summary.selected_candidate is not None:
        candidates.append(summary.selected_candidate)
    return any(
        _has_text(candidate.reasoning) or _has_text_values(candidate.evidence)
        for candidate in candidates
    )


def _audit_finding(
    *,
    finding_id: str,
    severity: DeclarationPacketReviewAuditCompletenessSeverity,
    category: DeclarationPacketReviewAuditCompletenessCategory,
    message: str,
    export_safe_message: str,
    group_ids: Sequence[str] = (),
    line_ids: Sequence[str] = (),
    issue_ids: Sequence[str] = (),
    field_keys: Sequence[str] = (),
) -> DeclarationPacketReviewAuditCompletenessFinding:
    return DeclarationPacketReviewAuditCompletenessFinding(
        finding_id=finding_id,
        severity=severity,
        category=category,
        message=message,
        export_safe_message=export_safe_message,
        group_ids=_dedupe_text_values(group_ids),
        line_ids=_dedupe_text_values(line_ids),
        issue_ids=_dedupe_text_values(issue_ids),
        field_keys=_dedupe_text_values(field_keys),
    )


def _audit_completeness_finding_sort_key(
    finding: DeclarationPacketReviewAuditCompletenessFinding,
) -> tuple[int, int, str, str, str, str, str]:
    return (
        _audit_completeness_category_order(finding.category),
        _audit_completeness_severity_order(finding.severity),
        ",".join(finding.group_ids),
        ",".join(finding.issue_ids),
        ",".join(finding.line_ids),
        ",".join(finding.field_keys),
        finding.finding_id,
    )


def _audit_completeness_category_order(
    category: DeclarationPacketReviewAuditCompletenessCategory,
) -> int:
    return {
        DeclarationPacketReviewAuditCompletenessCategory.PROVENANCE: 0,
        DeclarationPacketReviewAuditCompletenessCategory.VALIDATION_ISSUE_EVIDENCE: 1,
        DeclarationPacketReviewAuditCompletenessCategory.CLASSIFICATION_EVIDENCE: 2,
        DeclarationPacketReviewAuditCompletenessCategory.REVIEWER_DECISION: 3,
        DeclarationPacketReviewAuditCompletenessCategory.MANUAL_OVERRIDE_AUDIT: 4,
        DeclarationPacketReviewAuditCompletenessCategory.TARIC_NTM_STATUS: 5,
        DeclarationPacketReviewAuditCompletenessCategory.EXPORT_WARNING: 6,
    }[category]


def _audit_completeness_severity_order(
    severity: DeclarationPacketReviewAuditCompletenessSeverity,
) -> int:
    return {
        DeclarationPacketReviewAuditCompletenessSeverity.INCOMPLETE: 0,
        DeclarationPacketReviewAuditCompletenessSeverity.WARNING: 1,
    }[severity]


def _group_order(groups: Sequence[DeclarationLineReviewGroup]) -> dict[str, int]:
    return {
        group.group_id: index
        for index, group in enumerate(sorted(groups, key=_line_group_sort_key))
    }


def _validation_issue_sort_key(issue: PacketReviewIssueCard) -> tuple[str, str, str]:
    return (issue.issue_id, issue.field_key, issue.message)


def _manual_override_audit_sort_key(
    override: DeclarationGroupTaricManualOverride,
    group_order: dict[str, int],
) -> tuple[int, str, str, str]:
    group_id = _text_or_empty(override.group_id)
    decided_at = (
        override.decided_at.isoformat()
        if hasattr(override.decided_at, "isoformat")
        else _text_or_empty(override.decided_at)
    )
    return (
        group_order.get(group_id, 10_000),
        group_id,
        decided_at,
        _text_or_empty(override.taric_code),
    )


def _has_text(value: object | None) -> bool:
    return value is not None and str(value).strip() != ""


def _has_text_values(values: Sequence[object] | None) -> bool:
    if values is None:
        return False
    return any(_has_text(value) for value in values)


def _dedupe_text_values(values: Sequence[object] | None) -> list[str]:
    if values is None:
        return []
    deduped: list[str] = []
    seen: set[str] = set()
    for value in values:
        if value is None:
            continue
        text = str(value).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        deduped.append(text)
    return deduped


def _text_or_empty(value: object | None) -> str:
    return str(value).strip() if value is not None else ""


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
