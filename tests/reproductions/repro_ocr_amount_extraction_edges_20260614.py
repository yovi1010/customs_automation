"""Reproduce OCR amount extraction edge cases from June 2026 invoice samples."""

from __future__ import annotations

import asyncio
import json
import sys
from decimal import Decimal
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

import app.pages.batch.fasthtml_routes as batch_routes
from customs_assistant.batch.document_intelligence import DocumentReconciler, DocumentType
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)


AMAZON_TAX_FREE_INVOICE = """
Rechnung
Steuerfreie Lieferung - Vereinigtes Koenigreich Gesetzgebung VATA 1994, s.30
Rechnungsnummer GB5005TAY0NEJI
USt. %
Zwischensumme (ohne USt.)
USt.
0%
17,39 EUR
0,00 EUR
USt. Gesamt
17,39 EUR
0,00 EUR
Gesamtpreis
17,39 EUR
Zahlbetrag
17,39 EUR
Beschreibung
Menge
Stueckpreis (ohne USt.)
USt. %
Stueckpreis (inkl. USt.)
Zwischensumme (inkl. USt.)
STABILO - Permanent-Marker - Write-4-all - medium - 10er Pack - schwarz ASIN: B000TKHE8C 1 13,39 EUR 0% 13,39 EUR 13,39 EUR
Versandkosten 4,00 EUR 4,00 EUR 4,00 EUR
(1) Umsatzsteuer befreit
"""


AMAZON_WRAPPED_ITEM_INVOICE = """
Rechnung
Rechnungsdetails
Beschreibung Menge Stückpreis USt. % Stückpreis Zwischensumme
STABILO - Permanent-Marker - Write-4-all - medium - 10er Pack - schwarz
ASIN: B000TKHE8C 1 13,39 € 0% 13,39 € 13,39 €
Versandkosten 4,00 € 4,00 € 4,00 €
Gesamtpreis 17,39 €
USt. % Zwischensumme USt.
0% 17,39 € 0,00 €
USt. Gesamt 17,39 € 0,00 €
Zahlbetrag 17,39 €
"""


TURKISH_FREIGHT_INVOICE = """
FATURA / Invoice
AÇIKLAMA / DESCRIPTION TUTARI / AMOUNT $ / € / ₺
TR (ANTALYA / SVILENGRAD NAVLUN BEDELI 1.700.EURO
SVILENGRAD / BULGARISTAN NAVLUN BEDELI 675.EURO
YALNIZ / IKI BIN ÜÇ YÜZ YETMIŞ BEŞ EURO.
TOPLAM 2.375.EURO
"""


class TaxFreeWrongAmountProvider:
    """Provider that mimics bad LLM values observed in OCR review."""

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list | None = None,
    ) -> str:
        """Return deliberately unsafe tax and line item values."""

        assert json_mode is True
        return json.dumps(
            {
                "document_type": "commercial_invoice",
                "role": "primary_goods_invoice",
                "fields": [
                    {
                        "key": "currency.transaction_currency",
                        "value": "EUR",
                        "source_excerpt": "Gesamtpreis 17,39 EUR",
                        "confidence": 0.82,
                    }
                ],
                "totals": [
                    {
                        "key": "invoice.tax_amount",
                        "value": "17,39 EUR",
                        "source_excerpt": "USt. 0% 17,39 EUR 0,00 EUR",
                        "confidence": 0.82,
                    },
                    {
                        "key": "valuation.freight_amount",
                        "value": "17,39 EUR",
                        "source_excerpt": "Zahlbetrag 17,39 EUR",
                        "confidence": 0.82,
                    },
                    {
                        "key": "invoice.total_amount",
                        "value": "17,39 EUR",
                        "source_excerpt": "Gesamtpreis 17,39 EUR",
                        "confidence": 0.82,
                    },
                ],
                "line_items": [
                    {
                        "description": "STABILO - Permanent-Marker - Write-4-all - medium - 10er Pack - schwarz ASIN: B000TKHE8C",
                        "line_value": 4.0,
                        "currency": "EUR",
                        "source_excerpt": (
                            "STABILO - Permanent-Marker - Write-4-all - medium - 10er Pack - schwarz "
                            "ASIN: B000TKHE8C 1 13,39 EUR 0% 13,39 EUR 13,39 EUR\n"
                            "Versandkosten 4,00 EUR 4,00 EUR 4,00 EUR"
                        ),
                        "confidence": 0.78,
                    },
                    {
                        "description": "Versandkosten",
                        "line_value": 4.0,
                        "currency": "EUR",
                        "source_excerpt": "Versandkosten 4,00 EUR 4,00 EUR 4,00 EUR",
                        "confidence": 0.78,
                    },
                    {
                        "description": "STABILO - Permanent-Marker - Write-4-all - medium - 10er Pack - schwarz ASIN: B000TKHE8C",
                        "line_value": 13.39,
                        "currency": "EUR",
                        "source_excerpt": "STABILO - Permanent-Marker - Write-4-all - medium - 10er Pack - schwarz ASIN: B000TKHE8C 1 13,39 EUR 0% 13,39 EUR 13,39 EUR",
                        "confidence": 0.78,
                    },
                ],
                "alternatives": [],
                "source_notes": [],
                "confidence": 0.82,
            }
        )

    async def generate_with_image(
        self,
        prompt: str,
        image_base64: str,
        system: str | None = None,
        temperature: float = 0.1,
        json_mode: bool = False,
    ) -> str:
        """Prevent accidental image calls in the reproduction."""

        raise AssertionError("image calls are not used by the document object agent")


async def _assert_tax_free_invoice_edges_are_fixed() -> None:
    """Tax-free evidence and shipping rows should not contaminate goods/VAT."""

    base = DocumentReconciler().reconcile_text(
        "Rechnung\nRechnungsnummer GB5005TAY0NEJI\nGesamtpreis 17,39 EUR",
        filename="815_10dec_17_39_invoice.pdf",
    )
    bundle = await DocumentObjectExtractionAgent(
        llm_provider=TaxFreeWrongAmountProvider(),
        enabled=True,
        repair_enabled=False,
    ).enrich_bundle(
        ocr_text=AMAZON_TAX_FREE_INVOICE,
        base_bundle=base,
        filename="815_10dec_17_39_invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    tax_amount = bundle.declaration_facts.invoice.tax_amount
    assert tax_amount is None or tax_amount.value == "0,00 EUR"
    assert len(bundle.goods_candidates) == 1
    assert "STABILO" in bundle.goods_candidates[0].description
    assert bundle.goods_candidates[0].value == 13.39
    assert not any("Versandkosten" in candidate.description for candidate in bundle.goods_candidates)
    assert not any(fact.value == "17,39 EUR" for fact in bundle.valuation_evidence.freight_amounts)


def _assert_amount_parsing_edges_are_fixed() -> None:
    """OCR thousands and currency punctuation should keep full amount values."""

    reconciler = DocumentReconciler()
    assert reconciler._parse_decimal_amount("22.176") == 22176.0
    assert reconciler._parse_decimal_amount("1.700") == 1700.0
    assert reconciler._amount_text_from_line("NAVLUN BEDELI 1.700.EURO") == "1.700 EUR"
    assert batch_routes._decimal_from_text("22.176 EUR") == Decimal("22176")

    bundle = reconciler.reconcile_text(
        TURKISH_FREIGHT_INVOICE,
        filename="1_4.pdf",
        document_type_override=DocumentType.FREIGHT_INVOICE,
    )
    freight_values = {fact.value for fact in bundle.valuation_evidence.freight_amounts}
    assert bundle.valuation_evidence.freight_amounts[0].value == "2.375 EUR"
    assert "1.700 EUR" in freight_values
    assert "675 EUR" in freight_values


def _assert_wrapped_item_and_shipping_rows_are_fixed() -> None:
    """Wrapped product rows and shipping rows should not produce bad goods values."""

    bundle = DocumentReconciler().reconcile_text(
        AMAZON_WRAPPED_ITEM_INVOICE,
        filename="815_10dec_17_39_invoice.pdf",
    )
    goods_rows = [candidate for candidate in bundle.goods_candidates if "STABILO" in candidate.description]
    assert len(goods_rows) == 1
    assert goods_rows[0].value == 13.39
    assert "ASIN" in goods_rows[0].description
    assert not any(candidate.value == 4.0 for candidate in bundle.goods_candidates)
    assert not any("Gesamtpreis" in candidate.description for candidate in bundle.goods_candidates)
    assert "4,00 EUR" in {fact.value for fact in bundle.valuation_evidence.freight_amounts}


def main() -> None:
    """Run the reproduction assertions."""

    _assert_amount_parsing_edges_are_fixed()
    _assert_wrapped_item_and_shipping_rows_are_fixed()
    asyncio.run(_assert_tax_free_invoice_edges_are_fixed())


if __name__ == "__main__":
    main()
