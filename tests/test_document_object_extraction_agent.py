import json

import pytest

from customs_assistant.batch.document_intelligence import DocumentReconciler
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)


class FakeProvider:
    """Small async provider returning a fixed structured extraction."""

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
        assert "OCR text:" in prompt
        return json.dumps(
            {
                "document_type": "commercial_invoice",
                "role": "primary_goods_invoice",
                "invoice_number": "INV-777",
                "invoice_date": "2026-05-28",
                "seller": "Exporter Ltd",
                "buyer": "Importer GmbH",
                "currency": "EUR",
                "goods_value": "1200.00",
                "invoice_total": "1440.00 EUR",
                "line_items": [
                    {
                        "description": "Fresh oranges",
                        "quantity": 100.0,
                        "unit": "cartons",
                        "line_value": 1200.0,
                        "currency": "EUR",
                        "source_excerpt": "Fresh oranges 100 cartons 1200.00",
                        "confidence": 0.81,
                    }
                ],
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


@pytest.mark.asyncio
async def test_document_object_agent_enriches_sparse_invoice_bundle() -> None:
    """The agent should populate the existing canonical review object only."""

    base = DocumentReconciler().reconcile_text(
        "Invoice\nUnstructured goods table follows",
        filename="invoice.pdf",
        source_type="mistral_ocr",
    )

    bundle = await DocumentObjectExtractionAgent(
        llm_provider=FakeProvider(),
        enabled=True,
    ).enrich_bundle(
        ocr_text="Invoice\nUnstructured goods table follows",
        base_bundle=base,
        filename="invoice.pdf",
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
    assert facts.invoice.total_amount.value == "1440.00 EUR"
    assert len(bundle.goods_candidates) == 1
    assert bundle.goods_candidates[0].description == "Fresh oranges"
    assert bundle.goods_candidates[0].value == 1200.0
    assert bundle.goods_candidates[0].provenance[0].source_type == "llm_inferred"
