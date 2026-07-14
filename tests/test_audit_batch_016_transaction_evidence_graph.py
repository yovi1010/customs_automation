"""AUDIT-BATCH-016 transaction-scoped evidence graph regressions."""

from __future__ import annotations

import hashlib
from decimal import Decimal

import pytest

from customs_assistant.batch.document_intelligence.entity_graph import (
    EntityFact,
    EntityGraphLink,
    EntityLinkObservation,
    GraphEntity,
    GraphEntityType,
    LinkDecision,
    PacketEntityGraph,
    build_transaction_evidence_scope,
    detect_transaction_scoped_conflicts,
    review_entity_link,
    sum_transaction_numeric_facts,
)


def _observation(
    observation_id: str,
    source: str,
    target: str,
    payload: str,
) -> EntityLinkObservation:
    return EntityLinkObservation(
        observation_id=observation_id,
        source_entity_id=source,
        target_entity_id=target,
        rule_id="synthetic-reference-match",
        evidence_payload_json=payload,
        evidence_sha256=hashlib.sha256(payload.encode()).hexdigest(),
    )


def _link(
    link_id: str,
    source: str,
    target: str,
    *,
    decision: LinkDecision = LinkDecision.APPROVED,
) -> EntityGraphLink:
    observation = _observation(
        f"obs:{link_id}",
        source,
        target,
        f'{{"link":"{link_id}"}}',
    )
    return EntityGraphLink(
        link_id=link_id,
        source_entity_id=source,
        target_entity_id=target,
        link_type="supports_transaction",
        observation_ids=[observation.observation_id],
        observations=[observation],
        confidence="0.95",
        decision=decision,
    )


def _entity(entity_id: str, entity_type: GraphEntityType) -> GraphEntity:
    return GraphEntity(
        entity_id=entity_id,
        entity_type=entity_type,
        source_document_id=entity_id if "document" in entity_type.value else None,
        observation_ids=[f"obs:entity:{entity_id}"],
    )


def test_set4_only_matching_vehicle_freight_is_consumed() -> None:
    graph = PacketEntityGraph(
        packet_id="set4",
        entities=[
            _entity("transaction:set4", GraphEntityType.TRANSACTION),
            _entity("declaration:set4", GraphEntityType.DECLARATION),
            _entity("freight:X9625EM-X1437EM", GraphEntityType.DOCUMENT),
            _entity("freight:X3389KM-X0521EM", GraphEntityType.DOCUMENT),
            _entity("vehicle:X9625EM", GraphEntityType.VEHICLE),
            _entity("vehicle:X1437EM", GraphEntityType.VEHICLE),
        ],
        links=[
            _link("declaration-to-transaction", "declaration:set4", "transaction:set4"),
            _link("matched-freight", "freight:X9625EM-X1437EM", "transaction:set4"),
            _link("tractor", "vehicle:X9625EM", "transaction:set4"),
            _link("trailer", "vehicle:X1437EM", "transaction:set4"),
        ],
    )

    scope = build_transaction_evidence_scope(graph, "transaction:set4")

    assert "freight:X9625EM-X1437EM" in scope.consumable_entity_ids
    assert "freight:X3389KM-X0521EM" not in scope.consumable_entity_ids
    assert scope.unconsumed_document_entity_ids == ("freight:X3389KM-X0521EM",)

    totals = sum_transaction_numeric_facts(
        graph,
        "transaction:set4",
        [
            EntityFact(
                entity_id="freight:X9625EM-X1437EM",
                field_key="valuation.freight",
                value="1250.00",
                observation_ids=["obs:amount:matched"],
            ),
            EntityFact(
                entity_id="freight:X3389KM-X0521EM",
                field_key="valuation.freight",
                value="999.00",
                observation_ids=["obs:amount:unconsumed"],
            ),
        ],
        field_key="valuation.freight",
    )
    assert totals.total == Decimal("1250.00")
    assert totals.consumed_entity_ids == ("freight:X9625EM-X1437EM",)


def test_set7_packing_lists_attach_to_distinct_containers_and_combine() -> None:
    graph = PacketEntityGraph(
        packet_id="set7",
        entities=[
            _entity("transaction:set7", GraphEntityType.TRANSACTION),
            _entity("packing:1", GraphEntityType.DOCUMENT),
            _entity("packing:2", GraphEntityType.DOCUMENT),
            _entity("container:1", GraphEntityType.CONTAINER),
            _entity("container:2", GraphEntityType.CONTAINER),
        ],
        links=[
            _link("packing-1-container-1", "packing:1", "container:1"),
            _link("packing-2-container-2", "packing:2", "container:2"),
            _link("container-1-transaction", "container:1", "transaction:set7"),
            _link("container-2-transaction", "container:2", "transaction:set7"),
        ],
    )
    facts = [
        EntityFact(
            entity_id="container:1",
            field_key="package.count",
            value="10",
            observation_ids=["obs:packing:1"],
        ),
        EntityFact(
            entity_id="container:2",
            field_key="package.count",
            value="14",
            observation_ids=["obs:packing:2"],
        ),
    ]

    assert detect_transaction_scoped_conflicts(
        graph,
        "transaction:set7",
        facts,
    ) == []
    combined = sum_transaction_numeric_facts(
        graph,
        "transaction:set7",
        facts,
        field_key="package.count",
    )
    assert combined.total == Decimal("24")
    assert combined.consumed_entity_ids == ("container:1", "container:2")


def test_coa_rows_attach_to_grade_and_split_bf395m_lot_quantities() -> None:
    graph = PacketEntityGraph(
        packet_id="set7-bf395m",
        entities=[
            _entity("transaction:set7", GraphEntityType.TRANSACTION),
            _entity("coa:bf395m", GraphEntityType.DOCUMENT),
            _entity("grade:BF395M", GraphEntityType.PRODUCT_GRADE),
            _entity("lot:BF395M", GraphEntityType.LOT),
            _entity("line:BF395M:1", GraphEntityType.LINE),
            _entity("line:BF395M:2", GraphEntityType.LINE),
        ],
        links=[
            _link("coa-grade", "coa:bf395m", "grade:BF395M"),
            _link("coa-lot", "coa:bf395m", "lot:BF395M"),
            _link("lot-transaction", "lot:BF395M", "transaction:set7"),
            _link("line-1-lot", "line:BF395M:1", "lot:BF395M"),
            _link("line-2-lot", "line:BF395M:2", "lot:BF395M"),
        ],
    )
    quantities = [
        EntityFact(
            entity_id="line:BF395M:1",
            field_key="goods.quantity_kg",
            value="9900",
            observation_ids=["obs:bf395m:1"],
        ),
        EntityFact(
            entity_id="line:BF395M:2",
            field_key="goods.quantity_kg",
            value="4950",
            observation_ids=["obs:bf395m:2"],
        ),
    ]

    total = sum_transaction_numeric_facts(
        graph,
        "transaction:set7",
        quantities,
        field_key="goods.quantity_kg",
    )

    assert total.total == Decimal("14850")
    assert set(build_transaction_evidence_scope(graph, "transaction:set7").consumable_entity_ids) >= {
        "coa:bf395m",
        "grade:BF395M",
        "lot:BF395M",
        "line:BF395M:1",
        "line:BF395M:2",
    }


def test_ambiguous_link_blocks_scope_and_review_decisions_are_reversible() -> None:
    candidate = _link(
        "ambiguous-service-invoice",
        "document:service",
        "transaction:1",
        decision=LinkDecision.CANDIDATE,
    )
    graph = PacketEntityGraph(
        packet_id="ambiguous",
        entities=[
            _entity("transaction:1", GraphEntityType.TRANSACTION),
            _entity("document:service", GraphEntityType.DOCUMENT),
        ],
        links=[candidate],
    )

    scope = build_transaction_evidence_scope(graph, "transaction:1")
    assert scope.ready is False
    assert scope.ambiguous_link_ids == ("ambiguous-service-invoice",)
    assert "document:service" not in scope.consumable_entity_ids
    with pytest.raises(ValueError, match="ambiguous"):
        sum_transaction_numeric_facts(
            graph,
            "transaction:1",
            [
                EntityFact(
                    entity_id="document:service",
                    field_key="valuation.service_charge",
                    value="100.00",
                    observation_ids=["obs:charge"],
                )
            ],
            field_key="valuation.service_charge",
        )

    approved = review_entity_link(candidate, decision=LinkDecision.APPROVED, reviewer_command_id="cmd-1")
    rejected = review_entity_link(approved, decision=LinkDecision.REJECTED, reviewer_command_id="cmd-2")
    reopened = review_entity_link(rejected, decision=LinkDecision.CANDIDATE, reviewer_command_id="cmd-3")

    assert reopened.decision is LinkDecision.CANDIDATE
    assert reopened.reviewer_command_ids == ("cmd-1", "cmd-2", "cmd-3")
