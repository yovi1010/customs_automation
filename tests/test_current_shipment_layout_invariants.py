"""Shape tests for current-shipment linking and numbered-form layout extraction."""

from __future__ import annotations

from customs_assistant.batch.document_intelligence import (
    DocumentInput,
    DocumentReconciler,
    DocumentRole,
    DocumentShipmentLinkage,
    DocumentType,
)
from customs_assistant.batch.document_intelligence.packet_comparison import (
    build_packet_comparison_matrix,
)
from customs_assistant.batch.document_intelligence.packet_consistency import (
    PacketConsistencyReviewer,
)
from customs_assistant.batch.document_intelligence.table_columns import (
    resolve_table_column_role,
)


def _input(
    filename: str,
    text: str,
    document_type: DocumentType,
    role: DocumentRole,
    *,
    primary: bool = False,
    file_id: int | None = None,
) -> DocumentInput:
    return DocumentInput(
        filename=filename,
        text=text,
        file_id=file_id,
        is_primary=primary,
        confirmed_document_type=document_type,
        confirmed_role=role,
        reviewer_confirmed=True,
    )


def _weight_text(value: object) -> str:
    return str(value or "").replace(" ", "").casefold()


def _primary_invoice_text() -> str:
    return """
    COMMERCIAL INVOICE
    Invoice No: PAT2024000000118
    13) Description of Goods
    14) Quantity/unit
    15) Unit-price
    16) Amount
    PE - HDPE PIPE - HOSTALEN CRP100 BLACK
    23,375 MT
    EUR 1.100,00 /MT
    EUR 25.712,50
    TOTAL
    23,375 MT
    EUR 1.100,00 /MT
    EUR 25.712,50
    Delivery terms: DAP SOFIA, BULGARIA
    Truck 34 HLB 912
    """


def _packing_list_text(*, unitless: bool = False) -> str:
    net = "23375" if unitless else "23.375,00KGS"
    gross = "23923" if unitless else "23.923,00KGS"
    return f"""
    PACKING LIST
    Invoice No: PAT2024000000118
    10) Marks and number of PKGS
    11) Description of goods
    12) Quantity
    13) Net-weight
    14) Gross-weight
    935 BAGS ON 17 PALLETS
    PE - HDPE PIPE - HOSTALEN CRP100 BLACK
    {net}
    {gross}
    TOTAL
    {net}
    {gross}
    """


def _unrelated_bill_of_lading_text() -> str:
    return """
    BILL OF LADING
    Shipper: BASELL POLYOLEFINE GMBH
    Notify: PLASMAR PLASTICS
    Ocean vessel MSC ANYWHERE
    Port of loading: ANTWERP
    Port of discharge: AMBARLI
    990 BAGS
    HOSTALEN CRP100 BLACK
    NET WEIGHT : 24750.0000 KGS
    GROSS WEIGHT : 25330.500 KGS
    """


def test_numbered_box_headers_resolve_to_weight_roles() -> None:
    """Numbered packing-list boxes map to net/gross column roles."""

    assert resolve_table_column_role("13) Net-weight") == "net_weight"
    assert resolve_table_column_role("14) Gross-weight") == "gross_weight"


def test_unlinked_bill_of_lading_does_not_set_packet_net_or_vessel() -> None:
    """An upstream ocean B/L cannot set current-shipment masses or identity."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            _input(
                "commercial_invoice.pdf",
                _primary_invoice_text(),
                DocumentType.COMMERCIAL_INVOICE,
                DocumentRole.PRIMARY_GOODS_INVOICE,
                primary=True,
                file_id=1,
            ),
            _input(
                "packing_list.pdf",
                _packing_list_text(),
                DocumentType.PACKING_LIST,
                DocumentRole.SUPPORTING_PACKING,
                file_id=2,
            ),
            _input(
                "bill_of_lading.pdf",
                _unrelated_bill_of_lading_text(),
                DocumentType.BILL_OF_LADING,
                DocumentRole.SUPPORTING_TRANSPORT,
                file_id=3,
            ),
        ]
    )

    bl_link = next(
        link
        for link in bundle.entity_graph.links
        if link.source_entity_id == "upload:3"
    )
    assert bl_link.shipment_linkage in {
        DocumentShipmentLinkage.UPSTREAM_SUPPLIER_CHAIN.value,
        DocumentShipmentLinkage.UNLINKED_REVIEW_ONLY.value,
    }
    assert bl_link.shipment_linkage != (
        DocumentShipmentLinkage.CURRENT_TRANSPORT_OR_MOVEMENT.value
    )

    packages = bundle.declaration_facts.packages
    assert packages.net_weight is not None
    net_text = _weight_text(packages.net_weight.value)
    assert "24750" not in net_text
    assert "23375" in net_text or "23.375,00" in net_text
    vessel = bundle.declaration_facts.transport.vessel_or_vehicle
    if vessel is not None:
        assert "MSC" not in str(vessel.value).upper()

    matrix = build_packet_comparison_matrix(
        bundle,
        consistency_report=PacketConsistencyReviewer().review(bundle),
    )
    net_field = next(field for field in matrix.fields if field.field_key == "package.net_weight")
    source_docs = {source.source_document for source in net_field.sources}
    assert "bill_of_lading.pdf" not in source_docs


def test_unitless_numbered_packing_grid_binds_net_then_gross() -> None:
    """Headers above unitless mass cells still bind first=net, last=gross."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            _input(
                "commercial_invoice.pdf",
                _primary_invoice_text(),
                DocumentType.COMMERCIAL_INVOICE,
                DocumentRole.PRIMARY_GOODS_INVOICE,
                primary=True,
            ),
            _input(
                "packing_list.pdf",
                _packing_list_text(unitless=True),
                DocumentType.PACKING_LIST,
                DocumentRole.SUPPORTING_PACKING,
            ),
        ]
    )

    packages = bundle.declaration_facts.packages
    assert packages.net_weight is not None
    assert packages.gross_weight is not None
    assert "23375" in _weight_text(packages.net_weight.value)
    assert "23923" in _weight_text(packages.gross_weight.value)


def test_one_row_form_invoice_promotes_description_and_total() -> None:
    """A numbered one-row invoice fills goods description and invoice total."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            _input(
                "commercial_invoice.pdf",
                _primary_invoice_text(),
                DocumentType.COMMERCIAL_INVOICE,
                DocumentRole.PRIMARY_GOODS_INVOICE,
                primary=True,
            )
        ]
    )

    assert any(
        "HOSTALEN CRP100 BLACK" in candidate.description
        for candidate in bundle.goods_candidates
    )
    total = bundle.declaration_facts.invoice.total_amount
    assert total is not None
    total_text = str(total.value).replace(" ", "")
    assert "25712" in total_text or "25.712,50" in total_text

    matrix = build_packet_comparison_matrix(bundle)
    description = next(field for field in matrix.fields if field.field_key == "goods.description")
    invoice_value = next(
        field for field in matrix.fields if field.field_key == "invoice.total_amount"
    )
    assert description.status.value != "missing"
    assert invoice_value.status.value != "missing"


def test_service_invoice_does_not_become_goods_total() -> None:
    """Broker service invoices stay out of commercial goods value."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            _input(
                "commercial_invoice.pdf",
                _primary_invoice_text(),
                DocumentType.COMMERCIAL_INVOICE,
                DocumentRole.PRIMARY_GOODS_INVOICE,
                primary=True,
            ),
            _input(
                "custom_import_inv.pdf",
                """
                SERVICE INVOICE
                Customs brokerage fee
                Amount 70.00 BGN
                TOTAL 70.00 BGN
                """,
                DocumentType.SERVICE_INVOICE,
                DocumentRole.SUPPORTING_VALUATION,
            ),
        ]
    )

    total = bundle.declaration_facts.invoice.total_amount
    assert total is not None
    assert "70" not in str(total.value).replace(" ", "")
    description_blob = " ".join(
        candidate.description for candidate in bundle.merged_goods_candidates
    )
    assert "brokerage" not in description_blob.casefold()


def test_classic_labeled_net_weight_line_still_extracts() -> None:
    """Same-line Net weight labels remain the labeled-line profile."""

    bundle = DocumentReconciler().reconcile_text(
        "PACKING LIST\nNet weight 1000 kg\nGross weight 1100 kg\n",
        filename="packing_list.pdf",
        document_type_override=DocumentType.PACKING_LIST,
    )

    packages = bundle.declaration_facts.packages
    assert packages.net_weight is not None
    assert packages.gross_weight is not None
    assert "1000" in _weight_text(packages.net_weight.value)
    assert "1100" in _weight_text(packages.gross_weight.value)


def test_net_not_less_than_gross_is_a_review_issue() -> None:
    """Selected net >= gross becomes a packet consistency review issue."""

    bundle = DocumentReconciler().reconcile_text(
        "PACKING LIST\nNet weight 2000 kg\nGross weight 1500 kg\n",
        filename="packing_list.pdf",
        document_type_override=DocumentType.PACKING_LIST,
    )
    report = PacketConsistencyReviewer().review(bundle)
    assert any(
        issue.issue_id == "weight_mismatch:net_not_less_than_gross"
        for issue in report.issues
    )


def test_amount_column_is_not_invoice_total_without_total_label() -> None:
    """A lone Amount cell stays a line/goods value, not the invoice total."""

    bundle = DocumentReconciler().reconcile_text(
        """
        COMMERCIAL INVOICE
        Description of goods
        Quantity
        Amount
        Widget
        10 PCS
        EUR 100,00
        """,
        filename="commercial_invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    if bundle.declaration_facts.invoice.total_amount is not None:
        excerpt = " ".join(
            anchor.excerpt.casefold()
            for anchor in bundle.declaration_facts.invoice.total_amount.anchors
        )
        assert "total" in excerpt


def test_linked_cmr_corroborates_packing_list_gross_not_bill_of_lading() -> None:
    """A linked CMR gross matches the packing list and does not lose to an upstream B/L."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            _input(
                "commercial_invoice.pdf",
                _primary_invoice_text(),
                DocumentType.COMMERCIAL_INVOICE,
                DocumentRole.PRIMARY_GOODS_INVOICE,
                primary=True,
                file_id=1,
            ),
            _input(
                "packing_list.pdf",
                _packing_list_text(),
                DocumentType.PACKING_LIST,
                DocumentRole.SUPPORTING_PACKING,
                file_id=2,
            ),
            _input(
                "cmr.pdf",
                """
                CMR
                Invoice No: PAT2024000000118
                Truck 34 HLB 912
                Gross weight 23.923,00KGS
                Delivery DAP SOFIA
                """,
                DocumentType.CMR,
                DocumentRole.SUPPORTING_TRANSPORT,
                file_id=3,
            ),
            _input(
                "bill_of_lading.pdf",
                _unrelated_bill_of_lading_text(),
                DocumentType.BILL_OF_LADING,
                DocumentRole.SUPPORTING_TRANSPORT,
                file_id=4,
            ),
        ]
    )

    packages = bundle.declaration_facts.packages
    assert packages.gross_weight is not None
    gross_text = _weight_text(packages.gross_weight.value)
    assert "23923" in gross_text or "23.923,00" in gross_text
    assert "25330" not in gross_text
    vessel = bundle.declaration_facts.transport.vessel_or_vehicle
    if vessel is not None:
        assert "MSC" not in str(vessel.value).upper()
    cmr_link = next(
        link
        for link in bundle.entity_graph.links
        if link.source_entity_id == "upload:3"
    )
    assert cmr_link.shipment_linkage == (
        DocumentShipmentLinkage.CURRENT_TRANSPORT_OR_MOVEMENT.value
    )
