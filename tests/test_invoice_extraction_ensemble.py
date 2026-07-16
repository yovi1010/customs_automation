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
    assert result.state == InvoiceLineExtractionState.COMPLETE
    assert result.coverage_invariants_passed is True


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
    assert result.unresolved_gaps == ["strategy_failed:html_ocr_table"]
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


def test_builder_persists_artifacts_and_retains_prior_failed_check() -> None:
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
    assert result.coverage.line_total_check_passed is False
    assert result.status == ExtractionRunStatus.NEEDS_REVIEW
    assert "invoice_total_unreconciled" in result.unresolved_gaps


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
