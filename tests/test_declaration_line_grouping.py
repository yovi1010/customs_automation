"""Tests for deterministic declaration line review grouping."""

from __future__ import annotations

from decimal import Decimal

from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationDecision,
    DeclarationClassificationDecisionStatus,
    DeclarationClassificationWorkbench,
)
from customs_assistant.batch.declaration_line_grouping import (
    DeclarationLineGroupingCodeSource,
    group_declaration_lines_for_review,
)
from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine


def test_same_selected_taric_and_description_family_are_grouped() -> None:
    """Lines with the same selected TARIC and normalized family share a group."""

    groups = group_declaration_lines_for_review(
        [
            _line("line-002", description="HDPE granules grade B", value="200.00"),
            _line("line-001", description="HDPE granules grade A", value="100.00"),
        ],
        [
            _workbench("line-001", selected_taric_code="3901209000"),
            _workbench("line-002", selected_taric_code="3901.20.90.00"),
        ],
    )

    assert len(groups) == 1
    assert groups[0].grouping_code_source is DeclarationLineGroupingCodeSource.SELECTED_TARIC
    assert groups[0].grouping_code == "3901209000"
    assert groups[0].line_ids == ["line-001", "line-002"]
    assert groups[0].total_value == Decimal("300.00")
    assert groups[0].currency == "EUR"
    assert groups[0].review_required is False


def test_same_taric_with_different_description_families_are_separated() -> None:
    """Same-code lines remain separate when their normalized descriptions differ."""

    groups = group_declaration_lines_for_review(
        [
            _line("line-001", description="Cotton knit shirts"),
            _line("line-002", description="Cotton woven trousers"),
        ],
        [
            _workbench("line-001", selected_taric_code="6109100000"),
            _workbench("line-002", selected_taric_code="6109100000"),
        ],
    )

    assert [group.line_ids for group in groups] == [["line-001"], ["line-002"]]
    assert {group.normalized_description_family for group in groups} == {
        "cotton knit shirts",
        "cotton woven trousers",
    }


def test_printed_document_code_groups_when_selected_taric_is_missing() -> None:
    """Printed source codes are the deterministic fallback grouping key."""

    groups = group_declaration_lines_for_review(
        [
            _line("line-001", description="PVC resin grade 267RD", hs_code="3904.10.00"),
            _line("line-002", description="PVC resin grade 268RC", hs_code="39041000"),
        ],
        [
            _workbench("line-001", selected_taric_code=None),
            _workbench("line-002", selected_taric_code=None),
        ],
    )

    assert len(groups) == 1
    assert groups[0].grouping_code_source is DeclarationLineGroupingCodeSource.PRINTED_DOCUMENT_CODE
    assert groups[0].grouping_code == "39041000"
    assert groups[0].line_ids == ["line-001", "line-002"]


def test_no_code_group_requires_review() -> None:
    """Groups without selected or printed codes are explicitly review-required."""

    groups = group_declaration_lines_for_review(
        [_line("line-001", description="Uncoded textile samples", hs_code=None)]
    )

    assert len(groups) == 1
    assert groups[0].grouping_code_source is DeclarationLineGroupingCodeSource.NO_CODE
    assert groups[0].grouping_code is None
    assert groups[0].review_required is True
    assert any("No selected TARIC or printed document code" in reason for reason in groups[0].review_reasons)


def test_mixed_currencies_have_no_group_total_and_require_review() -> None:
    """Mixed currencies must not produce a misleading aggregate total."""

    groups = group_declaration_lines_for_review(
        [
            _line("line-001", description="Machine parts", value="100.00", currency="EUR"),
            _line("line-002", description="Machine parts", value="120.00", currency="USD"),
        ],
        [
            _workbench("line-001", selected_taric_code="8483908990"),
            _workbench("line-002", selected_taric_code="8483908990"),
        ],
    )

    assert len(groups) == 1
    assert groups[0].total_value is None
    assert groups[0].currency is None
    assert groups[0].review_required is True
    assert any("Mixed line currencies" in reason for reason in groups[0].review_reasons)


def test_unit_token_currency_does_not_create_misleading_total() -> None:
    """Quantity-unit tokens in the currency field require review."""

    groups = group_declaration_lines_for_review(
        [_line("line-001", description="HDPE granules", value="100.00", currency="KGS")],
        [_workbench("line-001", selected_taric_code="3901209000")],
    )

    assert len(groups) == 1
    assert groups[0].total_value is None
    assert groups[0].currency is None
    assert groups[0].review_required is True
    assert any(
        "invalid or ambiguous" in reason and "KGS" in reason
        for reason in groups[0].review_reasons
    )


def test_unparseable_value_does_not_crash_and_requires_review() -> None:
    """Bad value text should make totals unavailable instead of raising."""

    groups = group_declaration_lines_for_review(
        [_line("line-001", description="Steel fasteners", value="not available")],
        [_workbench("line-001", selected_taric_code="7318158898")],
    )

    assert len(groups) == 1
    assert groups[0].total_value is None
    assert groups[0].review_required is True
    assert any("line-001" in reason and "could not be parsed" in reason for reason in groups[0].review_reasons)


def test_group_ids_are_stable_for_input_order_changes() -> None:
    """Group IDs and memberships must be independent of input ordering."""

    lines = [
        _line("line-002", description="HDPE granules grade B", value="200.00"),
        _line("line-001", description="HDPE granules grade A", value="100.00"),
    ]
    workbenches = [
        _workbench("line-002", selected_taric_code="3901209000"),
        _workbench("line-001", selected_taric_code="3901209000"),
    ]

    forward = group_declaration_lines_for_review(lines, workbenches)
    reversed_order = group_declaration_lines_for_review(list(reversed(lines)), list(reversed(workbenches)))

    assert [group.group_id for group in forward] == [group.group_id for group in reversed_order]
    assert [group.line_ids for group in forward] == [group.line_ids for group in reversed_order]


def test_output_order_is_deterministic() -> None:
    """Groups sort predictably by source priority, code, and description key."""

    groups = group_declaration_lines_for_review(
        [
            _line("line-004", description="No-code spare part", hs_code=None),
            _line("line-003", description="Printed code gasket", hs_code="40169300"),
            _line("line-002", description="Selected code pump", hs_code="8413"),
            _line("line-001", description="Selected code motor", hs_code="8501"),
        ],
        [
            _workbench("line-002", selected_taric_code="8413308000"),
            _workbench("line-001", selected_taric_code="8501101000"),
        ],
    )

    assert [(group.grouping_code_source, group.grouping_code, group.line_ids) for group in groups] == [
        (DeclarationLineGroupingCodeSource.SELECTED_TARIC, "8413308000", ["line-002"]),
        (DeclarationLineGroupingCodeSource.SELECTED_TARIC, "8501101000", ["line-001"]),
        (DeclarationLineGroupingCodeSource.PRINTED_DOCUMENT_CODE, "40169300", ["line-003"]),
        (DeclarationLineGroupingCodeSource.NO_CODE, None, ["line-004"]),
    ]


def _line(
    line_id: str,
    *,
    description: str,
    hs_code: str | None = "39012090",
    value: str | None = "100.00",
    currency: str = "EUR",
) -> NormalizedDeclarationLine:
    return NormalizedDeclarationLine(
        line_id=line_id,
        source_line_id=f"src-{line_id}",
        description=description,
        value=value,
        currency=currency,
        hs_code=hs_code,
    )


def _workbench(
    line_id: str,
    *,
    selected_taric_code: str | None,
) -> DeclarationClassificationWorkbench:
    return DeclarationClassificationWorkbench(
        line_id=line_id,
        source_line_id=f"src-{line_id}",
        description="Synthetic classification workbench",
        decision=DeclarationClassificationDecision(
            status=(
                DeclarationClassificationDecisionStatus.APPROVED
                if selected_taric_code
                else DeclarationClassificationDecisionStatus.PENDING
            ),
            selected_taric_code=selected_taric_code,
        ),
    )
