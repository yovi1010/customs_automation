"""Invoice arithmetic excludes supporting records and preserves uncertainty."""

import pytest

from customs_assistant.batch.document_intelligence.fact_resolution import reconcile_fact_amounts
from customs_assistant.batch.document_intelligence.models import DocumentRecord
from tests.batch_set1_helpers import hostalen_document_bundle
from tests.test_batch_processor_document_bundle_pipeline import _bundle_with_supporting_customs_goods_row


def _stamp_invoice_anchors(bundle):
    primary = next(d for d in bundle.documents if d.document_id == bundle.primary_goods_document_id)
    for line in bundle.declaration_facts.goods.lines:
        for fact in line.facts():
            for anchor in fact.anchors:
                if anchor.source_document == primary.filename:
                    anchor.source_document_id = primary.document_id
    return bundle


def test_supporting_customs_row_does_not_change_invoice_subtotal() -> None:
    bundle = _stamp_invoice_anchors(_bundle_with_supporting_customs_goods_row())
    result = reconcile_fact_amounts(bundle)
    assert not result.failures
    assert len(bundle.declaration_facts.goods.lines) == 2


def test_real_invoice_mismatch_remains_blocking() -> None:
    bundle = _stamp_invoice_anchors(hostalen_document_bundle())
    bundle.declaration_facts.goods.lines[0].value.value = "26000 EUR"
    assert reconcile_fact_amounts(bundle).failures


@pytest.mark.parametrize("case", ["missing_amount", "ambiguous_filename"])
def test_incomplete_invoice_rows_do_not_create_partial_subtotal(case: str, monkeypatch) -> None:
    bundle = _stamp_invoice_anchors(hostalen_document_bundle())
    if case == "missing_amount":
        row = bundle.declaration_facts.goods.lines[0].model_copy(deep=True)
        row.line_id = "missing-row"
        row.value = None
        bundle.declaration_facts.goods.lines.append(row)
    else:
        primary = next(d for d in bundle.documents if d.filename == bundle.primary_goods_document)
        bundle.documents.append(primary.model_copy(update={"document_id": "other-invoice"}))
        for fact in bundle.declaration_facts.goods.lines[0].facts():
            for anchor in fact.anchors:
                anchor.source_document_id = ""
    from unittest.mock import Mock

    from customs_assistant.batch.document_intelligence import fact_resolution

    original = fact_resolution.reconcile_money_equations
    reconcile = Mock(wraps=original)
    monkeypatch.setattr(fact_resolution, "reconcile_money_equations", reconcile)
    reconcile_fact_amounts(bundle)
    assert reconcile.call_args.args[0].line_subtotal is None


@pytest.mark.parametrize("included_for", [None, "invoice_continuation", "valuation_adjustment"])
def test_only_selected_invoice_continuations_contribute(included_for: str | None) -> None:
    from customs_assistant.batch.document_intelligence.models import PrimaryInvoiceScope, PrimaryInvoiceScopeSegment

    bundle = _stamp_invoice_anchors(hostalen_document_bundle())
    record = DocumentRecord(document_id="second", filename="second.pdf", document_type="commercial_invoice")
    bundle.documents.append(record)
    row = bundle.declaration_facts.goods.lines[0].model_copy(deep=True)
    row.line_id = "second-row"
    row.value.value = "100 EUR"
    for fact in row.facts():
        for anchor in fact.anchors:
            anchor.source_document = record.filename
            anchor.source_document_id = record.document_id
    bundle.declaration_facts.goods.lines.append(row)
    if included_for:
        bundle.primary_invoice_scope = PrimaryInvoiceScope(
            included_segments=[
                PrimaryInvoiceScopeSegment(document_id="second", filename="second.pdf", included_for=included_for)
            ]
        )
    if included_for == "invoice_continuation":
        assert reconcile_fact_amounts(bundle).failures
        bundle.declaration_facts.invoice.goods_value.value = "25812.50 EUR"
        bundle.declaration_facts.invoice.total_amount.value = "25812.50 EUR"
    assert not reconcile_fact_amounts(bundle).failures


def test_legacy_unique_filename_still_detects_real_arithmetic_mismatch() -> None:
    bundle = hostalen_document_bundle()
    bundle.declaration_facts.goods.lines[0].value.value = "26000 EUR"
    assert reconcile_fact_amounts(bundle).failures
