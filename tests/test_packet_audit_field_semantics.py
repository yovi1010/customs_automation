"""Labels, identifiers and conditional fees are not shipment amounts."""

import pytest

from customs_assistant.batch.document_intelligence import DocumentReconciler, DocumentType


@pytest.mark.parametrize("text", [
    "governmental authorization No. AB/123-45) declares that these products are of preferential origin",
    "The exporter of the products covered by this document declares that these products are of Mexican preferential origin",
    "'S REF",
    "SCAC Code: TEST or See website for the reverse terms and conditions",
    "TO WHOM IT MAY CONCERN",
    "Port section of carriage as provided at 5.1 above, the Carrier liability",
])
def test_origin_declaration_boilerplate_is_not_a_party_identity(text):
    from customs_assistant.batch.document_intelligence.field_evidence import party_evidence_rejection

    assert party_evidence_rejection(text) == "document_instructions_not_party"


@pytest.mark.parametrize("identifier", ["VAT: BG 123456789", "VAT number: DE123456789", "Tax ID: 123456789"])
def test_tax_identifier_is_not_tax_amount(identifier):
    bundle = DocumentReconciler().reconcile_text(
        f"COMMERCIAL INVOICE\nCurrency USD\n{identifier}\nTotal 100 USD", filename="invoice.pdf")
    assert bundle.declaration_facts.invoice.tax_amount is None


def test_street_name_is_not_transport_mode():
    bundle = DocumentReconciler().reconcile_text("COMMERCIAL INVOICE\nSeller: Example\n22 INDUSTRIAL ROAD\nTotal 100 USD", filename="invoice.pdf")
    assert bundle.declaration_facts.transport.mode is None


def test_explicit_transport_mode_is_retained():
    bundle = DocumentReconciler().reconcile_text("Transport mode: ROAD", filename="transport.pdf")
    assert bundle.declaration_facts.transport.mode.value == "ROAD"


@pytest.mark.parametrize("text", ["Transport cancellation fee: 70 EUR if cancelled", "Freight penalty for late cancellation: 80 EUR"])
def test_contingent_fee_is_not_freight(text):
    facts = DocumentReconciler()._extract_freight_amounts(text, filename="conditions.pdf", source_type="synthetic", document_type=DocumentType.DISPATCH_INSTRUCTION)
    assert facts == []


def test_cmr_numbered_captions_are_not_mass():
    bundle = DocumentReconciler().reconcile_text("CMR\nStatistical number 11 Gross weight in Kg\nKg. as gross weight 12 Volume in m3\n20 PACKAGES WIDGETS 1230 KGS", filename="cmr.pdf")
    net = bundle.declaration_facts.packages.net_weight
    assert net is None or str(net.value) not in {"11 KG", "12 KG"}


def test_packing_tare_column_is_not_gross():
    bundle = DocumentReconciler().reconcile_text("PACKING LIST\nNET WEIGHT (KG) GROSS WEIGHT (KG) TARE (KG)\n1000 KG 1020 KG 20 KG", filename="packing.pdf")
    assert str(bundle.declaration_facts.packages.gross_weight.value) == "1020 KG"
    assert str(bundle.declaration_facts.packages.net_weight.value) == "1000 KG"


@pytest.mark.parametrize("key,value,excerpt", [
    ("invoice.tax_amount", "123456789 USD", "VAT: BG 123456789"),
    ("invoice.tax_amount", "123456789 USD", "VAT number: DE123456789"),
    ("valuation.freight_amount", "80 EUR", "Freight cancellation penalty: 80 EUR"),
])
def test_schema_rejects_amount_from_identifier_or_conditional_fee(key, value, excerpt):
    from customs_assistant.batch.document_intelligence.structured_extraction import DocumentObjectExtractionAgent, SchemaFieldValue
    from customs_assistant.batch.document_intelligence.review_schemas import get_review_schema

    schema = get_review_schema(DocumentType.COMMERCIAL_INVOICE)
    spec = next(field for field in schema.fields if field.key == key)
    assert DocumentObjectExtractionAgent(enabled=False)._money_context_issue(SchemaFieldValue(key=key, value=value, source_excerpt=excerpt), spec) is not None


def test_review_does_not_resurrect_rejected_tax_as_selected_input():
    from app.pages.batch.fasthtml_routes import _schema_field_value
    from customs_assistant.batch.document_intelligence.models import DocumentBundle, DeclarationFact, DeclarationFactCategory

    bundle = DocumentBundle()
    bundle.declaration_facts.alternatives.append(DeclarationFact(
        key="invoice.tax_amount", category=DeclarationFactCategory.INVOICE,
        value="123456789 USD", material=False, requires_confirmation=True,
        notes="Excluded from declaration arithmetic: identifier is not tax.",
    ))
    assert _schema_field_value(bundle, "invoice.tax_amount")[0] == ""


@pytest.mark.parametrize("line,expected", [("CIF Example Port USD 1,200.00", "Example Port"), ("CIP Terminal 3 Road EUR 500,00", "Terminal 3 Road")])
def test_incoterm_place_stops_before_adjacent_money_column(line, expected):
    from customs_assistant.batch.document_intelligence.structured_extraction import DocumentObjectExtractionAgent

    assert DocumentObjectExtractionAgent._incoterm_from_line(line)[1] == expected
    assert DocumentReconciler._clean_incoterm_place(line.split(" ", 1)[1]) == expected
