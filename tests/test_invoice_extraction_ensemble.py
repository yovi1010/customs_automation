"""Coverage-driven invoice extraction ensemble tests."""

from __future__ import annotations

from unittest.mock import patch

from customs_assistant.batch.document_intelligence import DocumentReconciler, DocumentType
from customs_assistant.batch.document_intelligence.models import (
    GoodsLineCandidate,
    InvoiceLineExtractionState,
)
from customs_assistant.core.models import EvidenceProvenance


def _candidate(description: str, row: int) -> GoodsLineCandidate:
    return GoodsLineCandidate(
        description=description,
        value=float(row * 10),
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
            return [
                _candidate("Goods A", 1),
                _candidate("Goods B", 2),
                _candidate("Goods C", 3),
            ], [], "complete grid"
        return [], [], "not applicable"

    with patch.object(reconciler, "_invoice_line_strategy_candidates", side_effect=strategies):
        result = reconciler._extract_invoice_line_candidates(
            "COMMERCIAL INVOICE",
            document_type=DocumentType.COMMERCIAL_INVOICE,
            filename="invoice.pdf",
            source_type="synthetic",
        )

    assert [item.strategy_name for item in result.strategy_attempts] == list(
        reconciler._INVOICE_LINE_STRATEGY_REGISTRY
    )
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
        )

    assert [item.description for item in result.candidates] == ["Recovered goods"]
    assert result.state == InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY
    assert result.unresolved_gaps == ["strategy_failed:html_ocr_table"]
    assert "sensitive provider payload" not in " ".join(result.warnings)
