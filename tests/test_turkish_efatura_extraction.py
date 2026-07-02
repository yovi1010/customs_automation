# ruff: noqa: RUF001
"""Regression coverage for Turkish e-Fatura signal handling."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from customs_assistant.batch.document_intelligence import (
    DocumentRole,
    DocumentTriageClassifier,
    DocumentType,
)
from customs_assistant.batch.document_intelligence.review_schemas import get_review_schema
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)
from customs_assistant.batch.document_intelligence.table_columns import (
    resolve_table_column_role,
)
from customs_assistant.batch.language_detection import detect_document_languages
from customs_assistant.batch.ocr_quality import (
    OcrBoundingBox,
    OcrLayoutArtifact,
    OcrLayoutTable,
    OcrPageLayout,
    OcrTableCell,
)

if TYPE_CHECKING:
    from customs_assistant.batch.document_intelligence.models import SchemaExtractionResult


TURKISH_EFATURA_TEXT = """
e-FATURA
Fatura No: TR202600001
Fatura Tarihi: 15.06.2026
Senaryo: İhracat
Malzeme / Hizmet Kodu | Malzeme / Hizmet Açıklaması | Miktar | Birim | Birim Fiyat | Malzeme / Hizmet Tutarı | GTİP İhracat | Menşe
6105 | PVC İNOVYN 267RD | 22.500 KG | KG | 0,9200 EUR | 20.700,00 EUR | 390410000019 | BELÇİKA
Mal / Hizmet Toplam Tutarı 20.700,00 EUR
Ödenecek Tutarı 20.700,00 EUR
Teslim Şartı: FCA ISTANBUL
MENŞE: BELÇİKA: Döviz Kuru 37,12 Teslim / Bedel Ödeme Yeri ISTANBUL
"""


def test_turkish_language_detection_applies_tr_pack() -> None:
    """Turkish e-Fatura OCR labels should activate the Turkish signal pack."""

    context = detect_document_languages(TURKISH_EFATURA_TEXT)

    assert "tr" in context.applied_language_packs
    assert "en" in context.applied_language_packs


@pytest.mark.asyncio
async def test_turkish_efatura_triage_is_primary_commercial_invoice() -> None:
    """Turkish e-Fatura text should classify deterministically as goods invoice."""

    decision = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_document(
        TURKISH_EFATURA_TEXT,
        filename="turkish_efatura.pdf",
    )

    assert decision.document_type == DocumentType.COMMERCIAL_INVOICE
    assert decision.role == DocumentRole.PRIMARY_GOODS_INVOICE
    assert decision.confidence >= 0.84
    assert decision.needs_human_review is False
    assert "tr" in decision.applied_language_packs


def test_turkish_efatura_table_column_roles() -> None:
    """Turkish e-Fatura headers should map to goods table roles."""

    assert resolve_table_column_role("Miktar") == "quantity"
    assert resolve_table_column_role("Birim Fiyat") == "unit_price"
    assert resolve_table_column_role("Malzeme / Hizmet Tutarı") == "line_value"
    assert resolve_table_column_role("GTİP İhracat") == "hs_code"
    assert resolve_table_column_role("Gümrük Tarife İstatistik Pozisyonu") == "hs_code"
    assert resolve_table_column_role("Menşe") == "origin"


def test_turkish_efatura_layout_extracts_lines_totals_and_origin() -> None:
    """Layout extraction should capture Turkish invoice fields before LLM fallback."""

    extraction = DocumentObjectExtractionAgent(
        enabled=False,
        repair_enabled=False,
    ).extract_from_layout_artifact(
        _turkish_efatura_layout_artifact(),
        filename="turkish_efatura.pdf",
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        source_type="synthetic_ocr_layout",
    )

    assert len(extraction.line_items) == 1
    item = extraction.line_items[0]
    assert item.description == "PVC INOVYN 267RD"
    assert item.quantity == pytest.approx(22500)
    assert item.unit == "KG"
    assert item.unit_price == pytest.approx(0.92)
    assert item.line_value == pytest.approx(20700)
    assert item.currency == "EUR"
    assert item.document_hs_code == "390410000019"

    assert _schema_value(extraction, "invoice.invoice_number") == "TR202600001"
    assert _schema_value(extraction, "invoice.invoice_date") == "15.06.2026"
    assert _schema_value(extraction, "invoice.goods_value") == "20.700,00 EUR"
    assert _schema_value(extraction, "invoice.total_amount") == "20.700,00 EUR"
    assert _schema_value(extraction, "incoterm.code") == "FCA"
    assert _schema_value(extraction, "incoterm.named_place") == "ISTANBUL"
    assert _schema_value(extraction, "country.origin_country") == "BE"


def _turkish_efatura_layout_artifact() -> OcrLayoutArtifact:
    """Return a sanitized layout artifact for one Turkish e-Fatura."""

    headers = [
        "Sıra No",
        "Malzeme / Hizmet Kodu",
        "Malzeme / Hizmet Açıklaması",
        "Miktar",
        "Birim",
        "Birim Fiyat",
        "Malzeme / Hizmet Tutarı",
        "GTİP İhracat",
        "Menşe",
    ]
    row = [
        "1",
        "6105",
        "PVC İNOVYN 267RD",
        "22.500 KG",
        "KG",
        "0,9200 EUR",
        "20.700,00 EUR",
        "390410000019",
        "BELÇİKA",
    ]
    return OcrLayoutArtifact(
        document_id="ticket-403-efatura",
        provider="synthetic",
        source="synthetic_ocr_layout",
        normalized_text=TURKISH_EFATURA_TEXT,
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

    column_width = 150.0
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
