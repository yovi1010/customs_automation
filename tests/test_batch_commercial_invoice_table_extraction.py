"""OCR-002 regression specs for table-aware commercial invoice extraction."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from customs_assistant.batch.declaration_lines import normalize_declaration_lines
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
from tests.fixtures.multi_invoice_fixture_suite import (
    MULTI_INVOICE_FIXTURES,
    REQUIRED_INV006_FEATURES,
    MultiInvoiceFixture,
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


@pytest.mark.parametrize("description", ["CHEMICAL 85% FOOD GRADE", "FABRIC 65% COTTON 35% POLYESTER"])
def test_plain_table_keeps_product_percentages(description: str) -> None:
    text = f"COMMERCIAL INVOICE\nCurrency USD\nDescription Quantity Unit Price Amount\n{description} 2 MT USD100.00 USD200.00\nInvoice total USD200.00"
    bundle = DocumentReconciler().reconcile_text(text, filename="synthetic.pdf")
    assert len(bundle.goods_candidates) == 1
    assert bundle.goods_candidates[0].description == description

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
    assert bundle.invoice_line_extraction.strategy_attempts[0].strategy_name == "html_ocr_table"
    assert bundle.invoice_line_extraction.candidates[0].strategy_name == "html_ocr_table"


def test_invoice_line_strategy_registry_records_table_candidate_metadata() -> None:
    """Deterministic invoice-line candidates should carry strategy diagnostics."""

    result = DocumentReconciler()._extract_invoice_line_candidates(
        commercial_invoice_markdown_text(),
        document_type=DocumentType.COMMERCIAL_INVOICE,
        filename=INVOICE_FILENAME,
        source_type="synthetic_ocr_layout",
        raw_text=commercial_invoice_markdown_text(),
    )

    assert [attempt.strategy_name for attempt in result.strategy_attempts] == list(
        DocumentReconciler._INVOICE_LINE_STRATEGY_REGISTRY
    )
    attempt = result.strategy_attempts[0]
    assert attempt.status == "accepted"
    assert attempt.accepted_count == 1

    assert len(result.candidates) == 1
    candidate = result.candidates[0]
    assert candidate.strategy_name == "html_ocr_table"
    assert candidate.strategy_reason
    assert candidate.description == EXPECTED_GOODS_LINE["description"]
    assert candidate.quantity == pytest.approx(float(EXPECTED_GOODS_LINE["quantity"]))
    assert candidate.unit == EXPECTED_GOODS_LINE["unit"]
    assert candidate.value == pytest.approx(float(EXPECTED_GOODS_LINE["line_value"]))
    assert candidate.currency == EXPECTED_GOODS_LINE["currency"]
    assert candidate.provenance
    assert candidate.provenance[0].table_id == "markdown-table-1"
    assert candidate.provenance[0].row_number == 2
    assert candidate.provenance[0].line_number == 10


def test_invoice_line_strategy_registry_explains_no_line_extracted() -> None:
    """No-line extraction should expose every failed strategy and reason."""

    result = DocumentReconciler()._extract_invoice_line_candidates(
        """
        COMMERCIAL INVOICE
        Invoice No: INV-001
        Seller: Synthetic Seller Ltd.
        Buyer: Synthetic Buyer Ltd.
        Invoice total EUR 10.00
        """,
        document_type=DocumentType.COMMERCIAL_INVOICE,
        filename="synthetic-no-lines.pdf",
        source_type="synthetic_ocr",
    )

    assert result.candidates == []
    assert [attempt.strategy_name for attempt in result.strategy_attempts] == [
        "html_ocr_table",
        "grid_table_rows",
        "label_value_split_form",
        "plain_row",
        "fallback_single_line_invoice",
        "reviewer_rescue_candidates",
    ]
    assert all(attempt.status == "no_candidates" for attempt in result.strategy_attempts)
    assert all(attempt.reason for attempt in result.strategy_attempts)
    assert "no_invoice_lines_extracted" in result.warnings


def test_invoice_line_strategy_registry_preserves_identical_positioned_rows() -> None:
    """Equal values on distinct physical rows must not be de-duplicated."""

    duplicate_row = (
        "| 2 | PE-HDPE PIPE - HOSTALEN CRP100 BLACK | 23.375 | MT | "
        "EUR 1,100.00/MT | EUR 25,712.50 |"
    )
    text = commercial_invoice_markdown_text().replace(
        "Goods value EUR 25,712.50",
        f"{duplicate_row}\nGoods value EUR 25,712.50",
    )

    result = DocumentReconciler()._extract_invoice_line_candidates(
        text,
        document_type=DocumentType.COMMERCIAL_INVOICE,
        filename=INVOICE_FILENAME,
        source_type="synthetic_ocr_layout",
        raw_text=text,
    )

    assert len(result.candidates) == 2
    assert len({candidate.candidate_id for candidate in result.candidates}) == 2
    assert any(
        diagnostic.action == "split"
        and len(diagnostic.output_candidate_ids) == 2
        for diagnostic in result.merge_diagnostics
    )


def test_reconciled_structured_table_skips_overlapping_grid_recovery() -> None:
    """Residual flattened OCR must not duplicate a reconciled structured row."""

    text = commercial_invoice_markdown_text() + "\nPE-HDPE PIPE - HOSTALEN CRP100 BLACK EUR 25,712.50"
    result = DocumentReconciler()._extract_invoice_line_candidates(
        text,
        document_type=DocumentType.COMMERCIAL_INVOICE,
        filename=INVOICE_FILENAME,
        source_type="synthetic_ocr_layout",
        raw_text=text,
    )

    assert len(result.candidates) == 1
    grid_attempt = next(
        attempt for attempt in result.strategy_attempts if attempt.strategy_name == "grid_table_rows"
    )
    assert grid_attempt.status == "skipped"
    assert "structured table rows reconcile" in grid_attempt.reason


def test_same_description_table_rows_with_different_values_are_preserved() -> None:
    """Same-SKU invoice lots with different values are distinct declaration rows."""

    text = "\n".join(
        [
            "COMMERCIAL INVOICE",
            "Invoice No: INV-LOT-001",
            "Currency: EUR",
            "| Line | Description | Quantity | Unit | Unit Price | Amount |",
            "| --- | --- | ---: | --- | ---: | ---: |",
            "| 1 | PE-HDPE PIPE - HOSTALEN CRP100 BLACK | 23.375 | MT | EUR 1,100.00/MT | EUR 25,712.50 |",
            "| 2 | PE-HDPE PIPE - HOSTALEN CRP100 BLACK | 23.375 | MT | EUR 1,050.00/MT | EUR 24,543.75 |",
            "Goods value EUR 50,256.25",
        ]
    )

    result = DocumentReconciler()._extract_invoice_line_candidates(
        text,
        document_type=DocumentType.COMMERCIAL_INVOICE,
        filename="synthetic-split-lot-invoice.pdf",
        source_type="synthetic_ocr_layout",
        raw_text=text,
    )

    assert [
        (candidate.description, candidate.quantity, candidate.unit, candidate.value)
        for candidate in result.candidates
    ] == [
        (
            "PE-HDPE PIPE - HOSTALEN CRP100 BLACK",
            pytest.approx(23.375),
            "MT",
            pytest.approx(25712.50),
        ),
        (
            "PE-HDPE PIPE - HOSTALEN CRP100 BLACK",
            pytest.approx(23.375),
            "MT",
            pytest.approx(24543.75),
        ),
    ]
    assert not any(
        diagnostic.action == "deduped"
        and diagnostic.description == "PE-HDPE PIPE - HOSTALEN CRP100 BLACK"
        and diagnostic.reason == "Duplicate candidate matched goods identity key."
        for diagnostic in result.merge_diagnostics
    )

    bundle = DocumentReconciler().reconcile_text(
        text,
        filename="synthetic-split-lot-invoice.pdf",
        source_type="synthetic_ocr_layout",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    assert len(bundle.goods_candidates) == 2
    assert len(bundle.invoice_line_extraction.candidates) == 2


def test_product_labeled_flat_row_prefers_clean_reviewer_rescue_candidate() -> None:
    """Product-labelled flat rows should not be duplicated by fallback parsing."""

    result = DocumentReconciler()._extract_invoice_line_candidates(
        """
        Commercial Invoice
        Seller: Synthetic Seller Ltd.
        Product Laptop computer SKU LAP-100 HS code 847130 quantity 10 pcs goods value 18000 EUR
        """,
        document_type=DocumentType.COMMERCIAL_INVOICE,
        filename="synthetic-flat-product-label.pdf",
        source_type="synthetic_ocr",
    )

    assert [(candidate.strategy_name, candidate.description) for candidate in result.candidates] == [
        ("reviewer_rescue_candidates", "Laptop computer SKU LAP-100")
    ]
    fallback_attempt = next(
        attempt
        for attempt in result.strategy_attempts
        if attempt.strategy_name == "fallback_single_line_invoice"
    )
    assert fallback_attempt.status == "no_candidates"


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
    assert candidate.strategy_name == "fallback_single_line_invoice"
    anchor = candidate.provenance[0]
    assert anchor.table_id == "flattened-invoice-lines"
    assert anchor.line_number is not None and anchor.line_number > 1
    assert anchor.row_number == anchor.line_number

    assert bundle.declaration_facts.invoice.invoice_date is not None
    assert bundle.declaration_facts.invoice.invoice_date.value["raw_date"] == "09.02.2024"


def test_flattened_invoice_row_preserves_four_decimal_unit_price() -> None:
    """Plain OCR rows should retain precise unit prices and reconcile totals."""

    ocr_text = """
    COMMERCIAL INVOICE
    Description Quantity Unit Price Amount
    EPS grade A 10000 KG 1.0048 10,048.00 USD
    Invoice total 10,048.00 USD
    """

    result = DocumentReconciler()._extract_invoice_line_candidates(
        ocr_text,
        document_type=DocumentType.COMMERCIAL_INVOICE,
        filename="commercial_invoice.pdf",
        source_type="synthetic_ocr",
        raw_text=ocr_text,
    )

    assert len(result.candidates) == 1
    candidate = result.candidates[0]
    assert candidate.description == "EPS grade A"
    assert candidate.unit_price == pytest.approx(1.0048)
    assert candidate.exact_unit_price is not None
    assert candidate.exact_unit_price.raw_token == "1.0048"
    assert candidate.exact_unit_price.canonical == "1.0048"
    assert result.coverage.quantity_price_checks_passed is True
    assert result.coverage_invariants_passed is True
    assert result.fusion_policy_version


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


def test_rowspan_commercial_invoice_keeps_description_for_split_price_rows() -> None:
    """HTML table rowspans should not turn quantity/package cells into descriptions."""

    ocr_text = """
    # COMMERCIAL INVOICE
    INVOICE NO.: 200702-CY-B124
    DATE: AUG.10,2020
    TO: Buyer Ltd.
    SHIPPING MARKS: N/M
    <table>
      <tr><th>DESCRIPTION OF GOODS</th><th>QUANTITY</th><th>UNIT PRICE</th><th>AMOUNT</th></tr>
      <tr>
        <td rowspan="2">PHOSPHORIC ACID 85% FOOD GRADE</td>
        <td>13.3MT/380DRUMS</td>
        <td>USD810/MT CIF VARNA,BULGARIA</td>
        <td>USD 10,773.00</td>
      </tr>
      <tr>
        <td>39.6MT/24 IBC DRUMS</td>
        <td>USD785/MT CIF VARNA,BULGARIA</td>
        <td>USD 31,086.00</td>
      </tr>
      <tr><td>TOTAL</td><td>52.9MT/404 DRUMS</td><td></td><td>USD 41,859.00</td></tr>
    </table>
    """

    bundle = DocumentReconciler().reconcile_text(
        ocr_text,
        filename="COMMERCIAL INVOICE.pdf",
        source_type="synthetic_mistral_ocr",
    )

    assert bundle.documents[0].document_type == DocumentType.COMMERCIAL_INVOICE
    assert bundle.documents[0].role == DocumentRole.PRIMARY_GOODS_INVOICE
    assert [
        (candidate.description, candidate.quantity, candidate.unit, candidate.value)
        for candidate in bundle.goods_candidates
    ] == [
        ("PHOSPHORIC ACID 85% FOOD GRADE", pytest.approx(13.3), "MT", pytest.approx(10773.0)),
        ("PHOSPHORIC ACID 85% FOOD GRADE", pytest.approx(39.6), "MT", pytest.approx(31086.0)),
    ]
    invoice_date = bundle.declaration_facts.invoice.invoice_date
    assert invoice_date is not None
    assert invoice_date.value["parsed_date"] == "2020-08-10"
    assert bundle.declaration_facts.parties.buyer is not None
    assert str(bundle.declaration_facts.parties.buyer.value).startswith("Buyer Ltd")


def test_net_weight_column_beats_package_count_for_customs_quantity() -> None:
    """Package-count quantity columns should not hide the net-weight goods quantity."""

    ocr_text = """
    Date :20.03.2020
    Refrence Num : BG202004
    # COMMERCIAL INVOICE
    CONSIGNOR: Supplier Ltd.
    CONSIGNEE: Buyer Ltd.
    <table>
      <tr>
        <th>No</th><th>Description of Goods</th><th>Unit Price (Ton)</th>
        <th>Quantity (box)</th><th>Net Weight</th><th>Gross Weight (kg)</th><th>Total Price</th>
      </tr>
      <tr>
        <td>1</td><td>Filter Aid Expanded Perlite (10-160 micron)</td><td>275 USD</td>
        <td>1012</td><td>20240.00</td><td>20540.00</td><td>$5,566.00</td>
      </tr>
    </table>
    TOTAL AMOUNT $ 5,566.00
    """

    bundle = DocumentReconciler().reconcile_text(
        ocr_text,
        filename="COMMERCIAL INVOICE.pdf",
        source_type="synthetic_mistral_ocr",
    )

    candidate = next(
        candidate
        for candidate in bundle.goods_candidates
        if candidate.description == "Filter Aid Expanded Perlite (10-160 micron)"
    )
    assert candidate.quantity == pytest.approx(20240.0)
    assert candidate.unit == "kg"
    assert candidate.value == pytest.approx(5566.0)

    invoice_number = bundle.declaration_facts.invoice.invoice_number
    assert invoice_number is not None
    assert invoice_number.value == "BG202004"


def test_weight_summary_row_does_not_extend_previous_description() -> None:
    """Gross/net-weight summary rows should not be appended to product names."""

    ocr_text = """
    INVOICE
    Date 29/11/2024
    Nr. M012024000000011
    <table>
      <tr><td colspan="6">Buyer Ltd. 5 Pozitano Str.</td></tr>
      <tr>
        <th>Description</th><th>Unit</th><th>Quantity</th>
        <th>Unit Price (Euro)</th><th>Disc.(%)</th><th>Total (Euro)</th>
      </tr>
      <tr><td>Expanded Perlite</td><td>kg</td><td>500,00</td><td>0,63</td><td></td><td>315,00</td></tr>
      <tr><td colspan="6">540 kg Gross Weight 500 kg Net Weight 1 pallet only</td></tr>
      <tr><td colspan="6">Only threehundredfifteen EURO</td></tr>
      <tr><td></td><td></td><td></td><td></td><td>TOTAL (Euro)</td><td>315,00</td></tr>
    </table>
    """

    bundle = DocumentReconciler().reconcile_text(
        ocr_text,
        filename="COMMERCIAL INVOICE.pdf",
        source_type="synthetic_mistral_ocr",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert [candidate.description for candidate in bundle.goods_candidates] == ["Expanded Perlite"]
    candidate = bundle.goods_candidates[0]
    assert candidate.quantity == pytest.approx(500.0)
    assert candidate.unit == "kg"
    assert candidate.value == pytest.approx(315.0)


def test_net_price_table_footer_populates_invoice_total() -> None:
    """Invoice table net-price footers should populate the invoice total amount."""

    ocr_text = """
    Commercial Invoice
    Date: 21.04.2023
    Invoice number 20230045
    <table>
      <tr>
        <th>Pos.</th><th>Quantity</th><th>Description</th>
        <th>Unit Price (USD)</th><th>Total Price (USD)</th>
      </tr>
      <tr>
        <td>1</td><td>12.800 MT</td><td>Expandable Polystyrene BF295</td>
        <td>1,570</td><td>20,096.00</td>
      </tr>
      <tr>
        <td>2</td><td>12.800 MT</td><td>Expandable Polystyrene BF395M</td>
        <td>1,570</td><td>20,096.00</td>
      </tr>
      <tr><td colspan="4"><b>Net-Price</b></td><td><b>40,192.00 USD</b></td></tr>
    </table>
    """

    bundle = DocumentReconciler().reconcile_text(
        ocr_text,
        filename="COMMERCIAL INVOICE.pdf",
        source_type="synthetic_mistral_ocr",
    )

    assert len(bundle.goods_candidates) == 2
    total_amount = bundle.declaration_facts.invoice.total_amount
    assert total_amount is not None
    assert total_amount.value == "40,192.00 USD"


def test_inv006_fixture_suite_covers_required_invoice_layout_features() -> None:
    """The committed INV-006 suite should cover known invoice layout families."""

    covered_features = frozenset(
        feature for fixture in MULTI_INVOICE_FIXTURES for feature in fixture.feature_tags
    )

    assert covered_features >= REQUIRED_INV006_FEATURES
    assert {fixture.fixture_id for fixture in MULTI_INVOICE_FIXTURES} >= {
        "set6_soap_noodles_plain_grid",
        "set7_eps_multilingual_net_price_table",
        "set8_phosphoric_acid_rowspan_packaging",
        "set9_perlite_net_weight_bilingual_packaging",
    }


@pytest.mark.parametrize(
    "fixture",
    MULTI_INVOICE_FIXTURES,
    ids=[fixture.fixture_id for fixture in MULTI_INVOICE_FIXTURES],
)
def test_inv006_multi_invoice_fixture_suite_extracts_expected_values(
    fixture: MultiInvoiceFixture,
) -> None:
    """INV-006 fixtures should extract expected invoice fields and valued rows."""

    bundle = DocumentReconciler().reconcile_text(
        fixture.ocr_text,
        filename=fixture.filename,
        source_type=fixture.source_type,
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    document = bundle.documents[0]

    assert document.document_type == DocumentType.COMMERCIAL_INVOICE
    assert document.role == fixture.expected_role
    assert document.filename == fixture.filename

    facts = bundle.declaration_facts
    assert _fact_payload(facts.invoice.invoice_number) == fixture.expected_invoice_number
    assert _parsed_invoice_date(facts.invoice.invoice_date) == fixture.expected_invoice_date
    assert _fact_payload(facts.currencies.transaction_currency) == fixture.expected_currency
    assert _fact_payload(facts.invoice.total_amount) == fixture.expected_total_amount
    assert tuple(bundle.invoice_line_extraction.warnings) == fixture.expected_warnings

    assert len(bundle.goods_candidates) == len(fixture.expected_lines)
    for candidate, expected in zip(
        bundle.goods_candidates,
        fixture.expected_lines,
        strict=True,
    ):
        assert candidate.description == expected.description
        assert candidate.quantity == pytest.approx(expected.quantity)
        assert candidate.unit == expected.unit
        assert candidate.value == pytest.approx(expected.value)
        assert candidate.currency == expected.currency
        assert candidate.strategy_name == expected.strategy_name
        assert candidate.source_document_type == DocumentType.COMMERCIAL_INVOICE

    assert any(
        candidate.value is not None
        and candidate.value > 0
        and candidate.currency
        and candidate.source_document_type == DocumentType.COMMERCIAL_INVOICE
        for candidate in bundle.goods_candidates
    )
    assert "primary commercial invoice did not yield declaration goods lines" not in (
        " ".join(bundle.invoice_line_extraction.warnings).casefold()
    )


def test_set8_rowspan_invoice_preserves_row_price_packaging_and_anchors() -> None:
    """SET8 split rows keep distinct monetary and package evidence."""

    fixture = next(
        item
        for item in MULTI_INVOICE_FIXTURES
        if item.fixture_id == "set8_phosphoric_acid_rowspan_packaging"
    )
    bundle = DocumentReconciler().reconcile_text(
        fixture.ocr_text,
        filename=fixture.filename,
        source_type=fixture.source_type,
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert len(bundle.goods_candidates) == 2
    first, second = bundle.goods_candidates
    assert first.candidate_id != second.candidate_id
    assert [candidate.unit_price for candidate in (first, second)] == [810.0, 785.0]
    assert [
        (fact.key, str(fact.value))
        for candidate in (first, second)
        for fact in candidate.supporting_facts
        if fact.key in {"goods.package_count", "goods.package_form"}
    ] == [
        ("goods.package_count", "380"),
        ("goods.package_form", "drums"),
        ("goods.package_count", "24"),
        ("goods.package_form", "IBC"),
    ]
    assert all(
        fact.anchors
        and fact.anchors[0].source_document == fixture.filename
        and fact.anchors[0].row_number is not None
        and fact.anchors[0].excerpt
        for candidate in (first, second)
        for fact in candidate.supporting_facts
        if fact.material
    )
    assert [
        str(line.package_count.value) if line.package_count is not None else None
        for line in bundle.declaration_facts.goods.lines
    ] == ["380", "24"]

    normalized = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={
            document.filename: document.document_type
            for document in bundle.documents
        },
        primary_goods_document=bundle.primary_goods_document,
        document_links=bundle.document_links,
    ).lines
    assert [
        (line.quantity, str(line.exact_unit_price.value), line.package_count, line.package_type)
        for line in normalized
    ] == [
        (13.3, "810", "380", "drums"),
        (39.6, "785", "24", "IBC"),
    ]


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
        and "Document total does not equal" in issue.message
        and issue.severity == "blocked"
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


def _fact_payload(fact: object) -> object:
    """Return the raw value payload from a declaration fact."""

    if fact is None:
        return None
    return getattr(fact, "value", None)


def _parsed_invoice_date(fact: object) -> object:
    """Return the parsed date from a date fact payload when present."""

    value = _fact_payload(fact)
    if isinstance(value, dict):
        return value.get("parsed_date")
    return value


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
