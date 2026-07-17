"""Exact deterministic charge and supporting-document allocation tests."""

from decimal import Decimal

import pytest
from pydantic import ValidationError

from customs_assistant.batch.document_intelligence.entity_graph import (
    AllocationDecision,
    ChargeAllocation,
    ChargeAllocationResult,
    GraphEntity,
    PacketEntityGraph,
    allocate_charge,
)
from customs_assistant.batch.document_intelligence.models import (
    InsuranceAmountSemanticLevel,
    InsuranceInclusionDecision,
    InsuranceMonetaryFact,
)
from customs_assistant.core.models import EvidenceFact, EvidenceProvenance
from customs_assistant.core.observations import ExactCustomsNumber


def _amount(value: str) -> ExactCustomsNumber:
    return ExactCustomsNumber.parse(value, locale="en-US", currency="EUR")


def test_single_invoice_charge_is_fully_allocated() -> None:
    result = allocate_charge(
        "freight-1",
        _amount("100.00"),
        ["invoice-1"],
        field_key="valuation.freight",
        observation_ids=("obs-freight",),
        reviewer_command_id="command-1",
    )

    assert result.decision == AllocationDecision.APPROVED
    assert result.field_key == "valuation.freight"
    assert result.source_amount == _amount("100.00")
    assert result.observation_ids == ("obs-freight",)
    assert result.reviewer_command_id == "command-1"
    assert result.allocations[0].amount.value == Decimal("100.00")
    assert result.allocations[0].target_entity_id == "invoice-1"


def test_weighted_split_is_exact_and_has_no_double_counting() -> None:
    result = allocate_charge(
        "freight-1",
        _amount("100.00"),
        ["line-1", "line-2", "line-3"],
        weights={"line-1": Decimal("1"), "line-2": Decimal("1"), "line-3": Decimal("1")},
        observation_ids=("obs-freight",),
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
    assert result.source_amount == _amount("50.00")


def test_insurance_amount_semantics_remain_separate_from_charge_allocation() -> None:
    """Allocation authority cannot turn insured value into an includable cost."""

    insured_value = EvidenceFact(
        key="insurance.insured_value",
        value="46,044.90 USD",
        provenance=[
            EvidenceProvenance(
                source_document="insurance-certificate.pdf",
                source_type="synthetic",
                field_path="insurance.insured_value",
                excerpt="Insured Value: USD 46,044.90",
            )
        ],
    )
    with pytest.raises(ValidationError, match="insured value cannot be included"):
        InsuranceMonetaryFact(
            amount=insured_value,
            currency="USD",
            semantic_level=InsuranceAmountSemanticLevel.INSURED_VALUE,
            inclusion_decision=InsuranceInclusionDecision.INCLUDE,
            reviewer_command_id="review-command-set8-005",
        )

    premium = insured_value.model_copy(
        update={
            "key": "insurance.premium_or_cost",
            "value": "125.00 USD",
        },
        deep=True,
    )
    with pytest.raises(ValidationError, match="requires reviewer_command_id"):
        InsuranceMonetaryFact(
            amount=premium,
            currency="USD",
            semantic_level=InsuranceAmountSemanticLevel.PREMIUM_OR_COST,
            inclusion_decision=InsuranceInclusionDecision.INCLUDE,
        )


def test_deterministic_allocation_without_source_authority_requires_review() -> None:
    result = allocate_charge("freight-1", _amount("100.00"), ["invoice-1"])

    assert result.decision == AllocationDecision.NEEDS_REVIEW
    assert result.allocations == ()
    assert result.review_reason == "allocation_authority_missing"


def test_packet_graph_rejects_unknown_or_incompatible_allocation_entities() -> None:
    allocation = allocate_charge(
        "charge-1",
        _amount("100.00"),
        ["missing-invoice"],
        observation_ids=("obs-charge",),
    )

    with pytest.raises(ValidationError, match="unknown allocation target"):
        PacketEntityGraph(
            entities=[GraphEntity(entity_id="charge-1", entity_type="charge")],
            charge_allocations=[allocation],
        )

    with pytest.raises(ValidationError, match="allocation source must be a charge"):
        PacketEntityGraph(
            entities=[
                GraphEntity(entity_id="charge-1", entity_type="document"),
                GraphEntity(entity_id="missing-invoice", entity_type="invoice"),
            ],
            charge_allocations=[allocation],
        )

    with pytest.raises(ValidationError, match="unsupported allocation target"):
        PacketEntityGraph(
            entities=[
                GraphEntity(entity_id="charge-1", entity_type="charge"),
                GraphEntity(entity_id="missing-invoice", entity_type="document"),
            ],
            charge_allocations=[allocation],
        )


def test_packet_graph_rejects_allocation_that_does_not_conserve_source_amount() -> None:
    with pytest.raises(ValidationError, match="allocation total does not match source amount"):
        ChargeAllocationResult(
            charge_entity_id="charge-1",
            decision=AllocationDecision.APPROVED,
            source_amount=_amount("100.00"),
            observation_ids=("obs-charge",),
            allocations=(
                ChargeAllocation(
                    allocation_id="allocation:charge-1:invoice-1",
                    charge_entity_id="charge-1",
                    target_entity_id="invoice-1",
                    amount=_amount("90.00"),
                ),
            ),
        )


def test_approved_allocation_requires_exact_source_and_authority() -> None:
    allocation = ChargeAllocation(
        allocation_id="allocation:charge-1:invoice-1",
        charge_entity_id="charge-1",
        target_entity_id="invoice-1",
        amount=_amount("100.00"),
    )

    with pytest.raises(ValidationError, match="exact source amount"):
        ChargeAllocationResult(
            charge_entity_id="charge-1",
            decision=AllocationDecision.APPROVED,
            observation_ids=("obs-charge",),
            allocations=(allocation,),
        )
    with pytest.raises(ValidationError, match="evidence or reviewer command"):
        ChargeAllocationResult(
            charge_entity_id="charge-1",
            decision=AllocationDecision.APPROVED,
            source_amount=_amount("100.00"),
            allocations=(allocation,),
        )
    with pytest.raises(ValidationError, match="cannot carry authoritative allocations"):
        ChargeAllocationResult(
            charge_entity_id="charge-1",
            decision=AllocationDecision.NEEDS_REVIEW,
            source_amount=_amount("100.00"),
            observation_ids=("obs-charge",),
            allocations=(allocation,),
        )


def test_graph_v2_owns_allocations_and_historical_v1_stays_readable() -> None:
    """Legacy v1 proposals migrate to explicit review instead of failing load."""

    assert PacketEntityGraph().schema_version == "packet_entity_graph.v2"
    historical = PacketEntityGraph.model_validate({"schema_version": "packet_entity_graph.v1"})
    assert historical.charge_allocations == ()

    legacy_allocation = ChargeAllocation(
        allocation_id="legacy:charge-1:invoice-1",
        charge_entity_id="charge-1",
        target_entity_id="invoice-1",
        amount=_amount("100.00"),
    )
    migrated = PacketEntityGraph.model_validate(
        {
            "schema_version": "packet_entity_graph.v1",
            "charge_allocations": [
                {
                    "charge_entity_id": "charge-1",
                    "decision": "approved",
                    "allocations": [legacy_allocation.model_dump(mode="json")],
                }
            ],
        }
    )

    assert migrated.schema_version == "packet_entity_graph.v2"
    assert migrated.charge_allocations[0].decision is AllocationDecision.NEEDS_REVIEW
    assert migrated.charge_allocations[0].allocations == ()
    assert migrated.charge_allocations[0].candidate_allocations == (legacy_allocation,)
    assert migrated.charge_allocations[0].source_amount == _amount("100.00")
    assert migrated.charge_allocations[0].review_reason == ("legacy_allocation_requires_revalidation")
    assert migrated.migration_issues[0].severity == "blocking"
    assert any(entity.entity_id == "charge-1" for entity in migrated.entities)


def test_v1_migration_consolidates_multiple_results_for_the_same_charge() -> None:
    """A valid v1 graph must not become unloadable under v2 uniqueness rules."""

    migrated = PacketEntityGraph.model_validate(
        {
            "schema_version": "packet_entity_graph.v1",
            "entities": [
                {"entity_id": "charge-1", "entity_type": "charge"},
                {"entity_id": "invoice-1", "entity_type": "invoice"},
                {"entity_id": "invoice-2", "entity_type": "invoice"},
            ],
            "charge_allocations": [
                {
                    "charge_entity_id": "charge-1",
                    "decision": "approved",
                    "field_key": "valuation.freight",
                    "observation_ids": ["obs-1"],
                    "allocations": [
                        ChargeAllocation(
                            allocation_id="legacy:charge-1:invoice-1",
                            charge_entity_id="charge-1",
                            target_entity_id="invoice-1",
                            amount=_amount("60.00"),
                        ).model_dump(mode="json")
                    ],
                },
                {
                    "charge_entity_id": "charge-1",
                    "decision": "approved",
                    "field_key": "valuation.freight",
                    "observation_ids": ["obs-2"],
                    "allocations": [
                        ChargeAllocation(
                            allocation_id="legacy:charge-1:invoice-2",
                            charge_entity_id="charge-1",
                            target_entity_id="invoice-2",
                            amount=_amount("40.00"),
                        ).model_dump(mode="json")
                    ],
                },
            ],
        }
    )

    assert len(migrated.charge_allocations) == 1
    result = migrated.charge_allocations[0]
    assert result.decision is AllocationDecision.NEEDS_REVIEW
    assert result.source_amount == _amount("100.00")
    assert result.observation_ids == ("obs-1", "obs-2")
    assert [item.target_entity_id for item in result.candidate_allocations] == [
        "invoice-1",
        "invoice-2",
    ]
    assert len(migrated.migration_issues) == 1
