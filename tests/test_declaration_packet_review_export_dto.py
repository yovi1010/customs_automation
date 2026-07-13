"""Tests for the packet-review export DTO."""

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
    GroupClassificationQuestionSource,
    GroupClassificationSummaryStatus,
    build_group_classification_summaries,
)
from customs_assistant.batch.declaration_line_grouping import (
    DeclarationLineGroupingCodeSource,
    DeclarationLineReviewGroup,
)
from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
from customs_assistant.batch.declaration_packet_review_export import (
    DeclarationPacketReviewAuditMetadata,
    DeclarationPacketReviewExport,
    build_declaration_packet_review_export,
)
from customs_assistant.batch.document_intelligence import (
    DocumentValidationIssue,
    DocumentValidationReport,
    DocumentValidationSeverity,
    DocumentValidationStatus,
    PacketReviewStatus,
    build_packet_review_summary,
)
from customs_assistant.batch.taric_enrichment import (
    DeclarationTaricEnrichment,
    DeclarationTaricReviewAction,
)
from customs_assistant.core.models import ConfidenceLevel, TaricMeasureRisk
from customs_assistant.core.regulatory_context import TaricRegulatoryContext

FIXED_TIMESTAMP = datetime(2026, 6, 27, 9, 30, tzinfo=UTC)


def test_packet_review_export_preserves_summary_issues_and_group_membership() -> None:
    """A synthetic packet review export keeps summary, issues, and grouped lines."""

    export = _synthetic_export()

    assert isinstance(export, DeclarationPacketReviewExport)
    assert export.job_id == "job-synthetic-001"
    assert export.shipment_id == "shipment-synthetic-001"
    assert export.generated_at == FIXED_TIMESTAMP
    assert export.packet_summary.status is PacketReviewStatus.BLOCKED
    assert export.validation_issues[0].issue_id == "missing_primary_goods_invoice"
    assert export.validation_issues[0].evidence_snippets == ["No primary invoice marker found."]
    assert export.validation_issue_sections[0].issue_count == 1
    assert export.line_groups[0].group_id == "group-synthetic-polymer"
    assert export.line_groups[0].line_ids == ["line-001", "line-002"]
    assert [line.line_id for line in export.line_groups[0].lines] == ["line-001", "line-002"]


def test_packet_review_export_preserves_classification_evidence_and_questions() -> None:
    """Group classification evidence and reviewer questions are export-visible."""

    export = _synthetic_export()
    summary = export.group_classification_summaries[0]

    assert summary.status is GroupClassificationSummaryStatus.NEEDS_REVIEW
    assert summary.selected_candidate is not None
    assert summary.selected_candidate.taric_code == "3901209000"
    assert summary.top_candidates[0].evidence == [
        "Synthetic evidence supports classification as HDPE primary forms.",
        "Second line evidence supports the same polymer candidate.",
    ]
    assert summary.bti_references == ["DEBTI-2026-001 - synthetic"]
    assert [question.question for question in export.reviewer_questions] == [
        "What is the polymer density for the products in this group?"
    ]
    assert export.reviewer_questions[0].source is GroupClassificationQuestionSource.MISSING_ATTRIBUTE


def test_packet_review_export_preserves_manual_override_audit_and_taric_status() -> None:
    """Manual TARIC decisions and downstream TARIC/NTM status remain auditable."""

    export = _synthetic_export()
    override = export.manual_taric_overrides[0]
    taric_status = export.taric_ntm_statuses[0]

    assert override.group_id == "group-synthetic-polymer"
    assert override.taric_code == "3917211010"
    assert override.reviewer == "classification-lead"
    assert override.reason == "Technical datasheet shows finished pipe rather than polymer granules."
    assert override.decided_at == FIXED_TIMESTAMP
    assert override.affected_member_line_ids == ["line-001", "line-002"]
    assert [(reference.line_id, reference.taric_code, reference.selected) for reference in override.original_candidate_references] == [
        ("line-001", "3901209000", True),
        ("line-002", "3901209000", True),
    ]
    assert override.downstream_taric_ntm_status is DeclarationGroupTaricDownstreamStatus.NOT_CHECKED
    assert taric_status.status is DeclarationGroupTaricDownstreamStatus.NEEDS_REVIEW
    assert taric_status.member_line_ids == ["line-001", "line-002"]
    assert taric_status.measure_risks[0].risk_category == "surveillance"
    assert taric_status.review_actions[0].field_key == "manual_signoff"


def test_packet_review_export_serializes_empty_optional_sections_as_lists() -> None:
    """Empty export sections serialize as empty lists rather than null or missing."""

    export = build_declaration_packet_review_export(
        job_id="job-empty",
        shipment_id="shipment-empty",
        generated_at=FIXED_TIMESTAMP,
        packet_summary=build_packet_review_summary(
            DocumentValidationReport(status=DocumentValidationStatus.PASS)
        ),
    )

    payload = export.model_dump(mode="json")

    assert payload["validation_issues"] == []
    assert payload["validation_issue_sections"] == []
    assert payload["line_groups"] == []
    assert payload["group_classification_summaries"] == []
    assert payload["reviewer_questions"] == []
    assert payload["manual_taric_overrides"] == []
    assert payload["taric_ntm_statuses"] == []
    assert payload["packet_readiness_status"] == "not_checked"
    assert payload["packet_readiness"] is None
    assert payload["open_review_issues"] == []
    assert payload["review_issue_decisions"] == []
    assert payload["human_correction_events"] == []
    assert payload["human_attention_warning"] is None
    assert payload["export_warnings"] == []


def test_packet_review_export_output_is_deterministic_with_fixed_timestamp() -> None:
    """Supplying the same timestamp and synthetic inputs yields repeatable JSON."""

    first = _synthetic_export().model_dump(mode="json")
    second = _synthetic_export().model_dump(mode="json")

    assert first == second
    assert first["generated_at"] == "2026-06-27T09:30:00Z"
    assert first["audit_metadata"]["fixture_id"] == "synthetic_packet_review_export"
    assert first["audit_metadata"]["attributes"] == {"ticket": "T302"}
    assert first["export_warnings"] == [
        "Synthetic packet includes one blocker; workbook export should flag review."
    ]


def _synthetic_export() -> DeclarationPacketReviewExport:
    group = _group()
    workbenches = [_workbench("line-001"), _workbench("line-002", second_line=True)]
    group_summaries = build_group_classification_summaries([group], workbenches)
    manual_override = build_declaration_group_taric_override(
        group,
        workbenches,
        taric_code="3917211010",
        reviewer="classification-lead",
        reason="Technical datasheet shows finished pipe rather than polymer granules.",
        decided_at=FIXED_TIMESTAMP,
    )
    taric_statuses = build_group_taric_enrichment_statuses(
        [group],
        [
            _enrichment(
                "line-001",
                measure_risks=[
                    TaricMeasureRisk(
                        code="3901209000",
                        measure_type_id=700,
                        label="Import surveillance",
                        risk_category="surveillance",
                        severity="review_required",
                    )
                ],
                review_actions=[
                    DeclarationTaricReviewAction(
                        action_id="surveillance:manual_signoff:700",
                        label="Manual TARIC signoff",
                        category="manual_signoff",
                        field_key="manual_signoff",
                        blocking=False,
                        reason="Synthetic surveillance measure requires reviewer signoff.",
                        measure_type_id=700,
                        citation="Synthetic OJ L 1/2026",
                    )
                ],
                regulatory_summary="MFN duty 6.5%; surveillance measure requires review.",
            ),
            _enrichment("line-002"),
        ],
    )
    return build_declaration_packet_review_export(
        job_id="job-synthetic-001",
        shipment_id="shipment-synthetic-001",
        generated_at=FIXED_TIMESTAMP,
        packet_summary=_packet_summary(),
        line_groups=[group],
        group_classification_summaries=group_summaries,
        manual_taric_overrides=[manual_override],
        taric_ntm_statuses=taric_statuses,
        export_warnings=[
            "Synthetic packet includes one blocker; workbook export should flag review."
        ],
        audit_metadata=DeclarationPacketReviewAuditMetadata(
            source="synthetic_test_fixture",
            source_id="packet-review-export-dto",
            workflow="packet_review_export",
            correlation_id="corr-synthetic-001",
            fixture_id="synthetic_packet_review_export",
            notes=["Synthetic data only."],
            attributes={"ticket": "T302"},
        ),
    )


def _packet_summary():
    issue = DocumentValidationIssue(
        issue_id="missing_primary_goods_invoice",
        severity=DocumentValidationSeverity.BLOCKING,
        field_key="document.primary_goods_document",
        document="synthetic_invoice.pdf",
        page_range=[1],
        message="No primary goods invoice selected.",
        evidence_snippets=["No primary invoice marker found."],
        suggested_action="Select the primary goods invoice before export.",
    )
    return build_packet_review_summary(
        DocumentValidationReport(
            status=DocumentValidationStatus.BLOCKED,
            issues=[issue],
            blocking_issue_count=1,
            can_process=False,
            requires_primary_invoice_confirmation=True,
        )
    )


def _group() -> DeclarationLineReviewGroup:
    lines = [_line("line-001"), _line("line-002")]
    return DeclarationLineReviewGroup(
        group_id="group-synthetic-polymer",
        grouping_code_source=DeclarationLineGroupingCodeSource.SELECTED_TARIC,
        grouping_code="3901209000",
        normalized_description_family="synthetic polymer",
        line_ids=[line.line_id for line in lines],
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


def _workbench(line_id: str, *, second_line: bool = False) -> DeclarationClassificationWorkbench:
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
                reasoning=(
                    "Second line evidence supports the same polymer candidate."
                    if second_line
                    else "Synthetic evidence supports classification as HDPE primary forms."
                ),
                selected=True,
            )
        ],
        confidence=ConfidenceLevel.HIGH,
        missing_classification_attributes=["polymer density"],
        bti_references=["DEBTI-2026-001 - synthetic"],
        decision=DeclarationClassificationDecision(selected_taric_code="3901209000"),
    )


def _enrichment(
    line_id: str,
    *,
    measure_risks: list[TaricMeasureRisk] | None = None,
    review_actions: list[DeclarationTaricReviewAction] | None = None,
    regulatory_summary: str = "MFN duty 6.5%; no TARIC/NTM risks.",
) -> DeclarationTaricEnrichment:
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
        measure_risks=measure_risks or [],
        review_actions=review_actions or [],
        regulatory_summary=regulatory_summary,
    )
