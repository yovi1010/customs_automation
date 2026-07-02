"""Focused regression coverage for material field verifier ticket behavior."""

from __future__ import annotations

import json
import re

import pytest

from customs_assistant.batch.document_intelligence import MaterialFieldVerifier
from customs_assistant.batch.document_intelligence.models import SchemaLineItem
from customs_assistant.batch.document_intelligence.review_schemas import get_review_schema
from customs_assistant.batch.document_intelligence.triage import DocumentType


class ConfirmingLineItemVerifierProvider:
    """Mock verifier that confirms every candidate it receives."""

    def __init__(self) -> None:
        self.prompt = ""

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list[object] | None = None,
    ) -> str:
        """Return one confirmed result per verifier candidate."""

        self.prompt = prompt
        candidate_ids = re.findall(r'"candidate_id": "([^"]+)"', prompt)
        field_keys = re.findall(r'"field_key": "([^"]+)"', prompt)
        return json.dumps(
            {
                "results": [
                    {
                        "candidate_id": candidate_id,
                        "field_key": field_key,
                        "verdict": "confirmed",
                        "verifier_value": None,
                        "evidence_excerpt": "22.500 KG 0,9200 EUR 20.700,00 EUR",
                        "reason": "The bounded OCR supports the candidate.",
                        "confidence": 0.95,
                    }
                    for candidate_id, field_key in zip(
                        candidate_ids,
                        field_keys,
                        strict=True,
                    )
                ]
            }
        )


@pytest.mark.asyncio
async def test_high_impact_unit_price_is_a_verifier_candidate() -> None:
    """Commercial invoice high-impact line fields include unit price."""

    provider = ConfirmingLineItemVerifierProvider()

    batch = await MaterialFieldVerifier(llm_provider=provider).verify(
        ocr_text="Commercial invoice\n22.500 KG 0,9200 EUR 20.700,00 EUR",
        filename="invoice.pdf",
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        candidates=[
            SchemaLineItem(
                description="PVC INOVYN 267RD",
                quantity=22500.0,
                unit="KG",
                unit_price=0.92,
                line_value=20700.0,
                currency="EUR",
                source_excerpt="22.500 KG 0,9200 EUR 20.700,00 EUR",
                confidence=0.97,
            )
        ],
    )

    field_keys = {result.field_key for result in batch.results}
    assert {
        "goods.quantity",
        "goods.unit",
        "goods.unit_price",
        "goods.line_value",
        "goods.currency",
    }.issubset(field_keys)
    assert '"field_key": "goods.unit_price"' in provider.prompt
    assert batch.review_issues == []
