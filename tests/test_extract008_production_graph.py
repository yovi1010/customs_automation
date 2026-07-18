"""Production entity-graph coverage for EXTRACT-008 reconciliation."""

from __future__ import annotations

from decimal import Decimal

import pytest

from customs_assistant.batch.document_intelligence import (
    CertificateOriginGoodsRow,
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentEvidenceUse,
    DocumentInput,
    DocumentReconciler,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    GoodsDeclarationFacts,
    GoodsLineCandidate,
    SupportingDocumentEvidenceItem,
    SupportingEvidenceBucket,
)
from customs_assistant.batch.document_intelligence.entity_graph import (
    AllocationDecision,
    ChargeAllocationResult,
    EntityGraphLink,
    GraphEntity,
    GraphEntityType,
    LinkDecision,
)
from customs_assistant.core.models import EvidenceProvenance


def _invoice(filename: str = "commercial_invoice.pdf") -> DocumentInput:
    return DocumentInput(
        filename=filename,
        file_id=801,
        is_primary=True,
        confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
        confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        text="""
        COMMERCIAL INVOICE
        Invoice No INV-XD8-2026-001
        Description | Quantity | Unit price | Amount
        Phosphoric Acid 85 percent Technical Grade | 1000 KG | 1.00 USD | 1000.00 USD
        Filter Aid Perlite Grade P2 | 500 KG | 2.00 USD | 1000.00 USD
        Total 2000.00 USD
        """,
    )


def _packing(filename: str = "packing_list.pdf") -> DocumentInput:
    return DocumentInput(
        filename=filename,
        file_id=802,
        confirmed_document_type=DocumentType.PACKING_LIST,
        confirmed_role=DocumentRole.SUPPORTING_PACKING,
        text="""
        PACKING LIST
        Invoice No INV-XD8-2026-001
        Phosphoric Acid 85 percent Technical Grade | 1000 KG
        Filter Aid Perlite Grade P2 | 500 KG
        Gross Weight 1550 KG
        """,
    )


def test_production_graph_has_immutable_transaction_invoice_and_line_scope() -> None:
    """A linked packing list covers every applicable primary-invoice row."""

    first = DocumentReconciler(parallel_enabled=False).reconcile_documents(
        [_invoice(), _packing()],
        packet_id="packet-extract-008",
        tenant_id="tenant-test",
    )
    renamed = DocumentReconciler(parallel_enabled=False).reconcile_documents(
        [_invoice("renamed-invoice.pdf"), _packing("renamed-packing.pdf")],
        packet_id="packet-extract-008",
        tenant_id="tenant-test",
    )

    graph = first.entity_graph
    entity_types = {item.entity_type for item in graph.entities}
    assert GraphEntityType.TRANSACTION in entity_types
    assert GraphEntityType.INVOICE in entity_types
    assert GraphEntityType.LINE in entity_types

    lines = [item for item in graph.entities if item.entity_type is GraphEntityType.LINE]
    assert len(lines) == 2
    assert all(item.source_document_id == "upload:801" for item in lines)
    assert all(item.source_line_id for item in lines)

    packing_link = next(item for item in graph.links if item.source_entity_id == "upload:802")
    assert packing_link.decision is LinkDecision.APPROVED
    assert packing_link.scope == "shipment"
    assert set(packing_link.covered_entity_ids) == {item.entity_id for item in lines}
    assert DocumentEvidenceUse.CLASSIFICATION.value in packing_link.usable_for

    immutable_types = {
        GraphEntityType.TRANSACTION,
        GraphEntityType.INVOICE,
        GraphEntityType.LINE,
    }
    assert {
        (item.entity_id, item.entity_type, item.source_document_id, item.source_line_id)
        for item in graph.entities
        if item.entity_type in immutable_types
    } == {
        (item.entity_id, item.entity_type, item.source_document_id, item.source_line_id)
        for item in renamed.entity_graph.entities
        if item.entity_type in immutable_types
    }


def test_origin_proof_without_exact_transaction_or_row_evidence_stays_candidate() -> None:
    """A generic C/O cannot self-authorize from origin text or similarity alone."""

    certificate = DocumentInput(
        filename="certificate_of_origin.pdf",
        file_id=803,
        confirmed_document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
        confirmed_role=DocumentRole.SUPPORTING_ORIGIN,
        text="""
        CERTIFICATE OF ORIGIN
        Country of Origin: China
        Goods: Phosphoric Acid Technical Grade
        """,
    )
    bundle = DocumentReconciler(parallel_enabled=False).reconcile_documents(
        [_invoice(), certificate],
        packet_id="packet-extract-008-origin",
    )

    link = next(item for item in bundle.entity_graph.links if item.source_entity_id == "upload:803")
    assert link.decision is LinkDecision.CANDIDATE
    assert link.covered_entity_ids == ()
    assert link.usable_for == (DocumentEvidenceUse.REVIEW_ONLY.value,)
    assert "preferential" not in link.link_type
    certificate_items = [
        item for item in bundle.supporting_evidence_store.all_items() if item.source_document_id == "upload:803"
    ]
    assert certificate_items
    assert all(item.usable_for == [DocumentEvidenceUse.REVIEW_ONLY] for item in certificate_items)


def test_shared_product_grade_is_not_treated_as_shipment_reference() -> None:
    """A product/SKU token cannot auto-link an otherwise unreferenced document."""

    invoice = DocumentInput(
        filename="invoice.pdf",
        file_id=811,
        is_primary=True,
        confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
        confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        text="""
        COMMERCIAL INVOICE
        Invoice No INV-811
        Description | Quantity | Amount
        HOSTALEN CRP100 BLACK | 1000 KG | 1000 USD
        """,
    )
    support = DocumentInput(
        filename="packing.pdf",
        file_id=812,
        confirmed_document_type=DocumentType.PACKING_LIST,
        confirmed_role=DocumentRole.SUPPORTING_PACKING,
        text="""
        PACKING LIST
        HOSTALEN CRP100 BLACK | 1000 KG
        """,
    )

    bundle = DocumentReconciler(parallel_enabled=False).reconcile_documents(
        [invoice, support],
        packet_id="packet-product-grade-not-reference",
    )

    link = next(item for item in bundle.entity_graph.links if item.source_entity_id == "upload:812")
    assert link.decision is not LinkDecision.APPROVED
    assert link.covered_entity_ids == ()
    assert link.usable_for == (DocumentEvidenceUse.REVIEW_ONLY.value,)


def test_supporting_evidence_carries_immutable_document_identity() -> None:
    """Supporting-store joins use the immutable upload ID, not the display name."""

    bundle = DocumentReconciler(parallel_enabled=False).reconcile_documents(
        [_invoice(), _packing()],
        packet_id="packet-extract-008-provenance",
    )

    items = [
        item for item in bundle.supporting_evidence_store.all_items() if item.source_document == "packing_list.pdf"
    ]
    assert items
    assert {item.source_document_id for item in items} == {"upload:802"}
    assert all(
        provenance.source_document_id == item.source_document_id for item in items for provenance in item.provenance
    )


def test_linked_service_charge_grants_only_field_level_valuation_use() -> None:
    """An exact service-invoice link can carry its typed valuation charge."""

    def fact(
        key: str,
        value: str,
        document_id: str,
        filename: str,
    ) -> DeclarationFact:
        return DeclarationFact(
            key=key,
            category=DeclarationFactCategory.INVOICE,
            value=value,
            anchors=[
                DeclarationSourceAnchor(
                    source_document=filename,
                    source_document_id=document_id,
                    field_path=key,
                    excerpt=value,
                )
            ],
        )

    primary = DocumentRecord(
        document_id="doc-primary",
        filename="invoice.pdf",
        document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE,
    )
    service = DocumentRecord(
        document_id="doc-service",
        filename="service.pdf",
        document_type=DocumentType.SERVICE_INVOICE,
        role=DocumentRole.SUPPORTING_VALUATION,
    )
    primary_bundle = DocumentBundle(documents=[primary])
    primary_bundle.declaration_facts.reference_numbers.invoice_number = fact(
        "reference.invoice_number",
        "INV-SERVICE-42",
        "doc-primary",
        "invoice.pdf",
    )
    service_bundle = DocumentBundle(
        documents=[service],
        declaration_facts=DeclarationFactBundle(
            alternatives=[
                fact(
                    "valuation.service_charge",
                    "150.00 EUR",
                    "doc-service",
                    "service.pdf",
                )
            ]
        ),
    )
    service_bundle.declaration_facts.reference_numbers.invoice_number = fact(
        "reference.invoice_number",
        "INV-SERVICE-42",
        "doc-service",
        "service.pdf",
    )

    link = DocumentReconciler(parallel_enabled=False)._assess_document_link(
        primary,
        service,
        primary_bundle=primary_bundle,
        support_bundle=service_bundle,
    )

    assert link.decision is LinkDecision.APPROVED
    assert link.usable_for == (
        DocumentEvidenceUse.VALUATION.value,
        DocumentEvidenceUse.REVIEW_ONLY.value,
    )


def test_manual_sku_text_cannot_impersonate_a_typed_shipment_reference() -> None:
    """Only typed reference facts can authorize a document association."""

    primary = DocumentRecord(
        document_id="doc-primary-sku",
        filename="invoice.pdf",
        document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE,
    )
    packing = DocumentRecord(
        document_id="doc-packing-sku",
        filename="packing.pdf",
        document_type=DocumentType.PACKING_LIST,
        role=DocumentRole.SUPPORTING_PACKING,
    )
    primary_bundle = DocumentBundle(
        documents=[primary],
        goods_candidates=[
            GoodsLineCandidate(
                description="Synthetic component SKU123",
                source_document_type=DocumentType.COMMERCIAL_INVOICE,
                provenance=[
                    EvidenceProvenance(
                        source_document="invoice.pdf",
                        source_document_id="doc-primary-sku",
                        excerpt="Synthetic component SKU123",
                    )
                ],
            )
        ],
    )
    packing_bundle = DocumentBundle(
        documents=[packing],
        goods_candidates=[
            GoodsLineCandidate(
                description="Synthetic component SKU123",
                source_document_type=DocumentType.PACKING_LIST,
                provenance=[
                    EvidenceProvenance(
                        source_document="packing.pdf",
                        source_document_id="doc-packing-sku",
                        excerpt="Synthetic component SKU123",
                    )
                ],
            )
        ],
    )
    reconciler = DocumentReconciler(parallel_enabled=False)

    sku_only = reconciler._assess_document_link(
        primary,
        packing,
        primary_bundle=primary_bundle,
        support_bundle=packing_bundle,
    )
    assert sku_only.decision is not LinkDecision.APPROVED

    def reference_fact(document_id: str, filename: str) -> DeclarationFact:
        return DeclarationFact(
            key="reference.invoice_number",
            category=DeclarationFactCategory.REFERENCE_NUMBER,
            value="INV-MANUAL-2026-001",
            anchors=[
                DeclarationSourceAnchor(
                    source_document=filename,
                    source_document_id=document_id,
                    field_path="reference.invoice_number",
                    excerpt="Invoice INV-MANUAL-2026-001",
                )
            ],
        )

    primary_bundle.declaration_facts.reference_numbers.invoice_number = reference_fact(
        "doc-primary-sku",
        "invoice.pdf",
    )
    packing_bundle.declaration_facts.reference_numbers.invoice_number = reference_fact(
        "doc-packing-sku",
        "packing.pdf",
    )
    exact_reference = reconciler._assess_document_link(
        primary,
        packing,
        primary_bundle=primary_bundle,
        support_bundle=packing_bundle,
    )
    assert exact_reference.decision is LinkDecision.APPROVED


def test_reconcile_documents_builds_exact_service_and_insurance_charges() -> None:
    """Insurance needs inclusion review after exact transaction linkage."""

    bundle = DocumentReconciler(parallel_enabled=False).reconcile_documents(
        [
            DocumentInput(
                filename="invoice-charge.pdf",
                file_id=901,
                is_primary=True,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
                text=(
                    "COMMERCIAL INVOICE\nInvoice No INV-CHARGE-2026-001\n"
                    "Product Resin\nQuantity 100 KG\nGoods value 1000.00 EUR\n"
                    "Invoice Total 1000.00 EUR"
                ),
            ),
            DocumentInput(
                filename="service-charge.pdf",
                file_id=902,
                confirmed_document_type=DocumentType.SERVICE_INVOICE,
                confirmed_role=DocumentRole.SUPPORTING_VALUATION,
                text=(
                    "SERVICE INVOICE\nInvoice No INV-CHARGE-2026-001\n"
                    "Customs representation service charge 150.00 EUR\n"
                    "Total 150.00 EUR"
                ),
            ),
            DocumentInput(
                filename="insurance-charge.pdf",
                file_id=903,
                confirmed_document_type=DocumentType.INSURANCE_CERTIFICATE,
                confirmed_role=DocumentRole.SUPPORTING_VALUATION,
                text=(
                    "INSURANCE CERTIFICATE\nInvoice No INV-CHARGE-2026-001\n"
                    "Insurance premium 25.00 EUR\nTotal 25.00 EUR"
                ),
            ),
        ],
        packet_id="packet-production-charge-allocation",
    )

    charge_entities = [
        entity for entity in bundle.entity_graph.entities if entity.entity_type is GraphEntityType.CHARGE
    ]
    assert {entity.source_document_id for entity in charge_entities} == {
        "upload:902",
        "upload:903",
    }
    transaction_id = next(
        entity.entity_id for entity in bundle.entity_graph.entities if entity.entity_type is GraphEntityType.TRANSACTION
    )
    assert len(bundle.entity_graph.charge_allocations) == 2
    allocations = {
        result.field_key: result
        for result in bundle.entity_graph.charge_allocations
    }
    service = allocations["valuation.service_amount"]
    assert service.decision is AllocationDecision.APPROVED
    assert service.allocations[0].target_entity_id == transaction_id
    insurance = allocations["valuation.insurance_amount"]
    assert insurance.decision is AllocationDecision.NEEDS_REVIEW
    assert insurance.allocations == ()
    assert insurance.source_amount is not None
    assert all(
        result.source_amount is not None and result.source_amount.currency == "EUR"
        for result in bundle.entity_graph.charge_allocations
    )
    assert {
        result.source_amount.value
        for result in bundle.entity_graph.charge_allocations
        if result.source_amount is not None
    } == {Decimal("150.00"), Decimal("25.00")}
    support_links = {
        link.source_entity_id: link
        for link in bundle.entity_graph.links
        if link.source_entity_id in {"upload:902", "upload:903"}
    }
    assert set(support_links) == {"upload:902", "upload:903"}
    assert all(
        DocumentEvidenceUse.VALUATION.value in link.usable_for
        and DocumentEvidenceUse.CLASSIFICATION.value not in link.usable_for
        for link in support_links.values()
    )
    charge_links = [
        link
        for link in bundle.entity_graph.links
        if link.source_entity_id in {entity.entity_id for entity in charge_entities}
    ]
    assert len(charge_links) == 2
    assert all(
        link.usable_for
        == (
            DocumentEvidenceUse.VALUATION.value,
            DocumentEvidenceUse.REVIEW_ONLY.value,
        )
        for link in charge_links
    )


def test_ambiguous_service_charge_allocation_stays_review_only() -> None:
    """A charge without an approved transaction association cannot allocate."""

    bundle = DocumentReconciler(parallel_enabled=False).reconcile_documents(
        [
            DocumentInput(
                filename="invoice-ambiguous-charge.pdf",
                file_id=911,
                is_primary=True,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
                text=(
                    "COMMERCIAL INVOICE\nInvoice No INV-PRIMARY-2026-001\n"
                    "Invoice Date 2026-07-01\nSeller: Export Ltd\nBuyer: Import Ltd\n"
                    "Product Resin\nQuantity 100 KG\nGoods value 1000.00 EUR\n"
                    "Invoice Total 1000.00 EUR"
                ),
            ),
            DocumentInput(
                filename="service-ambiguous-charge.pdf",
                file_id=912,
                confirmed_document_type=DocumentType.SERVICE_INVOICE,
                confirmed_role=DocumentRole.SUPPORTING_VALUATION,
                text=(
                    "SERVICE INVOICE\nInvoice No SVC-UNLINKED-2026-77\n"
                    "Invoice Date 2026-07-01\nSeller: Export Ltd\nBuyer: Import Ltd\n"
                    "Customs representation service charge 150.00 EUR\n"
                    "Total 150.00 EUR"
                ),
            ),
        ],
        packet_id="packet-ambiguous-charge-allocation",
    )

    association = next(link for link in bundle.entity_graph.links if link.source_entity_id == "upload:912")
    assert association.decision is LinkDecision.CANDIDATE
    assert association.usable_for == (DocumentEvidenceUse.REVIEW_ONLY.value,)
    allocation = bundle.entity_graph.charge_allocations[0]
    assert allocation.decision is AllocationDecision.NEEDS_REVIEW
    assert allocation.allocations == ()
    assert bundle.approved_charge_allocations() == []
    assert all(
        candidate.source_document_type is not DocumentType.SERVICE_INVOICE for candidate in bundle.goods_candidates
    )
    assert DocumentEvidenceUse.CLASSIFICATION.value not in {
        use
        for link in bundle.entity_graph.links
        if link.source_entity_id.startswith("charge:")
        for use in link.usable_for
    }


def _manual_service_charge_graph(
    charges: tuple[tuple[str, int], ...],
) -> tuple[list[GraphEntity], list[EntityGraphLink], list[ChargeAllocationResult]]:
    service = DocumentRecord(
        document_id="doc-service-manual",
        filename="service-manual.pdf",
        document_type=DocumentType.SERVICE_INVOICE,
        role=DocumentRole.SUPPORTING_VALUATION,
    )
    service_bundle = DocumentBundle(
        bundle_id="manual-service-charges",
        documents=[service],
        declaration_facts=DeclarationFactBundle(
            alternatives=[
                DeclarationFact(
                    key="valuation.service_charge",
                    category=DeclarationFactCategory.INVOICE,
                    value=value,
                    anchors=[
                        DeclarationSourceAnchor(
                            source_document="service-manual.pdf",
                            source_document_id="doc-service-manual",
                            field_path="valuation.service_charge",
                            excerpt=value,
                            page_number=1,
                            line_number=line_number,
                        )
                    ],
                )
                for value, line_number in charges
            ]
        ),
    )
    graph_entities = [
        GraphEntity(
            entity_id="doc-primary-manual",
            entity_type=GraphEntityType.DOCUMENT,
        ),
        GraphEntity(
            entity_id="doc-service-manual",
            entity_type=GraphEntityType.DOCUMENT,
        ),
        GraphEntity(
            entity_id="transaction-manual",
            entity_type=GraphEntityType.TRANSACTION,
        ),
    ]
    document_link = EntityGraphLink(
        link_id="manual-service-document-link",
        source_entity_id="doc-service-manual",
        target_entity_id="doc-primary-manual",
        link_type="supports_primary_goods_document",
        scope="shipment",
        confidence=Decimal("1"),
        decision=LinkDecision.APPROVED,
        reviewer_command_id="review-manual-service-link",
        usable_for=(DocumentEvidenceUse.VALUATION.value,),
    )
    return DocumentReconciler(parallel_enabled=False)._build_charge_graph(
        [service],
        [service_bundle],
        graph_entities,
        [document_link],
    )


def test_locale_ambiguous_service_charge_is_retained_for_review() -> None:
    """A comma with three trailing digits never becomes an approved amount implicitly."""

    charge_entities, charge_links, allocations = _manual_service_charge_graph((("1,234 EUR", 1),))

    assert len(charge_entities) == 1
    assert len(charge_links) == 1
    assert len(allocations) == 1
    assert allocations[0].decision is AllocationDecision.NEEDS_REVIEW
    assert allocations[0].allocations == ()
    assert allocations[0].source_amount is not None
    assert allocations[0].source_amount.value is None
    assert allocations[0].source_amount.ambiguous is True
    assert allocations[0].source_amount.requires_review is True


def test_equal_service_charges_at_distinct_coordinates_remain_distinct() -> None:
    """Equal amounts on different source lines create separate charges and allocations."""

    charge_entities, charge_links, allocations = _manual_service_charge_graph(
        (("50.00 EUR", 1), ("50.00 EUR", 2), ("50.00 EUR", 2))
    )

    assert len(charge_entities) == 2
    assert len({entity.entity_id for entity in charge_entities}) == 2
    assert len(charge_links) == 2
    assert len({link.link_id for link in charge_links}) == 2
    assert len(allocations) == 2
    assert all(
        allocation.decision is AllocationDecision.APPROVED
        and allocation.source_amount is not None
        and allocation.source_amount.value == Decimal("50.00")
        for allocation in allocations
    )


def _line_fact(
    key: str,
    value: str,
    *,
    line_id: str,
    document_id: str = "doc-invoice",
) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=DeclarationFactCategory.GOODS,
        value=value,
        anchors=[
            DeclarationSourceAnchor(
                source_document="invoice.pdf",
                source_document_id=document_id,
                field_path=key,
                excerpt=value,
                row_number=int(line_id.rsplit("-", 1)[-1]),
            )
        ],
    )


def _manual_invoice_facts() -> DeclarationFactBundle:
    return DeclarationFactBundle(
        goods=GoodsDeclarationFacts(
            lines=[
                DeclarationGoodsLine(
                    line_id="invoice-line-1",
                    description=_line_fact(
                        "goods.description",
                        "Phosphoric Acid Technical Grade",
                        line_id="invoice-line-1",
                    ),
                    quantity=_line_fact(
                        "goods.quantity",
                        "1000",
                        line_id="invoice-line-1",
                    ),
                    unit=_line_fact(
                        "goods.unit",
                        "KG",
                        line_id="invoice-line-1",
                    ),
                    source_document_type=DocumentType.COMMERCIAL_INVOICE,
                ),
                DeclarationGoodsLine(
                    line_id="invoice-line-2",
                    description=_line_fact(
                        "goods.description",
                        "Filter Aid Perlite",
                        line_id="invoice-line-2",
                    ),
                    quantity=_line_fact(
                        "goods.quantity",
                        "500",
                        line_id="invoice-line-2",
                    ),
                    unit=_line_fact(
                        "goods.unit",
                        "KG",
                        line_id="invoice-line-2",
                    ),
                    source_document_type=DocumentType.COMMERCIAL_INVOICE,
                ),
            ]
        )
    )


def test_transaction_graph_accepts_immutable_segment_provenance() -> None:
    """Segment-only anchors retain invoice-line graph identity."""

    facts = _manual_invoice_facts()
    for line in facts.goods.lines:
        for fact in line.facts():
            for anchor in fact.anchors:
                anchor.source_document_id = ""
                anchor.source_segment_id = "segment-invoice"
    primary = DocumentRecord(
        segment_id="segment-invoice",
        filename="invoice-segment.pdf",
        document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE,
    )

    entities, links = DocumentReconciler(parallel_enabled=False)._build_transaction_graph_scaffold(
        [primary],
        primary,
        facts,
        primary_invoice_scope=None,
    )

    line_entities = [item for item in entities if item.entity_type is GraphEntityType.LINE]
    assert len(line_entities) == 2
    assert {item.source_document_id for item in line_entities} == {"segment-invoice"}
    assert any(item.link_type == "invoice_contains_line" for item in links)


def test_certificate_rows_never_broaden_to_whole_invoice_coverage() -> None:
    """An invoice reference cannot turn partial C/O rows into blanket coverage."""

    reconciler = DocumentReconciler(parallel_enabled=False)
    primary = DocumentRecord(
        document_id="doc-invoice",
        filename="invoice.pdf",
        document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE,
        provenance=[
            EvidenceProvenance(
                source_document="invoice.pdf",
                source_document_id="doc-invoice",
                excerpt="Invoice INV-XD8-2026-001",
            )
        ],
    )
    certificate = DocumentRecord(
        document_id="doc-certificate",
        filename="origin.pdf",
        document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
        role=DocumentRole.SUPPORTING_ORIGIN,
        provenance=[
            EvidenceProvenance(
                source_document="origin.pdf",
                source_document_id="doc-certificate",
                excerpt="Invoice INV-XD8-2026-001",
            )
        ],
    )
    facts = _manual_invoice_facts()
    primary_bundle = DocumentBundle(
        documents=[primary],
        declaration_facts=facts,
    )
    certificate_bundle = DocumentBundle(
        documents=[certificate],
        declaration_facts=DeclarationFactBundle(
            certificate_goods_rows=[
                CertificateOriginGoodsRow(
                    description="Phosphoric Acid Technical Grade",
                    quantity=Decimal("1000"),
                    unit="KG",
                    origin_country="CN",
                ),
                CertificateOriginGoodsRow(
                    description="An Unmatched Product",
                    quantity=Decimal("200"),
                    unit="KG",
                    origin_country="CN",
                ),
            ]
        ),
    )
    entities, _ = reconciler._build_transaction_graph_scaffold(
        [primary, certificate],
        primary,
        facts,
        primary_invoice_scope=None,
    )
    link = reconciler._build_document_links(
        [primary, certificate],
        primary,
        [primary_bundle, certificate_bundle],
        graph_entities=entities,
        declaration_facts=facts,
    )[0]
    line_by_source = {
        item.source_line_id: item.entity_id for item in entities if item.entity_type is GraphEntityType.LINE
    }

    assert link.decision is LinkDecision.APPROVED
    assert link.scope == "item"
    assert link.link_type == "supports_non_preferential_origin_evidence"
    assert link.covered_entity_ids == (line_by_source["invoice-line-1"],)

    proof_record = certificate.model_copy(update={"document_type": DocumentType.PROOF_OF_ORIGIN})
    proof_bundle = certificate_bundle.model_copy(
        update={"documents": [proof_record]},
        deep=True,
    )
    proof_link = reconciler._build_document_links(
        [primary, proof_record],
        primary,
        [primary_bundle, proof_bundle],
        graph_entities=entities,
        declaration_facts=facts,
    )[0]
    assert proof_link.link_type == "supports_origin_evidence"
    assert "non_preferential" not in proof_link.link_type


def test_item_identifier_covers_only_its_exact_packing_row() -> None:
    """A shared VIN is item evidence and never shipment-wide authorization."""

    reconciler = DocumentReconciler(parallel_enabled=False)
    primary = DocumentRecord(
        document_id="doc-vehicle-invoice",
        filename="vehicles.pdf",
        document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE,
        provenance=[
            EvidenceProvenance(
                source_document="vehicles.pdf",
                source_document_id="doc-vehicle-invoice",
                excerpt="3FA6P0LU4HR371331 1G1RA6S53GU124758",
            )
        ],
    )
    packing = DocumentRecord(
        document_id="doc-vehicle-packing",
        filename="vehicles-packing.pdf",
        document_type=DocumentType.PACKING_LIST,
        role=DocumentRole.SUPPORTING_PACKING,
        provenance=[
            EvidenceProvenance(
                source_document="vehicles-packing.pdf",
                source_document_id="doc-vehicle-packing",
                excerpt="Packed vehicle 3FA6P0LU4HR371331",
            )
        ],
    )
    facts = DeclarationFactBundle(
        goods=GoodsDeclarationFacts(
            lines=[
                DeclarationGoodsLine(
                    line_id="vehicle-1",
                    description=_line_fact(
                        "goods.description",
                        "Ford Fusion VIN 3FA6P0LU4HR371331",
                        line_id="vehicle-1",
                        document_id="doc-vehicle-invoice",
                    ),
                ),
                DeclarationGoodsLine(
                    line_id="vehicle-2",
                    description=_line_fact(
                        "goods.description",
                        "Chevrolet Volt VIN 1G1RA6S53GU124758",
                        line_id="vehicle-2",
                        document_id="doc-vehicle-invoice",
                    ),
                ),
            ]
        )
    )
    primary_bundle = DocumentBundle(documents=[primary], declaration_facts=facts)
    packing_bundle = DocumentBundle(documents=[packing])
    entities, _ = reconciler._build_transaction_graph_scaffold(
        [primary, packing],
        primary,
        facts,
        primary_invoice_scope=None,
    )
    link = reconciler._build_document_links(
        [primary, packing],
        primary,
        [primary_bundle, packing_bundle],
        graph_entities=entities,
        declaration_facts=facts,
    )[0]
    first_line_id = next(item.entity_id for item in entities if item.source_line_id == "vehicle-1")

    assert link.decision is LinkDecision.APPROVED
    assert link.scope == "item"
    assert link.covered_entity_ids == (first_line_id,)


def test_production_conflicts_preserve_every_stable_source_candidate() -> None:
    """Material invoice disagreements reach the packet graph unresolved."""

    bundle = DocumentReconciler(parallel_enabled=False).reconcile_documents(
        [
            DocumentInput(
                filename="invoice-usd.pdf",
                file_id=811,
                is_primary=True,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
                text=(
                    "Commercial Invoice\nInvoice No INV-CF-2026-001\n"
                    "Product Resin\nQuantity 100 KG\nGoods value 1000 USD\n"
                    "Invoice Total 1000 USD"
                ),
            ),
            DocumentInput(
                filename="invoice-eur.pdf",
                file_id=812,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.SUPPORTING_GOODS_DETAIL,
                text=(
                    "Commercial Invoice\nInvoice No INV-CF-2026-001\n"
                    "Product Resin\nQuantity 100 KG\nGoods value 1000 EUR\n"
                    "Invoice Total 1000 EUR"
                ),
            ),
        ],
        packet_id="packet-extract-008-conflict",
    )

    currency_conflict = next(
        item for item in bundle.entity_graph.conflicts if item.field_key == "currency.transaction_currency"
    )
    assert currency_conflict.resolved is False
    assert set(currency_conflict.values) == {"USD", "EUR"}
    assert set(currency_conflict.entity_ids) == {"upload:811", "upload:812"}
    assert len(currency_conflict.candidates) == 2
    assert all(item.observation_ids for item in currency_conflict.candidates)
    assert currency_conflict.suggested_reviewer_action


def test_supporting_item_rejects_mismatched_stable_provenance() -> None:
    """An item cannot claim authority from a different immutable document."""

    with pytest.raises(ValueError, match="does not match provenance"):
        SupportingDocumentEvidenceItem(
            bucket=SupportingEvidenceBucket.ORIGIN,
            kind="declaration_fact",
            field_key="origin.claimed_origin",
            source_document="origin.pdf",
            source_document_id="doc-origin-a",
            provenance=[
                EvidenceProvenance(
                    source_document="origin.pdf",
                    source_document_id="doc-origin-b",
                )
            ],
        )


def test_provenance_with_conflicting_stable_ids_fails_closed() -> None:
    """Document and segment IDs must resolve to the same record."""

    bundle = DocumentBundle(
        documents=[
            DocumentRecord(
                document_id="doc-a",
                segment_id="segment-a",
                filename="invoice.pdf",
            ),
            DocumentRecord(
                document_id="doc-b",
                segment_id="segment-b",
                filename="invoice.pdf",
            ),
        ]
    )

    assert (
        bundle._record_for_provenance(
            EvidenceProvenance(
                source_document="invoice.pdf",
                source_document_id="doc-a",
                source_segment_id="segment-b",
            )
        )
        is None
    )


def test_primary_candidates_use_stable_id_without_display_filename() -> None:
    """The selected primary ID remains authoritative without display metadata."""

    primary_candidate = GoodsLineCandidate(
        description="Primary goods",
        source_document_type=DocumentType.COMMERCIAL_INVOICE,
        provenance=[EvidenceProvenance(source_document_id="doc-primary")],
    )
    secondary_candidate = GoodsLineCandidate(
        description="Secondary goods",
        source_document_type=DocumentType.COMMERCIAL_INVOICE,
        provenance=[EvidenceProvenance(source_document_id="doc-secondary")],
    )
    bundle = DocumentBundle(
        documents=[
            DocumentRecord(
                document_id="doc-primary",
                filename="",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
            ),
            DocumentRecord(
                document_id="doc-secondary",
                filename="secondary.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.SUPPORTING_GOODS_DETAIL,
            ),
        ],
        primary_goods_document_id="doc-primary",
        primary_goods_document=None,
        merged_goods_candidates=[primary_candidate, secondary_candidate],
    )

    assert bundle.primary_extraction_candidates() == [primary_candidate]


def test_filename_only_candidate_cannot_join_modern_primary_invoice() -> None:
    """A display name is not authority when the packet has immutable IDs."""

    candidate = GoodsLineCandidate(
        description="Filename-only goods",
        source_document_type=DocumentType.COMMERCIAL_INVOICE,
        provenance=[EvidenceProvenance(source_document="invoice.pdf")],
    )
    bundle = DocumentBundle(
        documents=[
            DocumentRecord(
                document_id="doc-primary",
                filename="invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
            )
        ],
        primary_goods_document="invoice.pdf",
        primary_goods_document_id="doc-primary",
        merged_goods_candidates=[candidate],
    )

    assert bundle.primary_extraction_candidates() == []
    assert bundle._candidate_is_goods_value_eligible(candidate) is False


@pytest.mark.parametrize(
    "provenance",
    [
        EvidenceProvenance(source_document="duplicate.pdf"),
        EvidenceProvenance(
            source_document="duplicate.pdf",
            source_document_id="unknown-document",
        ),
    ],
)
def test_goods_value_candidate_with_unresolved_source_fails_closed(
    provenance: EvidenceProvenance,
) -> None:
    """Unresolved legacy or stable source claims cannot authorize goods value."""

    bundle = DocumentBundle(
        documents=[
            DocumentRecord(
                document_id="doc-a",
                filename="duplicate.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
            ),
            DocumentRecord(
                document_id="doc-b",
                filename="duplicate.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
            ),
        ],
        primary_goods_document_id="doc-a",
    )
    candidate = GoodsLineCandidate(
        description="Ambiguous goods",
        source_document_type=DocumentType.COMMERCIAL_INVOICE,
        provenance=[provenance],
    )

    assert bundle._candidate_is_goods_value_eligible(candidate) is False
