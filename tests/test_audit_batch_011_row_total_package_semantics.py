"""Regressions for AUDIT-BATCH-011 row and total semantics."""

from __future__ import annotations

from customs_assistant.batch.document_intelligence import (
    DeclarationAmountSemanticLevel,
    DocumentInput,
    DocumentReconciler,
    DocumentRole,
    DocumentType,
)
from customs_assistant.batch.document_intelligence.packet_consistency import (
    PacketConsistencyIssueType,
    PacketConsistencyReviewer,
    PacketConsistencySeverity,
    PacketConsistencyStatus,
)


def _input(
    filename: str,
    text: str,
    document_type: DocumentType,
    role: DocumentRole,
    *,
    primary: bool = False,
) -> DocumentInput:
    """Return a reviewer-confirmed synthetic packet document."""

    return DocumentInput(
        filename=filename,
        text=text,
        is_primary=primary,
        confirmed_document_type=document_type,
        confirmed_role=role,
        reviewer_confirmed=True,
    )


def test_invoice_amount_extraction_preserves_semantic_level() -> None:
    """Line, subtotal, document, and packet amounts remain distinguishable."""

    bundle = DocumentReconciler().reconcile_text(
        """
        COMMERCIAL INVOICE
        Invoice No: INV-011
        Line total: 100.00 EUR
        Subtotal: 100.00 EUR
        Invoice total: 120.00 EUR
        Packet total: 120.00 EUR
        """,
        filename="invoice.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    records = bundle.declaration_facts.invoice.amount_records
    assert [record.semantic_level for record in records] == [
        DeclarationAmountSemanticLevel.LINE,
        DeclarationAmountSemanticLevel.SUBTOTAL,
        DeclarationAmountSemanticLevel.DOCUMENT_TOTAL,
        DeclarationAmountSemanticLevel.PACKET_TOTAL,
    ]
    assert all(record.amount.anchors for record in records)
    assert bundle.declaration_facts.invoice.total_amount is not None
    assert bundle.declaration_facts.invoice.total_amount.value == "120.00 EUR"


def test_per_container_amount_cannot_populate_invoice_total() -> None:
    """A partial per-container amount is retained but never selected as a total."""

    bundle = DocumentReconciler().reconcile_text(
        """
        COMMERCIAL INVOICE
        Invoice No: INV-PARTIAL-011
        Invoice total per container: 1,000.00 EUR
        """,
        filename="invoice.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert bundle.declaration_facts.invoice.total_amount is None
    assert len(bundle.declaration_facts.invoice.amount_records) == 1
    assert bundle.declaration_facts.invoice.amount_records[0].complete is False

    report = PacketConsistencyReviewer().review(bundle)

    assert report.status == PacketConsistencyStatus.BLOCKED
    issue = next(
        issue
        for issue in report.issues
        if issue.issue_type == PacketConsistencyIssueType.TOTAL_SCOPE_MISMATCH
    )
    assert issue.severity == PacketConsistencySeverity.BLOCKING
    assert "complete invoice or packet total" in issue.suggested_action.casefold()


def test_single_container_row_requires_explicit_shipment_scope() -> None:
    """One container row remains reviewable instead of becoming a shipment total."""

    bundle = DocumentReconciler().reconcile_text(
        (
            "PACKING LIST\n"
            "Container no ABCD1234567 | 10 drums | Net weight 1,000 KG | "
            "Gross weight 1,050 KG | Shipping marks: LOT-A"
        ),
        filename="packing-list.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.PACKING_LIST,
    )

    packages = bundle.declaration_facts.packages
    assert packages.package_count is None
    assert packages.net_weight is None
    assert packages.gross_weight is None

    report = PacketConsistencyReviewer().review(bundle)
    issue = next(
        issue
        for issue in report.issues
        if issue.issue_type == PacketConsistencyIssueType.PACKAGE_TOTAL_SCOPE_GAP
    )
    assert issue.severity == PacketConsistencySeverity.BLOCKING
    assert "complete shipment" in issue.suggested_action.casefold()


def test_multi_container_rows_reconcile_to_bill_of_lading_total() -> None:
    """Complementary packing rows sum to the B/L total without false conflicts."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            _input(
                "invoice.pdf",
                "COMMERCIAL INVOICE\nInvoice No: INV-011\nInvoice total: 2,000.00 EUR",
                DocumentType.COMMERCIAL_INVOICE,
                DocumentRole.PRIMARY_GOODS_INVOICE,
                primary=True,
            ),
            _input(
                "packing-1.pdf",
                (
                    "PACKING LIST\n"
                    "Container no ABCD1234567\n"
                    "TOTAL | 10 drums | Net weight 1,000 KG | Gross weight 1,050 KG | "
                    "Shipping marks: LOT-A"
                ),
                DocumentType.PACKING_LIST,
                DocumentRole.SUPPORTING_PACKING,
            ),
            _input(
                "packing-2.pdf",
                (
                    "PACKING LIST\n"
                    "Container no EFGH1234567\n"
                    "TOTAL | 10 drums | Net weight 1,000 KG | Gross weight 1,050 KG | "
                    "Shipping marks: LOT-B"
                ),
                DocumentType.PACKING_LIST,
                DocumentRole.SUPPORTING_PACKING,
            ),
            _input(
                "bill-of-lading.pdf",
                (
                    "BILL OF LADING\n"
                    "TOTAL | 20 drums | Net weight 2,000 KG | Gross weight 2,100 KG"
                ),
                DocumentType.BILL_OF_LADING,
                DocumentRole.SUPPORTING_TRANSPORT,
            ),
        ]
    )

    packages = bundle.declaration_facts.packages
    assert len(packages.rows) == 3
    details = [
        row
        for row in packages.rows
        if row.semantic_level == DeclarationAmountSemanticLevel.DOCUMENT_TOTAL
    ]
    assert [row.container_number.value for row in details if row.container_number] == [
        "ABCD1234567",
        "EFGH1234567",
    ]
    assert [row.shipping_marks.value for row in details if row.shipping_marks] == [
        "LOT-A",
        "LOT-B",
    ]
    assert packages.rows[-1].semantic_level == DeclarationAmountSemanticLevel.PACKET_TOTAL
    assert packages.package_count is not None
    assert packages.package_count.value == "20"
    assert packages.package_type is not None
    assert packages.package_type.value.casefold() == "drums"
    assert packages.net_weight is not None
    assert packages.net_weight.value == "2,000 KG"
    assert packages.gross_weight is not None
    assert packages.gross_weight.value == "2,100 KG"

    report = PacketConsistencyReviewer().review(bundle)
    assert not any(
        issue.issue_type
        in {
            PacketConsistencyIssueType.PACKAGE_TOTAL_MISMATCH,
            PacketConsistencyIssueType.WEIGHT_MISMATCH,
        }
        for issue in report.issues
    )


def test_mismatched_container_total_blocks_only_unsafe_aggregate() -> None:
    """A conflicting B/L total becomes a targeted blocker, not a selected value."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            _input(
                "invoice.pdf",
                "COMMERCIAL INVOICE\nInvoice No: INV-011\nInvoice total: 2,000.00 EUR",
                DocumentType.COMMERCIAL_INVOICE,
                DocumentRole.PRIMARY_GOODS_INVOICE,
                primary=True,
            ),
            _input(
                "packing-1.pdf",
                (
                    "PACKING LIST\n"
                    "Container no ABCD1234567\n"
                    "TOTAL | 10 drums | Net weight 1,000 KG | Gross weight 1,050 KG | "
                    "Shipping marks: LOT-A"
                ),
                DocumentType.PACKING_LIST,
                DocumentRole.SUPPORTING_PACKING,
            ),
            _input(
                "packing-2.pdf",
                (
                    "PACKING LIST\n"
                    "Container no EFGH1234567\n"
                    "TOTAL | 10 drums | Net weight 1,000 KG | Gross weight 1,050 KG | "
                    "Shipping marks: LOT-B"
                ),
                DocumentType.PACKING_LIST,
                DocumentRole.SUPPORTING_PACKING,
            ),
            _input(
                "bill-of-lading.pdf",
                (
                    "BILL OF LADING\n"
                    "TOTAL | 20 drums | Net weight 2,000 KG | Gross weight 2,090 KG"
                ),
                DocumentType.BILL_OF_LADING,
                DocumentRole.SUPPORTING_TRANSPORT,
            ),
        ]
    )

    packages = bundle.declaration_facts.packages
    assert packages.package_count is not None
    assert packages.net_weight is not None
    assert packages.gross_weight is None

    report = PacketConsistencyReviewer().review(bundle)

    assert report.status == PacketConsistencyStatus.BLOCKED
    issue = next(
        issue
        for issue in report.issues
        if issue.issue_type == PacketConsistencyIssueType.PACKAGE_TOTAL_MISMATCH
    )
    assert issue.severity == PacketConsistencySeverity.BLOCKING
    assert issue.field_keys == ["package.gross_weight"]
    assert set(issue.affected_documents) == {
        "bill-of-lading.pdf",
        "packing-1.pdf",
        "packing-2.pdf",
    }
    assert "all container rows" in issue.suggested_action.casefold()
