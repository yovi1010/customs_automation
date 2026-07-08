"""AUDIT-V3-005 regression specs for safe layout/text goods-line merging."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

import pytest

from customs_assistant.batch.document_intelligence import DocumentReconciler, DocumentType
from customs_assistant.batch.document_intelligence.models import DocumentBundle
from customs_assistant.batch.ocr_quality import (
    OcrBoundingBox,
    OcrLayoutArtifact,
    OcrLayoutTable,
    OcrPageLayout,
    OcrTableCell,
)

_FILENAME = "merge_safety_invoice.pdf"
_TEXT_SOURCE = "text_extraction"
_LAYOUT_SOURCE = "synthetic_ocr_layout"
_HEADERS = ["Line", "Description", "Quantity", "Unit", "Unit Price", "Amount EUR"]
_THREE_TEXT_ROWS = [
    ("1", "Steel bolts", "10", "pcs", "2.00", "20.00"),
    ("2", "Copper washers", "5", "pcs", "3.00", "15.00"),
    ("3", "Ceramic mugs", "12", "pcs", "4.00", "48.00"),
]


def test_incomplete_layout_lines_do_not_drop_text_extracted_goods(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two layout rows must not silently replace three text-derived goods rows."""

    base_bundle = _text_bundle(_THREE_TEXT_ROWS)
    assert len(base_bundle.goods_candidates) == 3
    assert len(base_bundle.declaration_facts.goods.lines) == 3

    bundle = _reconcile_layout_with_base(
        monkeypatch,
        base_bundle=base_bundle,
        artifact=_layout_artifact(_THREE_TEXT_ROWS[:2]),
    )

    assert len(bundle.goods_candidates) >= 3
    assert "Ceramic mugs" in _candidate_descriptions(bundle)
    assert len(bundle.declaration_facts.goods.lines) >= 3
    assert "Ceramic mugs" in _declaration_line_descriptions(bundle)


def test_incomplete_layout_lines_add_visible_review_signal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Layout/text line-count mismatches should be visible to review flows."""

    bundle = _reconcile_layout_with_base(
        monkeypatch,
        base_bundle=_text_bundle(_THREE_TEXT_ROWS),
        artifact=_layout_artifact(_THREE_TEXT_ROWS[:2]),
    )

    assert _has_layout_line_count_review_signal(bundle)


def test_equal_layout_line_count_can_replace_but_keeps_text_source_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Safe replacement/enrichment should retain audit history for text rows."""

    text_rows = _THREE_TEXT_ROWS[:2]
    layout_rows = [
        ("1", "Steel bolts", "10", "pcs", "2.10", "21.00"),
        ("2", "Copper washers", "5", "pcs", "3.20", "16.00"),
    ]

    bundle = _reconcile_layout_with_base(
        monkeypatch,
        base_bundle=_text_bundle(text_rows),
        artifact=_layout_artifact(layout_rows),
    )

    assert _candidate_descriptions(bundle) == ["Steel bolts", "Copper washers"]
    assert _declaration_line_descriptions(bundle) == ["Steel bolts", "Copper washers"]
    assert all(_has_layout_provenance(candidate) for candidate in bundle.goods_candidates)
    assert _has_goods_line_text_source_history(bundle)


def test_layout_superset_lines_are_accepted_with_provenance_and_review_signal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Layout rows can add missing text rows, but count mismatches stay reviewable."""

    bundle = _reconcile_layout_with_base(
        monkeypatch,
        base_bundle=_text_bundle(_THREE_TEXT_ROWS[:1]),
        artifact=_layout_artifact(_THREE_TEXT_ROWS),
    )

    assert _candidate_descriptions(bundle) == [
        "Steel bolts",
        "Copper washers",
        "Ceramic mugs",
    ]
    assert all(_has_layout_provenance(candidate) for candidate in bundle.goods_candidates)
    assert _has_layout_line_count_review_signal(bundle)


def test_layout_only_lines_refresh_invoice_line_extraction_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Layout-only line recovery should not retain stale text-pass failures."""

    base_bundle = _text_bundle([])
    assert "no_invoice_lines_extracted" in base_bundle.invoice_line_extraction.warnings

    bundle = _reconcile_layout_with_base(
        monkeypatch,
        base_bundle=base_bundle,
        artifact=_layout_artifact(_THREE_TEXT_ROWS[:2]),
    )

    extraction = bundle.invoice_line_extraction
    assert _candidate_descriptions(bundle) == ["Steel bolts", "Copper washers"]
    assert len(extraction.candidates) == 2
    assert "no_invoice_lines_extracted" not in extraction.warnings

    layout_attempt = next(
        attempt
        for attempt in extraction.strategy_attempts
        if attempt.strategy_name == "layout_schema_line_items"
    )
    assert layout_attempt.status == "accepted"
    assert layout_attempt.candidate_count == 2
    assert layout_attempt.accepted_count == 2
    assert any(
        diagnostic.action == "replaced"
        and diagnostic.strategy_name == "layout_schema_line_items"
        for diagnostic in extraction.merge_diagnostics
    )


def _text_bundle(rows: Sequence[Sequence[str]]) -> DocumentBundle:
    """Return a text-derived bundle with deterministic goods rows."""

    bundle = DocumentReconciler().reconcile_text(
        _invoice_text(rows),
        filename=_FILENAME,
        source_type=_TEXT_SOURCE,
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    assert len(bundle.goods_candidates) == len(rows)
    assert len(bundle.declaration_facts.goods.lines) == len(rows)
    return bundle


def _reconcile_layout_with_base(
    monkeypatch: pytest.MonkeyPatch,
    *,
    base_bundle: DocumentBundle,
    artifact: OcrLayoutArtifact,
) -> DocumentBundle:
    """Run layout reconciliation while controlling the text-derived base bundle."""

    reconciler = DocumentReconciler()

    def _fake_reconcile_text(*_args: object, **_kwargs: object) -> DocumentBundle:
        return base_bundle.model_copy(deep=True)

    monkeypatch.setattr(reconciler, "reconcile_text", _fake_reconcile_text)
    return reconciler.reconcile_layout_artifact(
        artifact,
        filename=_FILENAME,
        source_type=_LAYOUT_SOURCE,
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )


def _invoice_text(rows: Sequence[Sequence[str]]) -> str:
    """Return sanitized markdown invoice text for deterministic extraction."""

    total = sum(Decimal(row[5]) for row in rows)
    body = "\n".join("| " + " | ".join(row) + " |" for row in rows)
    return "\n".join(
        [
            "Commercial Invoice",
            "Invoice Number: INV-MERGE",
            "| " + " | ".join(_HEADERS) + " |",
            "| --- | --- | ---: | --- | ---: | ---: |",
            body,
            f"Invoice Total EUR {total:.2f}",
        ]
    )


def _layout_artifact(rows: Sequence[Sequence[str]]) -> OcrLayoutArtifact:
    """Return a synthetic layout artifact with one structured goods table."""

    cells = [
        *_table_row(row_index=0, values=_HEADERS, y0=120.0),
        *[
            cell
            for row_index, row in enumerate(rows, 1)
            for cell in _table_row(
                row_index=row_index,
                values=row,
                y0=120.0 + row_index * 44.0,
            )
        ],
    ]
    return OcrLayoutArtifact(
        document_id="audit-v3-005-layout",
        provider="synthetic",
        source=_LAYOUT_SOURCE,
        normalized_text=_invoice_text(rows),
        provider_metadata={"fixture_ticket": "AUDIT-V3-005"},
        raw_provider_payload={"source": "sanitized synthetic layout fixture"},
        confidence=0.96,
        pages=[
            OcrPageLayout(
                page_number=1,
                width=1240,
                height=1754,
                source_provider="synthetic",
                confidence=0.96,
                tables=[
                    OcrLayoutTable(
                        table_id="layout-goods-lines",
                        raw_provider_id="table-1",
                        bbox=OcrBoundingBox(x0=80, y0=112, x1=1160, y1=320),
                        confidence=0.96,
                        columns=[f"column_{index}" for index in range(len(_HEADERS))],
                        cells=cells,
                    )
                ],
            )
        ],
    )


def _table_row(
    *,
    row_index: int,
    values: Sequence[str],
    y0: float,
) -> list[OcrTableCell]:
    """Return one synthetic OCR table row."""

    column_widths = [60.0, 360.0, 120.0, 100.0, 150.0, 150.0]
    x0 = 80.0
    cells: list[OcrTableCell] = []
    for column_index, value in enumerate(values):
        width = column_widths[column_index]
        cells.append(
            OcrTableCell(
                row_index=row_index,
                column_index=column_index,
                column_name=f"column_{column_index}",
                text=value,
                bbox=OcrBoundingBox(x0=x0, y0=y0, x1=x0 + width, y1=y0 + 34.0),
                confidence=0.96,
                page_number=1,
            )
        )
        x0 += width
    return cells


def _candidate_descriptions(bundle: DocumentBundle) -> list[str]:
    """Return bundle goods candidate descriptions."""

    return [candidate.description for candidate in bundle.goods_candidates]


def _declaration_line_descriptions(bundle: DocumentBundle) -> list[str]:
    """Return declaration goods-line descriptions."""

    return [
        str(line.description.value)
        for line in bundle.declaration_facts.goods.lines
        if line.description is not None and line.description.value
    ]


def _has_layout_provenance(candidate: object) -> bool:
    """Return whether a candidate carries layout-table provenance."""

    return any(
        provenance.source_type == _LAYOUT_SOURCE
        and provenance.table_id == "layout-goods-lines"
        for provenance in getattr(candidate, "provenance", [])
    )


def _has_goods_line_text_source_history(bundle: DocumentBundle) -> bool:
    """Return whether text-derived goods-line history is still reviewable."""

    if _TEXT_SOURCE in _visible_review_text(bundle, goods_line_only=True):
        return True
    candidates = [*bundle.goods_candidates, *bundle.merged_goods_candidates]
    for candidate in candidates:
        if any(provenance.source_type == _TEXT_SOURCE for provenance in candidate.provenance):
            return True
    goods_line_facts = [
        fact
        for line in bundle.declaration_facts.goods.lines
        for fact in line.facts()
    ]
    goods_line_facts.extend(
        fact
        for fact in bundle.declaration_facts.alternatives
        if fact.key.startswith("goods.")
    )
    for fact in goods_line_facts:
        if _TEXT_SOURCE in fact.notes:
            return True
        if any(anchor.source_type == _TEXT_SOURCE for anchor in fact.anchors):
            return True
    return False


def _has_layout_line_count_review_signal(bundle: DocumentBundle) -> bool:
    """Return whether a layout/text line-count mismatch is visible for review."""

    text = _visible_review_text(bundle)
    return (
        "layout" in text
        and ("line" in text or "goods" in text)
        and (
            "count" in text
            or "mismatch" in text
            or "incomplete" in text
            or "text" in text
        )
    )


def _visible_review_text(
    bundle: DocumentBundle,
    *,
    goods_line_only: bool = False,
) -> str:
    """Flatten review-visible warnings, conflicts, confirmations, and notes."""

    messages: list[str] = [] if goods_line_only else [*bundle.missing_information]
    for document in bundle.documents:
        if not goods_line_only:
            messages.extend(document.warnings)
    for warning in bundle.declaration_facts.missing_source_warnings:
        if not goods_line_only or warning.field_key.startswith("goods."):
            messages.append(warning.message)
    for conflict in [*bundle.conflicts, *bundle.declaration_facts.conflicts]:
        if not goods_line_only or conflict.field_key.startswith("goods."):
            messages.append(conflict.explanation)
            messages.extend(conflict.values)
            messages.extend(provenance.source_type for provenance in conflict.provenance)
    for request in bundle.confirmation_requests:
        if not goods_line_only or request.field_key.startswith("goods."):
            messages.append(request.question)
            messages.append(request.reason)
            messages.append(str(request.proposed_value))
    for line in bundle.declaration_facts.goods.lines:
        messages.extend(warning.message for warning in line.missing_source_warnings)
        for fact in line.facts():
            messages.append(fact.notes)
            messages.extend(fact.contradictions)
            messages.extend(warning.message for warning in fact.missing_source_warnings)
    for fact in bundle.declaration_facts.alternatives:
        messages.append(fact.notes)
        messages.extend(anchor.source_type for anchor in fact.anchors)
    return " ".join(message for message in messages if message).casefold()
