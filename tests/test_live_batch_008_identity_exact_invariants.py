"""Acceptance coverage for LIVE-BATCH-008 identity and exact-field invariants."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from app.main import _build_verified_documents_context
from app.routes.batch_review_surface import _review_fact, append_packet_review_command
from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentRole,
    DocumentType,
    FieldValueOrigin,
    FieldVerificationBatch,
    FieldVerificationResult,
    FieldVerificationVerdict,
    ReviewFieldType,
    SchemaExtractionResult,
    SchemaFieldValue,
    SchemaLineItem,
)
from customs_assistant.batch.document_intelligence.reconciler import DocumentReconciler
from customs_assistant.batch.document_intelligence.review_commands import (
    ReviewCommandType,
    ReviewedGoodsRow,
)
from customs_assistant.batch.document_intelligence.review_schemas import get_review_schema
from customs_assistant.batch.document_intelligence.review_state import initialize_packet_review_state
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)
from customs_assistant.batch.line_set_integrity import (
    LineSetChangeType,
    apply_reviewed_rows_to_normalized_lines,
)
from customs_assistant.batch.models import BatchJob
from customs_assistant.core.models import EvidenceProvenance
from customs_assistant.core.observations import ExactCustomsNumber


def _exact(value: str, *, currency: str | None = None) -> ExactCustomsNumber:
    return ExactCustomsNumber.parse(value, locale="en", currency=currency)


def _fact(key: str, value: str, *, filename: str = "invoice.pdf") -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=DeclarationFactCategory.GOODS,
        value=value,
        anchors=[
            DeclarationSourceAnchor(
                source_document=filename,
                source_document_id="upload:11",
                field_path=key,
                excerpt=value,
            )
        ],
        material=True,
    )


def _line(line_id: str, description: str, quantity: str, value: str) -> DeclarationGoodsLine:
    return DeclarationGoodsLine(
        line_id=line_id,
        description=_fact(f"goods.{line_id}.description", description),
        quantity=_fact(f"goods.{line_id}.quantity", quantity),
        unit=_fact(f"goods.{line_id}.unit", "KGM"),
        value=_fact(f"goods.{line_id}.value", value),
        currency=_fact(f"goods.{line_id}.currency", "EUR"),
    )


def test_verified_context_rejects_filename_identity_mismatch() -> None:
    files = [
        {"id": 11, "filename": "commercial invoice.pdf", "is_primary": True},
        {"id": 12, "filename": "freight invoice.pdf", "is_primary": False},
    ]

    with pytest.raises(ValueError, match="immutable document identity"):
        _build_verified_documents_context(
            files,
            {"document_file_id": "11", "document_filename": "freight invoice.pdf"},
            "FREIGHT EUR 900",
            {11: "GOODS EUR 1000", 12: "FREIGHT EUR 900"},
        )


def test_verified_context_does_not_resolve_active_document_by_filename() -> None:
    with pytest.raises(ValueError, match="document_file_id"):
        _build_verified_documents_context(
            [{"id": 11, "filename": "commercial invoice.pdf", "is_primary": True}],
            {"document_filename": "commercial invoice.pdf"},
            "GOODS EUR 1000",
            {11: "GOODS EUR 1000"},
        )


def test_verified_context_uses_cached_ocr_when_posted_overlay_is_empty() -> None:
    """Agentic auto-start posts identity without editor OCR; cache must still bind."""

    files = [
        {"id": 11, "filename": "commercial_invoice.pdf", "is_primary": True},
        {"id": 12, "filename": "cmr.pdf", "is_primary": False},
    ]

    context, active_id, bundle = _build_verified_documents_context(
        files,
        {
            "document_file_id": "11",
            "document_filename": "commercial_invoice.pdf",
        },
        "",
        {
            11: "COMMERCIAL INVOICE goods value EUR 1000",
            12: "CMR consignment note",
        },
    )

    assert active_id == 11
    assert "OCR text not available" not in context
    assert "COMMERCIAL INVOICE" in context
    assert any(
        str(getattr(document, "filename", "") or "") == "commercial_invoice.pdf"
        for document in bundle.documents
    )


def test_source_document_id_survives_anchor_to_provenance() -> None:
    anchor = DeclarationSourceAnchor(
        source_document="commercial invoice.pdf",
        source_document_id="upload:11:pages:1",
        field_path="invoice.goods_value",
        excerpt="Goods total EUR 1000.00",
    )

    provenance = anchor.to_provenance()

    assert provenance.source_document_id == "upload:11:pages:1"
    assert provenance.source_document == "commercial invoice.pdf"
    restored = DocumentReconciler()._anchor_from_provenance(provenance)
    assert restored.source_document_id == "upload:11:pages:1"
    projected = _review_fact(
        DeclarationFact(
            key="invoice.goods_value",
            category=DeclarationFactCategory.INVOICE,
            value="1000.00 EUR",
            anchors=[anchor],
            material=True,
        ),
        artifacts={},
        reviewed_values={},
        document_ids={"commercial invoice.pdf": "mutable-filename-fallback"},
        reviewer_confirmed_fact_keys=frozenset(),
    )
    assert projected.sources[0].document_id == "upload:11:pages:1"


def test_material_review_schema_uses_distinct_identifier_and_package_types() -> None:
    invoice = get_review_schema(DocumentType.COMMERCIAL_INVOICE)
    packing = get_review_schema(DocumentType.PACKING_LIST)
    invoice_types = {field.key: field.field_type for field in invoice.fields}
    packing_types = {field.key: field.field_type for field in packing.fields}

    assert invoice_types["invoice.invoice_number"] is ReviewFieldType.IDENTIFIER
    assert packing_types["package.package_count"] is ReviewFieldType.PACKAGE_COUNT
    assert packing_types["package.package_type"] is ReviewFieldType.PACKAGE_TYPE
    assert ReviewFieldType.RATE.value == "rate"
    assert ReviewFieldType.PERCENTAGE.value == "percentage"


@pytest.mark.parametrize(
    ("value", "field_type", "expected"),
    [
        ("40", ReviewFieldType.PACKAGE_COUNT, True),
        ("40.5", ReviewFieldType.PACKAGE_COUNT, False),
        ("-1", ReviewFieldType.PACKAGE_COUNT, False),
        ("40 kg", ReviewFieldType.PACKAGE_COUNT, False),
        ("торби", ReviewFieldType.PACKAGE_TYPE, True),
        ("12 bananas", ReviewFieldType.RATE, False),
        ("1.2 g/10 min", ReviewFieldType.RATE, True),
        ("12.5%", ReviewFieldType.PERCENTAGE, True),
        ("125%", ReviewFieldType.PERCENTAGE, False),
        ("INV-2020/44", ReviewFieldType.IDENTIFIER, True),
        ("###", ReviewFieldType.IDENTIFIER, False),
    ],
)
def test_distinct_material_types_reject_semantically_invalid_values(
    value: str,
    field_type: ReviewFieldType,
    expected: bool,
) -> None:
    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)

    assert agent._value_matches_type(value, field_type) is expected


def test_schema_json_boundary_preserves_decimal_digits_and_scale() -> None:
    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)
    extraction = agent._parse_response(
        '{"document_type":"commercial_invoice","role":"primary_goods_invoice",'
        '"line_items":[{"description":"Precision grade",'
        '"quantity":0.123456789012345678901,"unit_price":1.20,'
        '"line_value":2.5000,"currency":"EUR"}]}',
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
    )
    assert extraction is not None
    item = extraction.line_items[0]

    assert item.quantity == pytest.approx(0.12345678901234568)
    assert item.exact_quantity is not None
    assert item.exact_quantity.canonical == "0.123456789012345678901"
    assert item.exact_unit_price is not None
    assert item.exact_unit_price.canonical == "1.20"
    assert item.exact_line_value is not None
    assert item.exact_line_value.canonical == "2.5000"


def test_packing_row_fractional_package_count_is_visibly_disputed() -> None:
    extraction = SchemaExtractionResult(
        document_type=DocumentType.PACKING_LIST,
        role=DocumentRole.SUPPORTING_PACKING,
        line_items=[
            SchemaLineItem(
                description="Soap noodles",
                package_count=Decimal("40.5"),
                source_excerpt="Soap noodles | 40.5 packages",
            )
        ],
    )
    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)

    valid, issues = agent._validated_extraction(
        extraction,
        schema=get_review_schema(DocumentType.PACKING_LIST),
        ocr_text="Soap noodles | 40.5 packages",
        filename="packing list.pdf",
    )

    assert valid.line_items == []
    assert any(
        issue.field_key == "goods.package_count"
        and issue.rule_id == "line_item:invalid_typed_field"
        for issue in issues
    )


def test_field_verification_is_scoped_by_immutable_document_and_line() -> None:
    bundle = DocumentBundle(bundle_id="packet-live-008")
    bundle.declaration_facts.goods.lines = [
        _line("source-1", "Grade 1", "10", "100.00"),
        _line("source-2", "Grade 2", "20", "200.00"),
    ]
    batch = FieldVerificationBatch(
        document_id="upload:11",
        filename="renamed-display.pdf",
        results=[
            FieldVerificationResult(
                candidate_id="line-1-goods.quantity",
                field_key="goods.quantity",
                field_path="line_items[1].quantity",
                line_index=1,
                verdict=FieldVerificationVerdict.CONFIRMED,
                source_provenance=[EvidenceProvenance(source_document_id="upload:11")],
            ),
            FieldVerificationResult(
                candidate_id="line-2-goods.quantity",
                field_key="goods.quantity",
                field_path="line_items[2].quantity",
                line_index=2,
                verdict=FieldVerificationVerdict.DISPUTED,
                source_provenance=[EvidenceProvenance(source_document_id="upload:11")],
            ),
        ],
    )

    DocumentObjectExtractionAgent(enabled=False)._apply_field_verification_batch(bundle, batch)

    assert bundle.declaration_facts.goods.lines[0].quantity.verification_status is FieldVerificationVerdict.CONFIRMED
    assert bundle.declaration_facts.goods.lines[1].quantity.verification_status is FieldVerificationVerdict.DISPUTED

    wrong_document = FieldVerificationBatch(
        document_id="upload:99",
        results=[
            FieldVerificationResult(
                field_key="goods.quantity",
                line_index=1,
                verdict=FieldVerificationVerdict.MISSING,
                source_provenance=[EvidenceProvenance(source_document_id="upload:99")],
            )
        ],
    )
    DocumentObjectExtractionAgent(enabled=False)._apply_field_verification_batch(
        bundle,
        wrong_document,
    )
    assert bundle.declaration_facts.goods.lines[0].quantity.verification_status is FieldVerificationVerdict.CONFIRMED


def test_set8_style_rows_receive_exact_reviewable_implied_unit_prices() -> None:
    ocr = "\n".join(
        (
            "Currency USD",
            "Phosphoric acid 10000 KGM USD 12500.00",
            "Phosphoric acid food grade 5000 KGM USD 7500.00",
            "Goods total USD 20000.00",
            "Invoice total USD 20000.00",
        )
    )
    extraction = SchemaExtractionResult(
        document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE,
        fields=[
            SchemaFieldValue(
                key="currency.transaction_currency",
                value="USD",
                source_excerpt="Currency USD",
            ),
        ],
        totals=[
            SchemaFieldValue(
                key="invoice.goods_value",
                value="USD 20000.00",
                source_excerpt="Goods total USD 20000.00",
            ),
            SchemaFieldValue(
                key="invoice.total_amount",
                value="USD 20000.00",
                source_excerpt="Invoice total USD 20000.00",
            ),
        ],
        line_items=[
            SchemaLineItem(
                description="Phosphoric acid",
                quantity=10000,
                unit="KGM",
                line_value=12500,
                currency="USD",
                source_excerpt="Phosphoric acid 10000 KGM USD 12500.00",
            ),
            SchemaLineItem(
                description="Phosphoric acid food grade",
                quantity=5000,
                unit="KGM",
                line_value=7500,
                currency="USD",
                source_excerpt="Phosphoric acid food grade 5000 KGM USD 7500.00",
            ),
        ],
    )
    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)

    valid, issues = agent._validated_extraction(
        extraction,
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        ocr_text=ocr,
        filename="commercial invoice.pdf",
    )

    assert not [issue for issue in issues if issue.severity == "blocked"]
    assert [item.exact_unit_price.value for item in valid.line_items] == [
        Decimal("1.25"),
        Decimal("1.5"),
    ]
    assert all(item.unit_price_origin is FieldValueOrigin.CALCULATED for item in valid.line_items)
    assert all(item.requires_confirmation for item in valid.line_items)
    assert all(
        item.verification_status is FieldVerificationVerdict.NOT_CHECKED
        for item in valid.line_items
    )
    supporting_facts = agent._supporting_facts_from_item(
        valid.line_items[0],
        filename="commercial invoice.pdf",
        source_type="ocr",
    )
    unit_price_fact = next(fact for fact in supporting_facts if fact.key == "goods.unit_price")
    assert unit_price_fact.value_origin is FieldValueOrigin.CALCULATED
    assert unit_price_fact.requires_confirmation
    assert unit_price_fact.anchors


def test_exact_quantity_times_unit_price_mismatch_blocks_the_row() -> None:
    extraction = SchemaExtractionResult(
        document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE,
        line_items=[
            SchemaLineItem(
                description="Synthetic goods",
                quantity=Decimal("0.3"),
                unit_price=Decimal("10.00"),
                line_value=Decimal("3.01"),
                currency="EUR",
                source_excerpt="Synthetic goods 0.3 x 10.00 = 3.01 EUR",
            )
        ],
    )
    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)

    issues = agent._line_total_issues(
        extraction,
        get_review_schema(DocumentType.COMMERCIAL_INVOICE),
    )

    assert any(
        issue.rule_id == "invoice_arithmetic:line_quantity_unit_price"
        and issue.severity == "blocked"
        for issue in issues
    )


def test_impossible_tax_is_unusable_and_excluded_from_invoice_arithmetic() -> None:
    ocr = "\n".join(
        (
            "Currency USD",
            "Synthetic goods USD 1500.00",
            "Goods total USD 1500.00",
            "VAT amount USD 131177940.00",
            "Invoice total USD 1500.00",
        )
    )
    extraction = SchemaExtractionResult(
        document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE,
        fields=[
            SchemaFieldValue(
                key="currency.transaction_currency",
                value="USD",
                source_excerpt="Currency USD",
            )
        ],
        totals=[
            SchemaFieldValue(
                key="invoice.goods_value",
                value="USD 1500.00",
                source_excerpt="Goods total USD 1500.00",
            ),
            SchemaFieldValue(
                key="invoice.tax_amount",
                value="USD 131177940.00",
                source_excerpt="VAT amount USD 131177940.00",
            ),
            SchemaFieldValue(
                key="invoice.total_amount",
                value="USD 1500.00",
                source_excerpt="Invoice total USD 1500.00",
            ),
        ],
        line_items=[
            SchemaLineItem(
                description="Synthetic goods",
                line_value=1500,
                currency="USD",
                source_excerpt="Synthetic goods USD 1500.00",
            )
        ],
    )
    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)

    valid, issues = agent._validated_extraction(
        extraction,
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        ocr_text=ocr,
        filename="commercial invoice.pdf",
    )

    assert "invoice.tax_amount" not in {field.key for field in valid.totals}
    assert "invoice.tax_amount" in {field.key for field in valid.alternatives}
    assert any(issue.rule_id == "money_semantics:impossible_outlier" for issue in issues)
    assert not any(issue.rule_id == "invoice_arithmetic:document_total" for issue in issues)


def test_deterministic_invoice_tax_outlier_is_retained_but_not_selected() -> None:
    bundle = DocumentReconciler().reconcile_text(
        "\n".join(
            (
                "COMMERCIAL INVOICE INV-008",
                "Goods total USD 1500.00",
                "VAT amount USD 131177940.00",
                "Invoice total USD 1500.00",
            )
        ),
        filename="commercial invoice.pdf",
        source_type="application/pdf",
    )

    assert bundle.declaration_facts.invoice.tax_amount is None
    assert any(
        fact.key == "invoice.tax_amount"
        and fact.value == "131177940.00 USD"
        and not fact.material
        and "Excluded from declaration arithmetic" in fact.notes
        for fact in bundle.declaration_facts.alternatives
    )
    assert "invoice.tax_amount_review" in bundle.missing_information
    assert any(
        request.field_key == "invoice.tax_amount" and request.required
        for request in bundle.confirmation_requests
    )


def test_one_reviewed_edit_overlays_without_dropping_untouched_rows() -> None:
    original = [
        NormalizedDeclarationLine(
            line_id=f"decl-line-{index:03d}",
            source_line_id=f"source-{index}",
            description=f"Grade {index}",
            quantity=index,
            unit="KGM",
            value=f"{index * 100}.00",
            currency="EUR",
        )
        for index in range(1, 6)
    ]
    reviewed = [
        ReviewedGoodsRow(
            line_id="source-3",
            description="Corrected grade 3",
            quantity=_exact("3"),
            unit="KGM",
            line_value=_exact("300.00", currency="EUR"),
            currency="EUR",
        )
    ]

    result = apply_reviewed_rows_to_normalized_lines(original, reviewed)

    assert len(result) == 5
    assert [line.source_line_id for line in result] == [f"source-{index}" for index in range(1, 6)]
    assert result[2].description == "Corrected grade 3"
    assert result[2].exact_quantity is not None
    assert result[2].exact_quantity.value == Decimal("3")
    assert result[2].exact_value is not None
    assert result[2].exact_value.value == Decimal("300.00")
    assert result[0].description == "Grade 1"
    assert result[4].value == "500.00"


def test_reviewed_currency_change_keeps_legacy_and_exact_values_consistent() -> None:
    original = [
        NormalizedDeclarationLine(
            line_id="decl-line-001",
            source_line_id="source-1",
            description="Grade 1",
            value="100.00 EUR",
            currency="EUR",
        )
    ]
    reviewed = [
        ReviewedGoodsRow(
            line_id="source-1",
            description="Grade 1",
            line_value=_exact("100.00", currency="EUR"),
            currency="USD",
        )
    ]

    result = apply_reviewed_rows_to_normalized_lines(original, reviewed)

    assert result[0].currency == "USD"
    assert result[0].value == "100.00 USD"
    assert result[0].exact_value is not None
    assert result[0].exact_value.currency == "USD"


def test_reviewer_add_and_delete_commands_persist_derivation_events() -> None:
    bundle = DocumentBundle(bundle_id="packet-live-008")
    bundle.declaration_facts.goods.lines = [
        _line("source-1", "Grade 1", "10", "100.00"),
        _line("source-2", "Grade 2", "20", "200.00"),
    ]
    ledger, log = initialize_packet_review_state(
        packet_id=bundle.bundle_id,
        owner_id="reviewer",
        bundle=bundle,
        created_at=datetime(2026, 7, 14, tzinfo=UTC),
    )
    job = BatchJob(
        job_id=bundle.bundle_id,
        owner_id="reviewer",
        document_bundle=bundle,
        packet_snapshot_ledger=ledger,
        packet_review_command_log=log,
    )

    assert append_packet_review_command(
        job,
        actor_id="reviewer",
        expected_revision=0,
        command_type=ReviewCommandType.ADD_GOODS_ROW,
        target_id="reviewed-recovery-3",
        reason="Recovered a printed invoice row missed by OCR.",
        description="Recovered grade 3",
    )
    assert append_packet_review_command(
        job,
        actor_id="reviewer",
        expected_revision=1,
        command_type=ReviewCommandType.DELETE_GOODS_ROW,
        target_id="source-2",
        reason="Confirmed this OCR row is a repeated footer, not goods.",
    )
    assert append_packet_review_command(
        job,
        actor_id="reviewer",
        expected_revision=2,
        command_type=ReviewCommandType.REOPEN_GOODS_ROW,
        target_id="source-2",
        reason="Reviewer confirmed the row is commercial goods after checking the PDF.",
        description="Grade 2",
    )

    assert [event.change_type for event in job.line_set_change_events] == [
        LineSetChangeType.RECOVERY,
        LineSetChangeType.DROP,
        LineSetChangeType.RECOVERY,
    ]
    assert all(event.actor_id == "reviewer" for event in job.line_set_change_events)
    assert all(event.reason for event in job.line_set_change_events)
    normalized = [
        NormalizedDeclarationLine(
            line_id="decl-line-001",
            source_line_id="source-1",
            description="Grade 1",
        ),
        NormalizedDeclarationLine(
            line_id="decl-line-002",
            source_line_id="source-2",
            description="Grade 2",
        ),
    ]
    current_rows = job.packet_snapshot_ledger.snapshots[-1].reviewed_rows
    reopened = apply_reviewed_rows_to_normalized_lines(
        normalized,
        current_rows,
        change_events=job.line_set_change_events,
    )
    assert {line.source_line_id for line in reopened} >= {"source-1", "source-2"}


def test_document_switch_waits_for_verified_panel_swap_before_visible_change() -> None:
    source = Path("app/main.py").read_text(encoding="utf-8")
    start = source.index("window.switchVerifyDocumentOption = function(option)")
    end = source.index("window.switchVerifyDocumentSelect = function(select)")
    switch_source = source[start:end]

    assert "window.__batchVerifySwitchPending" in switch_source
    assert switch_source.index("htmx.ajax") < switch_source.index("window.switchVerifyTab(fileId")
    assert "document-file-id" in switch_source
