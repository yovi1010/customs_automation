"""Regression tests for schema extraction canonicalization."""

from __future__ import annotations

from decimal import Decimal

from customs_assistant.batch.document_intelligence import (
    DocumentBundle,
    DocumentReconciler,
    DocumentRole,
    DocumentType,
    SchemaExtractionResult,
    SchemaFieldValue,
    get_review_schema,
)
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)


def test_currency_adjacent_unit_price_and_localized_amounts_are_bounded() -> None:
    """Currency adjacency and decimal separators retain their exact amount."""

    assert DocumentObjectExtractionAgent._money_text_from_layout("USD810/MT") == "810 USD"
    assert DocumentObjectExtractionAgent._parse_decimal("1 234,56") == Decimal("1234.56")
    assert DocumentObjectExtractionAgent._parse_decimal("1 234.56") == Decimal("1234.56")


def test_adjacent_whitespace_values_are_not_joined_into_one_amount() -> None:
    """Two neighboring OCR values separated by spaces remain ambiguous."""

    assert DocumentObjectExtractionAgent._parse_decimal("quantity 12 34 packages") is None


def test_origin_certificate_labels_normalize_to_certificate_of_origin() -> None:
    """Localized certificate headers should become stable proof identifiers."""

    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)
    bundle = agent.apply_extraction(
        base_bundle=DocumentBundle(bundle_id="origin-proof-label"),
        extraction=SchemaExtractionResult(
            document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
            role=DocumentRole.SUPPORTING_ORIGIN,
            fields=[
                SchemaFieldValue(
                    key="origin.proof_type",
                    value="MENŞE ŞAHADETNAMESİ",
                    source_excerpt="MENŞE ŞAHADETNAMESİ / CERTIFICATE OF ORIGIN",
                    confidence=0.88,
                )
            ],
            confidence=0.88,
        ),
        filename="certificat_origin.pdf",
        source_type=DocumentType.CERTIFICATE_OF_ORIGIN.value,
        schema=get_review_schema(DocumentType.CERTIFICATE_OF_ORIGIN),
    )

    assert bundle.origin_evidence.proof_type is not None
    assert bundle.origin_evidence.proof_type.value == "certificate_of_origin"


def test_atr_labels_normalize_to_movement_certificate_identifier() -> None:
    """A.TR labels should keep their stable movement-certificate identifier."""

    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)
    bundle = agent.apply_extraction(
        base_bundle=DocumentBundle(bundle_id="atr-proof-label"),
        extraction=SchemaExtractionResult(
            document_type=DocumentType.PROOF_OF_ORIGIN,
            role=DocumentRole.SUPPORTING_ORIGIN,
            fields=[
                SchemaFieldValue(
                    key="origin.proof_type",
                    value="DOLAŞIM BELGESI (MOVEMENT CERTIFICATE) A.TR",
                    source_excerpt="DOLAŞIM BELGESI (MOVEMENT CERTIFICATE) A.TR",
                    confidence=0.9,
                )
            ],
            confidence=0.9,
        ),
        filename="A_TR.pdf",
        source_type=DocumentType.PROOF_OF_ORIGIN.value,
        schema=get_review_schema(DocumentType.PROOF_OF_ORIGIN),
    )

    assert bundle.origin_evidence.proof_type is not None
    assert bundle.origin_evidence.proof_type.value == "A.TR"


def test_numeric_transport_reference_is_preserved_as_string_fact() -> None:
    """Numeric B/L references should not be rejected or coerced into amounts."""

    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)
    bundle = agent.apply_extraction(
        base_bundle=DocumentBundle(bundle_id="transport-reference"),
        extraction=SchemaExtractionResult(
            document_type=DocumentType.BILL_OF_LADING,
            role=DocumentRole.SUPPORTING_TRANSPORT,
            fields=[
                SchemaFieldValue(
                    key="reference.transport_reference",
                    value=609893963,
                    source_excerpt="B/L No: 609893963",
                    confidence=0.86,
                )
            ],
            confidence=0.86,
        ),
        filename="Bill_of_Landing.pdf",
        source_type=DocumentType.BILL_OF_LADING.value,
        schema=get_review_schema(DocumentType.BILL_OF_LADING),
    )

    assert bundle.declaration_facts.reference_numbers.transport_reference is not None
    assert bundle.declaration_facts.reference_numbers.transport_reference.value == "609893963"
    assert not bundle.missing_information


def test_date_and_ordinal_logistics_identifiers_are_schema_rejected() -> None:
    """Agent candidates cannot route dates or ordinals into equipment fields."""

    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)
    schema = get_review_schema(DocumentType.BILL_OF_LADING)
    extraction = SchemaExtractionResult(
        document_type=DocumentType.BILL_OF_LADING,
        role=DocumentRole.SUPPORTING_TRANSPORT,
        fields=[
            SchemaFieldValue(
                key="transport.container_number",
                value="2026-07-14",
                source_excerpt="Container No: 2026-07-14",
                confidence=0.88,
            ),
            SchemaFieldValue(
                key="transport.vessel_or_vehicle",
                value="21ST",
                source_excerpt="Vessel: 21ST",
                confidence=0.88,
            ),
        ],
        confidence=0.88,
    )

    valid, issues = agent._validated_extraction(
        extraction,
        schema=schema,
        ocr_text="BILL OF LADING\nContainer No: 2026-07-14\nVessel: 21ST",
        filename="bill-of-lading.pdf",
        emit_warnings=False,
    )

    assert valid.fields == []
    assert {issue.rule_id for issue in issues} == {
        "logistics_semantics:date_like_logistics_identifier",
        "logistics_semantics:ordinal_like_logistics_identifier",
    }


def test_visible_euro_name_near_amount_normalizes_money_and_currency() -> None:
    """Localized Euro labels near amounts should become auditable EUR facts."""

    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)
    schema = get_review_schema(DocumentType.COMMERCIAL_INVOICE)
    ocr_text = "COMMERCIAL INVOICE\nTOTAL (Euro) 315,00"
    extraction = SchemaExtractionResult(
        document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE,
        fields=[
            SchemaFieldValue(
                key="currency.transaction_currency",
                value="Euro",
                source_excerpt="TOTAL (Euro) 315,00",
                confidence=0.88,
            )
        ],
        totals=[
            SchemaFieldValue(
                key="invoice.total_amount",
                value="315,00 Euro",
                source_excerpt="TOTAL (Euro) 315,00",
                confidence=0.88,
            )
        ],
        confidence=0.88,
    )

    valid, issues = agent._validated_extraction(
        extraction,
        schema=schema,
        ocr_text=ocr_text,
        filename="commercial_invoice.pdf",
        emit_warnings=False,
    )

    assert not issues
    bundle = agent.apply_extraction(
        base_bundle=DocumentBundle(bundle_id="euro-name-money"),
        extraction=valid,
        filename="commercial_invoice.pdf",
        source_type=DocumentType.COMMERCIAL_INVOICE.value,
        schema=schema,
    )

    currency = bundle.declaration_facts.currencies.transaction_currency
    assert currency is not None
    assert currency.value == "EUR"
    assert currency.anchors
    assert currency.anchors[0].authority_reason

    total = bundle.declaration_facts.invoice.total_amount
    assert total is not None
    assert total.value == "315.00 EUR"


def test_date_line_does_not_emit_pen_currency_artifact() -> None:
    """A date-label OCR line containing PEN should not become invoice currency."""

    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)
    schema = get_review_schema(DocumentType.COMMERCIAL_INVOICE)
    extraction = SchemaExtractionResult(
        document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE,
        fields=[
            SchemaFieldValue(
                key="currency.transaction_currency",
                value="PEN",
                source_excerpt="Дата на издаване PEN",
                confidence=0.82,
            )
        ],
        confidence=0.82,
    )

    valid, issues = agent._validated_extraction(
        extraction,
        schema=schema,
        ocr_text="COMMERCIAL INVOICE\nДата на издаване PEN",
        filename="commercial_invoice.pdf",
        emit_warnings=False,
    )

    assert valid.fields == []
    assert any(issue.field_key == "currency.transaction_currency" for issue in issues)

    bundle = DocumentReconciler().reconcile_text(
        "COMMERCIAL INVOICE\nДата на издаване PEN\nInvoice total 315.00",
        filename="commercial_invoice.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    assert bundle.declaration_facts.currencies.transaction_currency is None


def test_address_cad_fragment_cannot_override_visible_invoice_currency() -> None:
    """Address abbreviations that look like currency codes should be ignored."""

    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)
    schema = get_review_schema(DocumentType.COMMERCIAL_INVOICE)
    extraction = SchemaExtractionResult(
        document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE,
        fields=[
            SchemaFieldValue(
                key="currency.transaction_currency",
                value="CAD",
                source_excerpt="Seller address SAMPLE MAH. TEST CAD. NO 1",
                confidence=0.84,
            )
        ],
        confidence=0.84,
    )

    valid, issues = agent._validated_extraction(
        extraction,
        schema=schema,
        ocr_text=(
            "COMMERCIAL INVOICE\n"
            "Seller address SAMPLE MAH. TEST CAD. NO 1\n"
            "Invoice currency EUR\n"
            "Invoice total EUR 315.00"
        ),
        filename="commercial_invoice.pdf",
        emit_warnings=False,
    )

    assert valid.fields == []
    assert any(issue.field_key == "currency.transaction_currency" for issue in issues)


def test_usdollars_url_fragment_normalizes_to_usd() -> None:
    """OCR fragments such as USDollars%20 should normalize to USD."""

    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)
    schema = get_review_schema(DocumentType.COMMERCIAL_INVOICE)
    extraction = SchemaExtractionResult(
        document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE,
        fields=[
            SchemaFieldValue(
                key="currency.transaction_currency",
                value="USDollars%20",
                source_excerpt="Currency USDollars%20",
                confidence=0.78,
            )
        ],
        confidence=0.78,
    )

    valid, issues = agent._validated_extraction(
        extraction,
        schema=schema,
        ocr_text="COMMERCIAL INVOICE\nCurrency USDollars%20",
        filename="commercial_invoice.pdf",
        emit_warnings=False,
    )

    assert not issues
    assert valid.fields[0].value == "USD"
