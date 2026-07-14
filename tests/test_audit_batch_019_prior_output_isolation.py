"""Acceptance tests for AUDIT-BATCH-019 prior customs-output isolation."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from fasthtml.common import to_xml

from app.components.batch_review_surface import PacketReviewSurface, render_packet_review_surface
from app.routes.batch_review_surface import build_packet_review_surface
from customs_assistant.batch.document_intelligence.models import (
    CustomsOutputVariance,
    DocumentBundle,
    DocumentInput,
    DocumentRole,
    DocumentType,
    PriorCustomsOutputField,
)
from customs_assistant.batch.document_intelligence.prior_customs_outputs import (
    build_customs_output_variances,
    extract_prior_customs_output,
)
from customs_assistant.batch.document_intelligence.reconciler import DocumentReconciler
from customs_assistant.batch.document_intelligence.review_state import initialize_packet_review_state
from customs_assistant.batch.document_intelligence.validation import DocumentValidationEngine
from customs_assistant.batch.models import BatchJob, ProcessedLineItem

PRIOR_DECLARATION_TEXT = """Prepared customs declaration / tax calculation
Commodity code: 2506100000
Declaration date: 04.12.2024
Duty rate: 0%
VAT rate: 20% PEN 04.12.2024
Tax base: BGN 1,163.72
VAT amount: BGN 232.74
"""


def test_prior_code_date_rate_base_and_tax_are_comparison_only_with_page_provenance() -> None:
    """Prepared-result facts have typed semantics and exact source anchors."""

    comparison = extract_prior_customs_output(
        PRIOR_DECLARATION_TEXT,
        filename="prepared-declaration.pdf",
        document_type=DocumentType.CUSTOMS_DECLARATION,
        source_type="ocr_verified",
        page_numbers=[7],
        segment_id="prepared-pages-7",
    )

    assert comparison is not None
    assert comparison.advisory_only is True
    assert comparison.can_satisfy_primary_source is False
    assert comparison.value_for(PriorCustomsOutputField.COMMODITY_CODE).normalized_value == "2506100000"
    assert comparison.value_for(PriorCustomsOutputField.DECLARATION_DATE).normalized_value == "2024-12-04"
    assert comparison.value_for(PriorCustomsOutputField.DUTY_RATE).rate_percent == Decimal("0")
    vat_rate = comparison.value_for(PriorCustomsOutputField.TAX_RATE)
    assert vat_rate.rate_percent == Decimal("20")
    assert vat_rate.currency is None
    assert vat_rate.numeric_value is None
    assert comparison.value_for(PriorCustomsOutputField.TAX_BASE).numeric_value == Decimal("1163.72")
    vat = comparison.value_for(PriorCustomsOutputField.TAX_AMOUNT)
    assert vat.numeric_value == Decimal("232.74")
    assert vat.currency == "BGN"
    assert vat.provenance[0].page_number == 7
    assert vat.provenance[0].source_segment_id == "prepared-pages-7"
    assert vat.provenance[0].source_region == "line:7"


def test_prepared_output_cannot_contaminate_current_invoice_values_or_currency() -> None:
    """Prior VAT and rates never become current transaction facts or charges."""

    bundle = DocumentReconciler(parallel_enabled=False).reconcile_documents(
        [
            DocumentInput(
                filename="commercial-invoice.pdf",
                file_id=1901,
                text="""COMMERCIAL INVOICE
Invoice no: INV-9
Invoice date: 04.12.2024
Currency: EUR
Incoterm: EXW Istanbul
Description | Quantity | Unit price | Amount
Expanded perlite | 500 kg | 0.63 EUR | 315.00 EUR
Goods total: 315.00 EUR
Invoice total: 315.00 EUR
""",
                is_primary=True,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
            ),
            DocumentInput(
                filename="prepared-declaration.pdf",
                file_id=1902,
                text=PRIOR_DECLARATION_TEXT,
                confirmed_document_type=DocumentType.CUSTOMS_DECLARATION,
                confirmed_role=DocumentRole.IGNORE,
                page_range=[7],
                segment_id="prepared-pages-7",
            ),
        ]
    )

    assert bundle.primary_goods_document == "commercial-invoice.pdf"
    assert bundle.prior_customs_outputs
    assert all(
        anchor.source_document != "prepared-declaration.pdf"
        for fact in bundle.declaration_facts.all_facts()
        for anchor in fact.anchors
    )
    assert all(
        provenance.source_document != "prepared-declaration.pdf"
        for candidate in bundle.goods_candidates
        for provenance in candidate.provenance
    )
    assert all(
        provenance.source_document != "prepared-declaration.pdf"
        for fact in (
            *bundle.valuation_evidence.freight_amounts,
            *bundle.valuation_evidence.insurance_amounts,
        )
        for provenance in fact.provenance
    )
    assert bundle.prior_customs_outputs[0].value_for(
        PriorCustomsOutputField.TAX_AMOUNT
    ).numeric_value == Decimal("232.74")
    assert bundle.prior_customs_outputs[0].value_for(
        PriorCustomsOutputField.TAX_RATE
    ).currency is None


def test_prepared_output_never_satisfies_missing_primary_invoice_evidence() -> None:
    """A packet containing only an expert result stays blocked for primary evidence."""

    bundle = DocumentReconciler(parallel_enabled=False).reconcile_documents(
        [
            DocumentInput(
                filename="prepared-declaration.pdf",
                text=PRIOR_DECLARATION_TEXT,
                is_primary=True,
                confirmed_document_type=DocumentType.CUSTOMS_DECLARATION,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
            )
        ]
    )
    report = DocumentValidationEngine().validate(bundle)

    assert bundle.primary_goods_document is None
    assert bundle.goods_candidates == []
    assert bundle.declaration_facts.all_facts() == []
    assert bundle.prior_customs_outputs
    assert report.status.value == "blocked"
    assert any(issue.field_key == "document.primary_goods_document" for issue in report.issues)


def test_variance_dto_keeps_source_prior_and_system_separate_without_auto_selection() -> None:
    """Prior values are visible comparators, never implicit selected values."""

    comparison = extract_prior_customs_output(
        PRIOR_DECLARATION_TEXT,
        filename="prepared-declaration.pdf",
        document_type=DocumentType.CUSTOMS_DECLARATION,
    )
    assert comparison is not None

    variances = build_customs_output_variances(
        [comparison],
        source_values={
            PriorCustomsOutputField.COMMODITY_CODE: "2506100010",
            PriorCustomsOutputField.TAX_BASE: "1163.72 BGN",
        },
        system_values={
            PriorCustomsOutputField.COMMODITY_CODE: "2506100090",
            PriorCustomsOutputField.TAX_BASE: "1164.00 BGN",
        },
    )

    code = next(item for item in variances if item.field_key == PriorCustomsOutputField.COMMODITY_CODE)
    assert code.source_value == "2506100010"
    assert code.prior_value == "2506100000"
    assert code.system_value == "2506100090"
    assert code.status == "different"
    assert code.selected_value_source == "none"
    assert code.prior_selectable is False


def test_packet_review_ui_renders_three_way_variance_as_advisory() -> None:
    """The review surface labels source, prior and system without prior approval controls."""

    variance = CustomsOutputVariance(
        field_key=PriorCustomsOutputField.TAX_AMOUNT,
        label="Tax amount",
        source_value="not provided",
        prior_value="232.74 BGN",
        system_value="233.00 BGN",
        status="different",
    )
    surface = PacketReviewSurface(
        packet_id="packet-019",
        revision=0,
        snapshot_id="snapshot-019",
        snapshot_sha256="a" * 64,
        readiness="needs_review",
        customs_output_variances=(variance,),
    )

    html = to_xml(render_packet_review_surface(surface))
    assert "Source evidence" in html
    assert "Prior expert output (advisory)" in html
    assert "System result" in html
    assert "232.74 BGN" in html
    assert 'data-prior-selectable="false"' in html
    assert "Use prior result" not in html


def test_packet_review_projection_builds_variances_from_current_job_state() -> None:
    """The live packet projection compares, but never promotes, prepared results."""

    comparison = extract_prior_customs_output(
        PRIOR_DECLARATION_TEXT,
        filename="prepared-declaration.pdf",
        document_type=DocumentType.CUSTOMS_DECLARATION,
    )
    assert comparison is not None
    bundle = DocumentBundle(
        bundle_id="packet-019-projection",
        prior_customs_outputs=[comparison],
    )
    ledger, log = initialize_packet_review_state(
        packet_id="packet-019-projection",
        owner_id="reviewer",
        bundle=bundle,
        created_at=datetime(2026, 7, 14, tzinfo=UTC),
    )
    job = BatchJob(
        job_id="packet-019-projection",
        owner_id="reviewer",
        document_bundle=bundle,
        packet_snapshot_ledger=ledger,
        packet_review_command_log=log,
        items=[
            ProcessedLineItem(
                line_number=1,
                description="Expanded perlite",
                taric_code="2506100090",
                duty_rate=0,
            )
        ],
    )

    surface = build_packet_review_surface(job)
    code = next(
        item
        for item in surface.customs_output_variances
        if item.field_key == PriorCustomsOutputField.COMMODITY_CODE
    )
    assert code.prior_value == "2506100000"
    assert code.system_value == "2506100090"
    assert code.selected_value_source == "none"
