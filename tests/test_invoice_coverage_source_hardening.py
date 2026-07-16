"""Focused regressions for source-faithful invoice coverage inputs."""

from __future__ import annotations

from decimal import Decimal

from customs_assistant.batch.document_intelligence import DocumentReconciler
from customs_assistant.batch.document_intelligence.models import (
    DocumentType,
    FieldValueOrigin,
    FieldVerificationVerdict,
    InvoiceCoverageReplayInputs,
    SchemaExtractionResult,
    SchemaFieldValue,
)
from customs_assistant.batch.document_intelligence.review_schemas import (
    get_review_schema,
)
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)
from customs_assistant.core.observations import ExactCustomsNumber


def test_schema_coverage_preserves_ambiguous_printed_money_token() -> None:
    """Normalization cannot turn an ambiguous source token into exact proof."""

    extraction = SchemaExtractionResult(
        totals=[
            SchemaFieldValue(
                key="invoice.total_amount",
                value="1,234 EUR",
                source_excerpt="Invoice total 1,234 EUR",
                value_origin=FieldValueOrigin.PRINTED,
            )
        ]
    )

    exact, origin = DocumentObjectExtractionAgent._schema_coverage_value(
        extraction,
        key="invoice.total_amount",
        currency="EUR",
    )

    assert exact is not None
    assert exact.raw_token == "1,234"
    assert exact.ambiguous is True
    assert exact.requires_review is True
    assert exact.value is None
    assert origin is FieldValueOrigin.PRINTED


def test_schema_coverage_preserves_unambiguous_printed_money_token() -> None:
    """A clear source token retains its original spelling and exact value."""

    extraction = SchemaExtractionResult(
        totals=[
            SchemaFieldValue(
                key="invoice.total_amount",
                value="1,234.50 EUR",
                source_excerpt="Invoice total 1,234.50 EUR",
                value_origin=FieldValueOrigin.PRINTED,
            )
        ]
    )

    exact, _origin = DocumentObjectExtractionAgent._schema_coverage_value(
        extraction,
        key="invoice.total_amount",
        currency="EUR",
    )

    assert exact is not None
    assert exact.raw_token == "1,234.50"
    assert exact.canonical == "1234.50"
    assert exact.ambiguous is False
    assert exact.requires_review is False


def test_unanchored_schema_money_cannot_claim_printed_origin() -> None:
    """A default origin without source evidence remains non-authoritative."""

    extraction = SchemaExtractionResult(
        totals=[
            SchemaFieldValue(
                key="invoice.total_amount",
                value="1234.50 EUR",
            )
        ]
    )

    exact, origin = DocumentObjectExtractionAgent._schema_coverage_value(
        extraction,
        key="invoice.total_amount",
        currency="EUR",
    )

    assert exact is not None
    assert exact.value is not None
    assert origin is FieldValueOrigin.INFERRED


def test_disputed_printed_schema_money_cannot_prove_coverage() -> None:
    """A verifier dispute survives exact-token parsing as a review requirement."""

    extraction = SchemaExtractionResult(
        totals=[
            SchemaFieldValue(
                key="invoice.total_amount",
                value="1234.50 EUR",
                source_excerpt="Invoice total 1234.50 EUR",
                value_origin=FieldValueOrigin.PRINTED,
                verification_status=FieldVerificationVerdict.DISPUTED,
            )
        ]
    )

    exact, origin = DocumentObjectExtractionAgent._schema_coverage_value(
        extraction,
        key="invoice.total_amount",
        currency="EUR",
    )

    assert exact is not None
    assert exact.value is not None
    assert exact.requires_review is True
    assert origin is FieldValueOrigin.PRINTED


def test_printed_total_fills_partial_replay_inputs_field_by_field() -> None:
    """Policy or inferred currency cannot suppress a newly parsed source total."""

    invoice_text = """
    COMMERCIAL INVOICE
    | Description | Quantity | Unit | Unit Price EUR | Amount EUR |
    | --- | ---: | --- | ---: | ---: |
    | Synthetic polymer | 10 | KG | 2.00 | 20.00 |
    Invoice total EUR 20.00
    """
    reconciler = DocumentReconciler()
    initial = reconciler.reconcile_text(
        invoice_text,
        filename="partial-replay-invoice.pdf",
        source_type="synthetic",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    ).invoice_line_extraction
    calculated_subtotal = ExactCustomsNumber.parse(
        "20.00",
        locale="en",
        currency="EUR",
    )
    partial_replay = InvoiceCoverageReplayInputs(
        declared_subtotal=calculated_subtotal,
        declared_subtotal_origin=FieldValueOrigin.CALCULATED,
        transaction_currency="EUR",
        transaction_currency_origin=FieldValueOrigin.INFERRED,
        totals_policy=get_review_schema(DocumentType.COMMERCIAL_INVOICE).totals_policy.model_copy(deep=True),
        explicit_currency_conversion=True,
        allow_negative_rows=True,
    )

    rebuilt = reconciler._build_current_invoice_line_extraction_result(
        normalized_text=invoice_text,
        document_id=initial.document_id,
        segment_id=initial.segment_id,
        candidates=[candidate.model_copy(deep=True) for candidate in initial.candidates],
        tables=[table.model_copy(deep=True) for table in initial.tables],
        warnings=[],
        strategy_attempts=[],
        coverage_inputs=partial_replay,
    )

    replay = rebuilt.coverage_inputs
    assert replay.declared_total is not None
    assert replay.declared_total.raw_token == "20.00"
    assert replay.declared_total_origin is FieldValueOrigin.PRINTED
    assert replay.declared_subtotal == calculated_subtotal
    assert replay.declared_subtotal_origin is FieldValueOrigin.CALCULATED
    assert replay.transaction_currency == "EUR"
    assert replay.transaction_currency_origin is FieldValueOrigin.INFERRED
    assert replay.explicit_currency_conversion is True
    assert replay.allow_negative_rows is True


def test_deterministic_parser_retains_ambiguous_printed_total_for_review() -> None:
    """Ambiguous source precision remains replayable instead of disappearing."""

    extraction = (
        DocumentReconciler()
        .reconcile_text(
            """COMMERCIAL INVOICE
        | Description | Quantity | Unit | Unit Price EUR | Amount EUR |
        | --- | ---: | --- | ---: | ---: |
        | Synthetic polymer | 1 | KG | 1234.00 | 1234.00 |
        Invoice total EUR 1,234""",
            filename="ambiguous-total-invoice.pdf",
            source_type="synthetic",
            document_type_override=DocumentType.COMMERCIAL_INVOICE,
        )
        .invoice_line_extraction
    )

    total = extraction.coverage_inputs.declared_total
    assert total is not None
    assert total.raw_token == "1,234"
    assert total.ambiguous is True
    assert total.requires_review is True
    assert extraction.coverage_inputs.total_reconciliation_gap_code == "invoice_declared_total_not_authoritative"


def test_total_invoice_value_label_reaches_balanced_replay_inputs() -> None:
    """A common total-before-invoice label must survive deterministic parsing."""

    extraction = (
        DocumentReconciler()
        .reconcile_text(
            """COMMERCIAL INVOICE
        | Description | Quantity | Unit | Unit Price EUR | Amount EUR |
        | --- | ---: | --- | ---: | ---: |
        | Synthetic polymer | 23.375 | MT | 1100.00 | 25712.50 |
        Total invoice value: 25712.50 EUR""",
            filename="total-invoice-value.pdf",
            source_type="synthetic",
            document_type_override=DocumentType.COMMERCIAL_INVOICE,
        )
        .invoice_line_extraction
    )

    total = extraction.coverage_inputs.declared_total
    assert total is not None
    assert total.value == Decimal("25712.50")
    assert extraction.coverage_inputs.declared_total_origin is FieldValueOrigin.PRINTED
    assert "invoice_total_missing_for_reconciliation" not in extraction.unresolved_gaps
