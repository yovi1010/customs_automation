"""Packet comparisons distinguish composition and container totals."""

import pytest

from customs_assistant.batch.document_intelligence.models import DocumentBundle, PackageContainerRow, DeclarationFactCategory
from customs_assistant.batch.document_intelligence.packet_consistency import PacketConsistencyReviewer
from tests.test_packet_comparison_matrix import _fact


def _row(document, row_id, kind, count):
    return PackageContainerRow(row_id=row_id,
        package_count=_fact("package.package_count", DeclarationFactCategory.PACKAGE, count, document),
        package_type=_fact("package.package_type", DeclarationFactCategory.PACKAGE, kind, document))


@pytest.mark.parametrize("second", [(22, 2), (20, 4)])
def test_equal_grand_totals_still_compare_packaging_composition(second):
    bundle = DocumentBundle()
    bundle.declaration_facts.packages.rows = [
        _row("packing.pdf", "p1", "drums", 20), _row("packing.pdf", "p2", "IBCs", 4),
        _row("bill.pdf", "b1", "drum", second[0]), _row("bill.pdf", "b2", "IBC", second[1]),
    ]
    report = PacketConsistencyReviewer().review(bundle)
    conflicts = [issue for issue in report.issues if issue.issue_id == "package_composition_mismatch"]
    assert bool(conflicts) == (second != (20, 4))
    if conflicts:
        assert set(conflicts[0].affected_documents) == {"packing.pdf", "bill.pdf"}
        assert conflicts[0].source_references


def test_separate_container_totals_sum_but_duplicate_copies_do_not():
    from customs_assistant.batch.document_intelligence import DocumentReconciler

    reconciler = DocumentReconciler()
    bundles = []
    for name, container in [("one.pdf", "TESU1234567"), ("two.pdf", "DEMU1234567"), ("copy.pdf", "TESU1234567")]:
        text = f"PACKING LIST\nContainer Id\n{container}\nGross Weight Tare Weight Net Weight\nTOTALES 1020 KG 20 KG 1000 KG"
        bundles.append(reconciler.reconcile_text(text, filename=name))
        assert bundles[-1].declaration_facts.packages.net_weight is not None
        assert bundles[-1].declaration_facts.packages.gross_weight is not None
    rows = [row for bundle in bundles for row in bundle.declaration_facts.packages.rows]
    assert len(rows) == 3
    combined = DocumentBundle()
    combined.declaration_facts.packages.rows = rows
    reconciler._resolve_package_totals(combined.declaration_facts)
    assert combined.declaration_facts.packages.net_weight.value == "2000 KG"
    assert combined.declaration_facts.packages.gross_weight.value == "2040 KG"


def test_invoice_total_package_count_overrides_first_line_count():
    from customs_assistant.batch.document_intelligence import DocumentReconciler

    bundle = DocumentReconciler().reconcile_text(
        "COMMERCIAL INVOICE\nDescription Quantity Unit Price Amount\n"
        "Resin 2MT/20 DRUMS USD100/MT USD200\n"
        "Resin 4MT/4 IBC USD100/MT USD400\nTOTAL 6MT/24 PACKAGES USD600",
        filename="invoice.pdf",
    )
    assert str(bundle.declaration_facts.packages.package_count.value) == "24"


def test_sea_waybill_preserves_bare_container_package_rows():
    from customs_assistant.batch.document_intelligence import DocumentReconciler, DocumentType

    reconciler = DocumentReconciler()
    bundle = reconciler.reconcile_text(
        "SEA WAYBILL\nShipper: Synthetic Exporter\nConsignee: Synthetic Buyer\n"
        "CNTR. NOS. W/SEAL NOS. QUANTITY OF PACKAGES GROSS WEIGHT\n"
        "TESU1234567 / SEAL01 / 22 DRUMS FCL / FCL/20GP/1020KGS\n"
        "DEMU1234567 / SEAL02 / 2 IBCS FCL / FCL/20GP/2040KGS\n"
        "24 PACKAGES IN TOTAL",
        filename="sea.pdf", document_type_override=DocumentType.SEA_WAYBILL,
    )
    rows = bundle.declaration_facts.packages.rows
    assert [(str(row.package_count.value), str(row.package_type.value).lower()) for row in rows if row.container_number] == [("22", "drums"), ("2", "ibcs")]
    assert all(reconciler._package_row_has_authoritative_source(row, {"sea.pdf": DocumentType.SEA_WAYBILL}, {"sea.pdf": bundle.documents[0].role}) for row in rows)


def test_unlinked_package_rows_remain_reviewable_without_setting_totals():
    from customs_assistant.batch.document_intelligence import DocumentReconciler
    from customs_assistant.batch.document_intelligence.models import DocumentInput

    reconciler = DocumentReconciler()
    bundle = reconciler.reconcile_documents([
        DocumentInput(filename="invoice.pdf", text="COMMERCIAL INVOICE\nInvoice No: SYN-1\nSeller: Synthetic Seller\nBuyer: Synthetic Buyer\nDescription Quantity Unit Price Amount\nResin 24 KG USD1 USD24\nTotal USD24", is_primary=True),
        DocumentInput(filename="sea.pdf", text="SEA WAYBILL\nShipper: Another Company\nConsignee: Different Buyer\nTESU1234567 / SEAL01 / 22 DRUMS\nDEMU1234567 / SEAL02 / 2 IBCS"),
    ])
    assert not bundle.declaration_facts.packages.rows
    assert len(bundle.declaration_facts.packages.review_only_rows) == 2
    assert bundle.declaration_facts.packages.package_count is None
    bundle.declaration_facts.packages.rows = [_row("packing.pdf", "p1", "drums", 20), _row("packing.pdf", "p2", "IBC", 4)]
    report = PacketConsistencyReviewer().review(bundle)
    assert not any(i.issue_id == "package_composition_mismatch" for i in report.issues)
    # Unlinked sources remain inspectable, but cannot establish a disagreement
    # with the current shipment or supply its declaration totals.
    assert len(bundle.declaration_facts.packages.review_only_rows) == 2
    assert bundle.declaration_facts.packages.package_count is None


def test_draft_surfaces_package_breakdown_conflict_even_when_total_agrees():
    from fasthtml.common import to_xml
    from app.pages.batch_flow.draft import render_flow_draft_body
    from customs_assistant.batch.models import BatchJob
    from customs_assistant.batch.document_intelligence.packet_comparison import build_packet_comparison_matrix
    from customs_assistant.batch.document_intelligence.review_summary import PacketReviewSummary, PacketReviewIssueCard

    job = BatchJob(job_id="synthetic", packet_review_summary=PacketReviewSummary(issues=[PacketReviewIssueCard(
        issue_id="packet_consistency:package_composition_mismatch", severity="blocking", field_key="package.package_count",
        message="Equal totals have different package breakdowns.", evidence_snippets=["packing.pdf: 20 drums, 4 IBC", "bill.pdf: 22 drums, 2 IBC"],
        suggested_action="Confirm shipment links and reconcile the packing breakdown.", section="packing",
    )]))
    job.document_bundle = DocumentBundle()
    job.document_bundle.declaration_facts.packages.rows = [
        _row("packing.pdf", "p1", "drums", 20), _row("packing.pdf", "p2", "IBC", 4),
        _row("bill.pdf", "b1", "drum", 22), _row("bill.pdf", "b2", "IBC", 2),
    ]
    page = str(to_xml(render_flow_draft_body(job.job_id, items=[], matrix=build_packet_comparison_matrix(DocumentBundle()), worksheet=None, flagged=False, lodging_office="", job=job)))
    from app.i18n import t_strict
    assert t_strict("flow.packet_open_diffs") in page
    assert f'/batch/flow/{job.job_id}/diffs' in page
    assert "20 drums, 4 IBC" not in page
    assert t_strict("batch.review_issue_conflict_consequence") not in page
