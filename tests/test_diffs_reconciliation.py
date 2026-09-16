"""Synthetic regressions for meaningful document discrepancy review."""

import pytest
from fasthtml.common import to_xml

from app.i18n import set_lang
from app.pages.batch_flow.diffs import _conflict_card, render_flow_diffs_body
from customs_assistant.batch.document_intelligence.models import DocumentType
from customs_assistant.batch.document_intelligence.packet_comparison import (
    _FIELD_SPECS,
    ComparisonFieldStatus,
    PacketComparisonMatrix,
    _build_field,
)
from customs_assistant.batch.document_intelligence.packet_consistency import _FactObservation


def observation(key, value, doc="invoice.pdf", kind=DocumentType.COMMERCIAL_INVOICE, excerpt=""):
    return _FactObservation(field_key=key, value=value, source_document=doc,
                            source_document_type=kind, excerpt=excerpt, page_range=(1,))


def field(key, observations, issues=()):
    return _build_field(next(s for s in _FIELD_SPECS if s.field_key == key),
                        observations=observations, issue_ids=list(issues),
                        primary_documents={"invoice.pdf"}, selected_value="")


def test_bulgarian_caption_does_not_compete_with_buyer():
    result = field("party.buyer", [observation("party.buyer", "Globulinks Ltd"),
        observation("party.consignee", "име, адрес, държава", "cmr.pdf", DocumentType.CMR)])
    assert result.status == ComparisonFieldStatus.MATCH
    assert len(result.sources) == 1


def test_invoice_reference_rejects_vehicle_and_tir_numbers():
    result = field("invoice.invoice_number", [observation("invoice.invoice_number", "INV-123"),
        observation("invoice.invoice_number", "PB9905CA/", "insurance.pdf", DocumentType.INSURANCE_CERTIFICATE,
                    "Камион / Контейнер № PB9905CA/"),
        observation("invoice.invoice_number", "268", "tir.pdf", DocumentType.TRANSPORT_DOCUMENT,
                    "9. Certificates of approval of road vehicles")])
    assert result.status == ComparisonFieldStatus.MATCH
    assert result.agreed_value == "INV-123"


def test_explicit_invoice_reference_on_supporting_document_still_competes():
    result = field("invoice.invoice_number", [observation("invoice.invoice_number", "INV-123"),
        observation("invoice.invoice_number", "INV-456", "origin.pdf", DocumentType.CERTIFICATE_OF_ORIGIN,
                    "Invoice number: INV-456")])
    assert result.status == ComparisonFieldStatus.MISMATCH


def test_singleton_issue_is_a_review_problem_not_a_conflict():
    result = field("package.net_weight", [observation("package.net_weight", "23375 KG"),
        observation("package.net_weight", "23.375 MT", "packing.pdf", DocumentType.PACKING_LIST)],
        ["weight_source_gap:net_weight"])
    assert result.review_reason == "weight_source_gap"
    set_lang("en")
    html = to_xml(render_flow_diffs_body("test", PacketComparisonMatrix(fields=[result])))
    assert "0 differences" in html
    assert "Documents disagree" not in html


def test_every_distinct_option_has_its_own_visible_evidence():
    obs = [observation("invoice.invoice_number", "INV-123", f"a{i}.pdf",
                       excerpt="Invoice number: INV-123") for i in range(4)]
    obs.append(observation("invoice.invoice_number", "INV-456", "z.pdf", excerpt="Invoice number: INV-456"))
    # Every page belongs to the selected invoice scope. Other invoices must
    # not supply this invoice's number merely because they share a field key.
    result = _build_field(next(s for s in _FIELD_SPECS if s.field_key == "invoice.invoice_number"),
                          observations=obs, issue_ids=[],
                          primary_documents={o.source_document for o in obs}, selected_value="")
    assert len(result.options) == 2
    set_lang("en")
    html = to_xml(_conflict_card("test", result))
    assert "Invoice number: INV-456" in html
    # Candidate evidence uses compact source badges inside each choice row.
    for document in [*(f"a{i}.pdf" for i in range(4)), "z.pdf"]:
        assert document in html
    assert "Enter another value" in html


def test_multiple_values_from_one_document_keep_all_evidence():
    result = field("invoice.invoice_number", [observation("invoice.invoice_number", "INV-123", excerpt="Invoice no INV-123"),
        observation("invoice.invoice_number", "INV-456", excerpt="Invoice no INV-456")])
    assert len(result.sources) == 2


def test_different_buyer_and_consignee_are_not_automatically_a_conflict():
    result = field("party.buyer", [observation("party.buyer", "Trading Buyer Ltd"),
        observation("party.consignee", "Delivery Warehouse Ltd", "cmr.pdf", DocumentType.CMR)])
    assert result.status == ComparisonFieldStatus.MATCH
    assert result.agreed_value == "Trading Buyer Ltd"


def test_matching_names_and_units_do_not_need_a_pick():
    result = field("party.buyer", [observation("party.buyer", "Globulinks Ltd"),
        observation("party.buyer", "GLOBULINKS LTD.", "packing.pdf", DocumentType.PACKING_LIST)])
    assert result.status == ComparisonFieldStatus.MATCH
    assert not result.options


def test_incoterm_on_technical_certificate_requires_delivery_context():
    result = field("incoterm.code", [observation("incoterm.code", "DAP"),
        observation("incoterm.code", "CIF", "inspection.pdf", DocumentType.INSPECTION_CERTIFICATE, "CIF")])
    assert result.status == ComparisonFieldStatus.MATCH
    explicit = field("incoterm.code", [observation("incoterm.code", "DAP"),
        observation("incoterm.code", "CIF", "inspection.pdf", DocumentType.INSPECTION_CERTIFICATE, "Delivery terms: CIF")])
    assert explicit.status == ComparisonFieldStatus.MISMATCH


@pytest.mark.parametrize("components", [(13300, 39600), (52900,)])
def test_container_components_do_not_compete_with_shipment_total(components):
    from customs_assistant.batch.document_intelligence.models import (
        DeclarationFactCategory,
        DocumentBundle,
        DocumentRecord,
        PackageContainerRow,
    )
    from customs_assistant.batch.document_intelligence.packet_comparison import build_packet_comparison_matrix
    from tests.test_packet_comparison_matrix import _fact, _field
    bundle = DocumentBundle(documents=[DocumentRecord(filename="packing.pdf", document_type=DocumentType.PACKING_LIST)])
    def mass(value):
        return _fact("package.net_weight", DeclarationFactCategory.PACKAGE, f"{value} KG", "packing.pdf")
    bundle.declaration_facts.packages.net_weight = mass(52900)
    bundle.declaration_facts.packages.rows = [PackageContainerRow(row_id=str(i), net_weight=mass(v))
                                            for i, v in enumerate(components)]
    result = _field(build_packet_comparison_matrix(bundle), "package.net_weight")
    assert result.status != ComparisonFieldStatus.MISMATCH
    assert [s.value_text for s in result.sources] == ["52900 KG"]


def test_quantity_conflicts_are_scoped_to_their_goods_line():
    from customs_assistant.batch.document_intelligence.models import (
        DeclarationFactCategory,
        DeclarationGoodsLine,
        DocumentBundle,
    )
    from customs_assistant.batch.document_intelligence.packet_comparison import build_packet_comparison_matrix
    from tests.test_packet_comparison_matrix import _fact
    def quantity(value, doc):
        return _fact("goods.quantity", DeclarationFactCategory.GOODS, value, doc)
    bundle = DocumentBundle()
    bundle.declaration_facts.goods.lines = [
        DeclarationGoodsLine(line_id="a", quantity=quantity(10, "invoice.pdf"),
                             supporting_facts=[quantity(12, "packing.pdf")]),
        DeclarationGoodsLine(line_id="b", quantity=quantity(25, "invoice.pdf")),
    ]
    matrix = build_packet_comparison_matrix(bundle)
    result = next(f for f in matrix.fields if f.field_key == "goods-line:a:quantity")
    assert result.status == ComparisonFieldStatus.MISMATCH
    assert {o.value_text for o in result.options} == {"10", "12"}
    assert all(o.value_text != "25" for o in result.options)


def test_manual_row_correction_is_audited_isolated_and_idempotent():
    from app.routes.batch_flow_resolution import apply_diff_value_pick, matrix_selected_values
    from tests.test_agentic_review_to_xml_acceptance import _reload, _review_job
    job = _review_job()
    rows = job.packet_snapshot_ledger.current_snapshot.reviewed_rows
    untouched = rows[1].model_copy(deep=True)
    key = f"goods-line:{rows[0].line_id}:quantity"
    assert apply_diff_value_pick(job, field_key=key, value="42", actor_id="acceptance-owner")
    job = _reload(job)
    assert job.packet_snapshot_ledger.current_snapshot.reviewed_rows[0].quantity.canonical == "42"
    assert job.packet_snapshot_ledger.current_snapshot.reviewed_rows[1] == untouched
    assert matrix_selected_values(job)[key] == "42"
    assert not apply_diff_value_pick(job, field_key=key, value="42", actor_id="acceptance-owner")
    from app.routes.batch_flow_resolution import comparison_matrix_for_job
    matrix = comparison_matrix_for_job(job)
    reviewed = next(f for f in matrix.fields if f.field_key == key)
    assert reviewed.selected_value == "42"
    assert all(s.value_text != "42" for s in reviewed.sources)
    from app.pages.batch_flow.diffs import render_flow_diffs_pick_html
    set_lang("en")
    response = render_flow_diffs_pick_html(job.job_id, matrix)
    assert "Saved for the draft: 42" in response
    assert 'id="flow-decision-' in response
    assert 'hx-swap-oob="innerHTML"' in response
