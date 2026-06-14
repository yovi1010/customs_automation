import json

import pytest

from customs_assistant.batch.document_intelligence import (
    DocumentReconciler,
    DocumentType,
)
from customs_assistant.batch.document_intelligence.models import (
    SchemaExtractionResult,
    SchemaFieldValue,
)
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)
from customs_assistant.batch.document_intelligence.review_schemas import get_review_schema


INVOICE_OCR = """
Invoice INV-777
Date 2026-05-28
Seller Exporter Ltd
Buyer Importer GmbH
Currency EUR
Goods value 1200.00 EUR
Invoice total 1200.00 EUR
Fresh oranges 100 cartons 1200.00 EUR
"""

TURKISH_INVOICE_OCR = """
e-FATURA
SAYIN
OGL Food Trade GmbH
Lohstrasse 25 b
85445 Oberding / Schwaig
Mal Hizmet Toplam Tutarı 22.176,00EUR
Toplam İskonto 0,00EUR
Hesaplanan KDV (%0) 0,00EUR
Vergiler Dahil Toplam Tutar 22.176,00EUR
Ödenecek Tutar 22.176,00EUR
"""

AMAZON_TAX_FREE_OCR = """
Rechnung
Steuerfreie Lieferung - Vereinigtes Koenigreich Gesetzgebung VATA 1994, s.30
Rechnungsnummer GB5005TAY0NEJI
USt. 0% 17,39 EUR 0,00 EUR
Gesamtpreis 17,39 EUR
Zahlbetrag 17,39 EUR
Beschreibung Menge Stückpreis Zwischensumme
STABILO - Permanent-Marker - Write-4-all - medium - 10er Pack - schwarz ASIN: B000TKHE8C 1 13,39 EUR 0% 13,39 EUR 13,39 EUR
Versandkosten 4,00 EUR 4,00 EUR 4,00 EUR
(1) Umsatzsteuer befreit
"""


class SchemaInvoiceProvider:
    """Small async provider returning a fixed schema extraction."""

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list | None = None,
    ) -> str:
        assert json_mode is True
        assert "Document schema:" in prompt
        assert "invoice.invoice_number" in prompt
        return json.dumps(
            {
                "document_type": "commercial_invoice",
                "role": "primary_goods_invoice",
                "fields": [
                    {
                        "key": "invoice.invoice_number",
                        "value": "INV-777",
                        "source_excerpt": "Invoice INV-777",
                        "confidence": 0.82,
                    },
                    {
                        "key": "invoice.invoice_date",
                        "value": "2026-05-28",
                        "source_excerpt": "Date 2026-05-28",
                        "confidence": 0.82,
                    },
                    {
                        "key": "party.seller",
                        "value": "Exporter Ltd",
                        "source_excerpt": "Seller Exporter Ltd",
                        "confidence": 0.82,
                    },
                    {
                        "key": "party.buyer",
                        "value": "Importer GmbH",
                        "source_excerpt": "Buyer Importer GmbH",
                        "confidence": 0.82,
                    },
                    {
                        "key": "currency.transaction_currency",
                        "value": "EUR",
                        "source_excerpt": "Currency EUR",
                        "confidence": 0.82,
                    },
                ],
                "totals": [
                    {
                        "key": "invoice.goods_value",
                        "value": "1200.00 EUR",
                        "source_excerpt": "Goods value 1200.00 EUR",
                        "confidence": 0.82,
                    },
                    {
                        "key": "invoice.total_amount",
                        "value": "1200.00 EUR",
                        "source_excerpt": "Invoice total 1200.00 EUR",
                        "confidence": 0.82,
                    },
                ],
                "line_items": [
                    {
                        "description": "Fresh oranges",
                        "quantity": 100.0,
                        "unit": "cartons",
                        "line_value": 1200.0,
                        "currency": "EUR",
                        "source_excerpt": "Fresh oranges 100 cartons 1200.00 EUR",
                        "confidence": 0.81,
                    }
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
        raise AssertionError("image calls are not used by the document object agent")


class BadExcerptProvider(SchemaInvoiceProvider):
    """Provider whose material field excerpt cannot be found in OCR text."""

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list | None = None,
    ) -> str:
        payload = json.loads(await super().generate(prompt, system, temperature, max_tokens, json_mode, tools))
        payload["fields"][0]["source_excerpt"] = "Not in source"
        return json.dumps(payload)


class FreightProvider:
    """Provider returning freight-only supporting document facts."""

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list | None = None,
    ) -> str:
        assert "freight_invoice" in prompt
        return json.dumps(
            {
                "document_type": "freight_invoice",
                "role": "supporting_transport",
                "fields": [
                    {
                        "key": "invoice.invoice_number",
                        "value": "F-100",
                        "source_excerpt": "Freight invoice F-100",
                        "confidence": 0.8,
                    }
                ],
                "totals": [
                    {
                        "key": "valuation.freight_amount",
                        "value": "1850.00 EUR",
                        "source_excerpt": "Freight 1850.00 EUR",
                        "confidence": 0.8,
                    }
                ],
                "line_items": [
                    {
                        "description": "Citrus fruit",
                        "line_value": 1850.0,
                        "currency": "EUR",
                        "source_excerpt": "Citrus fruit Freight 1850.00 EUR",
                        "confidence": 0.8,
                    }
                ],
                "alternatives": [],
                "source_notes": [],
                "confidence": 0.8,
            }
        )


class TaxFreeWrongAmountProvider(SchemaInvoiceProvider):
    """Provider returning unsafe tax and line-item values."""

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list | None = None,
    ) -> str:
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
                        "source_excerpt": "STABILO - Permanent-Marker - Write-4-all - medium - 10er Pack - schwarz ASIN: B000TKHE8C 1 13,39 EUR 0% 13,39 EUR 13,39 EUR",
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


class BrokenTotalsProvider(SchemaInvoiceProvider):
    """Provider returning schema values with mismatched line and invoice totals."""

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list | None = None,
    ) -> str:
        payload = json.loads(await super().generate(prompt, system, temperature, max_tokens, json_mode, tools))
        payload["totals"][0]["value"] = "1500.00 EUR"
        payload["totals"][0]["source_excerpt"] = "Goods value 1500.00 EUR"
        return json.dumps(payload)


class InvalidCurrencyProvider(SchemaInvoiceProvider):
    """Provider returning a currency that should fail schema validation."""

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list | None = None,
    ) -> str:
        payload = json.loads(await super().generate(prompt, system, temperature, max_tokens, json_mode, tools))
        for field in payload["fields"]:
            if field["key"] == "currency.transaction_currency":
                field["value"] = "euro"
                field["source_excerpt"] = "Currency euro"
        return json.dumps(payload)


class TaxInclusiveProvider(SchemaInvoiceProvider):
    """Provider returning a tax-inclusive invoice without a goods subtotal field."""

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list | None = None,
    ) -> str:
        payload = json.loads(await super().generate(prompt, system, temperature, max_tokens, json_mode, tools))
        payload["totals"] = [
            {
                "key": "invoice.tax_amount",
                "value": "240.00 EUR",
                "source_excerpt": "VAT 240.00 EUR",
                "confidence": 0.82,
            },
            {
                "key": "invoice.total_amount",
                "value": "1440.00 EUR",
                "source_excerpt": "Invoice total 1440.00 EUR",
                "confidence": 0.82,
            },
        ]
        return json.dumps(payload)


@pytest.mark.asyncio
async def test_document_object_agent_enriches_sparse_invoice_bundle() -> None:
    """The schema agent should populate the canonical review object only."""

    base = DocumentReconciler().reconcile_text(
        "Invoice\nUnstructured goods table follows",
        filename="invoice.pdf",
        source_type="mistral_ocr",
    )

    bundle = await DocumentObjectExtractionAgent(
        llm_provider=SchemaInvoiceProvider(),
        enabled=True,
        repair_enabled=False,
    ).enrich_bundle(
        ocr_text=INVOICE_OCR,
        base_bundle=base,
        filename="invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    facts = bundle.declaration_facts
    assert facts.invoice.invoice_number is not None
    assert facts.invoice.invoice_number.value == "INV-777"
    assert facts.parties.seller is not None
    assert facts.parties.seller.value == "Exporter Ltd"
    assert facts.parties.buyer is not None
    assert facts.parties.buyer.value == "Importer GmbH"
    assert facts.invoice.goods_value is not None
    assert facts.invoice.goods_value.value == "1200.00 EUR"
    assert facts.invoice.total_amount is not None
    assert facts.invoice.total_amount.value == "1200.00 EUR"
    assert len(bundle.goods_candidates) == 1
    assert bundle.goods_candidates[0].description == "Fresh oranges"
    assert bundle.goods_candidates[0].value == 1200.0
    assert bundle.goods_candidates[0].provenance[0].source_type == "llm_inferred"


@pytest.mark.asyncio
async def test_schema_agent_tags_llm_extraction_provenance() -> None:
    """Schema extraction payloads keep source provenance for each LLM field."""

    extraction = await DocumentObjectExtractionAgent(
        llm_provider=SchemaInvoiceProvider(),
        enabled=True,
        repair_enabled=False,
    ).extract(
        ocr_text=INVOICE_OCR,
        filename="invoice.pdf",
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        language="en",
    )

    assert extraction is not None
    assert extraction.source_provenance
    assert extraction.source_provenance[0].source_type == "llm_extraction"
    assert extraction.fields[0].source_provenance[0].field_path == "invoice.invoice_number"
    assert extraction.line_items[0].source_provenance[0].field_path == "line_items[1]"
    assert extraction.decision_id.startswith("schema-extraction-")
    assert extraction.model_provider
    assert extraction.model_id
    assert len(extraction.prompt_sha) == 12
    assert extraction.taric_version


@pytest.mark.asyncio
async def test_schema_agent_rejects_selected_field_without_source_excerpt_match() -> None:
    """Material fields need source evidence before becoming selected facts."""

    base = DocumentReconciler().reconcile_text("Invoice", filename="invoice.pdf")

    bundle = await DocumentObjectExtractionAgent(
        llm_provider=BadExcerptProvider(),
        enabled=True,
        repair_enabled=False,
    ).enrich_bundle(
        ocr_text=INVOICE_OCR,
        base_bundle=base,
        filename="invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert bundle.declaration_facts.invoice.invoice_number is None
    assert any(
        fact.key == "invoice.invoice_number" and fact.value == "INV-777"
        for fact in bundle.declaration_facts.alternatives
    )
    assert any(
        "Source excerpt was not found" in item
        for item in bundle.missing_information
    )


@pytest.mark.asyncio
async def test_schema_agent_does_not_create_goods_lines_for_freight_schema() -> None:
    """Supporting freight schemas capture freight but ignore agent goods lines."""

    text = "Freight invoice F-100\nCitrus fruit Freight 1850.00 EUR"
    base = DocumentReconciler().reconcile_text(text, filename="freight.pdf")

    bundle = await DocumentObjectExtractionAgent(
        llm_provider=FreightProvider(),
        enabled=True,
        repair_enabled=False,
    ).enrich_bundle(
        ocr_text=text,
        base_bundle=base,
        filename="freight.pdf",
        document_type_override=DocumentType.FREIGHT_INVOICE,
    )

    assert bundle.documents[0].document_type == DocumentType.FREIGHT_INVOICE
    assert bundle.valuation_evidence.freight_amounts
    assert not [
        candidate
        for candidate in bundle.goods_candidates
        if candidate.provenance and candidate.provenance[0].source_type == "llm_inferred"
    ]


@pytest.mark.asyncio
async def test_schema_agent_rejects_tax_free_vat_and_shipping_goods_lines() -> None:
    """Tax-exempt invoices should not use totals as VAT or shipping as goods."""

    base = DocumentReconciler().reconcile_text(
        AMAZON_TAX_FREE_OCR,
        filename="815_10dec_17_39_invoice.pdf",
    )

    bundle = await DocumentObjectExtractionAgent(
        llm_provider=TaxFreeWrongAmountProvider(),
        enabled=True,
        repair_enabled=False,
    ).enrich_bundle(
        ocr_text=AMAZON_TAX_FREE_OCR,
        base_bundle=base,
        filename="815_10dec_17_39_invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert bundle.declaration_facts.invoice.tax_amount is not None
    assert bundle.declaration_facts.invoice.tax_amount.value == "0,00 EUR"
    assert len(bundle.goods_candidates) == 1
    assert "STABILO" in bundle.goods_candidates[0].description
    assert bundle.goods_candidates[0].value == 13.39
    assert not any("Versandkosten" in candidate.description for candidate in bundle.goods_candidates)


@pytest.mark.asyncio
async def test_schema_agent_rejects_invoice_total_as_commercial_invoice_freight() -> None:
    """Commercial invoice totals should not become freight without freight context."""

    base = DocumentReconciler().reconcile_text(
        "Rechnung\nRechnungsnummer GB5005TAY0NEJI\nGesamtpreis 17,39 EUR",
        filename="815_10dec_17_39_invoice.pdf",
    )

    bundle = await DocumentObjectExtractionAgent(
        llm_provider=TaxFreeWrongAmountProvider(),
        enabled=True,
        repair_enabled=False,
    ).enrich_bundle(
        ocr_text=AMAZON_TAX_FREE_OCR,
        base_bundle=base,
        filename="815_10dec_17_39_invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert not any(fact.value == "17,39 EUR" for fact in bundle.valuation_evidence.freight_amounts)
    assert any(
        "Freight amount requires" in item
        for item in bundle.missing_information
    )


@pytest.mark.asyncio
async def test_schema_agent_does_not_overwrite_deterministic_facts() -> None:
    """Deterministic values stay selected; agent values become alternatives."""

    base = DocumentReconciler().reconcile_text(
        "Invoice Number : EXISTING-1\nInvoice total 1200.00 EUR",
        filename="invoice.pdf",
    )

    bundle = await DocumentObjectExtractionAgent(
        llm_provider=SchemaInvoiceProvider(),
        enabled=True,
        repair_enabled=False,
    ).enrich_bundle(
        ocr_text=INVOICE_OCR,
        base_bundle=base,
        filename="invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert bundle.declaration_facts.invoice.invoice_number is not None
    assert bundle.declaration_facts.invoice.invoice_number.value == "EXISTING-1"
    assert any(
        fact.key == "invoice.invoice_number" and fact.value == "INV-777"
        for fact in bundle.declaration_facts.alternatives
    )


@pytest.mark.asyncio
async def test_schema_validation_reports_broken_invoice_totals() -> None:
    """Broken arithmetic should become a review issue before UI rendering."""

    text = INVOICE_OCR.replace("Goods value 1200.00 EUR", "Goods value 1500.00 EUR")
    base = DocumentReconciler().reconcile_text("Invoice", filename="invoice.pdf")

    bundle = await DocumentObjectExtractionAgent(
        llm_provider=BrokenTotalsProvider(),
        enabled=True,
        repair_enabled=False,
    ).enrich_bundle(
        ocr_text=text,
        base_bundle=base,
        filename="invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert any(
        "Line item total does not match" in item
        for item in bundle.missing_information
    )


@pytest.mark.asyncio
async def test_schema_validation_rejects_invalid_currency_field() -> None:
    """Invalid typed values should not become selected facts."""

    text = INVOICE_OCR.replace("Currency EUR", "Currency euro")
    base = DocumentReconciler().reconcile_text("Invoice", filename="invoice.pdf")

    bundle = await DocumentObjectExtractionAgent(
        llm_provider=InvalidCurrencyProvider(),
        enabled=True,
        repair_enabled=False,
    ).enrich_bundle(
        ocr_text=text,
        base_bundle=base,
        filename="invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert bundle.declaration_facts.currencies.transaction_currency is None
    assert any("valid currency" in item for item in bundle.missing_information)


@pytest.mark.asyncio
async def test_schema_validation_accepts_tax_inclusive_invoice_total() -> None:
    """Tax-inclusive payable totals should not produce a false arithmetic issue."""

    text = INVOICE_OCR.replace(
        "Goods value 1200.00 EUR\nInvoice total 1200.00 EUR",
        "VAT 240.00 EUR\nInvoice total 1440.00 EUR",
    )
    base = DocumentReconciler().reconcile_text("Invoice", filename="invoice.pdf")

    bundle = await DocumentObjectExtractionAgent(
        llm_provider=TaxInclusiveProvider(),
        enabled=True,
        repair_enabled=False,
    ).enrich_bundle(
        ocr_text=text,
        base_bundle=base,
        filename="invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert not any(
        "Line item total does not match" in item
        for item in bundle.missing_information
    )
    assert any(
        fact.key == "invoice.tax_amount" and fact.value == "240.00 EUR"
        for fact in bundle.declaration_facts.alternatives
    )


def test_schema_validation_rejects_postcode_as_tax_amount() -> None:
    """Address postcodes should not be normalized into tax amounts."""

    base = DocumentReconciler().reconcile_text(TURKISH_INVOICE_OCR, filename="1_4.pdf")
    extraction = SchemaExtractionResult(
        document_type=DocumentType.COMMERCIAL_INVOICE,
        totals=[
            SchemaFieldValue(
                key="invoice.tax_amount",
                value="85445",
                source_excerpt="85445 Oberding / Schwaig",
                confidence=0.86,
            )
        ],
        confidence=0.86,
    )

    bundle = DocumentObjectExtractionAgent(enabled=True, repair_enabled=False).apply_extraction(
        base_bundle=base,
        extraction=extraction,
        filename="1_4.pdf",
        source_type="llm_inferred",
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        ocr_text=TURKISH_INVOICE_OCR,
    )

    assert bundle.declaration_facts.invoice.tax_amount is not None
    assert bundle.declaration_facts.invoice.tax_amount.value == "0,00 EUR"
    assert not any(
        fact.key == "invoice.tax_amount" and str(fact.value).startswith("85445")
        for fact in bundle.declaration_facts.alternatives
    )
