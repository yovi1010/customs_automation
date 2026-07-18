"""Tests for group TARIC/NTM enrichment status summaries."""

from __future__ import annotations

from customs_assistant.batch.declaration_group_classification import (
    DeclarationGroupTaricDownstreamStatus,
    build_group_taric_enrichment_statuses,
)
from customs_assistant.batch.declaration_line_grouping import (
    DeclarationLineGroupingCodeSource,
    DeclarationLineReviewGroup,
)
from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
from customs_assistant.batch.taric_enrichment import (
    DeclarationTaricEnrichment,
    DeclarationTaricReviewAction,
    PreferentialOpportunity,
)
from customs_assistant.core.models import TaricAdditionalCode, TaricMeasureRisk
from customs_assistant.core.regulatory_context import TaricRegulatoryContext


def test_missing_enrichment_marks_group_not_checked() -> None:
    """A group member without line enrichment is explicitly not checked."""

    statuses = build_group_taric_enrichment_statuses(
        [_group("group-polymer", ["line-001"])],
        [],
    )

    assert len(statuses) == 1
    assert statuses[0].status is DeclarationGroupTaricDownstreamStatus.NOT_CHECKED
    assert statuses[0].status.value == "not_checked"
    assert statuses[0].missing_line_ids == ["line-001"]
    assert statuses[0].review_required is True


def test_blocking_taric_action_marks_group_blocked() -> None:
    """A blocking TARIC/NTM action makes the group blocked."""

    statuses = build_group_taric_enrichment_statuses(
        [_group("group-fasteners", ["line-001"])],
        [
            _enrichment(
                "line-001",
                review_actions=[
                    DeclarationTaricReviewAction(
                        action_id="restriction:manual_signoff:277",
                        label="Resolve restriction",
                        category="restriction",
                        field_key="manual_signoff",
                        blocking=True,
                        reason="Import restriction must be resolved.",
                        measure_type_id=277,
                    )
                ],
                blocking_action_count=1,
            )
        ],
    )

    assert statuses[0].status is DeclarationGroupTaricDownstreamStatus.BLOCKED
    assert statuses[0].blocking_action_count == 1
    assert statuses[0].review_actions[0].blocking is True


def test_review_action_marks_group_needs_review() -> None:
    """A non-blocking TARIC/NTM action makes the group review-required."""

    statuses = build_group_taric_enrichment_statuses(
        [_group("group-quota", ["line-001"])],
        [
            _enrichment(
                "line-001",
                review_actions=[
                    DeclarationTaricReviewAction(
                        action_id="quota:quota_claimed:122",
                        label="Review quota claim",
                        category="quota",
                        field_key="quota_claimed",
                        blocking=False,
                        reason="Quota exposure must be reviewed.",
                        measure_type_id=122,
                    )
                ],
            )
        ],
    )

    assert statuses[0].status is DeclarationGroupTaricDownstreamStatus.NEEDS_REVIEW
    assert statuses[0].review_required is True
    assert statuses[0].review_actions[0].field_key == "quota_claimed"


def test_material_risk_marks_group_needs_review_without_review_action() -> None:
    """A material TARIC/NTM risk is not treated as a clean check."""

    statuses = build_group_taric_enrichment_statuses(
        [_group("group-surveillance", ["line-001"])],
        [
            _enrichment(
                "line-001",
                measure_risks=[
                    TaricMeasureRisk(
                        code="8507600000",
                        measure_type_id=700,
                        label="Import surveillance",
                        risk_category="surveillance",
                        severity="review_required",
                    )
                ],
            )
        ],
    )

    assert statuses[0].status is DeclarationGroupTaricDownstreamStatus.NEEDS_REVIEW
    assert statuses[0].measure_risks[0].risk_category == "surveillance"


def test_clean_enrichment_marks_group_checked_no_issues() -> None:
    """A fully enriched group with no actions or material risks is clean."""

    statuses = build_group_taric_enrichment_statuses(
        [_group("group-clean", ["line-001"])],
        [_enrichment("line-001", regulatory_summary="MFN duty 0%; no TARIC measure risks.")],
    )

    assert statuses[0].status is DeclarationGroupTaricDownstreamStatus.CHECKED_NO_ISSUES
    assert statuses[0].status.value == "checked_no_issues"
    assert statuses[0].review_required is False
    assert statuses[0].regulatory_summaries == ["MFN duty 0%; no TARIC measure risks."]


def test_risks_additional_codes_opportunities_and_summary_are_preserved() -> None:
    """Group status preserves reviewer-facing enrichment details."""

    risk = TaricMeasureRisk(
        code="7318150000",
        measure_type_id=552,
        label="Anti-dumping duty",
        risk_category="add_cvd",
        severity="review_required",
        additional_codes=[
            TaricAdditionalCode(
                code="A999",
                type="add_cvd",
                measure_id=552,
                description="Synthetic exporter code",
                required=True,
            )
        ],
    )
    additional_code = TaricAdditionalCode(
        code="B123",
        type="other",
        measure_id=777,
        description="Synthetic additional code",
        required=True,
    )
    opportunity = PreferentialOpportunity(
        label="EU-Synthetic FTA",
        reason="Synthetic proof of origin should be reviewed.",
        source="agreement_context",
    )

    statuses = build_group_taric_enrichment_statuses(
        [_group("group-detail", ["line-001"])],
        [
            _enrichment(
                "line-001",
                measure_risks=[risk],
                additional_codes=[additional_code],
                preferential_opportunities=[opportunity],
                regulatory_summary="MFN duty 6.5%; ADD/CVD exposure needs review.",
            )
        ],
    )

    status = statuses[0]
    assert status.status is DeclarationGroupTaricDownstreamStatus.NEEDS_REVIEW
    assert status.measure_risks == [risk]
    assert status.additional_codes == [additional_code]
    assert status.line_enrichments[0].measure_risks == [risk]
    assert status.line_enrichments[0].additional_codes == [additional_code]
    assert status.preferential_opportunities == [opportunity]
    assert status.regulatory_summaries == [
        "MFN duty 6.5%; ADD/CVD exposure needs review."
    ]
    assert status.line_enrichments[0].component_statuses.ntm.status == "conditional"


def test_group_status_ordering_is_deterministic() -> None:
    """Statuses are sorted by group key regardless of input order."""

    no_code_group = _group(
        "group-no-code",
        ["line-003"],
        code_source=DeclarationLineGroupingCodeSource.NO_CODE,
        code=None,
        family="uncoded articles",
    )
    selected_second = _group(
        "group-selected-second",
        ["line-002"],
        code="3901909000",
        family="polymer b",
    )
    selected_first = _group(
        "group-selected-first",
        ["line-001"],
        code="3901209000",
        family="polymer a",
    )

    statuses = build_group_taric_enrichment_statuses(
        [no_code_group, selected_second, selected_first],
        [
            _enrichment("line-003"),
            _enrichment("line-002"),
            _enrichment("line-001"),
        ],
    )

    assert [status.group_id for status in statuses] == [
        "group-selected-first",
        "group-selected-second",
        "group-no-code",
    ]
    assert [status.member_line_ids for status in statuses] == [
        ["line-001"],
        ["line-002"],
        ["line-003"],
    ]


def _group(
    group_id: str,
    line_ids: list[str],
    *,
    code_source: DeclarationLineGroupingCodeSource = DeclarationLineGroupingCodeSource.SELECTED_TARIC,
    code: str | None = "3901209000",
    family: str = "synthetic polymer",
) -> DeclarationLineReviewGroup:
    lines = [_line(line_id) for line_id in line_ids]
    return DeclarationLineReviewGroup(
        group_id=group_id,
        grouping_code_source=code_source,
        grouping_code=code,
        normalized_description_family=family,
        line_ids=line_ids,
        lines=lines,
        line_count=len(lines),
    )


def _line(line_id: str) -> NormalizedDeclarationLine:
    return NormalizedDeclarationLine(
        line_id=line_id,
        source_line_id=f"src-{line_id}",
        description="Synthetic polymer articles",
        hs_code="39012090",
    )


def _enrichment(
    line_id: str,
    *,
    measure_risks: list[TaricMeasureRisk] | None = None,
    additional_codes: list[TaricAdditionalCode] | None = None,
    preferential_opportunities: list[PreferentialOpportunity] | None = None,
    review_actions: list[DeclarationTaricReviewAction] | None = None,
    blocking_action_count: int = 0,
    regulatory_summary: str = "MFN duty 0%; 0 TARIC measure risk(s).",
    mfn_duty_rate: float = 0.0,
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
        mfn_duty_rate=mfn_duty_rate,
        measure_risks=measure_risks or [],
        additional_codes=additional_codes or [],
        preferential_opportunities=preferential_opportunities or [],
        review_actions=review_actions or [],
        blocking_action_count=blocking_action_count,
        regulatory_summary=regulatory_summary,
    )
