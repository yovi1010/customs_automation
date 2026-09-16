"""Synthetic packet identity and row-scoped packing regressions."""

from unittest.mock import AsyncMock

import pytest

from customs_assistant.batch.declaration_classification import classify_declaration_line
from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine, normalize_declaration_lines
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFactBundle, DocumentLink, GoodsDeclarationFacts,
    PackageContainerRow, PackageDeclarationFacts, DocumentType,
)
from tests.test_ca06_declaration_line_normalization import _fact, _line


def test_structured_packing_rows_keep_both_weights_and_descriptions() -> None:
    from customs_assistant.batch.document_intelligence import DocumentReconciler
    text = '''PACKING LIST
Invoice No INV-SYN
<table><tr><th>Description</th><th>Quantity</th><th>Net Weight</th><th>Gross Weight</th></tr>
<tr><td rowspan="2">SYNTHETIC CHEMICAL 85%</td><td>2MT/10 DRUMS</td><td>2000 KGS</td><td>2100 KGS</td></tr>
<tr><td>3MT/20 DRUMS</td><td>3000 KGS</td><td>3200 KGS</td></tr></table>'''
    bundle = DocumentReconciler().reconcile_text(text, filename="packing.pdf")
    assert [row.description for row in bundle.goods_candidates] == ["SYNTHETIC CHEMICAL 85%"] * 2
    assert len(bundle.declaration_facts.packages.rows) == 2
    assert [row.gross_weight.value for row in bundle.declaration_facts.packages.rows] == ["2100 KGS", "3200 KGS"]


def test_reconciled_invoice_and_packing_packet_hands_off_row_weights() -> None:
    from customs_assistant.batch.document_intelligence import DocumentReconciler
    from customs_assistant.batch.document_intelligence.models import DocumentInput
    invoice = '''COMMERCIAL INVOICE
INVOICE NO.: INV-SYN-12345
Currency USD
TOTAL PACKAGES: 30 DRUMS
<table><tr><th>Description</th><th>Quantity</th><th>Unit price</th><th>Amount</th></tr>
<tr><td rowspan="2">SYNTHETIC CHEMICAL 85%</td><td>2MT/10 DRUMS</td><td>100 USD</td><td>200 USD</td></tr>
<tr><td>3MT/20 DRUMS</td><td>110 USD</td><td>330 USD</td></tr></table>'''
    packing = '''PACKING LIST
INVOICE NO.: INV-SYN-12345
TOTAL PACKAGES: 30 DRUMS
<table><tr><th>Description</th><th>Quantity</th><th>Net Weight</th><th>Gross Weight</th></tr>
<tr><td rowspan="2">SYNTHETIC CHEMICAL 85%</td><td>2MT/10 DRUMS</td><td>2000 KGS</td><td>2100 KGS</td></tr>
<tr><td>3MT/20 DRUMS</td><td>3000 KGS</td><td>3200 KGS</td></tr></table>'''
    bundle = DocumentReconciler().reconcile_documents([
        DocumentInput(filename="invoice.pdf", text=invoice, document_type=DocumentType.COMMERCIAL_INVOICE),
        DocumentInput(filename="packing.pdf", text=packing, document_type=DocumentType.PACKING_LIST),
    ])
    lines = normalize_declaration_lines(
        bundle.declaration_facts, primary_goods_document=bundle.primary_goods_document,
        entity_graph=bundle.entity_graph, document_records=bundle.documents,
        document_links=bundle.document_links,
    ).lines
    assert [line.description for line in lines] == ["SYNTHETIC CHEMICAL 85%"] * 2
    assert [line.gross_mass for line in lines] == ["2100 kg", "3200 kg"]


@pytest.mark.asyncio
@pytest.mark.parametrize("description", ["", "/24 IBC DRUMS /MT CIF PORT", "380 DRUMS"])
async def test_packaging_fragment_does_not_reach_classifier(description: str) -> None:
    provider = AsyncMock()
    line = NormalizedDeclarationLine(line_id="line-1", source_line_id="goods-1", description=description)
    result = await classify_declaration_line(line, classifier=provider)
    provider.classify.assert_not_awaited()
    assert result.clarification_required
    assert not result.can_advance_to_taric_enrichment
    assert result.review_actions[0].action_id == "goods.identity_requires_review"


@pytest.mark.parametrize("ambiguous", [False, True])
def test_packing_weights_require_unique_bidirectional_row_match(ambiguous: bool) -> None:
    goods = [_line("goods-1", "CHEMICAL 85%", quantity="2", package_count="10")]
    if ambiguous:
        goods.append(_line("goods-2", "OTHER CHEMICAL", quantity="2", package_count="10"))
    row = PackageContainerRow(
        row_id="pack-1",
        package_count=_fact("package.package_count", "10", source_document="packing.pdf"),
        net_weight=_fact("package.net_weight", "2000 KG", source_document="packing.pdf"),
        gross_weight=_fact("package.gross_weight", "2100 KG", source_document="packing.pdf"),
    )
    facts = DeclarationFactBundle(
        goods=GoodsDeclarationFacts(lines=goods), packages=PackageDeclarationFacts(rows=[row]),
    )
    result = normalize_declaration_lines(facts, document_links=[DocumentLink(
        source_filename="packing.pdf", target_filename="commercial_invoice.pdf",
        relation="packing_for_invoice", applicability="linked", score=1.0,
    )])
    if ambiguous:
        assert all(line.gross_mass is None for line in result.lines)
        assert all(any(w.field_key == "goods.gross_weight" for w in line.missing_source_warnings) for line in result.lines)
    else:
        assert result.lines[0].gross_mass == "2100 kg"
        assert any(ref.source_document == "packing.pdf" for ref in result.lines[0].document_references)


def test_explicit_row_weight_is_used_without_shipment_allocation() -> None:
    goods = [_line("goods-1", "PUMP AX85"), _line("goods-2", "PUMP AX95")]
    goods[0].supporting_facts = [_fact("goods.gross_weight", "42 KG")]
    facts = DeclarationFactBundle(goods=GoodsDeclarationFacts(lines=goods))
    lines = normalize_declaration_lines(facts).lines
    assert lines[0].gross_mass == "42 KG"
    assert lines[1].gross_mass is None


@pytest.mark.parametrize("decision", [None, "candidate", "rejected", "approved"])
def test_identity_recovery_requires_linked_unique_packing_row(decision: str | None) -> None:
    from customs_assistant.batch.document_intelligence.entity_graph import EntityGraphLink, GraphEntity, PacketEntityGraph
    from customs_assistant.batch.document_intelligence.models import DocumentBundle, DocumentRecord
    from customs_assistant.batch.document_intelligence.validation import DocumentValidationEngine

    linked = decision == "approved"
    invoice = _line("goods-1", "/10 DRUMS", quantity="2", package_count="10")
    packing = _line("packing-1", "SYNTHETIC CHEMICAL 85%", quantity="2", package_count="10",
                    source_document="packing.pdf", document_type=DocumentType.PACKING_LIST)
    facts = DeclarationFactBundle(goods=GoodsDeclarationFacts(lines=[invoice, packing]))
    links = [DocumentLink(source_filename="packing.pdf", target_filename="commercial_invoice.pdf", relation="packing_for_invoice")]
    records = [
        DocumentRecord(document_id="invoice", filename="commercial_invoice.pdf", document_type=DocumentType.COMMERCIAL_INVOICE),
        DocumentRecord(document_id="packing", filename="packing.pdf", document_type=DocumentType.PACKING_LIST),
    ]
    for line, record in zip((invoice, packing), records):
        for fact in line.facts():
            for anchor in fact.anchors:
                anchor.source_document_id = record.document_id
    graph = PacketEntityGraph(
        entities=tuple(GraphEntity(entity_id=record.document_id, entity_type="document") for record in records),
        links=(EntityGraphLink(
            link_id="packing-for-invoice", source_entity_id="packing", target_entity_id="invoice",
            link_type="packing_for_invoice", scope="item", confidence=1, decision=decision,
            reviewer_command_id="review-packing-link" if linked else None,
            usable_for=("classification",), shipment_linkage="primary_current_shipment",
        ),) if decision else (),
    )
    bundle = DocumentBundle(
        declaration_facts=facts, primary_goods_document="commercial_invoice.pdf",
        primary_goods_document_id="invoice", documents=records, entity_graph=graph,
        # A legacy link must not bypass an absent, pending or rejected graph link.
        document_links=links,
    )
    lines = normalize_declaration_lines(
        facts, primary_goods_document=bundle.primary_goods_document,
        primary_goods_document_id=bundle.primary_goods_document_id,
        entity_graph=bundle.entity_graph, document_records=bundle.documents,
        document_links=bundle.document_links,
    ).lines
    assert len(lines) == 1
    assert lines[0].description == ("SYNTHETIC CHEMICAL 85%" if linked else "/10 DRUMS")
    if linked:
        assert any(ref.source_document == "packing.pdf" and ref.field_path == "goods.description" for ref in lines[0].document_references)
    issues = DocumentValidationEngine()._goods_identity_issues(bundle)
    assert bool(issues) is not linked


def test_unverified_saved_outputs_are_quarantined_without_losing_history() -> None:
    from tests.test_flow_revised_draft_refresh import _completed_draft_with_review_state
    job = _completed_draft_with_review_state()
    job.items[0].taric_code = "3923900000"
    job.ensure_decision_outputs_current()
    assert job.decision_outputs_stale and job.items[0].taric_code is None
    assert job.decision_output_history[-1].items[0].taric_code == "3923900000"
    job.ensure_decision_outputs_current()
    assert len(job.decision_output_history) == 1
