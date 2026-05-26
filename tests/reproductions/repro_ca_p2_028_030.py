"""Reproduce CA-P2-028 through CA-P2-030 reconciliation/OCR edge cases."""

from __future__ import annotations

import json

from customs_assistant.batch.document_intelligence import (
    DocumentReconciler,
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
from customs_assistant.batch.ocr import DocumentExtractor


def _fact(
    key: str,
    value: object,
    source_document: str,
    category: DeclarationFactCategory = DeclarationFactCategory.INVOICE,
) -> DeclarationFact:
    """Build one declaration fact for reproduction checks."""

    return DeclarationFact(
        key=key,
        category=category,
        value=value,
        label=key,
        confidence=0.75,
        material=True,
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


def _assert_numeric_equivalence_does_not_conflict() -> None:
    result = merge_declaration_fact_candidates(
        "invoice.goods_value",
        [
            _fact("invoice.goods_value", "100 EUR", "invoice.pdf"),
            _fact("invoice.goods_value", "100.00 EUR", "packing.pdf"),
            _fact("invoice.goods_value", "1,000.00 EUR", "audit.pdf"),
        ],
        {
            "invoice.pdf": DocumentType.COMMERCIAL_INVOICE,
            "packing.pdf": DocumentType.PACKING_LIST,
            "audit.pdf": DocumentType.OTHER,
        },
    )

    assert result.conflict is not None, "The 1,000.00 value should still conflict with the selected 100 EUR."
    assert "invoice.pdf" in result.conflict.explanation
    assert "100 EUR" in result.conflict.explanation

    equivalent = merge_declaration_fact_candidates(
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
    assert equivalent.conflict is None, "Equivalent decimal values should not conflict."


def _assert_country_equivalence_does_not_conflict() -> None:
    result = merge_declaration_fact_candidates(
        "country.origin_country",
        [
            _fact(
                "country.origin_country",
                "DE",
                "invoice.pdf",
                DeclarationFactCategory.COUNTRY,
            ),
            _fact(
                "country.origin_country",
                "DEU",
                "eur1.pdf",
                DeclarationFactCategory.COUNTRY,
            ),
            _fact(
                "country.origin_country",
                "Germany",
                "packing.pdf",
                DeclarationFactCategory.COUNTRY,
            ),
        ],
        {
            "invoice.pdf": DocumentType.COMMERCIAL_INVOICE,
            "eur1.pdf": DocumentType.PROOF_OF_ORIGIN,
            "packing.pdf": DocumentType.PACKING_LIST,
        },
    )

    assert result.conflict is None, "DE, DEU, and Germany should normalize together."


def _assert_reordered_vehicle_line_extracts() -> None:
    bundle = DocumentReconciler().reconcile_text(
        """
        Търговска фактура
        Фактура № BG-VIN-1
        Описание VIN Година Марка Модел Сума
        1 3FA6P0LU4HR371331 2017 Ford Fusion Accidented Vehicle 2,100.00 CAD
        Invoice Total CAD 2,100.00
        """,
        filename="bg_vehicle_invoice.pdf",
    )

    assert bundle.goods_candidates
    assert bundle.goods_candidates[0].description == "Ford Fusion 2017 Accidented Vehicle"
    assert bundle.goods_candidates[0].value == 2100.0


def _assert_multiple_invoice_numbers_are_retained() -> None:
    bundle = DocumentReconciler().reconcile_text(
        """
        Commercial Invoice
        Invoice Number: CI-100
        Proforma No: PF-200
        Product Widgets
        Invoice Total 100 EUR
        """,
        filename="multiple_invoice_numbers.pdf",
    )

    assert bundle.declaration_facts.invoice.invoice_number is not None
    alternative_values = {
        str(fact.value) for fact in bundle.declaration_facts.alternatives if fact.key == "invoice.invoice_number"
    }
    assert "PF-200" in alternative_values


def _assert_balanced_ocr_json_parser() -> None:
    payload = (
        "First parse this: "
        + json.dumps(
            {
                "invoice_date": "2026-05-26",
                "items": [{"description": "Widget", "value": 100, "currency": "EUR"}],
            }
        )
        + " Ignore trailing diagnostics "
        + json.dumps({"provider": "diagnostic"})
    )

    data = DocumentExtractor()._parse_llm_json_response(payload)

    assert data["invoice_date"] == "2026-05-26"
    assert data["items"][0]["description"] == "Widget"


def main() -> None:
    """Run all reproduction checks."""

    checks = [
        _assert_numeric_equivalence_does_not_conflict,
        _assert_country_equivalence_does_not_conflict,
        _assert_reordered_vehicle_line_extracts,
        _assert_multiple_invoice_numbers_are_retained,
        _assert_balanced_ocr_json_parser,
    ]
    for check in checks:
        check()
    print("CA-P2-028/029/030 reproduction checks passed")


if __name__ == "__main__":
    main()
