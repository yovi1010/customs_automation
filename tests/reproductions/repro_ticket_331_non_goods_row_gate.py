"""Reproduce ticket #331 non-goods row promotion and UOM currency leakage."""

# ruff: noqa: E402

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from customs_assistant.batch.declaration_export import build_declaration_export_package
from customs_assistant.batch.declaration_lines import (
    NormalizedDeclarationLine,
    normalize_declaration_lines,
)
from customs_assistant.batch.document_intelligence import (
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationSourceAnchor,
    DocumentType,
    GoodsDeclarationFacts,
)


def _fact(key: str, value: str, *, line_id: str, row_number: int) -> DeclarationFact:
    """Create a sourced declaration fact for a synthetic invoice row."""

    return DeclarationFact(
        key=key,
        category=DeclarationFactCategory.GOODS,
        value=value,
        confidence=0.9,
        material=True,
        anchors=[
            DeclarationSourceAnchor(
                source_document="set5-commercial-invoice.pdf",
                field_path=key,
                excerpt=f"{line_id}: {value}",
                page_number=1,
                row_number=row_number,
                confidence=0.9,
            )
        ],
    )


def _line(
    line_id: str,
    description: str,
    *,
    row_number: int,
    quantity: str | None = None,
    unit: str | None = None,
    value: str | None = None,
    currency: str | None = None,
) -> DeclarationGoodsLine:
    """Create one synthetic declaration goods candidate."""

    return DeclarationGoodsLine(
        line_id=line_id,
        description=_fact("goods.description", description, line_id=line_id, row_number=row_number),
        quantity=(
            _fact("goods.quantity", quantity, line_id=line_id, row_number=row_number)
            if quantity is not None
            else None
        ),
        unit=(
            _fact("goods.unit", unit, line_id=line_id, row_number=row_number)
            if unit is not None
            else None
        ),
        value=(
            _fact("goods.value", value, line_id=line_id, row_number=row_number)
            if value is not None
            else None
        ),
        currency=(
            _fact("goods.currency", currency, line_id=line_id, row_number=row_number)
            if currency is not None
            else None
        ),
        source_document_type=DocumentType.COMMERCIAL_INVOICE,
    )


def main() -> None:
    """Assert the ticket #331 downstream contract."""

    bundle = DeclarationFactBundle(
        goods=GoodsDeclarationFacts(
            lines=[
                _line(
                    "goods-001",
                    "PVC INOVYN 267RC",
                    row_number=1,
                    quantity="22.500",
                    unit="KGS",
                    value="20700.00 EUR",
                    currency="EUR",
                ),
                _line("goods-002", "NET", row_number=2, quantity="22.500", unit="KGS"),
                _line("goods-003", "GROSS", row_number=3, quantity="22.840", unit="KGS"),
                _line("goods-004", "BIGBAGS", row_number=4, quantity="20", unit="PCS"),
                _line(
                    "goods-005",
                    "WE HEREBY CERTIFY THIS INVOICE TO BE TRUE AND CORRECT. TOTAL FCA",
                    row_number=5,
                    value="20700.00",
                    currency="EUR",
                ),
            ]
        )
    )

    result = normalize_declaration_lines(
        bundle,
        source_document_types={"set5-commercial-invoice.pdf": DocumentType.COMMERCIAL_INVOICE},
        primary_goods_document="set5-commercial-invoice.pdf",
    )

    assert [line.description for line in result.lines] == ["PVC INOVYN 267RC"]
    assert result.lines[0].net_mass == "22.500 KGS"
    assert result.lines[0].gross_mass == "22.840 KGS"
    assert result.lines[0].package_count == "20"
    assert result.lines[0].package_type == "BIGBAGS"

    package = build_declaration_export_package(
        declaration_id="ticket-331",
        lines=[
            NormalizedDeclarationLine(
                line_id="decl-line-001",
                source_line_id="goods-001",
                description="PVC INOVYN 267RC",
                value="20700.00",
                currency="KGS",
            )
        ],
    )
    currency_entry = next(entry for entry in package.field_map if entry.source_path == "line.currency")
    assert currency_entry.value is None
    assert "KGS" not in package.csv_text


if __name__ == "__main__":
    main()
