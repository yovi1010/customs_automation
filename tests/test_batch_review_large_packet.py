"""Bounded deterministic rendering for large review packets."""

from time import perf_counter

from fasthtml.core import to_xml

from app.components.batch_review_surface import (
    MAX_DOCUMENTS_PER_PAGE,
    MAX_ROWS_PER_PAGE,
    PacketReviewSurface,
    ReviewDocument,
    ReviewFact,
    ReviewRow,
    render_packet_review_surface,
)


def test_large_packet_is_paginated_and_deterministic_without_providers() -> None:
    rows = tuple(
        ReviewRow(
            line_id=f"line-{index:04d}",
            values=(
                ReviewFact(
                    field_key="goods.description",
                    label="Description",
                    value=f"Synthetic item {index}",
                    state="missing",
                ),
            ),
        )
        for index in range(500)
    )
    documents = tuple(
        ReviewDocument(
            document_id=f"document-{index:03d}",
            title=f"Synthetic document {index}",
            role="supporting",
            extraction_state="machine extracted",
            pages=(1,),
        )
        for index in range(80)
    )
    surface = PacketReviewSurface(
        packet_id="large-packet",
        revision=7,
        snapshot_id="snapshot-7",
        snapshot_sha256="c" * 64,
        readiness="needs_review",
        rows=rows,
        documents=documents,
    )
    started = perf_counter()
    first = to_xml(render_packet_review_surface(surface, row_page=3, document_page=2))
    elapsed = perf_counter() - started
    second = to_xml(render_packet_review_surface(surface, row_page=3, document_page=2))
    assert first == second
    assert first.count('data-review-row="line-') == MAX_ROWS_PER_PAGE
    assert first.count("Synthetic document") == MAX_DOCUMENTS_PER_PAGE
    assert "Synthetic item 99" not in first
    assert "Synthetic item 100" in first
    assert elapsed < 1.0


def test_out_of_bounds_pages_are_clamped() -> None:
    surface = PacketReviewSurface(
        packet_id="packet",
        revision=0,
        snapshot_id="snapshot",
        snapshot_sha256="d" * 64,
        readiness="not_checked",
    )
    html = to_xml(render_packet_review_surface(surface, row_page=999, document_page=-4))
    assert "No invoice rows were promoted" in html
