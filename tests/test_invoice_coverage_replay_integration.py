"""Integration regressions for replayable EXTRACT-006 coverage state."""

from __future__ import annotations

from decimal import Decimal

from customs_assistant.batch.document_intelligence import DocumentReconciler
from customs_assistant.batch.document_intelligence.extraction_candidate_fusion import (
    build_coverage_neutral_invoice_extraction,
    filter_recomputable_invoice_coverage_gaps,
    fuse_invoice_line_candidates,
)
from customs_assistant.batch.document_intelligence.models import (
    DocumentBundle,
    DocumentType,
    ExtractionRunStatus,
    FieldValueOrigin,
    GoodsLineCandidate,
    InvoiceCoverageAmountSource,
    InvoiceCoverageReplayInputs,
    InvoiceLineCandidateBatch,
    InvoiceLineCandidateFusionResult,
    SchemaLineItem,
)
from customs_assistant.batch.document_intelligence.reconciler.extractors.goods import (
    GoodsExtractorMixin,
)
from customs_assistant.batch.document_intelligence.review_schemas import (
    get_review_schema,
)
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)
from customs_assistant.core.models import EvidenceProvenance
from customs_assistant.core.observations import (
    ExactCustomsNumber,
    ExtractionSourceRowIdentity,
    build_extraction_observation_id,
    build_extraction_source_row_id,
)


def _exact(token: str, *, currency: str | None = None) -> ExactCustomsNumber:
    return ExactCustomsNumber.parse(token, locale="en", currency=currency)


def _candidate(*, include_unit_price: bool) -> GoodsLineCandidate:
    unit_price = _exact("0.25", currency="EUR") if include_unit_price else None
    return GoodsLineCandidate(
        description="Synthetic goods",
        quantity=4.0,
        exact_quantity=_exact("4"),
        unit="KG",
        unit_price=(0.25 if include_unit_price else None),
        exact_unit_price=unit_price,
        unit_price_origin=(FieldValueOrigin.PRINTED if include_unit_price else FieldValueOrigin.MISSING),
        value=1.0,
        exact_value=_exact("1.00", currency="EUR"),
        currency="EUR",
        provenance=[
            EvidenceProvenance(
                source_document="invoice.pdf",
                source_document_id="doc-replay-invoice",
                source_type="ocr_table",
                field_path="goods.description",
                excerpt="Synthetic goods | 4 | KG | 0.25 | 1.00 EUR",
                line_number=1,
            )
        ],
    )


def _build(
    reconciler: DocumentReconciler,
    *,
    text: str,
    include_unit_price: bool,
):
    return reconciler._build_current_invoice_line_extraction_result(
        normalized_text=text,
        document_id="doc-replay-invoice",
        segment_id=None,
        candidates=[_candidate(include_unit_price=include_unit_price)],
        tables=[],
        warnings=[],
        strategy_attempts=[],
    )


def _fusion(extraction) -> InvoiceLineCandidateFusionResult:
    return fuse_invoice_line_candidates(
        [
            InvoiceLineCandidateBatch(
                source_kind="layout",
                strategy_name="layout_schema_line_items",
                candidates=[candidate.model_copy(deep=True) for candidate in extraction.candidates],
            )
        ],
        document_id=extraction.document_id,
        segment_id=extraction.segment_id,
    )


def test_coverage_neutral_fusion_preserves_replay_inputs() -> None:
    """Candidate fusion cannot erase the exact total and active policy."""

    reconciler = DocumentReconciler()
    prior = _build(
        reconciler,
        text="COMMERCIAL INVOICE\nInvoice total EUR 1.00",
        include_unit_price=True,
    )

    fused = build_coverage_neutral_invoice_extraction(
        prior,
        _fusion(prior),
        document_id=prior.document_id,
        segment_id=prior.segment_id,
    )

    assert fused.coverage_inputs == prior.coverage_inputs
    assert fused.coverage_inputs.declared_total is not None
    assert fused.coverage_inputs.declared_total.raw_token == "1.00"


def test_layout_refresh_retains_builder_enriched_replay_inputs() -> None:
    """A newly parsed source total survives the coordinator refresh wrapper."""

    reconciler = DocumentReconciler()
    initial = _build(
        reconciler,
        text="COMMERCIAL INVOICE",
        include_unit_price=True,
    )
    assert initial.coverage_inputs.declared_total is None
    bundle = DocumentBundle(invoice_line_extraction=initial)

    reconciler._refresh_layout_invoice_line_extraction(
        bundle,
        merged_candidates=initial.candidates,
        layout_count=1,
        existing_count=1,
        normalized_text="COMMERCIAL INVOICE\nInvoice total EUR 1.00",
        input_artifact_ids=(),
        fusion=_fusion(initial),
    )

    total = bundle.invoice_line_extraction.coverage_inputs.declared_total
    assert total is not None
    assert total.raw_token == "1.00"
    assert bundle.invoice_line_extraction.coverage_inputs.declared_total_origin is FieldValueOrigin.PRINTED


def test_calculated_unit_price_replay_does_not_add_generic_confirmation() -> None:
    """Evaluator-synthesized confirmation state is idempotent at integration."""

    reconciler = DocumentReconciler()
    first = _build(
        reconciler,
        text="COMMERCIAL INVOICE\nInvoice total EUR 1.00",
        include_unit_price=False,
    )
    first_codes = {issue.code for issue in first.coverage.issues}
    assert "unit_price_calculated_requires_confirmation" in first_codes
    assert "candidate_confirmation_required" not in first_codes
    bundle = DocumentBundle(invoice_line_extraction=first)

    reconciler._refresh_layout_invoice_line_extraction(
        bundle,
        merged_candidates=first.candidates,
        layout_count=1,
        existing_count=1,
        normalized_text="COMMERCIAL INVOICE\nInvoice total EUR 1.00",
        input_artifact_ids=(),
        fusion=_fusion(first),
    )

    replay_codes = {issue.code for issue in bundle.invoice_line_extraction.coverage.issues}
    assert replay_codes == first_codes
    assert "candidate_confirmation_required" not in replay_codes


def test_corrected_total_clears_recomputed_prior_failure() -> None:
    """A reviewer total correction is not blocked by the previous evaluation."""

    reconciler = DocumentReconciler()
    first = _build(
        reconciler,
        text="COMMERCIAL INVOICE\nInvoice total EUR 2.00",
        include_unit_price=True,
    )
    assert first.status is ExtractionRunStatus.BLOCKED
    assert "invoice_total_unreconciled" in first.unresolved_gaps
    corrected_inputs = first.coverage_inputs.model_copy(
        update={
            "declared_total": _exact("1.00", currency="EUR"),
            "declared_total_origin": FieldValueOrigin.REVIEWER,
        },
        deep=True,
    )
    corrected_payload = first.model_dump(mode="python", exclude={"content_sha256"})
    corrected_payload["coverage_inputs"] = corrected_inputs
    corrected = type(first).model_validate(corrected_payload)
    bundle = DocumentBundle(invoice_line_extraction=corrected)

    reconciler._refresh_layout_invoice_line_extraction(
        bundle,
        merged_candidates=corrected.candidates,
        layout_count=1,
        existing_count=1,
        normalized_text="COMMERCIAL INVOICE",
        input_artifact_ids=(),
        fusion=_fusion(corrected),
    )

    assert bundle.invoice_line_extraction.status is ExtractionRunStatus.COMPLETE
    assert "invoice_total_unreconciled" not in (bundle.invoice_line_extraction.unresolved_gaps)


def test_corrected_currency_clears_stale_gap_with_total_source_citation() -> None:
    """Currency correction clears replay output and retains total-row evidence."""

    total_identity = ExtractionSourceRowIdentity(
        document_id="doc-replay-invoice",
        line_number=2,
    )
    total_observation_id = build_extraction_observation_id(total_identity)
    coverage_inputs = InvoiceCoverageReplayInputs(
        declared_total=_exact("1.00", currency="ZZZ"),
        declared_total_origin=FieldValueOrigin.PRINTED,
        transaction_currency="EUR",
        transaction_currency_origin=FieldValueOrigin.PRINTED,
        totals_policy=get_review_schema(DocumentType.COMMERCIAL_INVOICE).totals_policy,
        amount_sources=(
            InvoiceCoverageAmountSource(
                amount_field="declared_total",
                source_identities=(total_identity,),
                observation_ids=(total_observation_id,),
            ),
        ),
    )
    reconciler = DocumentReconciler()
    first = reconciler._build_current_invoice_line_extraction_result(
        normalized_text="COMMERCIAL INVOICE",
        document_id="doc-replay-invoice",
        segment_id=None,
        candidates=[_candidate(include_unit_price=True)],
        tables=[],
        warnings=[],
        strategy_attempts=[],
        coverage_inputs=coverage_inputs,
    )
    issue = next(
        issue for issue in first.coverage.issues if issue.code == "invoice_declared_total_currency_unsupported"
    )

    assert issue.field_keys == ("invoice.total_amount",)
    assert issue.source_row_ids == (build_extraction_source_row_id(total_identity),)
    assert issue.source_observation_ids == (total_observation_id,)
    corrected_inputs = first.coverage_inputs.model_copy(
        update={
            "declared_total": _exact("1.00", currency="EUR"),
            "declared_total_origin": FieldValueOrigin.REVIEWER,
        },
        deep=True,
    )
    corrected_payload = first.model_dump(
        mode="python",
        exclude={"content_sha256"},
    )
    corrected_payload["coverage_inputs"] = corrected_inputs
    corrected = type(first).model_validate(corrected_payload)
    bundle = DocumentBundle(invoice_line_extraction=corrected)

    reconciler._refresh_layout_invoice_line_extraction(
        bundle,
        merged_candidates=corrected.candidates,
        layout_count=1,
        existing_count=1,
        normalized_text="COMMERCIAL INVOICE",
        input_artifact_ids=(),
        fusion=_fusion(corrected),
    )

    assert bundle.invoice_line_extraction.status is ExtractionRunStatus.COMPLETE
    assert "invoice_declared_total_currency_unsupported" not in (bundle.invoice_line_extraction.unresolved_gaps)


def test_recomputable_gap_filter_retains_only_independent_evidence_gaps() -> None:
    """Precision, confirmation, and total outputs are recomputed centrally."""

    assert filter_recomputable_invoice_coverage_gaps(
        [
            "invoice_line_number_source_precision_unverified",
            "candidate_confirmation_required",
            "invoice_total_unreconciled",
            "invoice_transaction_currency_unsupported",
            "invoice_declared_subtotal_currency_conflict",
            "invoice_declared_subtotal_currency_unsupported",
            "invoice_declared_total_currency_conflict",
            "invoice_declared_total_currency_unsupported",
            "invoice_total_adjustment_currency_conflict",
            "invoice_total_adjustment_currency_unsupported",
            "supplier_identity_conflict",
        ]
    ) == ["supplier_identity_conflict"]


def test_goods_gap_split_delegates_all_evaluator_owned_gaps() -> None:
    """The goods path must not preserve stale evaluator output on replay."""

    active, warnings = GoodsExtractorMixin._invoice_coverage_gap_inputs(
        [
            "Invoice total source precision unverified",
            "candidate_material_conflict",
            "supplier_identity_conflict",
            "packing_list_conflict",
            "gross_weight_conflict",
            "supplier_identity_conflict",
        ]
    )

    assert active == ["supplier_identity_conflict"]
    assert warnings == ["packing_list_conflict", "gross_weight_conflict"]


def test_exact_coverage_merge_distinguishes_ambiguous_source_tokens() -> None:
    """Different unresolved printed tokens cannot collapse into one value."""

    first = ExactCustomsNumber.parse("1,234", locale=None, currency="EUR")
    second = ExactCustomsNumber.parse("9,876", locale=None, currency="EUR")

    merged, origin, conflicted = DocumentReconciler._merge_exact_coverage_values(
        [
            (first, FieldValueOrigin.PRINTED),
            (second, FieldValueOrigin.PRINTED),
        ]
    )

    assert merged is None
    assert origin is FieldValueOrigin.MISSING
    assert conflicted is True


def test_exact_coverage_merge_preserves_full_source_number_semantics() -> None:
    """Source scale and token spelling remain material merge evidence."""

    first = _exact("1.0", currency="EUR")
    second = _exact("1.00", currency="EUR")

    merged, origin, conflicted = DocumentReconciler._merge_exact_coverage_values(
        [
            (first, FieldValueOrigin.PRINTED),
            (second, FieldValueOrigin.PRINTED),
        ]
    )

    assert merged is None
    assert origin is FieldValueOrigin.MISSING
    assert conflicted is True


def test_nonterminating_unit_price_is_not_fabricated_as_exact() -> None:
    """Finite Decimal context rounding cannot make one-sixth exact."""

    item = SchemaLineItem(
        description="Synthetic goods",
        quantity=6.0,
        exact_quantity=_exact("6"),
        line_value=1.0,
        exact_line_value=_exact("1.00", currency="EUR"),
        currency="EUR",
        source_excerpt="Synthetic goods | 6 | 1.00 EUR",
    )

    issues = DocumentObjectExtractionAgent._derive_implied_unit_prices(
        DocumentObjectExtractionAgent.__new__(DocumentObjectExtractionAgent),
        [item],
    )

    assert item.unit_price is None
    assert item.exact_unit_price is None
    assert [issue.rule_id for issue in issues] == ["invoice_arithmetic:unit_price_not_exact"]


def test_terminating_unit_price_is_derived_exactly() -> None:
    """A finite exact quotient remains available for human confirmation."""

    item = SchemaLineItem(
        description="Synthetic goods",
        quantity=8.0,
        exact_quantity=_exact("8"),
        line_value=1.0,
        exact_line_value=_exact("1.00", currency="EUR"),
        currency="EUR",
        source_excerpt="Synthetic goods | 8 | 1.00 EUR",
    )

    issues = DocumentObjectExtractionAgent._derive_implied_unit_prices(
        DocumentObjectExtractionAgent.__new__(DocumentObjectExtractionAgent),
        [item],
    )

    assert issues == []
    assert item.exact_unit_price is not None
    assert item.exact_unit_price.value == Decimal("0.125")
    assert item.unit_price_origin is FieldValueOrigin.CALCULATED
    assert item.requires_confirmation is True
