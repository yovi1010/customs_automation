# ruff: noqa: RUF001
"""Regression coverage for ticket #332 Turkish e-Fatura goods extraction."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from customs_assistant.batch.declaration_lines import normalize_declaration_lines
from customs_assistant.batch.document_intelligence import DocumentReconciler, DocumentType
from customs_assistant.batch.document_intelligence.review_schemas import get_review_schema
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)
from customs_assistant.batch.document_intelligence.table_columns import (
    resolve_table_column_role,
)
from customs_assistant.batch.ocr_quality import (
    OcrBoundingBox,
    OcrLayoutArtifact,
    OcrLayoutTable,
    OcrPageLayout,
    OcrTableCell,
)

if TYPE_CHECKING:
    from customs_assistant.batch.document_intelligence.models import SchemaExtractionResult

EFATURA_OCR = """
e-FATURA
| Malzeme / Hizmet Kodu | Malzeme / Hizmet Açıklaması | Malzeme / Hizmet Açıklaması | Malzeme / Hizmet Açıklaması | Miktar | Birim | Birim Fiyat | Malzeme / Hizmet Tutarı | Teslim Şartı | Gönderim Şekli | GTİP İhracat |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 6105 | PVC | İNOVYİ | 267RD | 22.500 KG | PX | 0.9000 EUR | 20.250,00 EUR | FCA | KARAYOLU | 390410000019 |
MENŞE: BELÇİKA
TESLİM,FCA İSTANBUL
GTİP-390410000019
"""


def test_turkish_efatura_composite_headers_map_to_goods_roles() -> None:
    """Turkish e-Fatura headers should resolve to deterministic table roles."""

    assert resolve_table_column_role("Malzeme / Hizmet Kodu") == "identifier"
    assert resolve_table_column_role("Malzeme / Hizmet Açıklaması") == "description"
    assert resolve_table_column_role("Malzeme / Hizmet Tutarı") == "line_value"
    assert resolve_table_column_role("GTİP İhracat") == "hs_code"
    assert resolve_table_column_role("MENŞE") == "origin"


def test_reconciler_extracts_turkish_efatura_markdown_line() -> None:
    """Markdown OCR should produce one canonical goods line and row evidence."""

    bundle = DocumentReconciler().reconcile_text(
        EFATURA_OCR,
        filename="e_faktura.pdf",
        source_type="ocr_verified",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    normalized = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={"e_faktura.pdf": DocumentType.COMMERCIAL_INVOICE},
        primary_goods_document="e_faktura.pdf",
    )

    assert [line.description for line in normalized.lines] == ["PVC INOVYN 267RD"]
    line = normalized.lines[0]
    assert line.quantity == pytest.approx(22500)
    assert line.unit == "KG"
    assert line.value == "20250.0 EUR"
    assert line.currency == "EUR"
    assert line.hs_code == "390410000019"  # Keep the source code for classifier review.
    assert line.origin_country == "BE"
    assert line.classification_evidence is not None
    assert [
        (code.code, code.normalized_code)
        for code in line.classification_evidence.document_hs_codes
    ] == [("390410000019", "390410000019")]

    fact_line = bundle.declaration_facts.goods.lines[0]
    assert {
        (fact.key, fact.value)
        for fact in fact_line.supporting_facts
    } >= {
        ("goods.supplier_material_code", "6105"),
        ("goods.document_hs_code", "390410000019"),
        ("goods.unit_price", "0.9000 EUR"),
    }
    assert bundle.declaration_facts.incoterms.incoterm is not None
    assert bundle.declaration_facts.incoterms.incoterm.value == "FCA"
    assert bundle.declaration_facts.incoterms.named_place is not None
    assert bundle.declaration_facts.incoterms.named_place.value == "ISTANBUL"


def test_layout_schema_extracts_turkish_efatura_repeated_description_columns() -> None:
    """Layout table extraction should join repeated e-Fatura description cells."""

    extraction = DocumentObjectExtractionAgent(
        enabled=False,
        repair_enabled=False,
    ).extract_from_layout_artifact(
        _efatura_layout_artifact(),
        filename="e_faktura.pdf",
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        source_type="synthetic_ocr_layout",
    )

    assert len(extraction.line_items) == 1
    item = extraction.line_items[0]
    assert item.description == "PVC INOVYN 267RD"
    assert item.quantity == pytest.approx(22500)
    assert item.unit == "KG"
    assert item.unit_price == pytest.approx(0.9)
    assert item.line_value == pytest.approx(20250)
    assert item.currency == "EUR"
    assert item.document_hs_code == "390410000019"
    assert _schema_value(extraction, "incoterm.code") == "FCA"
    assert _schema_value(extraction, "incoterm.named_place") == "ISTANBUL"


def _efatura_layout_artifact() -> OcrLayoutArtifact:
    """Return a minimal synthetic e-Fatura layout table."""

    headers = [
        "Malzeme / Hizmet Kodu",
        "Malzeme / Hizmet Açıklaması",
        "Malzeme / Hizmet Açıklaması",
        "Malzeme / Hizmet Açıklaması",
        "Miktar",
        "Birim",
        "Birim Fiyat",
        "Malzeme / Hizmet Tutarı",
        "Teslim Şartı",
        "Gönderim Şekli",
        "GTİP İhracat",
    ]
    row = [
        "6105",
        "PVC",
        "İNOVYİ",
        "267RD",
        "22.500 KG",
        "PX",
        "0.9000 EUR",
        "20.250,00 EUR",
        "FCA",
        "KARAYOLU",
        "390410000019",
    ]
    return OcrLayoutArtifact(
        document_id="ticket-332-efatura",
        provider="synthetic",
        source="synthetic_ocr_layout",
        normalized_text="\n".join(
            [
                "e-FATURA",
                " | ".join(headers),
                " | ".join(row),
                "MENŞE: BELÇİKA",
                "TESLİM,FCA İSTANBUL",
            ]
        ),
        confidence=0.96,
        pages=[
            OcrPageLayout(
                page_number=1,
                width=1600,
                height=1200,
                source_provider="synthetic",
                confidence=0.96,
                tables=[
                    OcrLayoutTable(
                        table_id="efatura-lines",
                        raw_provider_id="table-1",
                        bbox=OcrBoundingBox(x0=40, y0=120, x1=1560, y1=240),
                        confidence=0.96,
                        columns=[f"column_{index}" for index in range(len(headers))],
                        cells=[
                            *_table_row(row_index=0, values=headers, y0=120.0),
                            *_table_row(row_index=1, values=row, y0=168.0),
                        ],
                    )
                ],
            )
        ],
    )


def _table_row(
    *,
    row_index: int,
    values: list[str],
    y0: float,
) -> list[OcrTableCell]:
    """Build one synthetic OCR table row."""

    column_width = 132.0
    return [
        OcrTableCell(
            row_index=row_index,
            column_index=column_index,
            column_name=f"column_{column_index}",
            text=value,
            bbox=OcrBoundingBox(
                x0=40.0 + column_index * column_width,
                y0=y0,
                x1=40.0 + (column_index + 1) * column_width,
                y1=y0 + 34.0,
            ),
            confidence=0.96,
            page_number=1,
        )
        for column_index, value in enumerate(values)
    ]


def _schema_value(extraction: SchemaExtractionResult, key: str) -> object:
    """Return one selected schema value from fields or totals."""

    for value in [*extraction.fields, *extraction.totals]:
        if value.key == key:
            return value.value
    pytest.fail(f"Missing schema value for {key}.")
