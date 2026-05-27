# ruff: noqa: RUF001
"""Vehicle-line and Unicode hardening tests for document reconciliation."""

from __future__ import annotations

from customs_assistant.batch.document_intelligence import DocumentInput, DocumentReconciler
from customs_assistant.batch.text_normalization import normalize_ocr_text


def test_vehicle_line_extracts_when_vin_precedes_make_model() -> None:
    """VIN, year, make/model, and amount can appear in a different order."""

    bundle = DocumentReconciler().reconcile_text(
        """
        Commercial Invoice
        Invoice Number: VIN-100
        Description VIN Year Make Model Amount
        1 3FA6P0LU4HR371331 2017 Ford Fusion Accidented Vehicle 2,100.00 CAD
        Invoice Total CAD 2,100.00
        """,
        filename="vehicle_reordered.pdf",
    )

    assert len(bundle.goods_candidates) == 1
    candidate = bundle.goods_candidates[0]
    assert candidate.description == "Ford Fusion 2017 Accidented Vehicle"
    assert candidate.value == 2100.0
    assert candidate.currency == "CAD"


def test_bulgarian_vehicle_invoice_labels_do_not_block_extraction() -> None:
    """Bulgarian vehicle table labels still allow VIN-based extraction."""

    bundle = DocumentReconciler().reconcile_text(
        """
        Търговска фактура
        Фактура № BG-VIN-1
        Описание VIN Година Марка Модел Сума
        1 3FA6P0LU4HR371331 2017 Ford Fusion Употребяван автомобил 2,100.00 CAD
        Invoice Total CAD 2,100.00
        """,
        filename="bg_vehicle_invoice.pdf",
    )

    assert len(bundle.goods_candidates) == 1
    assert bundle.goods_candidates[0].description == ("Ford Fusion 2017 Употребяван автомобил")
    assert bundle.documents[0].document_type.value == "commercial_invoice"


def test_ocr_ambiguous_vin_character_does_not_drop_vehicle_line() -> None:
    """OCR-confused VIN characters should not hide itemized vehicle rows."""

    bundle = DocumentReconciler().reconcile_text(
        """
        Commercial Invoice
        Invoice Number: RA-E19061103
        N Make Model Year VIN Details Amount CAD
        1 Ford Fusion 2017 3FA6POLU4HR371331 Accidented Vehicle for Export 2,100.00
        2 Chevrolet Volt 2016 1G1RA6S53GU124758 Accidented Vehicle for Export 2,600.00
        3 Can-Am Maverick 2017 3JBPVAP22HJ000513 Accidented Vehicle for Export 1,900.00
        4 Jeep Wrangler 2015 1C4AJWAG9FL758474 Accidented Vehicle for Export 2,500.00
        Invoice Total, CAD 9,100.00
        """,
        filename="vehicle_ocr_vin.pdf",
    )

    assert [candidate.description for candidate in bundle.goods_candidates] == [
        "Ford Fusion 2017 Accidented Vehicle for Export",
        "Chevrolet Volt 2016 Accidented Vehicle for Export",
        "Can-Am Maverick 2017 Accidented Vehicle for Export",
        "Jeep Wrangler 2015 Accidented Vehicle for Export",
    ]
    assert [candidate.value for candidate in bundle.goods_candidates] == [
        2100.0,
        2600.0,
        1900.0,
        2500.0,
    ]


def test_invisible_unicode_no_longer_blocks_label_matching() -> None:
    """Zero-width and non-breaking characters are normalized before matching."""

    raw = (
        "Фактура\nНомер\u200b на фактура: BG-1001\nОписание\u200d: Пресни\u202fпортокали\nОбща\u200c сума: 100.00 EUR\n"
    )

    normalized = normalize_ocr_text(raw)
    bundle = DocumentReconciler().reconcile_text(raw, filename="unicode_invoice.pdf")

    assert "zero_width_space" in normalized.unicode_cleanup_applied
    assert "zero_width_joiner" in normalized.unicode_cleanup_applied
    assert "zero_width_non_joiner" in normalized.unicode_cleanup_applied
    assert bundle.declaration_facts.invoice.invoice_number is not None
    assert bundle.declaration_facts.invoice.invoice_number.value == "BG-1001"
    assert bundle.goods_candidates[0].description == "Пресни портокали"


def test_multiple_invoice_and_proforma_numbers_are_retained_as_alternatives() -> None:
    """Additional invoice/proforma numbers remain reviewable."""

    bundle = DocumentReconciler().reconcile_text(
        """
        Commercial Invoice
        Invoice Number: CI-100
        Proforma No: PF-200
        Product Widgets
        Invoice Total 100 EUR
        """,
        filename="multiple_numbers.pdf",
    )

    selected = bundle.declaration_facts.invoice.invoice_number
    alternatives = {
        str(fact.value) for fact in bundle.declaration_facts.alternatives if fact.key == "invoice.invoice_number"
    }

    assert selected is not None
    assert selected.value == "CI-100"
    assert selected.requires_confirmation is True
    assert "PF-200" in alternatives


def test_invoice_number_alternatives_survive_multi_document_merge() -> None:
    """Single-document alternatives are copied into shipment-level bundles."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="multiple_numbers.pdf",
                text="""
                Commercial Invoice
                Invoice Number: CI-100
                Proforma No: PF-200
                Product Widgets
                Invoice Total 100 EUR
                """,
                is_primary=True,
            )
        ]
    )

    alternatives = {
        str(fact.value) for fact in bundle.declaration_facts.alternatives if fact.key == "invoice.invoice_number"
    }

    assert "PF-200" in alternatives
