"""Regression tests for ticket #331 non-goods row suppression."""

from __future__ import annotations

import logging
import re

from customs_assistant.batch.declaration_export import (
    DeclarationFieldStatus,
    build_declaration_export_package,
)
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
from customs_assistant.core.money import normalize_monetary_currency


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
                source_document="commercial_invoice.pdf",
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


def _bundle_with_non_goods_rows() -> DeclarationFactBundle:
    return DeclarationFactBundle(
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
                _line("goods-005", "SUBTOTAL", row_number=5, value="20700.00", currency="EUR"),
                _line(
                    "goods-006",
                    "WE HEREBY CERTIFY THIS INVOICE TO BE TRUE AND CORRECT. TOTAL FCA",
                    row_number=6,
                    value="20700.00",
                    currency="EUR",
                ),
            ]
        )
    )


def test_non_goods_rows_are_suppressed_and_rerouted(
    caplog,
) -> None:
    """Only the product row becomes a declaration line; support rows become facts."""

    caplog.set_level(logging.WARNING, logger="customs_assistant.batch.declaration_lines")

    result = normalize_declaration_lines(
        _bundle_with_non_goods_rows(),
        source_document_types={"commercial_invoice.pdf": DocumentType.COMMERCIAL_INVOICE},
        primary_goods_document="commercial_invoice.pdf",
    )

    assert [line.description for line in result.lines] == ["PVC INOVYN 267RC"]
    assert result.lines[0].net_mass == "22.500 KGS"
    assert result.lines[0].gross_mass == "22.840 KGS"
    assert result.lines[0].package_count == "20"
    assert result.lines[0].package_type == "BIGBAGS"

    records = [
        record
        for record in caplog.records
        if getattr(record, "event", "") == "declaration_goods_line.suppressed"
    ]
    payloads = [vars(record) for record in records]

    assert {payload["reason"] for payload in payloads} == {
        "net_weight_row",
        "gross_weight_row",
        "package_only_row",
        "total_only_row",
        "footer_or_certification_text",
    }
    assert all(str(payload["source_document_id"]).startswith("doc_") for payload in payloads)
    assert all("source_document" not in payload for payload in payloads)
    assert {payload["line_index"] for payload in payloads} == {2, 3, 4, 5, 6}
    assert all(
        re.fullmatch(r"[a-f0-9]{64}", str(payload["source_excerpt_hash"]))
        for payload in payloads
    )


def test_monetary_currency_normalization_rejects_uom_tokens() -> None:
    """Mass, package, and count units must not be accepted as currencies."""

    assert normalize_monetary_currency("EUR") == "EUR"
    assert normalize_monetary_currency("Total 20700.00 EUR") == "EUR"
    for token in ("KGS", "KG", "KGM", "PCS", "PX", "BIGBAGS"):
        assert normalize_monetary_currency(token) is None


def test_mixed_product_weight_row_keeps_product_and_attaches_weight() -> None:
    """Inline gross weight should not pollute the goods description."""

    result = normalize_declaration_lines(
        DeclarationFactBundle(
            goods=GoodsDeclarationFacts(
                lines=[
                    _line(
                        "goods-001",
                        "PVC INOVYN 267RC gross weight 22.840 KGS",
                        row_number=1,
                        quantity="22.500",
                        unit="KGS",
                        value="20700.00 EUR",
                        currency="EUR",
                    )
                ]
            )
        )
    )

    assert [line.description for line in result.lines] == ["PVC INOVYN 267RC"]
    assert result.lines[0].gross_mass == "22.840 KGS"


def test_broker_export_rejects_uom_currency_at_final_boundary() -> None:
    """Declaration export must not serialize UOM tokens in currency fields."""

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
    assert currency_entry.status is DeclarationFieldStatus.MISSING
    assert "KGS" not in package.csv_text
