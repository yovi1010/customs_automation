"""Focused regression coverage for semantic packet reviewer wiring."""

from __future__ import annotations

import json

import pytest

from customs_assistant.batch.document_intelligence.packet_consistency import (
    PacketConsistencyStatus,
    SemanticPacketReviewer,
)
from tests.test_packet_consistency_review import _semantic_conflict_bundle


class RecordingSemanticProvider:
    """Mock semantic provider that records prompts without calling a live LLM."""

    def __init__(self, response: str) -> None:
        self.response = response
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
        """Record the semantic-review prompt and return a static JSON result."""

        self.prompt = prompt
        return self.response


@pytest.mark.asyncio
async def test_semantic_prompt_excludes_raw_ocr_source_excerpts() -> None:
    """Semantic reviewer input should contain references, not OCR excerpt text."""

    provider = RecordingSemanticProvider(json.dumps({"issues": []}))
    bundle = _semantic_conflict_bundle()
    raw_ocr = (
        "RAW_FULL_OCR_TEXT_BEGIN Acme Imports Ltd invoice INV-2026-000123 "
        "123 Main Street Sofia IBAN DE89370400440532013000 50000 EUR "
        "private invoice body RAW_FULL_OCR_TEXT_END"
    )
    line = bundle.declaration_facts.goods.lines[0]
    assert line.description is not None
    line.description.anchors[0].excerpt = raw_ocr

    report = await SemanticPacketReviewer(
        llm_provider=provider,
        enabled=True,
    ).review(bundle=bundle)

    assert report.status == PacketConsistencyStatus.READY
    assert "Finished electric control module" in provider.prompt
    assert "Loose resistors and capacitors" in provider.prompt
    assert "synthetic_invoice.pdf" in provider.prompt
    assert "RAW_FULL_OCR_TEXT_BEGIN" not in provider.prompt
    assert "RAW_FULL_OCR_TEXT_END" not in provider.prompt
    assert "Acme Imports" not in provider.prompt
    assert "INV-2026-000123" not in provider.prompt
    assert "Main Street" not in provider.prompt
    assert "DE89370400440532013000" not in provider.prompt
    assert "50000 EUR" not in provider.prompt
