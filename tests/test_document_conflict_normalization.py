"""Tests for type-aware declaration conflict normalization."""

from __future__ import annotations

import time

from customs_assistant.batch.document_intelligence.conflicts import (
    normalize_country_code,
    normalize_currency_code,
    normalize_identifier,
    normalize_unit_code,
    parse_decimal_text,
)
from customs_assistant.batch.document_intelligence.merging import (
    merge_declaration_fact_candidates,
)
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactCategory,
    DeclarationSourceAnchor,
    DocumentType,
)


def _fact(
    key: str,
    value: object,
    source_document: str,
    category: DeclarationFactCategory = DeclarationFactCategory.INVOICE,
    *,
    material: bool = True,
) -> DeclarationFact:
    """Build one declaration fact for merge tests."""

    return DeclarationFact(
        key=key,
        category=category,
        value=value,
        label=key,
        confidence=0.75,
        material=material,
        anchors=[
            DeclarationSourceAnchor(
                source_document=source_document,
                field_path=key,
                excerpt=f"{key}: {value}",
                line_number=1,
                confidence=0.75,
            )
        ],
    )


def test_decimal_country_currency_and_identifier_normalizers() -> None:
    """Normalizers collapse equivalent display forms."""

    assert parse_decimal_text("100") == parse_decimal_text("100.00")
    assert parse_decimal_text("1,000.00") == parse_decimal_text("1000")
    assert parse_decimal_text("1.000,00") == parse_decimal_text("1000.00")
    assert normalize_country_code("DE") == "DE"
    assert normalize_country_code("DEU") == "DE"
    assert normalize_country_code("Germany") == "DE"
    assert normalize_currency_code("€") == "EUR"
    assert normalize_currency_code("euro") == "EUR"
    assert normalize_currency_code("EUR") == "EUR"
    assert normalize_unit_code("100 kilograms") == "KG"
    assert normalize_identifier("inv-001/2026") == normalize_identifier("INV 001.2026")


def test_equivalent_amounts_and_dates_do_not_conflict() -> None:
    """Decimal and date-equivalent source values merge without phantom conflicts."""

    amount = merge_declaration_fact_candidates(
        "invoice.goods_value",
        [
            _fact("invoice.goods_value", "100 EUR", "invoice.pdf"),
            _fact("invoice.goods_value", "100.00 EUR", "packing.pdf"),
        ],
        {
            "invoice.pdf": DocumentType.COMMERCIAL_INVOICE,
            "packing.pdf": DocumentType.PACKING_LIST,
        },
    )
    date = merge_declaration_fact_candidates(
        "invoice.invoice_date",
        [
            _fact("invoice.invoice_date", "2026-05-26", "invoice.pdf"),
            _fact("invoice.invoice_date", "26.05.2026", "packing.pdf"),
        ],
        {
            "invoice.pdf": DocumentType.COMMERCIAL_INVOICE,
            "packing.pdf": DocumentType.PACKING_LIST,
        },
    )

    assert amount.conflict is None
    assert date.conflict is None


def test_conflict_explanation_includes_values_and_source_filenames() -> None:
    """Conflicts show inline values and filenames for reviewer context."""

    result = merge_declaration_fact_candidates(
        "invoice.goods_value",
        [
            _fact("invoice.goods_value", "100 EUR", "invoice.pdf"),
            _fact("invoice.goods_value", "1,000.00 EUR", "packing.pdf"),
        ],
        {
            "invoice.pdf": DocumentType.COMMERCIAL_INVOICE,
            "packing.pdf": DocumentType.PACKING_LIST,
        },
    )

    assert result.conflict is not None
    assert result.conflict.values == ["100 EUR", "1,000.00 EUR"]
    assert "invoice.pdf: 100 EUR" in result.conflict.explanation
    assert "packing.pdf: 1,000.00 EUR" in result.conflict.explanation


def test_country_and_currency_equivalents_do_not_conflict() -> None:
    """ISO country/currency equivalents compare by normalized codes."""

    country = merge_declaration_fact_candidates(
        "country.origin_country",
        [
            _fact("country.origin_country", "DE", "invoice.pdf", DeclarationFactCategory.COUNTRY),
            _fact("country.origin_country", "DEU", "eur1.pdf", DeclarationFactCategory.COUNTRY),
            _fact("country.origin_country", "Germany", "packing.pdf", DeclarationFactCategory.COUNTRY),
        ],
        {
            "invoice.pdf": DocumentType.COMMERCIAL_INVOICE,
            "eur1.pdf": DocumentType.PROOF_OF_ORIGIN,
            "packing.pdf": DocumentType.PACKING_LIST,
        },
    )
    currency = merge_declaration_fact_candidates(
        "currency.transaction_currency",
        [
            _fact("currency.transaction_currency", "EUR", "invoice.pdf", DeclarationFactCategory.CURRENCY),
            _fact("currency.transaction_currency", "€", "packing.pdf", DeclarationFactCategory.CURRENCY),
        ],
        {
            "invoice.pdf": DocumentType.COMMERCIAL_INVOICE,
            "packing.pdf": DocumentType.PACKING_LIST,
        },
    )

    assert country.conflict is None
    assert currency.conflict is None


def test_named_place_unicode_whitespace_and_terminal_punctuation_do_not_conflict() -> None:
    """Benign display formatting must not create a named-place question."""

    result = merge_declaration_fact_candidates(
        "incoterm.named_place",
        [
            _fact("incoterm.named_place", "ISTANBUL", "invoice.pdf"),
            _fact("incoterm.named_place", "  Istanbul.\u00a0", "freight.pdf"),
        ],
        {
            "invoice.pdf": DocumentType.COMMERCIAL_INVOICE,
            "freight.pdf": DocumentType.FREIGHT_INVOICE,
        },
    )

    assert result.conflict is None


def test_quantity_units_remain_part_of_decimal_conflict_keys() -> None:
    """Numeric equivalence does not erase explicit quantity or weight units."""

    result = merge_declaration_fact_candidates(
        "package.gross_weight",
        [
            _fact(
                "package.gross_weight",
                "100 KG",
                "packing.pdf",
                DeclarationFactCategory.PACKAGE,
            ),
            _fact(
                "package.gross_weight",
                "100 LB",
                "invoice.pdf",
                DeclarationFactCategory.PACKAGE,
            ),
        ],
        {
            "packing.pdf": DocumentType.PACKING_LIST,
            "invoice.pdf": DocumentType.COMMERCIAL_INVOICE,
        },
    )

    assert result.conflict is not None
    assert result.conflict.values == ["100 KG", "100 LB"]

    quantity = merge_declaration_fact_candidates(
        "goods.goods-001.quantity",
        [
            _fact(
                "goods.goods-001.quantity",
                "100 PCS",
                "invoice.pdf",
                DeclarationFactCategory.GOODS,
            ),
            _fact(
                "goods.goods-001.quantity",
                "100 pieces",
                "packing.pdf",
                DeclarationFactCategory.GOODS,
            ),
        ],
        {
            "invoice.pdf": DocumentType.COMMERCIAL_INVOICE,
            "packing.pdf": DocumentType.PACKING_LIST,
        },
    )
    pounds = merge_declaration_fact_candidates(
        "package.gross_weight",
        [
            _fact(
                "package.gross_weight",
                "100 lbs",
                "invoice.pdf",
                DeclarationFactCategory.PACKAGE,
            ),
            _fact(
                "package.gross_weight",
                "100 pounds",
                "packing.pdf",
                DeclarationFactCategory.PACKAGE,
            ),
        ],
        {
            "invoice.pdf": DocumentType.COMMERCIAL_INVOICE,
            "packing.pdf": DocumentType.PACKING_LIST,
        },
    )

    assert quantity.conflict is None
    assert pounds.conflict is None


def test_empty_vs_present_material_field_creates_missing_data_disagreement() -> None:
    """Material empty values are surfaced instead of silently skipped."""

    result = merge_declaration_fact_candidates(
        "invoice.goods_value",
        [
            _fact("invoice.goods_value", "", "invoice.pdf"),
            _fact("invoice.goods_value", "100 EUR", "packing.pdf"),
        ],
        {
            "invoice.pdf": DocumentType.COMMERCIAL_INVOICE,
            "packing.pdf": DocumentType.PACKING_LIST,
        },
    )

    assert result.conflict is not None
    assert result.conflict.values == ["100 EUR", "<missing>"]
    assert "missing_data_disagreement" in result.conflict.explanation


def test_large_candidate_dedup_uses_set_backed_keys() -> None:
    """Large same-value candidate groups merge within a bounded time."""

    candidates = [
        _fact(
            "invoice.goods_value",
            "100.00 EUR" if index % 2 else "100 EUR",
            f"invoice-{index}.pdf",
        )
        for index in range(1500)
    ]
    source_types = {f"invoice-{index}.pdf": DocumentType.COMMERCIAL_INVOICE for index in range(1500)}

    started_at = time.perf_counter()
    result = merge_declaration_fact_candidates(
        "invoice.goods_value",
        candidates,
        source_types,
    )
    elapsed = time.perf_counter() - started_at

    assert result.conflict is None
    assert result.selected_fact is not None
    assert len(result.selected_fact.anchors) == 1500
    assert elapsed < 2.0
