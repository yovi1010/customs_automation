"""Synthetic regressions for source-scoped package review and confirmations."""
from __future__ import annotations

from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact, DeclarationFactCategory, DeclarationSourceAnchor,
    DocumentBundle, PackageContainerRow,
)
from customs_assistant.batch.document_intelligence.packet_consistency import PacketConsistencyReviewer
from customs_assistant.batch.document_intelligence.validation import DocumentValidationEngine
from customs_assistant.core.models import ConfirmationRequest, EvidenceFact, EvidenceProvenance


def fact(field: str, value: object, source: str) -> DeclarationFact:
    return DeclarationFact(key=f"package.{field}", category=DeclarationFactCategory.PACKAGE,
        value=value, anchors=[DeclarationSourceAnchor(source_document=source, page_number=1)])


def row(source: str, identity: str, count: int, kind: str = "DRUMS", *, total: bool = False) -> PackageContainerRow:
    return PackageContainerRow(row_id=identity, semantic_level="document_total" if total else "line",
        package_count=fact("package_count", count, source), package_type=fact("package_type", kind, source), complete=False)


def packet_rows() -> DocumentBundle:
    bundle = DocumentBundle(bundle_id="synthetic-packages")
    bundle.declaration_facts.packages.rows = [
        row("bl.pdf", "b1", 388), row("bl.pdf", "b2", 16, "IBCS"),
        row("packing.pdf", "p1", 380), row("packing.pdf", "p2", 24, "IBCS"),
        row("invoice.pdf", "it", 404, total=True), row("packing.pdf", "pt", 404, total=True),
    ]
    return bundle


def test_same_total_across_documents_is_not_added_twice() -> None:
    issues = PacketConsistencyReviewer()._package_row_issues(packet_rows())
    assert not any(i.issue_id == "package_total_mismatch:package_count" for i in issues)
    assert PacketConsistencyReviewer()._package_composition_issues(packet_rows())


def test_diffs_compares_totals_not_individual_package_rows() -> None:
    from customs_assistant.batch.document_intelligence.packet_comparison import build_packet_comparison_matrix
    matrix = build_packet_comparison_matrix(packet_rows())
    field = next(f for f in matrix.fields if f.field_key == "package.package_count")
    assert field.status != "mismatch"
    assert {s.value_text for s in field.sources} == {"404"}


def test_actual_total_difference_is_retained() -> None:
    bundle = packet_rows()
    bundle.declaration_facts.packages.rows[-1].package_count.value = 405
    assert any("package_total_mismatch:package_count" in i.issue_id
               for i in PacketConsistencyReviewer()._package_row_issues(bundle))


def test_repeated_source_row_does_not_inflate_total() -> None:
    bundle = packet_rows()
    bundle.declaration_facts.packages.rows.append(bundle.declaration_facts.packages.rows[0].model_copy(deep=True))
    assert not any(i.issue_id == "package_total_mismatch:package_count"
                   for i in PacketConsistencyReviewer()._package_row_issues(bundle))


def test_explicit_weight_totals_cover_missing_document_row_weights() -> None:
    bundle = packet_rows()
    total = bundle.declaration_facts.packages.rows[-1]
    total.net_weight = fact("net_weight", "1000 kg", "packing.pdf")
    total.gross_weight = fact("gross_weight", "1100 kg", "packing.pdf")
    assert not any(i.issue_id.startswith("package_row_incomplete:")
                   for i in PacketConsistencyReviewer()._package_row_issues(bundle))


def test_full_packing_breakdown_supplies_weights_missing_on_other_documents() -> None:
    bundle = packet_rows()
    for row_item in bundle.declaration_facts.packages.rows[2:4]:
        row_item.net_weight = fact("net_weight", "100 kg", "packing.pdf")
        row_item.gross_weight = fact("gross_weight", "110 kg", "packing.pdf")
    assert not any(i.issue_id.startswith("package_row_incomplete:")
                   for i in PacketConsistencyReviewer()._package_row_issues(bundle))


def test_pallet_and_drum_counts_are_not_summed_as_packages() -> None:
    bundle = DocumentBundle(bundle_id="nested-packaging")
    bundle.declaration_facts.packages.rows = [row("packing.pdf", "p1", 10, "PALLETS"),
        row("packing.pdf", "p2", 100, "DRUMS"), row("invoice.pdf", "it", 100, total=True)]
    assert not any(i.issue_id == "package_total_mismatch:package_count"
                   for i in PacketConsistencyReviewer()._package_row_issues(bundle))


def test_pallet_count_is_not_compared_to_drum_total() -> None:
    bundle = DocumentBundle(bundle_id="different-levels")
    bundle.declaration_facts.packages.rows = [row("packing.pdf", "p", 10, "PALLETS"),
        row("invoice.pdf", "t", 100, "DRUMS", total=True)]
    assert not any(i.issue_id == "package_total_mismatch:package_count"
                   for i in PacketConsistencyReviewer()._package_row_issues(bundle))


def test_subtotal_does_not_double_package_composition() -> None:
    bundle = packet_rows()
    subtotal = row("packing.pdf", "subtotal", 380)
    subtotal.semantic_level = type(subtotal.semantic_level).SUBTOTAL
    bundle.declaration_facts.packages.rows.append(subtotal)
    issues = PacketConsistencyReviewer()._package_composition_issues(bundle)
    assert len(issues) == 1
    assert any("380 drum" in snippet for snippet in issues[0].evidence_snippets)


def test_composition_issue_addresses_source_rows() -> None:
    issue = PacketConsistencyReviewer()._package_composition_issues(packet_rows())[0]
    assert "package.rows[p1].package_count" in issue.field_keys
    assert "package.rows[b2].package_type" in issue.field_keys


def test_different_container_scopes_are_not_claimed_as_a_conflict() -> None:
    bundle = packet_rows()
    for item in bundle.declaration_facts.packages.rows[:4]:
        item.container_number = fact("container_number", "CONTAINER-A" if item.row_id.startswith("b") else "CONTAINER-B", "bl.pdf" if item.row_id.startswith("b") else "packing.pdf")
    issues = PacketConsistencyReviewer()._package_composition_issues(bundle)
    assert [i.issue_id for i in issues] == ["package_composition_scope_gap"]
    assert "package.rows[p1].container_number" in issues[0].field_keys


def test_tax_confirmation_uses_own_excluded_evidence() -> None:
    bundle = DocumentBundle(bundle_id="excluded-tax")
    bundle.confirmation_requests = [ConfirmationRequest(confirmation_id="tax-review", field_key="invoice.tax_amount",
        proposed_value="133.00 BGN", question="Review tax", reason="invoice_tax_scope",
        evidence=[EvidenceFact(key="invoice.tax_amount", value="133.00 BGN", provenance=[
            EvidenceProvenance(source_document="service.pdf", page_number=2)])])]
    issue = DocumentValidationEngine()._bundle_conflict_issues(bundle)[0]
    assert issue.document == "service.pdf"
    assert issue.page_range == [2]
    assert issue.evidence_options[0].document == "service.pdf"
    assert issue.confirmation_reason == "invoice_tax_scope"


def test_confirmation_preserves_multiple_sources_and_missing_provenance() -> None:
    bundle = DocumentBundle(bundle_id="multi-source-tax")
    request = ConfirmationRequest(confirmation_id="tax-review", field_key="invoice.tax_amount",
        proposed_value="133.00 BGN", question="Review tax", reason="unknown_reason")
    bundle.confirmation_requests = [request]
    issue = DocumentValidationEngine()._bundle_conflict_issues(bundle)[0]
    assert issue.document == "" and issue.evidence_options == []
    request.evidence = [EvidenceFact(key="invoice.tax_amount", value="133.00 BGN", provenance=[
        EvidenceProvenance(source_document="first.pdf", page_number=1),
        EvidenceProvenance(source_document="second.pdf", page_number=3)])]
    issue = DocumentValidationEngine()._bundle_conflict_issues(bundle)[0]
    assert issue.document == ""
    assert {o.document for o in issue.evidence_options} == {"first.pdf", "second.pdf"}
