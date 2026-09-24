"""Regressions for price denominators in the active extraction and review UI."""
from types import SimpleNamespace

import pytest
from fasthtml.common import to_xml

from customs_assistant.batch.document_intelligence.extraction_candidates import CandidateInvoiceRow
from customs_assistant.batch.document_intelligence.extraction_evidence import ExtractionEvidenceRegion
from customs_assistant.batch.document_intelligence.structured_extraction import DocumentObjectExtractionAgent


@pytest.mark.parametrize('explicit,table,expected', [(None, 'items', 'ton'), ('ton', 'items', 'ton'), (None, 'unrelated', None)])
def test_active_candidate_adapter_preserves_source_price_basis(explicit, table, expected):
    row = CandidateInvoiceRow(description='Synthetic mineral', quantity='20240', unit='kg',
                              unit_price='275', line_value='5566', **({'unit_price_unit': explicit} if explicit else {}))
    region = ExtractionEvidenceRegion(region_id='region-' + 'a'*24, sequence=1, kind='table_row',
        text='Synthetic mineral | 20240 | 275 | 5566', material=True, observation_ids=('row-observation',),
        table_id='items', page_number=1, row_index=1)
    header = ExtractionEvidenceRegion(region_id='region-' + 'b'*24, sequence=2, kind='table_header',
        text='Description | Weight (kg) | Unit Price (Ton) | Amount', material=True,
        observation_ids=('header-observation',), table_id=table, page_number=1)
    pack = SimpleNamespace(document_id='synthetic-invoice', regions=(region, header))
    agent = object.__new__(DocumentObjectExtractionAgent)
    item = agent._schema_line_from_candidate_row(row, region=region, evidence_pack=pack,
                                                 filename='synthetic.pdf', segment_id=None)
    assert item.unit_price_unit == expected
    if expected:
        basis_source = next(p for p in item.source_provenance
                            if p.field_path == 'line_items.unit_price_unit')
        assert basis_source.source_region == header.region_id
        assert basis_source.page_number == header.page_number
        assert basis_source.excerpt == header.text
        # Header support is cited without widening the goods row's identity.
        assert basis_source.observation_ids == []
        assert item.observation_ids == ['row-observation']


def test_equal_invoice_total_does_not_inherit_line_price_warning():
    from app.pages.batch_flow.diffs import _amount_notice
    invoice = SimpleNamespace(field_key='invoice.total_amount', review_reason='', requires_question=False)
    line = SimpleNamespace(field_key='goods-line:x:line_value', review_reason='invoice_arithmetic', requires_question=True)
    assert 'arithmetic-warning' not in to_xml(_amount_notice(invoice, 'arithmetic-warning'))
    assert 'arithmetic-warning' in to_xml(_amount_notice(line, 'arithmetic-warning'))


def test_arithmetic_review_exposes_the_editor_in_the_question_card():
    from app.pages.batch_flow.diffs import _conflict_card
    from tests.test_diffs_reconciliation import field, observation

    item = field(
        "invoice.total_amount",
        [observation("invoice.total_amount", "8400 USD")],
    )
    item.review_reason = "invoice_arithmetic"
    item.options = []

    html = to_xml(_conflict_card("synthetic", item))

    assert "Confirm:" not in html
    assert '<details open class="flow-manual-value">' in html
    assert 'name="value"' in html


def test_diffs_footer_keeps_only_navigation_actions():
    from app.pages.batch_flow.diffs import _diffs_footer_bar

    unresolved = [SimpleNamespace(field_key="invoice.total_amount", label_en="Invoice total", label_bg="Общо")]
    html = to_xml(
        _diffs_footer_bar(
            "synthetic",
            unresolved,
            resolved=0,
            total=1,
            review_message="long duplicated arithmetic instruction",
        )
    )

    assert "long duplicated arithmetic instruction" not in html
    assert "flow-inline-action" not in html
    assert html.count('class="flow-btn ') == 2


def test_active_candidate_basis_reaches_canonical_arithmetic_with_stale_candidate_id():
    from customs_assistant.batch.document_intelligence.models import (
        DocumentBundle, SchemaLineItem, DeclarationGoodsLine,
    )
    from customs_assistant.batch.document_intelligence.fact_resolution import resolve_packet_facts
    from tests.test_meaningful_packet_review import _fact

    agent = object.__new__(DocumentObjectExtractionAgent)
    item = SchemaLineItem(description="Synthetic mineral", quantity=20240, unit="kg",
                          unit_price=275, unit_price_unit="ton", line_value=5566)
    facts = agent._supporting_facts_from_item(item, filename="synthetic.pdf", source_type="llm_extraction")
    bundle = DocumentBundle()
    bundle.declaration_facts.goods.lines = [DeclarationGoodsLine(
        line_id="one", description=_fact("goods.description", "Synthetic", "synthetic.pdf"),
        quantity=_fact("goods.quantity", "20240", "synthetic.pdf"),
        unit=_fact("goods.unit", "kg", "synthetic.pdf"),
        value=_fact("goods.line_value", "5566", "synthetic.pdf"),
        currency=_fact("goods.currency", "USD", "synthetic.pdf"),
        source_candidate_ids=["older-candidate-identity"], supporting_facts=facts,
    )]
    assert resolve_packet_facts(bundle).arithmetic_checks[0].status == "passed"


def test_missing_price_basis_does_not_create_a_false_line_value_difference():
    """A printed total cannot prove a mismatch when the price denominator is absent."""
    from customs_assistant.batch.document_intelligence.fact_resolution import resolve_packet_facts
    from customs_assistant.batch.document_intelligence.models import DocumentBundle, DeclarationGoodsLine
    from tests.test_meaningful_packet_review import _fact

    bundle = DocumentBundle()
    bundle.declaration_facts.invoice.total_amount = _fact(
        "invoice.total_amount", "5,566.00 USD", "synthetic.pdf"
    )
    bundle.declaration_facts.goods.lines = [DeclarationGoodsLine(
        line_id="one",
        description=_fact("goods.description", "Synthetic mineral", "synthetic.pdf"),
        quantity=_fact("goods.quantity", "20240", "synthetic.pdf"),
        unit=_fact("goods.unit", "kg", "synthetic.pdf"),
        value=_fact("goods.line_value", "5566.0 USD", "synthetic.pdf"),
        currency=_fact("goods.currency", "USD", "synthetic.pdf"),
        supporting_facts=[_fact("goods.unit_price", "275 USD", "synthetic.pdf")],
    )]

    resolution = resolve_packet_facts(bundle)

    assert resolution.arithmetic_checks[0].status == "not_checked"
    assert not any(
        field.review_reason == "invoice_arithmetic"
        for field in resolution.matrix.question_fields
    )
