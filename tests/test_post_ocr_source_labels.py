"""Regression coverage for human-readable source labels in extracted data."""

from fasthtml.core import to_xml

from app.components.batch_review_surface import (
    PacketReviewSurface,
    ReviewFact,
    SourceLink,
    render_packet_review_surface,
)
from app.i18n import set_lang


def _render(source: SourceLink) -> str:
    surface = PacketReviewSurface(
        packet_id="packet-1",
        revision=1,
        snapshot_id="snapshot-1",
        snapshot_sha256="d" * 64,
        readiness="needs_review",
        header_facts=(
            ReviewFact(
                field_key="invoice.number",
                label="Invoice number",
                value="INV-1",
                sources=(source,),
            ),
        ),
    )
    return to_xml(render_packet_review_surface(surface))


def test_source_label_prefers_actual_filename_and_page() -> None:
    set_lang("bg")
    html = _render(
        SourceLink(
            document_id="file-32-pages-1",
            document_label="commercial_invoice.pdf",
            page_number=1,
            field_key="invoice.number",
        )
    )

    assert "commercial_invoice.pdf, Стр. 1" in html
    assert ">file-32-pages-1, p.1<" not in html


def test_source_label_removes_internal_page_fragment_from_filename() -> None:
    set_lang("bg")
    html = _render(
        SourceLink(
            document_id="file-32-pages-1",
            document_label="commercial_invoice.pdf#pages=1",
            page_number=1,
            field_key="invoice.number",
        )
    )

    assert "commercial_invoice.pdf, Стр. 1" in html
    assert "#pages=" not in html


def test_source_label_extracts_filename_from_localized_source_caption() -> None:
    set_lang("bg")
    html = _render(
        SourceLink(
            document_id="file-32-pages-1",
            document_label="Фактура (commercial_invoice.pdf, стр. 1)",
            page_number=1,
            field_key="invoice.number",
        )
    )

    assert "commercial_invoice.pdf, Стр. 1" in html
    assert "Фактура (" not in html


def test_opaque_file_id_degrades_to_localized_document_number() -> None:
    set_lang("bg")
    html = _render(
        SourceLink(
            document_id="file-32-pages-1",
            page_number=1,
            field_key="invoice.number",
        )
    )

    assert "Документ 32, Стр. 1" in html
    assert ">file-32-pages-1, p.1<" not in html
