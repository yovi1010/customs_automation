"""Coverage-driven invoice extraction ensemble tests."""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import patch

from customs_assistant.batch.document_intelligence import DocumentReconciler, DocumentType
from customs_assistant.batch.document_intelligence.models import (
    ExtractionRunStatus,
    GoodsLineCandidate,
    InvoiceLineExtractionResult,
    InvoiceLineExtractionState,
    SchemaLineItem,
    stamp_goods_candidate_source_identity,
    stamp_schema_line_source_identity,
)
from customs_assistant.core.models import EvidenceProvenance
from customs_assistant.core.observations import (
    ExactCustomsNumber,
    ExtractionSourceRowIdentity,
    build_extraction_candidate_id,
    build_extraction_observation_id,
)
from tests.fixtures.ocr_table_invoice_case import (
    INVOICE_FILENAME,
    commercial_invoice_markdown_text,
)


def _candidate(
    description: str,
    row: int,
    *,
    value: float | None = None,
) -> GoodsLineCandidate:
    applied_value = value if value is not None else float(row * 10)
    return GoodsLineCandidate(
        description=description,
        value=applied_value,
        exact_value=ExactCustomsNumber.parse(
            str(applied_value),
            locale="en",
            currency="EUR",
        ),
        currency="EUR",
        provenance=[
            EvidenceProvenance(
                source_document="invoice.pdf",
                source_type="synthetic",
                field_path="goods.description",
                table_id="table-1",
                row_number=row,
                line_number=row + 1,
            )
        ],
    )


def test_all_strategies_run_and_partial_html_does_not_hide_rows() -> None:
    reconciler = DocumentReconciler()
    calls: list[str] = []

    def strategies(name: str, **_: object):
        calls.append(name)
        if name == "html_ocr_table":
            return [_candidate("Goods A", 1)], [], "partial html"
        if name == "grid_table_rows":
            return (
                [
                    _candidate("Goods A", 1),
                    _candidate("Goods B", 2),
                    _candidate("Goods C", 3),
                ],
                [],
                "complete grid",
            )
        return [], [], "not applicable"

    with patch.object(reconciler, "_invoice_line_strategy_candidates", side_effect=strategies):
        result = reconciler._extract_invoice_line_candidates(
            "COMMERCIAL INVOICE",
            document_type=DocumentType.COMMERCIAL_INVOICE,
            filename="invoice.pdf",
            source_type="synthetic",
            document_id="doc-1",
            segment_id="seg-1",
        )

    assert [item.strategy_name for item in result.strategy_attempts] == list(reconciler._INVOICE_LINE_STRATEGY_REGISTRY)
    assert calls == ["html_ocr_table", "grid_table_rows", "label_value_split_form"]
    assert [item.description for item in result.candidates] == ["Goods A", "Goods B", "Goods C"]
    assert result.state == InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY
    assert result.coverage_invariants_passed is False
    assert "invoice_total_missing_for_reconciliation" in result.unresolved_gaps
    assert result.fusion_policy_version


def test_exact_rows_from_distinct_non_parser_tables_are_not_aliased() -> None:
    """Cross-strategy equality cannot erase distinct physical table rows."""

    reconciler = DocumentReconciler()
    first = _candidate("Repeated goods", 1)
    second = _candidate("Repeated goods", 1)
    first.provenance[0].table_id = "physical-table-a"
    second.provenance[0].table_id = "physical-table-b"
    first.provenance[0].excerpt = "Repeated goods 10 KG"
    second.provenance[0].excerpt = "Repeated goods 10 KG"

    def strategies(name: str, **_: object):
        if name == "html_ocr_table":
            return [first], [], "first physical table"
        if name == "grid_table_rows":
            return [second], [], "second physical table"
        return [], [], "not applicable"

    with patch.object(
        reconciler,
        "_invoice_line_strategy_candidates",
        side_effect=strategies,
    ):
        result = reconciler._extract_invoice_line_candidates(
            "COMMERCIAL INVOICE",
            document_type=DocumentType.COMMERCIAL_INVOICE,
            filename="invoice.pdf",
            source_type="synthetic",
            document_id="doc-distinct-tables",
        )

    assert len(result.candidates) == 2
    assert len({candidate.candidate_id for candidate in result.candidates}) == 2


def test_strategy_error_is_reviewable_and_other_candidates_survive() -> None:
    reconciler = DocumentReconciler()

    def strategies(name: str, **_: object):
        if name == "html_ocr_table":
            raise RuntimeError("sensitive provider payload must not leak")
        if name == "grid_table_rows":
            return [_candidate("Recovered goods", 1)], [], "grid recovery"
        return [], [], "not applicable"

    with patch.object(reconciler, "_invoice_line_strategy_candidates", side_effect=strategies):
        result = reconciler._extract_invoice_line_candidates(
            "COMMERCIAL INVOICE",
            document_type=DocumentType.COMMERCIAL_INVOICE,
            filename="invoice.pdf",
            source_type="synthetic",
            document_id="doc-1",
            segment_id="seg-1",
        )

    assert [item.description for item in result.candidates] == ["Recovered goods"]
    assert result.state == InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY
    assert result.coverage_invariants_passed is False
    assert result.unresolved_gaps == ["invoice_total_missing_for_reconciliation"]
    assert result.coverage.legacy_shadow is not None
    assert "strategy_failed_html_ocr_table" in (
        result.coverage.legacy_shadow.unresolved_gap_codes
    )
    assert "sensitive provider payload" not in " ".join(result.warnings)


def _run_identified_ensemble(
    rows: list[tuple[str, int, float]],
) -> InvoiceLineExtractionResult:
    reconciler = DocumentReconciler()

    def strategies(name: str, **_: object):
        if name == "html_ocr_table":
            return (
                [_candidate(description, row, value=value) for description, row, value in rows],
                [],
                "identified html rows",
            )
        return [], [], "not applicable"

    with patch.object(
        reconciler,
        "_invoice_line_strategy_candidates",
        side_effect=strategies,
    ):
        return reconciler._extract_invoice_line_candidates(
            "COMMERCIAL INVOICE",
            document_type=DocumentType.COMMERCIAL_INVOICE,
            filename="invoice.pdf",
            source_type="synthetic",
            document_id="doc-1",
            segment_id="seg-1",
        )


def test_ensemble_row_ids_are_stable_when_extracted_values_change() -> None:
    first = _run_identified_ensemble([("Original goods A", 1, 10.0), ("Original goods B", 2, 20.0)])
    corrected = _run_identified_ensemble([("Corrected description A", 1, 11.5), ("Corrected description B", 2, 25.0)])

    first_candidate_ids = [item.candidate_id for item in first.candidates]
    corrected_candidate_ids = [item.candidate_id for item in corrected.candidates]
    first_observation_ids = [item.observation_ids for item in first.candidates]
    corrected_observation_ids = [item.observation_ids for item in corrected.candidates]

    assert all(first_candidate_ids)
    assert all(first_observation_ids)
    assert first_candidate_ids == corrected_candidate_ids
    assert first_observation_ids == corrected_observation_ids
    assert list(first.coverage.candidate_row_ids) == first_candidate_ids
    assert list(corrected.coverage.candidate_row_ids) == corrected_candidate_ids
    assert first.coverage.input_observation_ids == corrected.coverage.input_observation_ids
    assert [item.source_row_id for item in first.row_inventory] == [
        item.source_row_id for item in corrected.row_inventory
    ]


def test_schema_and_goods_rows_keep_one_source_candidate_identity() -> None:
    provenance = EvidenceProvenance(
        source_document="invoice.pdf",
        source_document_id="doc-1",
        source_segment_id="seg-1",
        source_type="synthetic",
        table_id="table-1",
        row_number=2,
        line_number=10,
    )
    schema_row = SchemaLineItem(
        description="Goods A",
        source_provenance=[provenance.model_copy(deep=True)],
    )
    stamp_schema_line_source_identity(
        schema_row,
        document_id="doc-1",
        segment_id="seg-1",
        source_sequence=1,
    )
    goods_row = GoodsLineCandidate(
        candidate_id=schema_row.candidate_id,
        description="Goods A",
        observation_ids=list(schema_row.observation_ids),
        provenance=[provenance.model_copy(deep=True)],
    )

    stamp_goods_candidate_source_identity(
        goods_row,
        document_id="doc-1",
        segment_id="seg-1",
        source_sequence=1,
    )

    assert goods_row.candidate_id == schema_row.candidate_id
    assert goods_row.observation_ids == schema_row.observation_ids


def test_goods_identity_replaces_stale_ids_and_force_recomputes_observations() -> None:
    identity = ExtractionSourceRowIdentity(
        document_id="doc-current",
        segment_id="seg-current",
        table_id="table-1",
        row_number=2,
        line_number=10,
    )
    provenance = EvidenceProvenance(
        source_document="invoice.pdf",
        source_document_id=identity.document_id,
        source_segment_id=identity.segment_id or "",
        source_type="synthetic",
        table_id=identity.table_id,
        row_number=identity.row_number,
        line_number=identity.line_number,
        observation_ids=["obs-aaaaaaaaaaaaaaaaaaaaaaaa"],
    )
    candidate = GoodsLineCandidate(
        candidate_id="candidate-bbbbbbbbbbbbbbbbbbbbbbbb",
        description="Goods A",
        observation_ids=["obs-aaaaaaaaaaaaaaaaaaaaaaaa"],
        provenance=[provenance],
    )

    stamp_goods_candidate_source_identity(
        candidate,
        document_id=identity.document_id,
        segment_id=identity.segment_id,
        source_sequence=1,
        force_recompute=True,
    )

    assert candidate.candidate_id == build_extraction_candidate_id(
        identity,
        candidate_kind="source_row",
    )
    assert candidate.observation_ids == [build_extraction_observation_id(identity)]
    assert candidate.provenance[0].observation_ids == candidate.observation_ids


def test_cell_only_source_anchor_is_canonical_without_inventing_a_line() -> None:
    """Cell IDs alone are a stable row anchor and retain canonical ordering."""

    candidate = GoodsLineCandidate(
        description="Cell-positioned goods",
        provenance=[
            EvidenceProvenance(
                source_document="invoice.pdf",
                source_document_id="doc-cells",
                source_segment_id="seg-cells",
                source_type="synthetic",
                table_id="table-cells",
                cell_ids=["cell-b", "cell-a", "cell-b"],
            )
        ],
    )
    result = DocumentReconciler()._build_current_invoice_line_extraction_result(
        normalized_text="Cell-positioned goods",
        document_id="doc-cells",
        segment_id="seg-cells",
        candidates=[candidate],
        tables=[],
        warnings=[],
        strategy_attempts=[],
        state=InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY,
        recompute_coverage_after_fusion=True,
    )
    identity = ExtractionSourceRowIdentity(
        document_id="doc-cells",
        segment_id="seg-cells",
        table_id="table-cells",
        cell_ids=("cell-a", "cell-b"),
    )

    assert result.candidates[0].candidate_id == build_extraction_candidate_id(
        identity,
        candidate_kind="source_row",
    )
    assert result.candidates[0].observation_ids == [
        build_extraction_observation_id(identity)
    ]
    assert result.candidates[0].provenance[0].line_number is None
    assert result.coverage.source_anchor_check_passed is True
    assert "source_row_anchor_missing" not in result.unresolved_gaps


def test_builder_persists_artifacts_and_clears_stale_prior_failed_check() -> None:
    reconciler = DocumentReconciler()
    result = reconciler._build_current_invoice_line_extraction_result(
        normalized_text="Goods A",
        document_id="doc-1",
        segment_id="seg-1",
        candidates=[_candidate("Goods A", 1)],
        tables=[],
        warnings=[],
        strategy_attempts=[],
        state=InvoiceLineExtractionState.COMPLETE,
        coverage_invariants_passed=True,
        input_artifact_ids=["artifact-1", "artifact-1"],
        prior_line_total_check_passed=False,
    )

    assert result.input_artifact_ids == ["artifact-1"]
    assert result.coverage.line_total_check_passed is None
    assert result.status == ExtractionRunStatus.NEEDS_REVIEW
    assert "prior_line_total_check_failed" not in result.unresolved_gaps
    assert "invoice_total_missing_for_reconciliation" in result.unresolved_gaps


def test_description_only_fused_row_cannot_claim_complete_coverage() -> None:
    """A positioned description without any monetary measure stays reviewable."""

    candidate = GoodsLineCandidate(
        description="Description-only goods",
        provenance=[
            EvidenceProvenance(
                source_document="invoice.pdf",
                source_document_id="doc-description-only",
                source_type="synthetic_layout",
                table_id="layout-lines",
                row_number=1,
                line_number=3,
            )
        ],
    )
    result = DocumentReconciler()._build_current_invoice_line_extraction_result(
        normalized_text="Description-only goods",
        document_id="doc-description-only",
        segment_id=None,
        candidates=[candidate],
        tables=[],
        warnings=[],
        strategy_attempts=[],
        state=InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY,
        recompute_coverage_after_fusion=True,
    )

    assert result.state == InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY
    assert result.coverage_invariants_passed is False
    assert "invoice_line_material_measure_missing" in result.unresolved_gaps


def test_value_only_fused_row_without_currency_cannot_claim_complete_coverage() -> None:
    """A monetary row needs currency evidence before coverage can complete."""

    candidate = GoodsLineCandidate(
        description="Value-only goods",
        value=10.0,
        provenance=[
            EvidenceProvenance(
                source_document="invoice.pdf",
                source_document_id="doc-value-only",
                source_type="synthetic_layout",
                table_id="layout-lines",
                row_number=1,
                line_number=3,
            )
        ],
    )
    result = DocumentReconciler()._build_current_invoice_line_extraction_result(
        normalized_text="Value-only goods 10.00",
        document_id="doc-value-only",
        segment_id=None,
        candidates=[candidate],
        tables=[],
        warnings=[],
        strategy_attempts=[],
        state=InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY,
        recompute_coverage_after_fusion=True,
    )

    assert result.state == InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY
    assert result.coverage_invariants_passed is False
    assert "invoice_line_currency_missing" in result.unresolved_gaps
    assert (
        f"line_items[{result.candidates[0].candidate_id}].currency"
        in result.coverage.material_field_missing
    )


def test_exact_monetary_currency_is_populated_and_checked_for_completeness() -> None:
    """A consistent exact currency can safely populate the canonical row field."""

    candidate = GoodsLineCandidate(
        description="Exact-currency goods",
        value=10.0,
        exact_value=ExactCustomsNumber.parse(
            "10.00",
            locale="en",
            currency="EUR",
        ),
        provenance=[
            EvidenceProvenance(
                source_document="invoice.pdf",
                source_document_id="doc-exact-currency",
                source_type="synthetic_layout",
                table_id="layout-lines",
                row_number=1,
                line_number=3,
            )
        ],
    )
    result = DocumentReconciler()._build_current_invoice_line_extraction_result(
        normalized_text="Exact-currency goods 10.00",
        document_id="doc-exact-currency",
        segment_id=None,
        candidates=[candidate],
        tables=[],
        warnings=[],
        strategy_attempts=[],
        state=InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY,
        recompute_coverage_after_fusion=True,
    )

    assert result.candidates[0].currency == "EUR"
    assert result.coverage.currency_check_passed is True
    assert not any(key.endswith(".currency") for key in result.not_found_keys)


def test_mixed_or_internal_exact_currencies_block_completeness() -> None:
    """Exact monetary currency conflicts must remain reviewable."""

    candidates = []
    for row, currency in enumerate(("EUR", "USD"), 1):
        candidates.append(
            GoodsLineCandidate(
                description=f"Mixed-currency goods {row}",
                value=10.0,
                exact_value=ExactCustomsNumber.parse(
                    "10.00",
                    locale="en",
                    currency=currency,
                ),
                provenance=[
                    EvidenceProvenance(
                        source_document="invoice.pdf",
                        source_document_id="doc-mixed-currency",
                        source_type="synthetic_layout",
                        table_id="layout-lines",
                        row_number=row,
                        line_number=row + 2,
                    )
                ],
            )
        )
    result = DocumentReconciler()._build_current_invoice_line_extraction_result(
        normalized_text="Mixed-currency goods",
        document_id="doc-mixed-currency",
        segment_id=None,
        candidates=candidates,
        tables=[],
        warnings=[],
        strategy_attempts=[],
        state=InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY,
        recompute_coverage_after_fusion=True,
    )

    assert result.state == InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY
    assert result.coverage.currency_check_passed is False
    assert "currency_reconciliation_failed" in result.unresolved_gaps
    assert "invoice_total_missing_for_reconciliation" in result.unresolved_gaps

    internal = candidates[0].model_copy(deep=True)
    internal.currency = ""
    internal.exact_unit_price = ExactCustomsNumber.parse(
        "5.00",
        locale="en",
        currency="USD",
    )
    internal_result = DocumentReconciler()._build_current_invoice_line_extraction_result(
        normalized_text="Internal currency mismatch",
        document_id="doc-mixed-currency",
        segment_id=None,
        candidates=[internal],
        tables=[],
        warnings=[],
        strategy_attempts=[],
        state=InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY,
        recompute_coverage_after_fusion=True,
    )
    assert internal_result.coverage.currency_check_passed is False
    assert "currency_reconciliation_failed" in internal_result.unresolved_gaps


def test_structured_invoice_preserves_unit_price_and_metric_ton_scale() -> None:
    text = commercial_invoice_markdown_text()
    result = DocumentReconciler()._extract_invoice_line_candidates(
        text,
        document_type=DocumentType.COMMERCIAL_INVOICE,
        filename=INVOICE_FILENAME,
        source_type="synthetic",
        raw_text=text,
        document_id="doc-1",
    )

    candidate = result.candidates[0]
    assert candidate.unit_price == 1100.0
    assert candidate.exact_unit_price is not None
    assert candidate.exact_unit_price.raw_token == "1,100.00"
    assert candidate.exact_unit_price.value == Decimal("1100.00")
    assert candidate.exact_quantity is not None
    assert candidate.exact_quantity.raw_token == "23.375"
    assert candidate.exact_quantity.scale == 3
    assert not any(key.endswith(".unit_price") for key in result.not_found_keys)


def test_skipped_document_is_not_checked_but_failed_invoice_is_blocked() -> None:
    reconciler = DocumentReconciler()
    skipped = reconciler._extract_invoice_line_candidates(
        "A.TR MOVEMENT CERTIFICATE",
        document_type=DocumentType.ATR_MOVEMENT_CERTIFICATE,
        filename="atr.pdf",
        source_type="synthetic",
    )
    failed = reconciler._extract_invoice_line_candidates(
        "COMMERCIAL INVOICE\nInvoice No: INV-001",
        document_type=DocumentType.COMMERCIAL_INVOICE,
        filename="invoice.pdf",
        source_type="synthetic",
    )

    assert skipped.status == ExtractionRunStatus.NOT_CHECKED
    assert skipped.state == InvoiceLineExtractionState.BLOCKED
    assert skipped.requested_keys == []
    assert skipped.coverage.material_field_missing == ()
    assert failed.status == ExtractionRunStatus.BLOCKED
    assert failed.state == InvoiceLineExtractionState.BLOCKED
