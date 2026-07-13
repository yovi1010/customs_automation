"""Tests for packet-review export audit completeness checks."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationCandidate,
    DeclarationClassificationCandidateSource,
    DeclarationClassificationDecision,
    DeclarationClassificationWorkbench,
)
from customs_assistant.batch.declaration_group_classification import (
    DeclarationGroupTaricDownstreamStatus,
    build_declaration_group_taric_override,
    build_group_taric_enrichment_statuses,
)
from customs_assistant.batch.declaration_group_classification_summary import (
    GroupClassificationSummary,
    build_group_classification_summaries,
)
from customs_assistant.batch.declaration_line_grouping import (
    DeclarationLineGroupingCodeSource,
    DeclarationLineReviewGroup,
)
from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
from customs_assistant.batch.declaration_packet_review_export import (
    DeclarationPacketReviewAuditCompletenessCategory,
    DeclarationPacketReviewAuditCompletenessSeverity,
    DeclarationPacketReviewAuditCompletenessStatus,
    DeclarationPacketReviewAuditMetadata,
    DeclarationPacketReviewExport,
    build_declaration_packet_review_export,
    check_declaration_packet_review_audit_completeness,
)
from customs_assistant.batch.document_intelligence import (
    DocumentValidationIssue,
    DocumentValidationReport,
    DocumentValidationSeverity,
    DocumentValidationStatus,
    build_packet_review_summary,
)
from customs_assistant.batch.taric_enrichment import DeclarationTaricEnrichment
from customs_assistant.core.models import ConfidenceLevel
from customs_assistant.core.regulatory_context import TaricRegulatoryContext

FIXED_TIMESTAMP = datetime(2026, 6, 27, 9, 30, tzinfo=UTC)


def test_complete_packet_review_export_passes_audit_completeness() -> None:
    """A fully evidenced synthetic packet-review export has no findings."""

    report = check_declaration_packet_review_audit_completeness(_complete_export())

    assert report.status is DeclarationPacketReviewAuditCompletenessStatus.COMPLETE
    assert report.findings == []
    assert report.warning_count == 0
    assert report.incomplete_count == 0


def test_manual_override_without_reason_is_flagged_with_affected_ids() -> None:
    """Legacy override records without a reason are incomplete for audit."""

    group = _group()
    workbenches = [_workbench("line-001"), _workbench("line-002")]
    override = build_declaration_group_taric_override(
        group,
        workbenches,
        taric_code="3917211010",
        reviewer="classification-lead",
        reason="Reviewed technical datasheet.",
        decided_at=FIXED_TIMESTAMP,
    ).model_copy(
        update={
            "reason": "",
            "downstream_taric_ntm_status": (
                DeclarationGroupTaricDownstreamStatus.CHECKED_NO_ISSUES
            ),
        },
        deep=True,
    )
    export = _complete_export(
        line_groups=[group],
        group_classification_summaries=build_group_classification_summaries(
            [group],
            workbenches,
        ),
        manual_taric_overrides=[override],
    )

    report = check_declaration_packet_review_audit_completeness(export)

    assert report.status is DeclarationPacketReviewAuditCompletenessStatus.INCOMPLETE
    assert report.incomplete_count == 1
    finding = report.findings[0]
    assert finding.severity is DeclarationPacketReviewAuditCompletenessSeverity.INCOMPLETE
    assert finding.category is DeclarationPacketReviewAuditCompletenessCategory.MANUAL_OVERRIDE_AUDIT
    assert finding.group_ids == ["group-synthetic-polymer"]
    assert finding.line_ids == ["line-001", "line-002"]
    assert finding.issue_ids == []
    assert finding.field_keys == ["manual_taric_overrides.reason"]
    assert "reviewer reason" in finding.export_safe_message


def test_validation_issue_without_evidence_warns_and_preserves_issue_id() -> None:
    """Validation findings without evidence snippets are reported as weak."""

    issue = DocumentValidationIssue(
        issue_id="missing_fact:invoice.invoice_number",
        severity=DocumentValidationSeverity.REVIEW_REQUIRED,
        field_key="invoice.invoice_number",
        document="synthetic_invoice.pdf",
        page_range=[1],
        message="Invoice number is missing or ambiguous.",
        suggested_action="Confirm this value from the primary commercial invoice.",
    )

    report = check_declaration_packet_review_audit_completeness(
        _complete_export(packet_summary=_packet_summary([issue]))
    )

    assert report.status is DeclarationPacketReviewAuditCompletenessStatus.WARNINGS
    finding = _single_finding(
        report,
        DeclarationPacketReviewAuditCompletenessCategory.VALIDATION_ISSUE_EVIDENCE,
    )
    assert finding.issue_ids == ["missing_fact:invoice.invoice_number"]
    assert finding.field_keys == ["invoice.invoice_number"]
    assert finding.group_ids == []
    assert finding.line_ids == []
    assert "Validation issue has no evidence snippet" in finding.export_safe_message


def test_classification_summary_without_evidence_warns() -> None:
    """Classification summaries must carry candidate or legal evidence."""

    summary = _classification_summary_without_evidence()

    report = check_declaration_packet_review_audit_completeness(
        _complete_export(group_classification_summaries=[summary])
    )

    assert report.status is DeclarationPacketReviewAuditCompletenessStatus.WARNINGS
    finding = _single_finding(
        report,
        DeclarationPacketReviewAuditCompletenessCategory.CLASSIFICATION_EVIDENCE,
    )
    assert finding.group_ids == ["group-synthetic-polymer"]
    assert finding.line_ids == ["line-001", "line-002"]
    assert finding.issue_ids == []
    assert "Classification summary has no supporting evidence" in finding.export_safe_message


def test_not_checked_taric_ntm_status_warns_with_group_and_line_ids() -> None:
    """Not-checked TARIC/NTM status is explicit audit weakness."""

    group = _group()
    status = _checked_taric_statuses([group])[0].model_copy(
        update={
            "status": DeclarationGroupTaricDownstreamStatus.NOT_CHECKED,
            "review_required": True,
            "missing_line_ids": ["line-002"],
            "review_reasons": [
                "TARIC/NTM enrichment is missing for line IDs: line-002.",
            ],
        },
        deep=True,
    )

    report = check_declaration_packet_review_audit_completeness(
        _complete_export(taric_ntm_statuses=[status])
    )

    assert report.status is DeclarationPacketReviewAuditCompletenessStatus.WARNINGS
    finding = _single_finding(
        report,
        DeclarationPacketReviewAuditCompletenessCategory.TARIC_NTM_STATUS,
    )
    assert finding.group_ids == ["group-synthetic-polymer"]
    assert finding.line_ids == ["line-001", "line-002"]
    assert finding.issue_ids == []
    assert "not checked" in finding.export_safe_message


def test_audit_completeness_finding_order_is_deterministic() -> None:
    """Findings are sorted by category and affected IDs, not input list order."""

    issue_a = DocumentValidationIssue(
        issue_id="missing_fact:invoice.invoice_date",
        severity=DocumentValidationSeverity.REVIEW_REQUIRED,
        field_key="invoice.invoice_date",
        document="synthetic_invoice.pdf",
        page_range=[1],
        message="Invoice date is missing or ambiguous.",
        suggested_action="Confirm this value from the primary commercial invoice.",
    )
    issue_b = DocumentValidationIssue(
        issue_id="missing_fact:party.seller",
        severity=DocumentValidationSeverity.REVIEW_REQUIRED,
        field_key="party.seller",
        document="synthetic_invoice.pdf",
        page_range=[1],
        message="Seller party is missing or ambiguous.",
        suggested_action="Confirm this value from the primary commercial invoice.",
    )
    group_a = _group(
        group_id="group-a",
        line_ids=["line-001"],
        grouping_code="3901209000",
        family="synthetic polymer a",
    )
    group_b = _group(
        group_id="group-b",
        line_ids=["line-002"],
        grouping_code="3901909000",
        family="synthetic polymer b",
    )
    summary_a = _classification_summary_without_evidence(group=group_a)
    summary_b = _classification_summary_without_evidence(group=group_b)
    status_a = _checked_taric_statuses([group_a])[0].model_copy(
        update={"status": DeclarationGroupTaricDownstreamStatus.NOT_CHECKED},
        deep=True,
    )
    status_b = _checked_taric_statuses([group_b])[0].model_copy(
        update={"status": DeclarationGroupTaricDownstreamStatus.NOT_CHECKED},
        deep=True,
    )
    export = _complete_export(
        packet_summary=_packet_summary([issue_b, issue_a]),
        line_groups=[group_b, group_a],
        group_classification_summaries=[summary_b, summary_a],
        taric_ntm_statuses=[status_b, status_a],
    )
    reversed_export = export.model_copy(
        update={
            "validation_issues": list(reversed(export.validation_issues)),
            "group_classification_summaries": list(
                reversed(export.group_classification_summaries)
            ),
            "taric_ntm_statuses": list(reversed(export.taric_ntm_statuses)),
        },
        deep=True,
    )

    first = check_declaration_packet_review_audit_completeness(export)
    second = check_declaration_packet_review_audit_completeness(reversed_export)

    assert first.model_dump(mode="json") == second.model_dump(mode="json")
    assert [finding.finding_id for finding in first.findings] == [
        "validation_issue_evidence:missing_fact:invoice.invoice_date",
        "validation_issue_evidence:missing_fact:party.seller",
        "classification_evidence:group-a",
        "classification_evidence:group-b",
        "taric_ntm_status:not_checked:group-a",
        "taric_ntm_status:not_checked:group-b",
    ]


def _complete_export(
    *,
    packet_summary=None,
    line_groups: list[DeclarationLineReviewGroup] | None = None,
    group_classification_summaries: list[GroupClassificationSummary] | None = None,
    manual_taric_overrides: list[object] | None = None,
    taric_ntm_statuses: list[object] | None = None,
) -> DeclarationPacketReviewExport:
    groups = line_groups or [_group()]
    workbenches = [
        _workbench(line_id)
        for group in groups
        for line_id in group.line_ids
    ]
    summaries = (
        group_classification_summaries
        if group_classification_summaries is not None
        else build_group_classification_summaries(groups, workbenches)
    )
    statuses = (
        taric_ntm_statuses
        if taric_ntm_statuses is not None
        else _checked_taric_statuses(groups)
    )
    return build_declaration_packet_review_export(
        job_id="job-audit-completeness-001",
        shipment_id="shipment-audit-completeness-001",
        generated_at=FIXED_TIMESTAMP,
        packet_summary=packet_summary
        or build_packet_review_summary(
            DocumentValidationReport(status=DocumentValidationStatus.PASS)
        ),
        line_groups=groups,
        group_classification_summaries=summaries,
        manual_taric_overrides=manual_taric_overrides or [],
        taric_ntm_statuses=statuses,
        audit_metadata=DeclarationPacketReviewAuditMetadata(
            source="synthetic_test_fixture",
            source_id="packet-audit-completeness",
            workflow="packet_review_export",
            correlation_id="corr-audit-completeness-001",
            fixture_id="synthetic_packet_audit_completeness",
            notes=["Synthetic data only."],
            attributes={"ticket": "T303"},
        ),
    )


def _packet_summary(issues: list[DocumentValidationIssue]):
    return build_packet_review_summary(
        DocumentValidationReport(
            status=DocumentValidationStatus.REVIEW_REQUIRED,
            issues=issues,
            review_issue_count=len(issues),
            can_process=True,
        )
    )


def _classification_summary_without_evidence(
    *,
    group: DeclarationLineReviewGroup | None = None,
) -> GroupClassificationSummary:
    target_group = group or _group()
    summary = build_group_classification_summaries(
        [target_group],
        [_workbench(line_id) for line_id in target_group.line_ids],
    )[0]
    top_candidates = [
        candidate.model_copy(update={"evidence": [], "reasoning": ""}, deep=True)
        for candidate in summary.top_candidates
    ]
    selected_candidate = (
        summary.selected_candidate.model_copy(
            update={"evidence": [], "reasoning": ""},
            deep=True,
        )
        if summary.selected_candidate is not None
        else None
    )
    return summary.model_copy(
        update={
            "selected_candidate": selected_candidate,
            "top_candidates": top_candidates,
            "bti_references": [],
            "ecj_references": [],
        },
        deep=True,
    )


def _checked_taric_statuses(
    groups: list[DeclarationLineReviewGroup],
):
    enrichments = [
        _enrichment(line_id)
        for group in groups
        for line_id in group.line_ids
    ]
    return build_group_taric_enrichment_statuses(groups, enrichments)


def _group(
    *,
    group_id: str = "group-synthetic-polymer",
    line_ids: list[str] | None = None,
    grouping_code: str = "3901209000",
    family: str = "synthetic polymer",
) -> DeclarationLineReviewGroup:
    ids = line_ids or ["line-001", "line-002"]
    lines = [_line(line_id) for line_id in ids]
    return DeclarationLineReviewGroup(
        group_id=group_id,
        grouping_code_source=DeclarationLineGroupingCodeSource.SELECTED_TARIC,
        grouping_code=grouping_code,
        normalized_description_family=family,
        line_ids=ids,
        lines=lines,
        line_count=len(lines),
        total_value=Decimal("1250.00"),
        currency="EUR",
    )


def _line(line_id: str) -> NormalizedDeclarationLine:
    return NormalizedDeclarationLine(
        line_id=line_id,
        source_line_id=f"src-{line_id}",
        description="Synthetic HDPE granules",
        hs_code="39012090",
        value="625.00",
        currency="EUR",
    )


def _workbench(line_id: str) -> DeclarationClassificationWorkbench:
    return DeclarationClassificationWorkbench(
        line_id=line_id,
        source_line_id=f"src-{line_id}",
        description="Synthetic classification workbench",
        candidates=[
            DeclarationClassificationCandidate(
                rank=1,
                taric_code="3901209000",
                description="Synthetic HDPE in primary forms",
                source=DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED_EXPANDED,
                reasoning=f"Source evidence supports {line_id} as HDPE primary forms.",
                selected=True,
            )
        ],
        confidence=ConfidenceLevel.HIGH,
        bti_references=["DEBTI-2026-001 - synthetic"],
        decision=DeclarationClassificationDecision(selected_taric_code="3901209000"),
    )


def _enrichment(line_id: str) -> DeclarationTaricEnrichment:
    return DeclarationTaricEnrichment(
        line_id=line_id,
        taric_code="3901209000",
        origin_country="TR",
        regulatory_context=TaricRegulatoryContext.model_validate(
            {
                "effective_date": "2024-01-15",
                "origin_country": "TR",
                "destination_country": "BG",
                "customs_procedure": "4000",
                "preference": "customs_union",
            }
        ),
        mfn_duty_rate=6.5,
        regulatory_summary="MFN duty 6.5%; no TARIC/NTM risks.",
    )


def _single_finding(report, category):
    findings = [finding for finding in report.findings if finding.category is category]
    assert len(findings) == 1
    return findings[0]
