"""AUDIT-BATCH-009 regressions for invoice representation deduplication."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal

from fasthtml.core import to_xml

from app.components.batch_review_surface import render_packet_review_surface
from app.routes.batch_review_surface import (
    append_packet_review_command,
    build_packet_review_surface,
)
from customs_assistant.batch.document_intelligence.entity_graph import (
    EntityGraphLink,
    GraphEntity,
    InvoiceRelationshipDecision,
    LinkDecision,
    PacketEntityGraph,
    review_invoice_relationship,
)
from customs_assistant.batch.document_intelligence.models import (
    DocumentBundle,
    DocumentInput,
    DocumentRole,
    DocumentType,
)
from customs_assistant.batch.document_intelligence.reconciler import DocumentReconciler
from customs_assistant.batch.document_intelligence.review_commands import ReviewCommandType
from customs_assistant.batch.document_intelligence.review_state import (
    initialize_packet_review_state,
)
from customs_assistant.batch.models import BatchJob

INVOICE = """
COMMERCIAL INVOICE
Invoice No: INV-2026-009
Invoice Date: 2026-07-02
Seller: Synthetic Exporter Ltd
Buyer: Synthetic Importer AD
Currency: EUR
Description | Quantity | Unit | Amount
Filter aid | 500 | KG | 1500.00 EUR
Total Amount: 1500.00 EUR
"""


def _input(filename: str, file_id: int, *, selected: bool = False) -> DocumentInput:
    return DocumentInput(
        filename=filename,
        text=INVOICE,
        file_id=file_id,
        is_primary=selected,
        confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
        confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        reviewer_confirmed=selected,
    )


def test_same_transaction_detection_uses_full_invoice_fingerprint() -> None:
    """Matching identifiers, parties, money, date, and lines create one link."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            _input("invoice.pdf", 1, selected=True),
            _input("invoice.xml", 2),
        ]
    )
    link = next(item for item in bundle.entity_graph.links if item.source_entity_id == "upload:2")
    evidence = json.loads(link.observations[0].evidence_payload_json)
    reasons = set(evidence["reasons"])

    assert link.link_type == "represents_same_invoice_transaction"
    assert {
        "matching invoice invoice_number",
        "matching invoice seller",
        "matching invoice buyer",
        "matching invoice currency",
        "matching invoice amount",
        "matching invoice date",
        "matching invoice line_fingerprint",
    } <= reasons
    assert bundle.declaration_facts.invoice.total_amount is not None
    assert str(bundle.declaration_facts.invoice.total_amount.value) == "1500.00 EUR"


def test_reviewer_relationship_decision_is_reversible_and_evidence_preserving() -> None:
    """False-positive deduplication can be undone and later restored."""

    original = EntityGraphLink(
        link_id="invoice-link-1",
        source_entity_id="invoice-xml",
        target_entity_id="invoice-pdf",
        link_type="represents_same_invoice_transaction",
        confidence=Decimal("0.95"),
        decision=LinkDecision.CANDIDATE,
    )
    independent = review_invoice_relationship(
        original,
        relationship=InvoiceRelationshipDecision.INDEPENDENT_INVOICE,
        reviewer_command_id="review-1",
    )
    restored = review_invoice_relationship(
        independent,
        relationship=InvoiceRelationshipDecision.SAME_TRANSACTION,
        reviewer_command_id="review-2",
    )

    assert independent.link_type == "independent_invoice"
    assert independent.decision is LinkDecision.REJECTED
    assert restored.link_id == original.link_id
    assert restored.link_type == "represents_same_invoice_transaction"
    assert restored.decision is LinkDecision.APPROVED
    assert restored.reviewer_command_id == "review-2"


def test_credit_note_relation_is_distinct_from_duplicate_representation() -> None:
    """A credit note adjusts the canonical invoice instead of replacing it."""

    credit_note = DocumentInput(
        filename="credit_note.pdf",
        file_id=3,
        text=INVOICE.replace("COMMERCIAL INVOICE", "CREDIT NOTE").replace(
            "Total Amount: 1500.00 EUR",
            "Credit amount: 100.00 EUR",
        ),
        confirmed_document_type=DocumentType.CREDIT_NOTE,
        confirmed_role=DocumentRole.SUPPORTING_VALUATION,
        reviewer_confirmed=True,
    )
    bundle = DocumentReconciler().reconcile_documents([_input("invoice.pdf", 1, selected=True), credit_note])

    assert any(
        link.source_entity_id == "upload:3" and link.link_type == "adjusts_invoice_value"
        for link in bundle.entity_graph.links
    )


def test_packet_review_snapshot_retains_candidate_links_for_human_decision() -> None:
    """Candidate relationships remain visible instead of being discarded."""

    link = EntityGraphLink(
        link_id="invoice-link-2",
        source_entity_id="invoice-xml",
        target_entity_id="invoice-pdf",
        link_type="possible_invoice_representation",
        confidence=Decimal("0.65"),
    )
    graph = PacketEntityGraph(
        packet_id="packet-009",
        entities=(
            GraphEntity(entity_id="invoice-pdf", entity_type="document"),
            GraphEntity(entity_id="invoice-xml", entity_type="document"),
        ),
        links=(link,),
    )
    bundle = DocumentBundle(bundle_id="packet-009", entity_graph=graph)

    ledger, _log = initialize_packet_review_state(
        packet_id="packet-009",
        owner_id="reviewer",
        bundle=bundle,
        created_at=datetime(2026, 7, 2, tzinfo=UTC),
    )

    assert ledger.current_snapshot.reviewed_links == (link,)


def test_reviewer_can_reverse_invoice_relationship_through_audited_commands() -> None:
    """The packet surface and command log support reversible transaction decisions."""

    link = EntityGraphLink(
        link_id="invoice-link-3",
        source_entity_id="invoice-xml",
        target_entity_id="invoice-pdf",
        link_type="possible_invoice_representation",
        confidence=Decimal("0.65"),
    )
    graph = PacketEntityGraph(
        packet_id="packet-009-review",
        entities=(
            GraphEntity(entity_id="invoice-pdf", entity_type="document"),
            GraphEntity(entity_id="invoice-xml", entity_type="document"),
        ),
        links=(link,),
    )
    bundle = DocumentBundle(bundle_id="packet-009-review", entity_graph=graph)
    ledger, log = initialize_packet_review_state(
        packet_id="packet-009-review",
        owner_id="reviewer",
        bundle=bundle,
        created_at=datetime(2026, 7, 2, tzinfo=UTC),
    )
    job = BatchJob(
        job_id="packet-009-review",
        owner_id="reviewer",
        document_bundle=bundle,
        packet_snapshot_ledger=ledger,
        packet_review_command_log=log,
    )

    html = to_xml(render_packet_review_surface(build_packet_review_surface(job)))
    assert 'data-invoice-relationship-link="invoice-link-3"' in html
    assert 'value="set_invoice_relationship"' in html
    assert 'value="same_transaction"' in html
    assert 'value="credit_debit_relation"' in html
    assert 'value="independent_invoice"' in html

    append_packet_review_command(
        job,
        actor_id="reviewer",
        expected_revision=0,
        command_type=ReviewCommandType.SET_INVOICE_RELATIONSHIP,
        target_id=link.link_id,
        reason="These documents cover separate purchases.",
        after_value=InvoiceRelationshipDecision.INDEPENDENT_INVOICE.value,
    )
    independent = job.packet_snapshot_ledger.current_snapshot.reviewed_links[0]
    assert independent.link_type == "independent_invoice"
    assert independent.decision is LinkDecision.REJECTED
    assert job.packet_snapshot_ledger.snapshots[0].reviewed_links == (link,)

    append_packet_review_command(
        job,
        actor_id="reviewer",
        expected_revision=1,
        command_type=ReviewCommandType.SET_INVOICE_RELATIONSHIP,
        target_id=link.link_id,
        reason="Rechecked invoice identity fields and confirmed one purchase.",
        after_value=InvoiceRelationshipDecision.SAME_TRANSACTION.value,
    )
    restored = job.packet_snapshot_ledger.current_snapshot.reviewed_links[0]
    assert restored.link_type == "represents_same_invoice_transaction"
    assert restored.decision is LinkDecision.APPROVED
    assert len(job.packet_review_command_log.commands) == 2
    assert restored.reviewer_command_id == job.packet_review_command_log.commands[-1].command_id
