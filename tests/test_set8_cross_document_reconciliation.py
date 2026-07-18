"""Synthetic SET_8-shaped cross-document reconciliation regression."""

from datetime import UTC, datetime
from decimal import Decimal

from customs_assistant.batch.document_intelligence.entity_graph import (
    AllocationDecision,
    EntityGraphLink,
    GraphEntity,
    GraphEntityType,
    LinkDecision,
    PacketEntityGraph,
    allocate_charge,
)
from customs_assistant.batch.document_intelligence.models import (
    DocumentBundle,
    DocumentRecord,
    DocumentType,
)
from customs_assistant.batch.document_intelligence.snapshots import (
    ReviewedDocumentRole,
    ReviewedPacketSnapshot,
)
from customs_assistant.batch.domain_dossiers import build_snapshot_bound_domain_dossiers
from customs_assistant.core.observations import ExactCustomsNumber


def _amount(value: str) -> ExactCustomsNumber:
    return ExactCustomsNumber.parse(value, locale="en-US", currency="USD")


def _approved_link(
    link_id: str,
    source: str,
    target: str,
    *,
    scope: str,
    covered: tuple[str, ...] = (),
    usable_for: tuple[str, ...] = (),
) -> EntityGraphLink:
    return EntityGraphLink(
        link_id=link_id,
        source_entity_id=source,
        target_entity_id=target,
        link_type="supports_transaction_evidence",
        scope=scope,
        covered_entity_ids=covered,
        observation_ids=(f"obs:{link_id}",),
        confidence=Decimal("1"),
        decision=LinkDecision.APPROVED,
        usable_for=usable_for,
    )


def _set8_packet() -> tuple[ReviewedPacketSnapshot, DocumentBundle]:
    lines = ("line-1", "line-2")
    links = (
        _approved_link(
            "invoice-transaction",
            "invoice-1",
            "transaction-1",
            scope="invoice",
            covered=lines,
            usable_for=("classification", "origin", "valuation"),
        ),
        _approved_link(
            "invoice-line-1",
            "line-1",
            "invoice-1",
            scope="line",
            covered=("line-1",),
            usable_for=("classification", "origin", "valuation"),
        ),
        _approved_link(
            "invoice-line-2",
            "line-2",
            "invoice-1",
            scope="line",
            covered=("line-2",),
            usable_for=("classification", "origin", "valuation"),
        ),
        _approved_link(
            "packing-shipment",
            "doc-packing",
            "invoice-1",
            scope="shipment",
            covered=lines,
            usable_for=("classification",),
        ),
        _approved_link(
            "bill-of-lading-shipment",
            "doc-bl",
            "transaction-1",
            scope="shipment",
            covered=lines,
            usable_for=("transport", "valuation"),
        ),
        _approved_link(
            "coo-covered-lines",
            "doc-coo",
            "invoice-1",
            scope="line",
            covered=lines,
            usable_for=("origin",),
        ),
        _approved_link(
            "insurance-transaction",
            "charge-insurance",
            "transaction-1",
            scope="invoice",
            covered=lines,
            usable_for=("valuation",),
        ),
        _approved_link(
            "service-transaction",
            "charge-service",
            "transaction-1",
            scope="invoice",
            covered=lines,
            usable_for=("valuation",),
        ),
    )
    insurance = allocate_charge(
        "charge-insurance",
        _amount("250.00"),
        ["transaction-1"],
        field_key="valuation.insurance_amount",
        observation_ids=("obs:insurance-amount",),
    )
    service = allocate_charge(
        "charge-service",
        _amount("100.00"),
        list(lines),
        field_key="valuation.service_amount",
        observation_ids=("obs:service-amount",),
    )
    assert insurance.decision is AllocationDecision.APPROVED
    assert service.decision is AllocationDecision.NEEDS_REVIEW

    graph = PacketEntityGraph(
        packet_id="set8-synthetic",
        entities=(
            GraphEntity(entity_id="transaction-1", entity_type=GraphEntityType.TRANSACTION),
            GraphEntity(
                entity_id="invoice-1",
                entity_type=GraphEntityType.INVOICE,
                source_document_id="record-invoice",
            ),
            GraphEntity(
                entity_id="line-1",
                entity_type=GraphEntityType.LINE,
                source_document_id="record-invoice",
                source_line_id="line-1",
            ),
            GraphEntity(
                entity_id="line-2",
                entity_type=GraphEntityType.LINE,
                source_document_id="record-invoice",
                source_line_id="line-2",
            ),
            GraphEntity(
                entity_id="doc-packing",
                entity_type=GraphEntityType.DOCUMENT,
                source_document_id="record-packing",
            ),
            GraphEntity(
                entity_id="doc-bl",
                entity_type=GraphEntityType.TRANSPORT_DOCUMENT,
                source_document_id="record-bl",
            ),
            GraphEntity(
                entity_id="doc-coo",
                entity_type=GraphEntityType.DOCUMENT,
                source_document_id="record-coo",
            ),
            GraphEntity(
                entity_id="charge-insurance",
                entity_type=GraphEntityType.CHARGE,
                source_document_id="record-insurance",
            ),
            GraphEntity(
                entity_id="charge-service",
                entity_type=GraphEntityType.CHARGE,
                source_document_id="record-service",
            ),
        ),
        links=links,
        charge_allocations=(insurance, service),
    )
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="snapshot-set8-synthetic",
        packet_id="set8-synthetic",
        owner_id="owner-1",
        revision=0,
        base_artifact_hashes={},
        command_log_position=0,
        reviewed_values={
            "classification.line-1.description": "Expanded perlite grade A",
            "classification.line-2.description": "Expanded perlite grade B",
            "origin.line-1.preferential_statement": "CN",
            "origin.line-2.preferential_statement": "CN",
            "valuation.line-1.line_amount": "10519.00 USD",
            "valuation.line-2.line_amount": "31340.00 USD",
        },
        reviewed_entities=graph.entities,
        reviewed_links=links,
        reviewed_charge_allocations=(insurance, service),
        reviewed_document_roles=(
            ReviewedDocumentRole(
                document_id="record-coo",
                document_type=DocumentType.CERTIFICATE_OF_ORIGIN.value,
            ),
        ),
        actor_id="reviewer",
        created_at=datetime(2026, 7, 16, tzinfo=UTC),
    )
    bundle = DocumentBundle(
        bundle_id="set8-synthetic",
        documents=(
            DocumentRecord(
                document_id="record-invoice",
                filename="commercial invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
            ),
            DocumentRecord(
                document_id="record-packing",
                filename="packing list.pdf",
                document_type=DocumentType.PACKING_LIST,
            ),
            DocumentRecord(
                document_id="record-bl",
                filename="bill of lading.pdf",
                document_type=DocumentType.BILL_OF_LADING,
            ),
            DocumentRecord(
                document_id="record-coo",
                filename="certificate of origin.pdf",
                document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
            ),
            DocumentRecord(
                document_id="record-insurance",
                filename="insurance certificate.pdf",
                document_type=DocumentType.INSURANCE_CERTIFICATE,
            ),
            DocumentRecord(
                document_id="record-service",
                filename="service invoice.pdf",
                document_type=DocumentType.SERVICE_INVOICE,
            ),
        ),
        entity_graph=graph,
    )
    return snapshot, bundle


def test_set8_reconciles_rows_documents_and_charges_without_domain_leakage() -> None:
    snapshot, bundle = _set8_packet()

    dossiers = build_snapshot_bound_domain_dossiers(
        snapshot=snapshot,
        bundle=bundle,
        line_ids=["line-1", "line-2"],
    )

    classification_links = {item.link_id for item in dossiers.classification.approved_links}
    origin_links = {item.link_id for item in dossiers.origin.approved_links}
    valuation_links = {item.link_id for item in dossiers.valuation.approved_links}
    assert "packing-shipment" in classification_links
    assert "bill-of-lading-shipment" not in classification_links
    assert "coo-covered-lines" in origin_links
    assert "packing-shipment" not in origin_links
    assert "bill-of-lading-shipment" in valuation_links
    assert "coo-covered-lines" not in valuation_links

    assert {item.evidence_kind for item in dossiers.origin.evidence} == {"non_preferential"}
    assert all(item.line_ids in {("line-1",), ("line-2",)} for item in dossiers.origin.evidence)

    # Shipment-level charges need an explicit line allocation basis before a
    # line dossier can consume them, even when the source amount is approved.
    assert dossiers.valuation.charge_allocations == ()
    assert dossiers.valuation.ambiguous_allocation_ids == (
        "charge-insurance",
        "charge-service",
    )
    assert dossiers.valuation.status == "needs_review"
    assert dossiers.classification.status == "ready"
    assert dossiers.origin.status == "ready"

    goods_total = sum(item.amount for item in dossiers.valuation.amounts if item.field_key == "line_amount")
    assert goods_total == Decimal("41859.00")
    assert "charge-insurance" not in dossiers.classification.model_dump_json()
    assert "charge-service" not in dossiers.classification.model_dump_json()
    assert "250.00" not in dossiers.classification.model_dump_json()
    assert "charge-insurance" not in dossiers.origin.model_dump_json()


def test_set8_ambiguous_certificate_coverage_cannot_auto_promote() -> None:
    snapshot, bundle = _set8_packet()
    candidate = EntityGraphLink(
        link_id="coo-ambiguous-coverage",
        source_entity_id="doc-coo",
        target_entity_id="invoice-1",
        link_type="possible_origin_support",
        scope="invoice",
        observation_ids=("obs:coo-ambiguous",),
        confidence=Decimal("0.70"),
        decision=LinkDecision.CANDIDATE,
        usable_for=("origin",),
    )
    revised = ReviewedPacketSnapshot.build(
        snapshot_id="snapshot-set8-ambiguous",
        packet_id=snapshot.packet_id,
        owner_id=snapshot.owner_id,
        revision=1,
        base_artifact_hashes=dict(snapshot.base_artifact_hashes),
        command_log_position=1,
        reviewed_values=dict(snapshot.reviewed_values),
        reviewed_entities=snapshot.reviewed_entities,
        reviewed_links=(*snapshot.reviewed_links, candidate),
        reviewed_charge_allocations=snapshot.reviewed_charge_allocations,
        reviewed_document_roles=snapshot.reviewed_document_roles,
        actor_id="reviewer",
        created_at=datetime(2026, 7, 16, tzinfo=UTC),
    )

    dossiers = build_snapshot_bound_domain_dossiers(
        snapshot=revised,
        bundle=bundle,
        line_ids=["line-1", "line-2"],
    )

    assert dossiers.origin.status == "needs_review"
    assert dossiers.origin.ambiguous_link_ids == ("coo-ambiguous-coverage",)
    assert "coo-ambiguous-coverage" not in {item.link_id for item in dossiers.origin.approved_links}
    assert dossiers.classification.status == "ready"


def test_set8_approved_amount_cannot_bypass_candidate_charge_coverage() -> None:
    snapshot, bundle = _set8_packet()
    links = tuple(
        link.model_copy(update={"decision": LinkDecision.CANDIDATE})
        if link.link_id == "insurance-transaction"
        else link
        for link in snapshot.reviewed_links
    )
    revised = ReviewedPacketSnapshot.build(
        snapshot_id="snapshot-set8-candidate-insurance",
        packet_id=snapshot.packet_id,
        owner_id=snapshot.owner_id,
        revision=1,
        base_artifact_hashes=dict(snapshot.base_artifact_hashes),
        command_log_position=1,
        reviewed_values=dict(snapshot.reviewed_values),
        reviewed_entities=snapshot.reviewed_entities,
        reviewed_links=links,
        reviewed_charge_allocations=snapshot.reviewed_charge_allocations,
        reviewed_document_roles=snapshot.reviewed_document_roles,
        actor_id="reviewer",
        created_at=datetime(2026, 7, 16, tzinfo=UTC),
    )

    dossiers = build_snapshot_bound_domain_dossiers(
        snapshot=revised,
        bundle=bundle,
        line_ids=["line-1", "line-2"],
    )

    assert dossiers.valuation.charge_allocations == ()
    assert "insurance-transaction" in dossiers.valuation.ambiguous_link_ids
    assert dossiers.valuation.status == "needs_review"
    assert "charge-insurance" not in dossiers.classification.model_dump_json()
    assert "charge-insurance" not in dossiers.origin.model_dump_json()
