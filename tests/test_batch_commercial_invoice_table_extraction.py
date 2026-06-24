"""OCR-002 regression specs for table-aware commercial invoice extraction."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from customs_assistant.batch.document_intelligence import DocumentReconciler, DocumentType
from customs_assistant.batch.document_intelligence.models import (
    DocumentBundle,
    DocumentRole,
    GoodsLineCandidate,
    SchemaExtractionResult,
    SchemaFieldValue,
    SchemaLineItem,
)
from customs_assistant.batch.document_intelligence.review_schemas import get_review_schema
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)
from tests.fixtures.ocr_table_invoice_case import (
    EXPECTED_GOODS_LINE,
    EXPECTED_INVOICE,
    INVOICE_FILENAME,
    commercial_invoice_layout_artifact,
    commercial_invoice_markdown_text,
    commercial_invoice_token_layout_artifact,
)

if TYPE_CHECKING:
    from customs_assistant.batch.ocr_quality import OcrLayoutArtifact

def test_extracts_goods_line_from_structured_ocr_table_cells() -> None:
    """Structured layout cells should recover the audited HOSTALEN invoice row."""

    bundle = _bundle_from_layout(commercial_invoice_layout_artifact())
    candidate = _single_hostalen_candidate(bundle)

    assert candidate.description == EXPECTED_GOODS_LINE["description"]
    assert candidate.quantity == pytest.approx(float(EXPECTED_GOODS_LINE["quantity"]))
    assert candidate.unit == EXPECTED_GOODS_LINE["unit"]
    assert candidate.value == pytest.approx(float(EXPECTED_GOODS_LINE["line_value"]))
    assert candidate.currency == EXPECTED_GOODS_LINE["currency"]
    assert candidate.source_document_type == DocumentType.COMMERCIAL_INVOICE
    assert candidate.provenance
    assert candidate.provenance[0].table_id == "commercial-invoice-lines"
    assert candidate.provenance[0].page_number == 1
    assert "EUR 1,100.00/MT" in candidate.provenance[0].excerpt


def test_extracts_goods_line_from_layout_row_grouping_without_table_cells() -> None:
    """Token positions should recover a row when OCR table cells are unavailable."""

    bundle = _bundle_from_layout(commercial_invoice_token_layout_artifact())
    candidate = _single_hostalen_candidate(bundle)

    assert candidate.description == EXPECTED_GOODS_LINE["description"]
    assert candidate.quantity == pytest.approx(float(EXPECTED_GOODS_LINE["quantity"]))
    assert candidate.unit == EXPECTED_GOODS_LINE["unit"]
    assert candidate.value == pytest.approx(float(EXPECTED_GOODS_LINE["line_value"]))
    assert candidate.provenance[0].page_number == 1


def test_normalizes_metric_ton_quantity_money_and_unit_price_from_invoice_table() -> None:
    """The audited table row should preserve quantity, unit price, and amount."""

    bundle = DocumentReconciler().reconcile_text(
        commercial_invoice_markdown_text(),
        filename=INVOICE_FILENAME,
        source_type="synthetic_ocr_layout",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    candidate = _single_hostalen_candidate(bundle)

    assert candidate.quantity == pytest.approx(float(EXPECTED_GOODS_LINE["quantity"]))
    assert candidate.unit == EXPECTED_GOODS_LINE["unit"]
    assert candidate.value == pytest.approx(float(EXPECTED_GOODS_LINE["line_value"]))
    assert candidate.currency == EXPECTED_GOODS_LINE["currency"]
    assert "EUR 1,100.00/MT" in candidate.provenance[0].excerpt


def test_flattened_live_ocr_invoice_row_extracts_goods_not_header() -> None:
    """Mistral-style flattened invoice rows should not collapse to header text."""

    ocr_text = """
    # COMMERCIAL INVOICE
    8) No & Date
    PAT2024000000118 09.02.2024
    13) Description of Goods
    14) Quantity/unit
    15) Unit-price
    16) Amount
    DELIVERY TERMS: DAP SOFIA,BULGARIA,INCOTERMS 2020
    PE - HDPE PIPE - HOSTALEN CRP100 BLACK 23,375 MT EUR 1.100,00 /MT EUR 25.712,50
    TOTAL 23,375 MT EUR 1.100,00 /MT EUR 25.712,50
    """

    bundle = DocumentReconciler().reconcile_text(
        ocr_text,
        filename=INVOICE_FILENAME,
        source_type="synthetic_live_ocr_text",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    descriptions = [candidate.description.casefold() for candidate in bundle.goods_candidates]
    assert "of goods" not in descriptions
    candidate = next(
        candidate
        for candidate in bundle.goods_candidates
        if "HOSTALEN CRP100 BLACK" in candidate.description
    )
    assert candidate.description == "PE - HDPE PIPE - HOSTALEN CRP100 BLACK"
    assert candidate.quantity == pytest.approx(23.375)
    assert candidate.unit == "MT"
    assert candidate.value == pytest.approx(25712.50)
    assert candidate.currency == "EUR"
    assert candidate.requires_confirmation is False

    assert bundle.declaration_facts.invoice.invoice_date is not None
    assert bundle.declaration_facts.invoice.invoice_date.value["raw_date"] == "09.02.2024"


def test_split_form_line_invoice_row_extracts_goods_values() -> None:
    """Mistral OCR can split invoice form headers and row cells onto separate lines."""

    ocr_text = """
    COMMERCIAL INVOICE
    8) No & Date
    PAT2024000000118 09.02.2024
    13) Description of Goods
    14) Quantity/unit
    15) Unit-price
    16) Amount
    DELIVERY TERMS: DAP SOFIA,BULGARIA,INCOTERMS 2020
    PE - HDPE PIPE - HOSTALEN CRP100 BLACK
    23,375 MT
    EUR 1.100,00 /MT
    EUR 25.712,50
    TOTAL
    23,375 MT
    EUR 1.100,00 /MT
    EUR 25.712,50
    """

    bundle = DocumentReconciler().reconcile_text(
        ocr_text,
        filename=INVOICE_FILENAME,
        source_type="synthetic_split_form_ocr",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    candidate = next(
        candidate
        for candidate in bundle.goods_candidates
        if "HOSTALEN CRP100 BLACK" in candidate.description
    )
    assert candidate.description == "PE - HDPE PIPE - HOSTALEN CRP100 BLACK"
    assert candidate.quantity == pytest.approx(23.375)
    assert candidate.unit == "MT"
    assert candidate.value == pytest.approx(25712.50)
    assert candidate.currency == "EUR"
    assert candidate.requires_confirmation is False


def test_schema_parser_salvages_line_items_from_drifted_payload_shape() -> None:
    """Malformed collection shapes should not drop otherwise valid invoice rows."""

    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)
    payload: dict[str, object] = {
        "document_type": "commercial_invoice",
        "role": "primary_goods_invoice",
        "fields": {
            "key": "invoice.invoice_number",
            "value": EXPECTED_INVOICE["invoice_number"],
            "source_excerpt": "Invoice No: PAT20240000000118",
            "confidence": "high",
        },
        "line_items": {
            "description": EXPECTED_GOODS_LINE["description"],
            "quantity": EXPECTED_GOODS_LINE["quantity"],
            "unit": EXPECTED_GOODS_LINE["unit"],
            "unit_price": EXPECTED_GOODS_LINE["unit_price"],
            "line_value": EXPECTED_GOODS_LINE["line_value"],
            "currency": EXPECTED_GOODS_LINE["currency"],
            "source_excerpt": EXPECTED_GOODS_LINE["source_excerpt"],
            "confidence": "high",
        },
        "totals": {
            "invoice.total_amount": {
                "value": EXPECTED_INVOICE["invoice_total"],
                "source_excerpt": "Invoice total EUR 25,712.50",
                "confidence": "medium",
            }
        },
        "confidence": "high",
    }

    extraction = agent._parse_response(
        json.dumps(payload),
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
    )

    assert extraction is not None
    assert _schema_value(extraction, "invoice.invoice_number") == EXPECTED_INVOICE[
        "invoice_number"
    ]
    assert _schema_value(extraction, "invoice.total_amount") == EXPECTED_INVOICE["invoice_total"]
    assert len(extraction.line_items) == 1
    item = extraction.line_items[0]
    assert item.description == EXPECTED_GOODS_LINE["description"]
    assert item.quantity == pytest.approx(float(EXPECTED_GOODS_LINE["quantity"]))
    assert item.line_value == pytest.approx(float(EXPECTED_GOODS_LINE["line_value"]))


def test_extracts_invoice_header_parties_incoterm_and_total_from_layout() -> None:
    """Layout-aware extraction should populate material invoice header fields."""

    extraction = _schema_extraction_from_layout(commercial_invoice_layout_artifact())

    assert _schema_value(extraction, "invoice.invoice_number") == EXPECTED_INVOICE["invoice_number"]
    assert _schema_value(extraction, "invoice.invoice_date") == EXPECTED_INVOICE["invoice_date"]
    assert _schema_value(extraction, "party.seller") == EXPECTED_INVOICE["seller"]
    assert _schema_value(extraction, "party.buyer") == EXPECTED_INVOICE["buyer"]
    assert _schema_value(extraction, "incoterm.code") == EXPECTED_INVOICE["incoterm"]
    assert _schema_value(extraction, "incoterm.named_place") == EXPECTED_INVOICE["incoterm_named_place"]
    assert _schema_value(extraction, "currency.transaction_currency") == EXPECTED_INVOICE["currency"]
    assert _schema_value(extraction, "invoice.total_amount") == EXPECTED_INVOICE["invoice_total"]


def test_layout_schema_line_item_includes_unit_price_and_normalized_amounts() -> None:
    """The schema line item should carry unit price as well as line total."""

    extraction = _schema_extraction_from_layout(commercial_invoice_layout_artifact())

    assert len(extraction.line_items) == 1
    item = extraction.line_items[0]
    assert item.description == EXPECTED_GOODS_LINE["description"]
    assert item.quantity == pytest.approx(float(EXPECTED_GOODS_LINE["quantity"]))
    assert item.unit == EXPECTED_GOODS_LINE["unit"]
    assert item.unit_price == pytest.approx(float(EXPECTED_GOODS_LINE["unit_price"]))
    assert item.line_value == pytest.approx(float(EXPECTED_GOODS_LINE["line_value"]))
    assert item.currency == EXPECTED_GOODS_LINE["currency"]
    assert "EUR 1,100.00/MT" in item.source_excerpt


def test_schema_balance_check_accepts_equal_line_sum_and_flags_mismatch() -> None:
    """Commercial invoice validation should compare line totals with invoice total."""

    agent = DocumentObjectExtractionAgent(enabled=True, repair_enabled=False)
    schema = get_review_schema(DocumentType.COMMERCIAL_INVOICE)
    valid, issues = agent._validated_extraction(
        _schema_extraction(invoice_total="25712.50 EUR"),
        schema=schema,
        ocr_text=commercial_invoice_markdown_text(),
    )

    assert len(valid.line_items) == 1
    assert not [
        issue
        for issue in issues
        if issue.field_key == "invoice.total_reconciliation"
    ]

    _valid, mismatch_issues = agent._validated_extraction(
        _schema_extraction(invoice_total="25713.50 EUR"),
        schema=schema,
        ocr_text=commercial_invoice_markdown_text(),
    )

    assert any(
        issue.field_key == "invoice.total_reconciliation"
        and "Line item total does not match" in issue.message
        for issue in mismatch_issues
    )


def test_non_goods_service_rows_are_not_used_as_goods_lines() -> None:
    """Freight or customs-service rows in invoice tables must not become goods."""

    agent = DocumentObjectExtractionAgent(enabled=True, repair_enabled=False)
    valid, issues = agent._validated_extraction(
        _schema_extraction(include_service_line=True),
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        ocr_text=commercial_invoice_markdown_text(include_service_rows=True),
    )

    assert [item.description for item in valid.line_items] == [
        EXPECTED_GOODS_LINE["description"]
    ]
    assert any(
        "service" in issue.source_excerpt.casefold()
        and issue.field_key == "goods.description"
        for issue in issues
    )


def test_layout_extracted_material_fields_include_page_excerpt_and_confidence() -> None:
    """Goods and total facts should retain document, page, excerpt, and confidence."""

    bundle = _bundle_from_layout(commercial_invoice_layout_artifact())
    candidate = _single_hostalen_candidate(bundle)
    candidate_provenance = candidate.provenance[0]

    assert candidate_provenance.source_document == INVOICE_FILENAME
    assert candidate_provenance.page_number == 1
    assert candidate_provenance.table_id == "commercial-invoice-lines"
    assert EXPECTED_GOODS_LINE["source_excerpt"] in candidate_provenance.excerpt
    assert candidate_provenance.confidence > 0

    total = bundle.declaration_facts.invoice.total_amount
    assert total is not None
    assert total.anchors
    total_anchor = total.anchors[0]
    assert total_anchor.source_document == INVOICE_FILENAME
    assert total_anchor.page_number == 1
    assert "25,712.50" in total_anchor.excerpt
    assert total_anchor.confidence > 0


def _bundle_from_layout(artifact: OcrLayoutArtifact) -> DocumentBundle:
    """Call the future deterministic layout reconciliation seam."""

    reconciler = DocumentReconciler()
    for method_name in (
        "reconcile_layout_artifact",
        "reconcile_ocr_layout",
        "_reconcile_ocr_layout_artifact",
    ):
        method = getattr(reconciler, method_name, None)
        if callable(method):
            result = method(
                artifact,
                filename=INVOICE_FILENAME,
                source_type="synthetic_ocr_layout",
                document_type_override=DocumentType.COMMERCIAL_INVOICE,
            )
            assert isinstance(result, DocumentBundle)
            return result
    pytest.fail("Missing deterministic OCR layout reconciliation seam.")


def _schema_extraction_from_layout(artifact: OcrLayoutArtifact) -> SchemaExtractionResult:
    """Call the future deterministic layout-to-schema extraction seam."""

    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)
    for method_name in (
        "extract_from_layout_artifact",
        "extract_layout_artifact",
        "_extract_layout_artifact",
    ):
        method = getattr(agent, method_name, None)
        if callable(method):
            result = method(
                artifact,
                filename=INVOICE_FILENAME,
                schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
            )
            assert isinstance(result, SchemaExtractionResult)
            return result
    pytest.fail("Missing deterministic layout-to-schema extraction seam.")


def _single_hostalen_candidate(bundle: DocumentBundle) -> GoodsLineCandidate:
    """Return the single HOSTALEN goods candidate from a bundle."""

    matches = [
        candidate
        for candidate in bundle.goods_candidates
        if candidate.description == EXPECTED_GOODS_LINE["description"]
    ]
    assert len(matches) == 1
    return matches[0]


def _schema_value(extraction: SchemaExtractionResult, key: str) -> object:
    """Return one selected schema field or total value."""

    for value in [*extraction.fields, *extraction.totals]:
        if value.key == key:
            return value.value
    pytest.fail(f"Missing schema value for {key}.")


def _schema_extraction(
    *,
    invoice_total: str = "25712.50 EUR",
    include_service_line: bool = False,
) -> SchemaExtractionResult:
    """Return a deterministic schema extraction payload for validation tests."""

    line_items = [
        SchemaLineItem(
            description=str(EXPECTED_GOODS_LINE["description"]),
            quantity=float(EXPECTED_GOODS_LINE["quantity"]),
            unit=str(EXPECTED_GOODS_LINE["unit"]),
            unit_price=float(EXPECTED_GOODS_LINE["unit_price"]),
            line_value=float(EXPECTED_GOODS_LINE["line_value"]),
            currency=str(EXPECTED_GOODS_LINE["currency"]),
            source_excerpt=str(EXPECTED_GOODS_LINE["source_excerpt"]),
            confidence=0.93,
        )
    ]
    if include_service_line:
        line_items.append(
            SchemaLineItem(
                description="Customs clearance service",
                quantity=None,
                unit=None,
                unit_price=None,
                line_value=80.0,
                currency="EUR",
                source_excerpt="Customs clearance service | | | | EUR 80.00",
                confidence=0.88,
            )
        )
    return SchemaExtractionResult(
        document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE,
        fields=[
            SchemaFieldValue(
                key="invoice.invoice_number",
                value=EXPECTED_INVOICE["invoice_number"],
                source_excerpt="Invoice No: PAT20240000000118",
                confidence=0.95,
            ),
            SchemaFieldValue(
                key="invoice.invoice_date",
                value=EXPECTED_INVOICE["invoice_date"],
                source_excerpt="Invoice Date: 09.02.2024",
                confidence=0.95,
            ),
            SchemaFieldValue(
                key="currency.transaction_currency",
                value=EXPECTED_INVOICE["currency"],
                source_excerpt="Currency: EUR",
                confidence=0.95,
            ),
        ],
        line_items=line_items,
        totals=[
            SchemaFieldValue(
                key="invoice.total_amount",
                value=invoice_total,
                source_excerpt="Invoice total EUR 25,712.50",
                confidence=0.94,
            )
        ],
        confidence=0.93,
    )
