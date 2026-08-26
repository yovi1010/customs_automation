"""SET8-004 logistics extraction and reconciliation regressions."""

from __future__ import annotations

from customs_assistant.batch.document_intelligence import (
    DeclarationAmountSemanticLevel,
    DocumentInput,
    DocumentReconciler,
    DocumentRole,
    DocumentType,
)


def _confirmed_input(
    filename: str,
    text: str,
    document_type: DocumentType,
    role: DocumentRole,
    *,
    segment_id: str,
    page: int,
    primary: bool = False,
) -> DocumentInput:
    """Return one reviewer-confirmed synthetic packet segment."""

    return DocumentInput(
        filename=filename,
        text=text,
        is_primary=primary,
        source_file_id=800,
        segment_id=segment_id,
        page_range=[page],
        confirmed_document_type=document_type,
        confirmed_role=role,
        reviewer_confirmed=True,
    )


def test_set8_packing_list_preserves_exact_shipment_totals_and_unit() -> None:
    """Packing totals remain aggregate facts with exact source coordinates."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            _confirmed_input(
                "packing-list.pdf",
                ("PACKING LIST\nSHIPMENT TOTAL | 404 PACKAGES | NET WEIGHT: 52,900 KG | GROSS WEIGHT: 54,838 KG"),
                DocumentType.PACKING_LIST,
                DocumentRole.SUPPORTING_PACKING,
                segment_id="segment-packing-page-2",
                page=2,
            )
        ]
    )

    packages = bundle.declaration_facts.packages
    assert packages.package_count is not None
    assert packages.package_count.value == "404"
    assert packages.package_type is not None
    assert str(packages.package_type.value).casefold() == "packages"
    assert packages.net_weight is not None
    assert packages.net_weight.value == "52,900 KG"
    assert packages.gross_weight is not None
    assert packages.gross_weight.value == "54,838 KG"
    assert packages.weight_unit is not None
    assert packages.weight_unit.value == "KG"
    assert len(packages.rows) == 1
    assert packages.rows[0].semantic_level is DeclarationAmountSemanticLevel.PACKET_TOTAL
    assert packages.rows[0].weight_unit is not None
    assert packages.rows[0].weight_unit.value == "KG"
    assert all(
        anchor.source_document_id == "segment-packing-page-2" and anchor.page_number == 2 and anchor.row_number == 2
        for fact in (
            packages.package_count,
            packages.net_weight,
            packages.gross_weight,
            packages.weight_unit,
        )
        for anchor in fact.anchors
    )


def test_set8_bill_of_lading_preserves_reference_route_vessel_and_containers() -> None:
    """B/L identity, route, equipment, packages, and mass remain reviewable."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            _confirmed_input(
                "bill-of-lading.pdf",
                (
                    "BILL OF LADING\n"
                    "B/L NO: BL/SET8/004\n"
                    "VESSEL / VOYAGE: MV EXAMPLE / 017E\n"
                    "PORT OF LOADING: GEMLIK\n"
                    "PORT OF DISCHARGE: BURGAS\n"
                    "CONTAINER NO: ABCD1234567\n"
                    "CONTAINER NO: EFGH1234567\n"
                    "SHIPMENT TOTAL | 404 PACKAGES | NET WEIGHT: 52,900 KG | "
                    "GROSS WEIGHT: 54,838 KG"
                ),
                DocumentType.BILL_OF_LADING,
                DocumentRole.SUPPORTING_TRANSPORT,
                segment_id="segment-bol-page-4",
                page=4,
            )
        ]
    )

    facts = bundle.declaration_facts
    assert facts.reference_numbers.transport_reference is not None
    assert facts.reference_numbers.transport_reference.value == "BL/SET8/004"
    assert facts.transport.vessel_or_vehicle is not None
    assert facts.transport.vessel_or_vehicle.value == "MV EXAMPLE / 017E"
    assert facts.transport.route_from is not None
    assert facts.transport.route_from.value == "GEMLIK"
    assert facts.transport.route_to is not None
    assert facts.transport.route_to.value == "BURGAS"
    assert facts.transport.bl_number is not None
    assert facts.transport.bl_number.value == "BL/SET8/004"
    assert facts.transport.port_of_loading is not None
    assert facts.transport.port_of_loading.value == "GEMLIK"
    assert facts.transport.port_of_discharge is not None
    assert facts.transport.port_of_discharge.value == "BURGAS"
    assert [fact.value for fact in facts.transport.container_numbers] == [
        "ABCD1234567",
        "EFGH1234567",
    ]
    assert facts.transport.container_number is None
    assert facts.packages.package_count is not None
    assert facts.packages.package_count.value == "404"
    assert facts.packages.gross_weight is not None
    assert facts.packages.gross_weight.value == "54,838 KG"
    assert all(
        anchor.source_document_id == "segment-bol-page-4" and anchor.page_number == 4 and anchor.row_number is not None
        for fact in facts.transport.facts()
        for anchor in fact.anchors
    )


def test_invalid_logistics_candidates_are_rejected_with_stable_reasons() -> None:
    """Dates, ordinals, and unsupported mass units cannot become logistics facts."""

    bundle = DocumentReconciler().reconcile_text(
        ("BILL OF LADING\nCONTAINER NO: 2026-07-14\nCONTAINER NO: 3RD\nVESSEL: 21ST\nGROSS WEIGHT: 54,838 M3"),
        filename="invalid-logistics.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.BILL_OF_LADING,
    )

    facts = bundle.declaration_facts
    assert facts.transport.container_number is None
    assert facts.transport.container_numbers == []
    assert facts.transport.vessel_or_vehicle is None
    assert facts.packages.gross_weight is None
    assert {(rejection.field_key, rejection.reason_code) for rejection in facts.logistics_rejections} == {
        ("transport.container_number", "date_like_logistics_identifier"),
        ("transport.container_number", "ordinal_like_logistics_identifier"),
        ("transport.vessel_or_vehicle", "ordinal_like_logistics_identifier"),
        ("package.gross_weight", "unsupported_weight_unit"),
    }
    assert all(rejection.anchor.row_number is not None for rejection in facts.logistics_rejections)


def test_cross_document_logistics_mismatch_preserves_both_values_and_scope() -> None:
    """Packing/B/L disagreements remain one unresolved shipment conflict."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            _confirmed_input(
                "invoice.pdf",
                (
                    "COMMERCIAL INVOICE\nInvoice No: INV-SET8-004\n"
                    "Description Quantity Amount\nSynthetic resin 1 KG 100 EUR\n"
                    "Invoice total: 100 EUR"
                ),
                DocumentType.COMMERCIAL_INVOICE,
                DocumentRole.PRIMARY_GOODS_INVOICE,
                segment_id="segment-invoice-page-1",
                page=1,
                primary=True,
            ),
            _confirmed_input(
                "packing-list.pdf",
                "PACKING LIST\nSHIPMENT TOTAL | 404 PACKAGES | GROSS WEIGHT: 54,838 KG",
                DocumentType.PACKING_LIST,
                DocumentRole.SUPPORTING_PACKING,
                segment_id="segment-packing-page-2",
                page=2,
            ),
            _confirmed_input(
                "bill-of-lading.pdf",
                ("BILL OF LADING\nB/L NO: BL/SET8/004\nSHIPMENT TOTAL | 404 PACKAGES | GROSS WEIGHT: 54,800 KG"),
                DocumentType.BILL_OF_LADING,
                DocumentRole.SUPPORTING_TRANSPORT,
                segment_id="segment-bol-page-4",
                page=4,
            ),
        ]
    )

    assert bundle.declaration_facts.packages.gross_weight is None
    conflicts = [conflict for conflict in bundle.entity_graph.conflicts if conflict.field_key == "package.gross_weight"]
    assert len(conflicts) == 1
    conflict = conflicts[0]
    assert set(conflict.values) == {"54,800 KG", "54,838 KG"}
    assert {candidate.entity_id for candidate in conflict.candidates} == {
        "segment-packing-page-2",
        "segment-bol-page-4",
    }
    affected_types = {
        entity.entity_type
        for entity in bundle.entity_graph.entities
        if entity.entity_id in conflict.affected_entity_ids
    }
    assert affected_types == {"transaction", "line"}


def test_bill_of_lading_shipper_seal_is_not_the_shipper_name() -> None:
    """B/L 'Shipper Seal' digits must not replace the shipper company."""

    bundle = DocumentReconciler().reconcile_text(
        (
            "BILL OF LADING\n"
            "Shipper\n"
            "PLASMAR PLASTIK VE KIMYA SAN VE DIS TIC LTD\n"
            "ISTANBUL / TURKIYE\n"
            "Shipper Seal: 9816009\n"
            "Consignee\n"
            "SAIPOL LTD\n"
            "SOFIA / BULGARIA\n"
        ),
        filename="Bill_of_Landing.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.BILL_OF_LADING,
    )

    shipper = bundle.declaration_facts.parties.shipper
    assert shipper is not None
    assert "PLASMAR" in str(shipper.value).upper()
    assert "9816009" not in str(shipper.value)
    seller = bundle.declaration_facts.parties.seller
    if seller is not None:
        assert "9816009" not in str(seller.value)
