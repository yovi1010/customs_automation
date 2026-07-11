"""Exact deterministic charge and supporting-document allocation tests."""

from decimal import Decimal

from customs_assistant.batch.document_intelligence.entity_graph import (
    AllocationDecision,
    allocate_charge,
)
from customs_assistant.core.observations import ExactCustomsNumber


def _amount(value: str) -> ExactCustomsNumber:
    return ExactCustomsNumber.parse(value, locale="en-US", currency="EUR")


def test_single_invoice_charge_is_fully_allocated() -> None:
    result = allocate_charge("freight-1", _amount("100.00"), ["invoice-1"])

    assert result.decision == AllocationDecision.APPROVED
    assert result.allocations[0].amount.value == Decimal("100.00")
    assert result.allocations[0].target_entity_id == "invoice-1"


def test_weighted_split_is_exact_and_has_no_double_counting() -> None:
    result = allocate_charge(
        "freight-1",
        _amount("100.00"),
        ["line-1", "line-2", "line-3"],
        weights={"line-1": Decimal("1"), "line-2": Decimal("1"), "line-3": Decimal("1")},
    )

    assert result.decision == AllocationDecision.APPROVED
    assert sum(item.amount.value or Decimal("0") for item in result.allocations) == Decimal("100.00")
    assert [item.amount.value for item in result.allocations] == [
        Decimal("33.34"),
        Decimal("33.33"),
        Decimal("33.33"),
    ]


def test_ambiguous_multi_target_allocation_requires_review() -> None:
    result = allocate_charge("insurance-1", _amount("50.00"), ["invoice-1", "invoice-2"])

    assert result.decision == AllocationDecision.NEEDS_REVIEW
    assert result.allocations == ()
    assert result.review_reason == "allocation_basis_missing"
