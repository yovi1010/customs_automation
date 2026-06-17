"""SET_1 fact extraction and reconciliation regression tests."""

from __future__ import annotations

from decimal import Decimal

from .batch_set1_helpers import load_documents, load_facts, segment_for


def test_set1_reconciled_facts_capture_hdpe_primary_form_evidence() -> None:
    """The compact fixture preserves facts that separate resin from pipe articles."""

    facts = load_facts()

    assert facts.product_trade_name == "Hostalen CRP 100 Black"
    assert "HOSTALEN CRP100 BLACK" in facts.commercial_description
    assert "HDPE" in facts.material_family
    assert facts.polymer_type == "HDPE"
    assert facts.density_g_cm3 == Decimal("0.959")
    assert facts.density_g_cm3 >= Decimal("0.94")
    assert facts.package_presentation == "bags on pallets"
    assert facts.bag_count == 935
    assert facts.pallet_count == 17
    assert facts.document_supplied_hs == "39012090"


def test_set1_reconciled_facts_capture_origin_value_and_incoterm() -> None:
    """Origin and valuation facts are available without live OCR or LLM calls."""

    facts = load_facts()

    assert facts.origin_country == "Germany"
    assert facts.normalized_origin_country == "DE"
    assert facts.invoice_value == Decimal("25712.50")
    assert facts.currency == "EUR"
    assert facts.unit_price_eur_per_mt == Decimal("1100.00")
    assert facts.incoterm == "DAP"
    assert facts.incoterm_named_place == "Sofia"
    assert facts.net_weight_kg == Decimal("23375")
    assert facts.gross_weight_kg == Decimal("23923")


def test_set1_document_excerpts_include_decisive_source_facts() -> None:
    """Representative OCR snippets include decisive broker evidence."""

    inspection = segment_for("inspection_certificate.pdf")
    packing = segment_for("packing_list.pdf")
    bill_of_lading = segment_for("Bill_of_Landing.pdf")

    inspection_text = " ".join(inspection.key_excerpts + [fact.value for fact in inspection.extracted_facts])
    packing_text = " ".join(packing.key_excerpts + [fact.value for fact in packing.extracted_facts])
    bl_text = " ".join(bill_of_lading.key_excerpts + [fact.value for fact in bill_of_lading.extracted_facts])

    assert "hostalen crp 100 black" in inspection_text.lower()
    assert "0.959" in inspection_text
    assert "935" in packing_text
    assert "17" in packing_text
    assert "39012090" in bl_text


def test_set1_service_invoice_and_customs_helpers_are_not_goods_value_sources() -> None:
    """Review-only support docs do not add goods value or classification facts."""

    documents = {document.filename: document for document in load_documents().documents}
    ignored_filenames = {
        "custom_import_inv.pdf",
        "declaration_temp_storage.pdf",
        "some_helper_custom_doc.pdf",
    }

    for filename in ignored_filenames:
        fact_keys = {fact.key for fact in documents[filename].extracted_facts}
        assert "invoice_total" not in fact_keys
        assert "document_hs_code" not in fact_keys
