# ruff: noqa: RUF001
import json
import logging
import re
from decimal import Decimal

import pytest

from customs_assistant.batch.document_intelligence import (
    DeclarationFact,
    DeclarationFactCategory,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentReconciler,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    GoodsLineCandidate,
)
from customs_assistant.batch.document_intelligence.models import (
    ExtractionRunStatus,
    SchemaExtractionResult,
    SchemaFieldValue,
    SchemaLineItem,
    SchemaValidationIssue,
)
from customs_assistant.batch.document_intelligence.review_queue import build_review_queue
from customs_assistant.batch.document_intelligence.review_schemas import get_review_schema
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)
from customs_assistant.core.config import CustomsConfig
from customs_assistant.core.models import EvidenceFact, EvidenceProvenance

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


def test_candidate_exact_number_retains_printed_numeric_token() -> None:
    """Candidate normalization retains raw text beside its exact value."""

    exact = DocumentObjectExtractionAgent._candidate_exact_number_contract(
        "1 234,56",
        currency="EUR",
    )

    assert exact is not None
    assert exact.raw_token == "1 234,56"
    assert exact.canonical == "1234.56"
    assert exact.value == Decimal("1234.56")
    assert exact.currency == "EUR"


def test_candidate_zero_and_absent_costs_remain_distinct() -> None:
    """An evidenced zero cost is not normalized into a missing cost."""

    zero = DocumentObjectExtractionAgent._candidate_exact_number_contract(
        "0.00",
        currency="USD",
    )

    assert zero is not None and zero.value == Decimal("0.00")
    assert DocumentObjectExtractionAgent._candidate_exact_number_contract(None) is None
    assert DocumentObjectExtractionAgent._candidate_exact_number(None) is None

REPAIRABLE_INVOICE_OCR = INVOICE_OCR.replace(
    "Currency EUR",
    "Currency EUR\nДата на издаване PEN",
).replace(
    "Goods value 1200.00 EUR",
    "Goods value 1200.00 EUR\nGoods value 1500.00 EUR",
)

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
                field["value"] = "PEN"
                field["source_excerpt"] = "Дата на издаване PEN"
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


class LegacyWholePayloadRepairTrapProvider(SchemaInvoiceProvider):
    """Provider exposing any obsolete whole-payload repair call."""

    def __init__(self) -> None:
        self.calls = 0
        self.legacy_repair_calls = 0
        self._base_payload: dict[str, object] | None = None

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
        self.calls += 1
        if "Repair the schema extraction JSON" in prompt:
            self.legacy_repair_calls += 1
            if self._base_payload is None:
                raise AssertionError("legacy repair requested before initial extraction")
            payload = json.loads(json.dumps(self._base_payload))
            for field in payload["fields"]:
                if field["key"] == "invoice.invoice_number":
                    field["value"] = "2026-05-28"
                    field["source_excerpt"] = "Date 2026-05-28"
            return json.dumps(payload)

        payload = json.loads(
            await super().generate(prompt, system, temperature, max_tokens, json_mode, tools)
        )
        self._base_payload = json.loads(json.dumps(payload))
        payload["totals"][0]["value"] = "1500.00 EUR"
        payload["totals"][0]["source_excerpt"] = "Goods value 1500.00 EUR"
        return json.dumps(payload)


class CountingFieldVerifierProvider:
    """Mock provider used by verification-aware enrichment gate tests."""

    def __init__(self, *, dispute_line_value: bool = False) -> None:
        self.dispute_line_value = dispute_line_value
        self.calls = 0
        self.prompts: list[str] = []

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
        assert "Verify only these candidate customs-document fields" in prompt
        assert "Document schema:" in prompt
        self.calls += 1
        self.prompts.append(prompt)
        candidate_ids = re.findall(r'"candidate_id": "([^"]+)"', prompt)
        field_keys = re.findall(r'"field_key": "([^"]+)"', prompt)
        results = []
        for candidate_id, field_key in zip(candidate_ids, field_keys, strict=True):
            disputed = self.dispute_line_value and field_key == "goods.line_value"
            results.append(
                {
                    "candidate_id": candidate_id,
                    "field_key": field_key,
                    "verdict": "disputed" if disputed else "confirmed",
                    "verifier_value": "10,000 EUR" if disputed else None,
                    "evidence_excerpt": (
                        "Widget A net weight 10 kg line value 10,000 EUR"
                        if disputed
                        else "Widget A 1 pcs 1200.00 EUR"
                    ),
                    "reason": (
                        "The deterministic value is adjacent to kg; the visible money value is 10,000 EUR."
                        if disputed
                        else "The OCR supports the deterministic value."
                    ),
                    "confidence": 0.9,
                }
            )
        return json.dumps({"results": results})

    async def generate_with_image(
        self,
        prompt: str,
        image_base64: str,
        system: str | None = None,
        temperature: float = 0.1,
        json_mode: bool = False,
    ) -> str:
        raise AssertionError("image calls are not used by the material field verifier")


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
@pytest.mark.parametrize("invoice_first", [False, True])
async def test_schema_override_targets_selected_document_in_multi_document_bundle(
    invoice_first: bool,
) -> None:
    """Schema enrichment must not mutate the first supporting document."""

    certificate = DocumentRecord(
        filename="origin-certificate.pdf#pages=1",
        document_id="certificate-segment",
        segment_id="certificate-segment",
        document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
        role=DocumentRole.SUPPORTING_ORIGIN,
        confidence=0.94,
    )
    invoice = DocumentRecord(
        filename="commercial-invoice.pdf#pages=1",
        document_id="invoice-segment",
        segment_id="invoice-segment",
        document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE,
        confidence=0.91,
    )
    documents = [invoice, certificate] if invoice_first else [certificate, invoice]
    base = DocumentBundle(
        bundle_id="synthetic-multi-document-packet",
        documents=documents,
        primary_goods_document=invoice.filename,
        primary_goods_document_id=invoice.document_id,
    )

    enriched = await DocumentObjectExtractionAgent(enabled=False).enrich_bundle(
        ocr_text=INVOICE_OCR,
        base_bundle=base,
        filename=invoice.filename,
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    records = {record.document_id: record for record in enriched.documents}
    assert records[certificate.document_id].document_type == DocumentType.CERTIFICATE_OF_ORIGIN
    assert records[certificate.document_id].role == DocumentRole.SUPPORTING_ORIGIN
    assert records[invoice.document_id].document_type == DocumentType.COMMERCIAL_INVOICE
    assert records[invoice.document_id].role == DocumentRole.PRIMARY_GOODS_INVOICE
    assert sum(
        record.role == DocumentRole.PRIMARY_GOODS_INVOICE
        for record in enriched.documents
    ) == 1


@pytest.mark.asyncio
async def test_schema_override_fails_closed_when_multi_document_target_is_missing() -> None:
    """An unresolved multi-document target must not mutate bundle order position zero."""

    base = DocumentBundle(
        bundle_id="synthetic-unresolved-target",
        documents=[
            DocumentRecord(
                filename="origin-certificate.pdf#pages=1",
                document_id="certificate-segment",
                segment_id="certificate-segment",
                document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
                role=DocumentRole.SUPPORTING_ORIGIN,
                confidence=0.94,
            ),
            DocumentRecord(
                filename="packing-list.pdf#pages=1",
                document_id="packing-segment",
                segment_id="packing-segment",
                document_type=DocumentType.PACKING_LIST,
                role=DocumentRole.SUPPORTING_PACKING,
                confidence=0.9,
            ),
        ],
    )

    enriched = await DocumentObjectExtractionAgent(enabled=False).enrich_bundle(
        ocr_text=INVOICE_OCR,
        base_bundle=base,
        filename="missing-invoice.pdf#pages=1",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert enriched.documents == base.documents
    assert "schema_extraction_target_unresolved" in enriched.missing_information
    assert enriched.extraction_run_traces[-1].terminal_status == ExtractionRunStatus.NOT_CHECKED
    assert "target_document_unresolved" in enriched.extraction_run_traces[-1].issue_codes


@pytest.mark.asyncio
async def test_schema_trace_uses_conservative_finalized_result_status() -> None:
    """A promoted value payload cannot leave a falsely complete run trace."""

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

    assert len(bundle.schema_extraction_results) == 1
    assert len(bundle.extraction_run_traces) == 1
    result = bundle.schema_extraction_results[0]
    trace = bundle.extraction_run_traces[0]
    assert result.status == ExtractionRunStatus.NEEDS_REVIEW
    assert trace.terminal_status == result.status
    assert trace.run_id == result.run_id
    assert result.unresolved_keys


@pytest.mark.asyncio
async def test_enriched_schema_bundle_survives_json_round_trip() -> None:
    """Persisted value, coverage, row identity, and trace contracts reload together."""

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

    restored = DocumentBundle.model_validate_json(bundle.model_dump_json())

    assert restored == bundle
    assert restored.schema_extraction_results[0].content_sha256 == (
        bundle.schema_extraction_results[0].content_sha256
    )
    assert restored.schema_extraction_results[0].coverage.candidate_row_ids == (
        bundle.schema_extraction_results[0].coverage.candidate_row_ids
    )


def test_schema_line_provenance_allocates_blank_and_repeated_rows_uniquely() -> None:
    """Blank fallbacks and repeated visible rows receive distinct source identities."""

    ocr_text = "\nHeader\nRepeated goods 1 10\nRepeated goods 1 10"
    extraction = SchemaExtractionResult(
        line_items=[
            SchemaLineItem(),
            SchemaLineItem(
                description="Repeated goods",
                source_excerpt="Repeated goods 1 10",
            ),
            SchemaLineItem(
                description="Repeated goods",
                source_excerpt="Repeated goods 1 10",
            ),
        ]
    )
    agent = DocumentObjectExtractionAgent(enabled=False)
    agent._attach_extraction_provenance(
        extraction,
        filename="invoice.pdf",
        ocr_text=ocr_text,
    )

    assert [item.source_line_index for item in extraction.line_items] == [5, 3, 4]
    assert extraction.line_items[0].source_provenance[0].source_type == (
        "llm_extraction_sequence_fallback"
    )
    finalized = agent._finalize_schema_extraction_contract(
        extraction,
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        filename="invoice.pdf",
        ocr_text=ocr_text,
        document_id="doc-source-allocation",
    )

    candidate_ids = [item.candidate_id for item in finalized.line_items]
    source_row_ids = [item.source_row_id for item in finalized.row_inventory]
    assert len(candidate_ids) == len(set(candidate_ids)) == 3
    assert len(source_row_ids) == len(set(source_row_ids)) == 3
    assert "candidate_source_identity_missing" in finalized.coverage.unresolved_gap_codes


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
async def test_schema_material_verifier_disabled_preserves_complete_bundle_without_call() -> None:
    """Verifier config off keeps complete deterministic bundles on the old path."""

    provider = CountingFieldVerifierProvider()
    base = _complete_deterministic_invoice_bundle(
        line_value=1200.0,
        line_confidence=0.55,
        line_excerpt="Widget A 1 pcs 1200.00 EUR",
    )
    ocr_text = _complete_invoice_ocr_text("Widget A 1 pcs 1200.00 EUR")

    bundle = await DocumentObjectExtractionAgent(
        llm_provider=provider,
        enabled=True,
        repair_enabled=False,
        verify_material_fields=False,
    ).enrich_bundle(
        ocr_text=ocr_text,
        base_bundle=base,
        filename="invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert provider.calls == 0
    assert bundle.field_verifications == []
    assert bundle.goods_candidates[0].value == 1200.0


@pytest.mark.asyncio
async def test_schema_material_verifier_checks_high_confidence_commercial_invoice() -> None:
    """High-impact commercial invoice fields should be verified even at high confidence."""

    provider = CountingFieldVerifierProvider()
    base = _complete_deterministic_invoice_bundle(
        line_value=1200.0,
        line_confidence=0.95,
        line_excerpt="Widget A 1 pcs 1200.00 EUR",
    )
    ocr_text = _complete_invoice_ocr_text("Widget A 1 pcs 1200.00 EUR")

    bundle = await DocumentObjectExtractionAgent(
        llm_provider=provider,
        enabled=True,
        repair_enabled=False,
        verify_material_fields=True,
        always_verify_high_impact_fields=True,
        verification_confidence_threshold=0.82,
    ).enrich_bundle(
        ocr_text=ocr_text,
        base_bundle=base,
        filename="invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert provider.calls == 1
    assert '"field_key": "invoice.goods_value"' in provider.prompts[0]
    assert '"field_key": "invoice.total_amount"' in provider.prompts[0]
    assert '"field_key": "invoice.invoice_number"' in provider.prompts[0]
    assert '"field_key": "invoice.invoice_date"' in provider.prompts[0]
    assert '"field_key": "currency.transaction_currency"' in provider.prompts[0]
    assert '"field_key": "country.origin_country"' in provider.prompts[0]
    assert '"field_key": "goods.line_value"' in provider.prompts[0]
    assert '"field_key": "goods.unit_price"' in provider.prompts[0]
    assert '"field_key": "goods.quantity"' in provider.prompts[0]
    assert '"field_key": "goods.unit"' in provider.prompts[0]
    assert '"field_key": "goods.currency"' in provider.prompts[0]
    assert '"field_key": "party.seller"' not in provider.prompts[0]
    assert len(bundle.field_verifications) == 1
    assert all(
        result.verdict.value == "confirmed"
        for result in bundle.field_verifications[0].results
    )


@pytest.mark.asyncio
async def test_schema_material_verifier_default_preserves_high_confidence_skip() -> None:
    """High-confidence fields are not verified without explicit policy opt-in."""

    provider = CountingFieldVerifierProvider()
    base = _complete_deterministic_invoice_bundle(
        line_value=1200.0,
        line_confidence=0.95,
        line_excerpt="Widget A 1 pcs 1200.00 EUR",
    )
    ocr_text = _complete_invoice_ocr_text("Widget A 1 pcs 1200.00 EUR")

    bundle = await DocumentObjectExtractionAgent(
        llm_provider=provider,
        enabled=True,
        repair_enabled=False,
        verify_material_fields=True,
        verification_confidence_threshold=0.82,
    ).enrich_bundle(
        ocr_text=ocr_text,
        base_bundle=base,
        filename="invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert provider.calls == 0
    assert bundle.field_verifications == []


@pytest.mark.asyncio
async def test_schema_material_verifier_does_not_always_check_transport_document() -> None:
    """High-impact commercial invoice allowlist must not broaden CMR verification."""

    base = _complete_deterministic_invoice_bundle(
        line_value=1200.0,
        line_confidence=0.95,
        line_excerpt="Widget A 1 pcs 1200.00 EUR",
    )
    base.documents[0].document_type = DocumentType.CMR
    base.documents[0].role = DocumentRole.SUPPORTING_TRANSPORT
    ocr_text = _complete_invoice_ocr_text("Widget A 1 pcs 1200.00 EUR")

    candidates = DocumentObjectExtractionAgent(
        enabled=True,
        repair_enabled=False,
        verify_material_fields=True,
        verification_confidence_threshold=0.82,
    )._material_verification_candidates(
        base,
        schema=get_review_schema(DocumentType.CMR),
        ocr_text=ocr_text,
        filename="invoice.pdf",
    )

    assert candidates == []


@pytest.mark.asyncio
async def test_schema_material_verifier_runs_for_complete_low_confidence_bundle() -> None:
    """Low-confidence deterministic material fields trigger verifier when enabled."""

    provider = CountingFieldVerifierProvider()
    base = _complete_deterministic_invoice_bundle(
        line_value=1200.0,
        line_confidence=0.55,
        line_excerpt="Widget A 1 pcs 1200.00 EUR",
    )
    ocr_text = _complete_invoice_ocr_text("Widget A 1 pcs 1200.00 EUR")

    bundle = await DocumentObjectExtractionAgent(
        llm_provider=provider,
        enabled=True,
        repair_enabled=False,
        verify_material_fields=True,
        verification_confidence_threshold=0.82,
    ).enrich_bundle(
        ocr_text=ocr_text,
        base_bundle=base,
        filename="invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert provider.calls == 1
    assert "goods.line_value" in provider.prompts[0]
    assert len(bundle.field_verifications) == 1
    assert bundle.field_verifications[0].results[0].verdict.value == "confirmed"
    assert bundle.goods_candidates[0].value == 1200.0
    assert not any("Field verification" in item for item in bundle.missing_information)


@pytest.mark.asyncio
async def test_schema_material_verifier_runs_for_semantic_money_weight_issue(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Semantic money-vs-weight validation triggers verifier and review without overwrite."""

    caplog.set_level(
        logging.WARNING,
        logger="customs_assistant.batch.document_intelligence.structured_extraction",
    )
    provider = CountingFieldVerifierProvider(dispute_line_value=True)
    excerpt = "Widget A net weight 10 kg line value 10,000 EUR"
    base = _complete_deterministic_invoice_bundle(
        amount_text="10,000 EUR",
        line_value=10.0,
        line_confidence=0.95,
        line_excerpt=excerpt,
    )
    ocr_text = _complete_invoice_ocr_text(excerpt, amount_text="10,000 EUR")

    bundle = await DocumentObjectExtractionAgent(
        llm_provider=provider,
        enabled=True,
        repair_enabled=False,
        verify_material_fields=True,
        verification_confidence_threshold=0.82,
    ).enrich_bundle(
        ocr_text=ocr_text,
        base_bundle=base,
        filename="invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert provider.calls == 1
    assert bundle.goods_candidates[0].value == 10.0
    assert len(bundle.field_verifications) == 1
    result = next(
        result
        for result in bundle.field_verifications[0].results
        if result.field_key == "goods.line_value"
    )
    assert result.field_key == "goods.line_value"
    assert result.deterministic_value == 10.0
    assert result.verifier_value == "10,000 EUR"
    assert result.needs_human_review is True
    assert any("Field verification disputed" in item for item in bundle.missing_information)
    assert bundle.confirmation_requests[-1].field_key == "goods.line_value"
    assert bundle.confirmation_requests[-1].proposed_value == "10,000 EUR"
    queue = build_review_queue(field_verification_batches=bundle.field_verifications)
    assert any(
        item.issue_id.startswith("field_verification:invoice.pdf:goods.line_value:")
        for item in queue.items
    )
    assert not any(
        getattr(record, "event", "") == "document_object_agent.schema_validation_failed"
        for record in caplog.records
    )
    assert "10.0" not in caplog.text
    assert "10,000" not in caplog.text


@pytest.mark.asyncio
async def test_schema_material_verifier_runs_for_ocr_quality_warning() -> None:
    """OCR quality warnings trigger verification even for high-confidence material rows."""

    provider = CountingFieldVerifierProvider()
    base = _complete_deterministic_invoice_bundle(
        line_value=1200.0,
        line_confidence=0.95,
        line_excerpt="Widget A 1 pcs 1200.00 EUR",
        quality_warnings=["low_ocr_confidence_on_material_page"],
    )
    ocr_text = _complete_invoice_ocr_text("Widget A 1 pcs 1200.00 EUR")

    bundle = await DocumentObjectExtractionAgent(
        llm_provider=provider,
        enabled=True,
        repair_enabled=False,
        verify_material_fields=True,
        verification_confidence_threshold=0.82,
    ).enrich_bundle(
        ocr_text=ocr_text,
        base_bundle=base,
        filename="invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert provider.calls == 1
    assert any(
        result.field_key == "goods.line_value"
        for result in bundle.field_verifications[0].results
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
        "does not equal" in item
        for item in bundle.missing_information
    )


@pytest.mark.asyncio
async def test_schema_validation_rejects_invalid_currency_field() -> None:
    """Invalid typed values should not become selected facts."""

    text = INVOICE_OCR.replace("Currency EUR", "Дата на издаване PEN")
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
        "does not equal" in item
        for item in bundle.missing_information
    )
    assert any(
        fact.key == "invoice.tax_amount" and fact.value == "240.00 EUR"
        for fact in bundle.declaration_facts.alternatives
    )


def test_schema_agent_repair_max_attempts_defaults_to_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """The repair attempt cap preserves the previous one-pass default."""

    monkeypatch.delenv("CUSTOMS_SCHEMA_AGENT_REPAIR_MAX_ATTEMPTS", raising=False)

    assert CustomsConfig().schema_agent_repair_max_attempts == 1


@pytest.mark.asyncio
async def test_schema_agent_repair_max_attempts_zero_disables_repair() -> None:
    """A max attempt cap of zero leaves current validation issues for review."""

    provider = LegacyWholePayloadRepairTrapProvider()

    extraction = await DocumentObjectExtractionAgent(
        llm_provider=provider,
        enabled=True,
        repair_enabled=True,
        repair_max_attempts=0,
    ).extract(
        ocr_text=REPAIRABLE_INVOICE_OCR,
        filename="invoice.pdf",
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
    )

    assert extraction is not None
    assert provider.calls == 1
    assert provider.legacy_repair_calls == 0
    assert _has_issue(extraction, "does not equal")


def test_schema_agent_rejects_multiple_targeted_repair_attempts() -> None:
    """The current targeted-repair policy permits at most one attempt."""

    with pytest.raises(ValueError):
        DocumentObjectExtractionAgent(
            enabled=True,
            repair_enabled=True,
            repair_max_attempts=2,
        )


@pytest.mark.asyncio
async def test_direct_text_extraction_never_runs_legacy_whole_payload_repair() -> None:
    """Pre-identity text extraction keeps correct values and defers repair."""

    provider = LegacyWholePayloadRepairTrapProvider()

    extraction = await DocumentObjectExtractionAgent(
        llm_provider=provider,
        enabled=True,
        repair_enabled=True,
        repair_max_attempts=1,
    ).extract(
        ocr_text=REPAIRABLE_INVOICE_OCR,
        filename="invoice.pdf",
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
    )

    assert extraction is not None
    assert provider.calls == 1
    assert provider.legacy_repair_calls == 0
    assert next(
        field.value
        for field in extraction.fields
        if field.key == "invoice.invoice_number"
    ) == "INV-777"
    assert _has_issue(extraction, "does not equal")


def _has_issue(extraction: SchemaExtractionResult, message_fragment: str) -> bool:
    """Return whether a validation issue contains the expected message text."""

    return any(
        message_fragment in issue.message
        for issue in extraction.validation_issues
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


def test_schema_validation_flags_line_value_adjacent_to_kg() -> None:
    """Line item money fields should not accept weight values as customs value."""

    excerpt = "Widget A net weight 10 kg line value 10,000 EUR"
    valid, issues = _validate_line_item(
        SchemaLineItem(
            description="Widget A",
            line_value=10.0,
            source_excerpt=excerpt,
            confidence=0.81,
        ),
        ocr_text=f"Commercial invoice\n{excerpt}",
    )

    assert valid.line_items == []
    issue = _single_line_money_issue(issues)
    assert issue.severity == "review_required"
    assert issue.line_index == 1
    assert issue.source_excerpt == excerpt


def test_schema_validation_flags_unit_price_adjacent_to_kg() -> None:
    """Unit prices should also be checked for quantity/weight confusion."""

    excerpt = "Description: Widget A | Unit price: 10 kg | Line value: 100 EUR"
    valid, issues = _validate_line_item(
        SchemaLineItem(
            description="Widget A",
            unit_price=10.0,
            line_value=100.0,
            currency="EUR",
            source_excerpt=excerpt,
            confidence=0.81,
        ),
        ocr_text=f"Commercial invoice\n{excerpt}",
    )

    assert valid.line_items == []
    issue = _single_line_money_issue(issues)
    assert issue.field_key == "goods.unit_price"
    assert issue.line_index == 1


def test_schema_validation_flags_line_value_adjacent_to_net_weight() -> None:
    """A net-weight number without money evidence requires reviewer attention."""

    excerpt = "Widget A net weight: 10"
    valid, issues = _validate_line_item(
        SchemaLineItem(
            description="Widget A",
            line_value=10.0,
            source_excerpt=excerpt,
            confidence=0.81,
        ),
        ocr_text=f"Commercial invoice\n{excerpt}",
    )

    assert valid.line_items == []
    assert _single_line_money_issue(issues).line_index == 1


def test_schema_validation_flags_kgs_currency_when_context_is_weight() -> None:
    """KGS should be treated as kilograms when the row context says weight."""

    excerpt = "Widget A net weight 10 KGS"
    valid, issues = _validate_line_item(
        SchemaLineItem(
            description="Widget A",
            line_value=10.0,
            currency="KGS",
            source_excerpt=excerpt,
            confidence=0.81,
        ),
        ocr_text=f"Commercial invoice\n{excerpt}",
    )

    assert valid.line_items == []
    issue = _single_line_money_issue(issues)
    assert issue.field_key in {"goods.line_value", "goods.currency"}
    assert issue.severity == "review_required"


def test_schema_validation_accepts_eur_value_when_weight_is_also_present() -> None:
    """A row with both weight and money should keep the monetary EUR amount."""

    excerpt = "Widget A net weight 10 kg line value 10,000 EUR"
    valid, issues = _validate_line_item(
        SchemaLineItem(
            description="Widget A",
            quantity=10.0,
            unit="kg",
            line_value=10000.0,
            currency="EUR",
            source_excerpt=excerpt,
            confidence=0.81,
        ),
        ocr_text=f"Commercial invoice\n{excerpt}",
    )

    assert len(valid.line_items) == 1
    assert valid.line_items[0].line_value == 10000.0
    assert not _line_money_issues(issues)


def test_schema_validation_accepts_kgs_currency_with_clear_money_context() -> None:
    """Kyrgyzstani Som remains valid when the row has clear money context."""

    excerpt = "Widget A line value 10 KGS"
    valid, issues = _validate_line_item(
        SchemaLineItem(
            description="Widget A",
            line_value=10.0,
            currency="KGS",
            source_excerpt=excerpt,
            confidence=0.81,
        ),
        ocr_text=f"Commercial invoice\n{excerpt}",
    )

    assert len(valid.line_items) == 1
    assert valid.line_items[0].currency == "KGS"
    assert not _line_money_issues(issues)


def test_schema_validation_accepts_kgs_money_when_kgs_weight_is_also_present() -> None:
    """A KGS weight cue should not invalidate a separate KGS money value."""

    excerpt = "Description: Widget A | Gross weight: 10 KGS | Line value: 50 KGS"
    valid, issues = _validate_line_item(
        SchemaLineItem(
            description="Widget A",
            line_value=50.0,
            currency="KGS",
            source_excerpt=excerpt,
            confidence=0.81,
        ),
        ocr_text=f"Commercial invoice\n{excerpt}",
    )

    assert len(valid.line_items) == 1
    assert valid.line_items[0].line_value == 50.0
    assert valid.line_items[0].currency == "KGS"
    assert not _line_money_issues(issues)


def _complete_deterministic_invoice_bundle(
    *,
    line_value: float,
    line_confidence: float,
    line_excerpt: str,
    amount_text: str = "1200.00 EUR",
    unit_price: float | None = 1200.0,
    quality_warnings: list[str] | None = None,
) -> DocumentBundle:
    """Build a complete commercial-invoice bundle that should not need extraction."""

    bundle = DocumentBundle(
        documents=[
            DocumentRecord(
                filename="invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                confidence=0.95,
                quality_warnings=quality_warnings or [],
                quality_score=0.95,
            )
        ],
        primary_goods_document="invoice.pdf",
    )
    facts = bundle.declaration_facts
    facts.invoice.invoice_number = _deterministic_fact(
        "invoice.invoice_number",
        "INV-100",
    )
    facts.invoice.invoice_date = _deterministic_fact(
        "invoice.invoice_date",
        "2026-05-28",
    )
    facts.invoice.goods_value = _deterministic_fact(
        "invoice.goods_value",
        amount_text,
    )
    facts.invoice.tax_amount = _deterministic_fact(
        "invoice.tax_amount",
        "0.00 EUR",
        source_excerpt="VAT amount: 0.00 EUR",
    )
    facts.invoice.total_amount = _deterministic_fact(
        "invoice.total_amount",
        amount_text,
    )
    facts.parties.seller = _deterministic_fact("party.seller", "Exporter Ltd")
    facts.parties.buyer = _deterministic_fact("party.buyer", "Importer GmbH")
    facts.currencies.transaction_currency = _deterministic_fact(
        "currency.transaction_currency",
        "EUR",
    )
    facts.incoterms.incoterm = _deterministic_fact("incoterm.code", "FCA")
    facts.incoterms.named_place = _deterministic_fact(
        "incoterm.named_place",
        "Sofia",
    )
    facts.countries.origin_country = _deterministic_fact(
        "country.origin_country",
        "BG",
    )
    facts.alternatives.append(
        _deterministic_fact("invoice.discount_amount", "0.00 EUR")
    )
    provenance = EvidenceProvenance(
        source_document="invoice.pdf",
        source_type="deterministic_ocr",
        field_path="goods.line_value",
        excerpt=line_excerpt,
        confidence=line_confidence,
    )
    bundle.goods_candidates = [
        GoodsLineCandidate(
            description="Widget A",
            value=line_value,
            currency="EUR",
            quantity=1.0,
            unit="pcs",
            unit_price=unit_price,
            confidence=line_confidence,
            source_document_type=DocumentType.COMMERCIAL_INVOICE,
            provenance=[provenance],
        )
    ]
    bundle.valuation_evidence.freight_amounts = [
        EvidenceFact(
            key="valuation.freight_amount",
            value="100.00 EUR",
            confidence=0.95,
            material=True,
            provenance=[
                EvidenceProvenance(
                    source_document="invoice.pdf",
                    source_type="deterministic_ocr",
                    field_path="valuation.freight_amount",
                    excerpt="Freight 100.00 EUR",
                    confidence=0.95,
                )
            ],
        )
    ]
    bundle.valuation_evidence.insurance_amounts = [
        EvidenceFact(
            key="valuation.insurance_amount",
            value="0.00 EUR",
            confidence=0.95,
            material=True,
            provenance=[
                EvidenceProvenance(
                    source_document="invoice.pdf",
                    source_type="deterministic_ocr",
                    field_path="valuation.insurance_amount",
                    excerpt="Insurance 0.00 EUR",
                    confidence=0.95,
                )
            ],
        )
    ]
    return bundle


def _complete_invoice_ocr_text(
    line_excerpt: str,
    *,
    amount_text: str = "1200.00 EUR",
) -> str:
    """Return OCR text containing every deterministic source excerpt."""

    return f"""
Commercial invoice
invoice.invoice_number: INV-100
invoice.invoice_date: 2026-05-28
invoice.goods_value: {amount_text}
VAT amount: 0.00 EUR
invoice.total_amount: {amount_text}
party.seller: Exporter Ltd
party.buyer: Importer GmbH
currency.transaction_currency: EUR
incoterm.code: FCA
incoterm.named_place: Sofia
country.origin_country: BG
invoice.discount_amount: 0.00 EUR
Freight 100.00 EUR
Insurance 0.00 EUR
{line_excerpt}
"""


def _deterministic_fact(
    key: str,
    value: object,
    *,
    confidence: float = 0.95,
    source_excerpt: str | None = None,
) -> DeclarationFact:
    """Build a deterministic declaration fact with source provenance."""

    excerpt = source_excerpt or f"{key}: {value}"
    return DeclarationFact(
        key=key,
        category=_fact_category(key),
        value=value,
        label=key,
        confidence=confidence,
        material=True,
        anchors=[
            DeclarationSourceAnchor(
                source_document="invoice.pdf",
                source_type="deterministic_ocr",
                field_path=key,
                excerpt=excerpt,
                confidence=confidence,
            )
        ],
    )


def _fact_category(key: str) -> DeclarationFactCategory:
    """Return the declaration fact category for a test field key."""

    prefix = key.split(".", 1)[0]
    return {
        "invoice": DeclarationFactCategory.INVOICE,
        "party": DeclarationFactCategory.PARTY,
        "currency": DeclarationFactCategory.CURRENCY,
        "incoterm": DeclarationFactCategory.INCOTERM,
        "country": DeclarationFactCategory.COUNTRY,
        "valuation": DeclarationFactCategory.INVOICE,
    }.get(prefix, DeclarationFactCategory.GOODS)


def _validate_line_item(
    item: SchemaLineItem,
    *,
    ocr_text: str,
) -> tuple[SchemaExtractionResult, list[SchemaValidationIssue]]:
    """Run the schema validator for one synthetic commercial invoice row."""

    agent = DocumentObjectExtractionAgent(enabled=True, repair_enabled=False)
    return agent._validated_extraction(
        SchemaExtractionResult(
            document_type=DocumentType.COMMERCIAL_INVOICE,
            line_items=[item],
            confidence=0.81,
        ),
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        ocr_text=ocr_text,
        filename="invoice.pdf",
    )


def _line_money_issues(
    issues: list[SchemaValidationIssue],
) -> list[SchemaValidationIssue]:
    """Return money-vs-weight line-item validation issues."""

    return [
        issue
        for issue in issues
        if (
            issue.field_key in {"goods.line_value", "goods.unit_price", "goods.currency"}
            and (
                "quantity or weight" in issue.message
                or "kilograms" in issue.message
            )
        )
    ]


def _single_line_money_issue(
    issues: list[SchemaValidationIssue],
) -> SchemaValidationIssue:
    """Return the single money-vs-weight issue from a validation result."""

    money_issues = _line_money_issues(issues)
    assert len(money_issues) == 1
    return money_issues[0]
