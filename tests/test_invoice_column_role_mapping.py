# ruff: noqa: RUF001
"""AUDIT-V3-004 regression specs for invoice table column-role mapping."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from customs_assistant.batch.document_intelligence import DocumentType
from customs_assistant.batch.document_intelligence.reconciler.extractors.goods import (
    GoodsExtractorMixin,
)
from customs_assistant.batch.document_intelligence.review_schemas import get_review_schema
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)
from customs_assistant.batch.ocr_quality import (
    OcrBoundingBox,
    OcrLayoutArtifact,
    OcrLayoutTable,
    OcrPageLayout,
    OcrTableCell,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from customs_assistant.batch.document_intelligence.models import SchemaExtractionResult


class _GoodsRoleProbe(GoodsExtractorMixin):
    """Expose goods extractor role detection for focused tests."""


_LANGUAGE_CODES = ["en", "bg", "de", "tr"]


@pytest.mark.parametrize(
    ("header", "expected_role"),
    [
        ("Description", "description"),
        ("Goods Description", "description"),
        ("Description of goods", "description"),
        ("Unit price (EUR)", "unit_price"),
        ("Price EUR/MT", "unit_price"),
        ("Amount EUR", "line_value"),
        ("Line total", "line_value"),
        ("Qty", "quantity"),
        ("Quantity (MT)", "quantity"),
        ("Описание", "description"),
        ("Количество", "quantity"),
        ("Единична цена", "unit_price"),
        ("Стойност", "line_value"),
        ("Beschreibung", "description"),
        ("Warenbezeichnung", "description"),
        ("Menge", "quantity"),
        ("Einheit", "unit"),
        ("Einzelpreis", "unit_price"),
        ("Betrag", "line_value"),
        ("Açıklama", "description"),
        ("Mal Tanimi / Description of Goods", "description"),
        ("Miktar", "quantity"),
        ("Birim Fiyat", "unit_price"),
        ("Tutar", "line_value"),
        ("Net Agirlik / Net Weight", "net_weight"),
        ("Brut Agirlik / Gross Weight", "gross_weight"),
    ],
)
def test_layout_and_goods_column_roles_match_multilingual_invoice_headers(
    header: str,
    expected_role: str,
) -> None:
    """Layout and text invoice extraction should classify shared headers alike."""

    assert DocumentObjectExtractionAgent._layout_column_role(header) == expected_role
    assert _goods_role(header) == expected_role


@pytest.mark.parametrize(
    ("header", "expected_role"),
    [
        ("13) Net-weight", "net_weight"),
        ("14) Gross-weight", "gross_weight"),
    ],
)
def test_numbered_box_headers_resolve_to_weight_roles(
    header: str,
    expected_role: str,
) -> None:
    """Numbered packing-list boxes bind to net/gross column roles."""

    assert DocumentObjectExtractionAgent._layout_column_role(header) == expected_role


def test_packing_list_layout_table_without_price_binds_weights() -> None:
    """Packing tables with net/gross columns bind masses without a price column."""

    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)
    artifact = _invoice_layout_artifact(
        table_id="packing-weights",
        headers=["Description", "13) Net-weight", "14) Gross-weight"],
        row=["HOSTALEN CRP100 BLACK", "23375", "23923"],
    )
    table = artifact.pages[0].tables[0]
    header_index, roles = agent._layout_table_roles(table, _rows_from_table(table))

    assert header_index == 0
    assert "net_weight" in roles
    assert "gross_weight" in roles

    extraction = agent.extract_from_layout_artifact(
        artifact,
        filename="packing_list.pdf",
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        source_type="synthetic_ocr_layout",
    )
    values = {field.key: str(field.value) for field in [*extraction.fields, *extraction.totals]}
    assert "23375" in values.get("package.net_weight", "")
    assert "23923" in values.get("package.gross_weight", "")


@pytest.mark.parametrize(
    ("header", "expected_role"),
    [
        ("HS Code", "hs_code"),
        ("CN code", "hs_code"),
        ("TARIC", "hs_code"),
        ("Origin", "origin"),
        ("Country of origin", "origin"),
        ("Ursprung", "origin"),
    ],
)
def test_goods_column_role_detects_trade_code_and_origin_headers(
    header: str,
    expected_role: str,
) -> None:
    """Text goods extraction should retain HS/CN/TARIC and origin role coverage."""

    assert _goods_role(header) == expected_role


def test_layout_table_extraction_maps_currency_and_unit_suffix_headers() -> None:
    """Currency/unit suffixes in visible headers should still produce goods rows."""

    extraction = _extract_from_layout(
        _invoice_layout_artifact(
            table_id="suffix-header-invoice",
            headers=[
                "Line",
                "Description of goods",
                "Quantity (MT)",
                "Unit",
                "Unit price (EUR)",
                "Amount EUR",
            ],
            row=[
                "1",
                "Steel bolts grade A",
                "2.5",
                "MT",
                "EUR 100.00/MT",
                "EUR 250.00",
            ],
        )
    )

    assert len(extraction.line_items) == 1
    item = extraction.line_items[0]
    assert item.description == "Steel bolts grade A"
    assert item.quantity == pytest.approx(2.5)
    assert item.unit == "MT"
    assert item.unit_price == pytest.approx(100.0)
    assert item.line_value == pytest.approx(250.0)
    assert item.currency == "EUR"


def test_german_layout_table_headers_are_detected_for_invoice_extraction() -> None:
    """German table headers should map to invoice roles instead of falling through."""

    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)
    artifact = _invoice_layout_artifact(
        table_id="german-invoice-lines",
        headers=[
            "Pos",
            "Warenbezeichnung",
            "Menge",
            "Einheit",
            "Einzelpreis",
            "Betrag",
            "Ursprung",
        ],
        row=[
            "1",
            "Aluminiumprofile",
            "10",
            "KG",
            "EUR 12.00/KG",
            "EUR 120.00",
            "DE",
        ],
    )
    table = artifact.pages[0].tables[0]
    rows = _rows_from_table(table)

    header_index, roles = agent._layout_table_roles(table, rows)

    assert header_index == 0
    assert roles["description"] == [1]
    assert roles["quantity"] == [2]
    assert roles["unit"] == [3]
    assert roles["unit_price"] == [4]
    assert roles["line_value"] == [5]
    assert roles["origin"] == [6]

    extraction = _extract_from_layout(artifact)
    assert len(extraction.line_items) == 1
    assert extraction.line_items[0].description == "Aluminiumprofile"
    assert extraction.line_items[0].quantity == pytest.approx(10.0)
    assert extraction.line_items[0].line_value == pytest.approx(120.0)


def test_layout_and_text_extractors_produce_consistent_roles_for_same_headers() -> None:
    """The same invoice headers should not diverge between layout and text paths."""

    headers = [
        "Description of goods",
        "Quantity (MT)",
        "Unit price (EUR)",
        "Amount EUR",
        "HS Code",
        "CN code",
        "TARIC",
        "Country of origin",
        "Warenbezeichnung",
        "Menge",
        "Einzelpreis",
        "Betrag",
        "Ursprung",
        "Açıklama",
        "Birim Fiyat",
        "Tutar",
    ]

    for header in headers:
        assert DocumentObjectExtractionAgent._layout_column_role(header) == _goods_role(header)


def _goods_role(header: str) -> str | None:
    """Return the role assigned by the text goods extractor."""

    return _GoodsRoleProbe()._column_role(header, _LANGUAGE_CODES)


def _extract_from_layout(artifact: OcrLayoutArtifact) -> SchemaExtractionResult:
    """Run deterministic layout invoice extraction for tests."""

    return DocumentObjectExtractionAgent(enabled=False, repair_enabled=False).extract_from_layout_artifact(
        artifact,
        filename="synthetic_multilingual_invoice.pdf",
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        source_type="synthetic_ocr_layout",
    )


def _invoice_layout_artifact(
    *,
    table_id: str,
    headers: Sequence[str],
    row: Sequence[str],
) -> OcrLayoutArtifact:
    """Return a minimal synthetic OCR layout artifact with one invoice table."""

    cells = [
        *_table_row(row_index=0, values=headers, y0=120.0),
        *_table_row(row_index=1, values=row, y0=168.0),
    ]
    return OcrLayoutArtifact(
        document_id=table_id,
        provider="synthetic",
        source="synthetic_ocr_layout",
        normalized_text="\n".join(
            [
                "COMMERCIAL INVOICE",
                " | ".join(headers),
                " | ".join(row),
            ]
        ),
        provider_metadata={"fixture_ticket": "AUDIT-V3-004"},
        raw_provider_payload={"source": "sanitized synthetic layout fixture"},
        confidence=0.95,
        pages=[
            OcrPageLayout(
                page_number=1,
                width=1240,
                height=1754,
                source_provider="synthetic",
                confidence=0.95,
                tables=[
                    OcrLayoutTable(
                        table_id=table_id,
                        raw_provider_id="table-1",
                        bbox=OcrBoundingBox(x0=80, y0=112, x1=1160, y1=220),
                        confidence=0.95,
                        columns=[f"column_{index}" for index in range(len(headers))],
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
    """Build one synthetic OCR table row."""

    column_width = 120.0
    return [
        OcrTableCell(
            row_index=row_index,
            column_index=column_index,
            column_name=f"column_{column_index}",
            text=value,
            bbox=OcrBoundingBox(
                x0=80.0 + column_index * column_width,
                y0=y0,
                x1=80.0 + (column_index + 1) * column_width,
                y1=y0 + 34.0,
            ),
            confidence=0.95,
            page_number=1,
        )
        for column_index, value in enumerate(values)
    ]


def _rows_from_table(table: OcrLayoutTable) -> dict[int, list[object]]:
    """Return table cells grouped in the same shape used by layout extraction."""

    rows: dict[int, list[object]] = {}
    for cell in table.cells:
        rows.setdefault(cell.row_index, []).append(cell)
    return {
        index: sorted(cells, key=lambda cell: cell.column_index)
        for index, cells in sorted(rows.items())
    }
