"""Synthetic regression coverage for credited invoices and correction cards."""

from decimal import Decimal
import pytest

from fasthtml.common import to_xml

from customs_assistant.batch.document_intelligence import DocumentReconciler, DocumentType
from customs_assistant.batch.document_intelligence.fact_resolution import reconcile_fact_amounts
from customs_assistant.core.money import parse_money_amount


def test_precise_comma_unit_price_is_not_a_grouped_integer() -> None:
    assert parse_money_amount("$0,85000").amount == Decimal("0.85000")
    assert DocumentReconciler()._parse_decimal_amount("0,85000") == 0.85
    assert parse_money_amount("18.700 USD").amount == Decimal("18700")


@pytest.mark.parametrize("html_table", [False, True])
def test_inline_credit_reconciles_invoice_without_changing_printed_line(html_table: bool) -> None:
    rows = (
        "Synthetic granules\nSea container loading (CIF Sampleport) 10.000 KG $0,85000 $8.500,00\n"
        "Credit Note DTD. 28.04.2020 $100,00\nTotal CIF $8.400,00\n"
    )
    if html_table:
        rows = (
            "<table><tr><th>Description</th><th>Quantity</th><th>Unit</th><th>Price(Usd)</th><th>Total Amount</th></tr>"
            "<tr><td>Synthetic granules</td><td>10.000</td><td>KG</td><td>$0,85000</td><td>$8.500,00</td></tr>"
            "<tr><td></td><td></td><td></td><td>Credit Note DTD.<br/>28.04.2020</td><td>$100,00</td></tr>"
            "<tr><td></td><td>10.000,00</td><td></td><td>Total CIF</td><td>$8.400,00</td></tr></table>\n"
        )
    bundle = DocumentReconciler().reconcile_text(
        "Commercial invoice\n" + rows +
        "Amount Only : Eight Thousand Four Hundred USDollars %20",
        filename="synthetic.pdf", source_type="synthetic",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    invoice = bundle.declaration_facts.invoice
    assert invoice.goods_value is None or "20 USD" != invoice.goods_value.value
    credits = [r for r in invoice.amount_records if r.amount.key == "invoice.credit_amount"]
    assert len(credits) == 1
    assert credits[0].amount.anchors
    candidate = bundle.invoice_line_extraction.candidates[0]
    assert candidate.exact_unit_price.value == Decimal("0.85")
    assert candidate.exact_unit_price.scale == 5
    assert not reconcile_fact_amounts(bundle).failures
    from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
    from customs_assistant.batch.declaration_valuation import declaration_valuation_input_from_bundle
    from tests.test_meaningful_packet_review import _fact
    bundle.declaration_facts.invoice.invoice_date = _fact("invoice.invoice_date", "2026-09-01", "synthetic.pdf", "Invoice date 2026-09-01")
    valuation = declaration_valuation_input_from_bundle(
        [NormalizedDeclarationLine(line_id="synthetic-line", source_line_id="goods-001", description="Synthetic granules", value="8500 USD", currency="USD")],
        bundle, fallback_shipment_id="synthetic",
    )
    assert valuation.lines[0].invoice_value == Decimal("8400")
    assert valuation.shipment.valuation_adjustments[0].evidence_refs
    from customs_assistant.batch.document_intelligence.review_state import initialize_packet_review_state, project_reviewed_packet
    from customs_assistant.batch.document_intelligence.validation import DocumentValidationEngine
    from customs_assistant.batch.document_intelligence.fact_resolution import resolve_packet_facts
    ledger, _ = initialize_packet_review_state(
        packet_id="synthetic", owner_id="tester", bundle=bundle,
        validation_report=DocumentValidationEngine().validate(bundle),
    )
    reviewed = project_reviewed_packet(bundle, ledger.current_snapshot)
    assert not any(f.review_reason == "invoice_arithmetic" for f in resolve_packet_facts(reviewed).matrix.question_fields)
    invoice = bundle.declaration_facts.invoice
    credit = next(r for r in invoice.amount_records if r.amount.key == "invoice.credit_amount")
    credit.amount.value = "100 EUR"
    assert reconcile_fact_amounts(bundle).failures
    credit.amount.value = "100 USD"
    invoice.total_amount.value = "8500 USD"
    assert reconcile_fact_amounts(bundle).failures


def test_arithmetic_card_keeps_source_value_when_there_are_no_pick_options() -> None:
    from app.pages.batch_flow.diffs import _conflict_card
    from tests.test_diffs_reconciliation import field, observation

    item = field("invoice.total_amount", [observation("invoice.total_amount", "8400 USD", excerpt="Total CIF $8.400,00")])
    item.review_reason = "invoice_arithmetic"
    item.options = []
    html = to_xml(_conflict_card("synthetic", item))
    assert "Total CIF $8.400,00" in html
    assert "8400" in html


@pytest.mark.parametrize("page_cache", [None, ["Commercial invoice\fCredit note\fFrom: Correspondent"]])
def test_cached_page_separators_keep_later_pages_out_of_invoice_segment(page_cache) -> None:
    from customs_assistant.batch.document_intelligence.models import DocumentTriageGroup, DocumentTriageResult, DocumentRole
    from customs_assistant.batch.document_intelligence.segments import build_document_page_segments

    segments = build_document_page_segments(
        file_id=1, filename="synthetic.pdf",
        full_text="Commercial invoice\nTotal USD 8400\fCredit note\nPrevious invoice USD 100\fFrom: Correspondent",
        page_texts=page_cache,
        triage_result=DocumentTriageResult(groups=[DocumentTriageGroup(
            filename="synthetic.pdf", document_type=DocumentType.COMMERCIAL_INVOICE,
            role=DocumentRole.PRIMARY_GOODS_INVOICE, page_range=[1], confidence=0.9,
        )]),
    )
    assert "Previous invoice" not in segments[0].text
    assert "Correspondent" not in segments[0].text
