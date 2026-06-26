"""Reproduce ticket #333 source-anchor validation failures."""

# ruff: noqa: E402, RUF001

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from customs_assistant.batch.document_intelligence import DocumentType, get_review_schema
from customs_assistant.batch.document_intelligence.models import (
    SchemaExtractionResult,
    SchemaFieldValue,
    SchemaLineItem,
)
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)

EFATURA_OCR = """
e-FATURA
| Malzeme / Hizmet Kodu | Malzeme / Hizmet Açıklaması | Miktar | Birim Fiyat | Malzeme / Hizmet Tutarı | Teslim Şartı | GTİP İhracat |
| --- | --- | --- | --- | --- | --- | --- |
| 6105 | PVC İNOVYİ 267RD | 22.500 KG | 0.9000 EUR | 20.250,00 EUR | FCA | 390410000019 |
TESLİM,FCA İSTANBUL
"""


def main() -> None:
    """Assert canonical source-anchor matching accepts visible values."""

    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)
    schema = get_review_schema(DocumentType.COMMERCIAL_INVOICE)
    extraction = SchemaExtractionResult(
        document_type=DocumentType.COMMERCIAL_INVOICE,
        fields=[
            SchemaFieldValue(
                key="incoterm.code",
                value="FCA",
                source_excerpt="Delivery term: FCA Istanbul",
                confidence=0.84,
            )
        ],
        line_items=[
            SchemaLineItem(
                description="PVC INOVYN 267RD",
                quantity=22500,
                unit="KG",
                unit_price=0.9,
                line_value=20250.0,
                currency="EUR",
                source_excerpt="PVC INOVYN 267RD 22,500 KG 20,250.00 EUR",
                confidence=0.84,
            )
        ],
        confidence=0.84,
    )

    valid, issues = agent._validated_extraction(
        extraction,
        schema=schema,
        ocr_text=EFATURA_OCR,
        filename="e_faktura.pdf",
    )

    assert not [issue for issue in issues if issue.field_key in {"incoterm.code", "goods.line_items"}]
    assert [field.key for field in valid.fields] == ["incoterm.code"]
    assert [item.description for item in valid.line_items] == ["PVC INOVYN 267RD"]

    freight_schema = get_review_schema(DocumentType.FREIGHT_INVOICE)
    freight_extraction = SchemaExtractionResult(
        document_type=DocumentType.FREIGHT_INVOICE,
        totals=[
            SchemaFieldValue(
                key="valuation.freight_amount",
                value="1250.00 EUR",
                source_excerpt="Total payable 1,250.00 EUR",
                confidence=0.82,
            )
        ],
        confidence=0.82,
    )
    valid_freight, freight_issues = agent._validated_extraction(
        freight_extraction,
        schema=freight_schema,
        ocr_text="Freight forwarding invoice\nTransport total 1,250.00 EUR",
        filename="freight_forwarding_inv.pdf",
    )
    assert not [issue for issue in freight_issues if issue.field_key == "valuation.freight_amount"]
    assert [total.key for total in valid_freight.totals] == ["valuation.freight_amount"]

    rejected, rejected_issues = agent._validated_extraction(
        freight_extraction,
        schema=freight_schema,
        ocr_text="Office address\nPostal code 1250 Sofia",
        filename="freight_forwarding_inv.pdf",
    )
    assert not rejected.totals
    assert any(issue.field_key == "valuation.freight_amount" for issue in rejected_issues)


if __name__ == "__main__":
    main()
