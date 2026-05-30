import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from customs_assistant.batch.document_intelligence import DocumentTriageClassifier
from customs_assistant.batch.models import UploadedInvoice
from customs_assistant.batch.ocr import DocumentExtractor
from customs_assistant.batch.valuation import BatchValuator
from customs_assistant.core.localization import (
    language_name,
    prompt_response_instruction,
)
from customs_assistant.origin.non_preferential_lite import determine_non_preferential_origin


ROOT = Path(__file__).resolve().parents[1]


def _flatten_keys(value: object, prefix: str = "") -> set[str]:
    """Return dot-separated leaf keys from a locale dictionary."""

    if not isinstance(value, dict):
        return {prefix.rstrip(".")}
    keys: set[str] = set()
    for key, child in value.items():
        keys.update(_flatten_keys(child, f"{prefix}{key}."))
    return keys


def test_english_and_bulgarian_locale_keys_match() -> None:
    """Bulgarian translations should stay in lockstep with English keys."""

    en_locale = json.loads((ROOT / "app" / "locales" / "en.json").read_text(encoding="utf-8"))
    bg_locale = json.loads((ROOT / "app" / "locales" / "bg.json").read_text(encoding="utf-8"))

    assert _flatten_keys(en_locale) == _flatten_keys(bg_locale)


def test_prompt_language_helper_preserves_schema_stability() -> None:
    """Prompt language instructions should translate prose without mutating schemas."""

    assert language_name("bg") == "Bulgarian"
    instruction = prompt_response_instruction("bg")

    assert "Respond in Bulgarian" in instruction
    assert "JSON keys" in instruction
    assert "enum values" in instruction


@pytest.mark.asyncio
async def test_document_triage_llm_prompt_includes_bulgarian_instruction() -> None:
    """Document triage fallback prompts should carry the selected UI language."""

    provider = AsyncMock()
    provider.generate = AsyncMock(
        return_value=json.dumps(
            {
                "document_type": "other",
                "role": "unknown",
                "confidence": 0.55,
                "evidence_snippets": ["ambiguous customs document"],
                "missing_signals": ["invoice lines"],
                "recommended_extraction_profile": "generic",
                "needs_human_review": True,
                "rationale": "Ambiguous document.",
            }
        )
    )
    classifier = DocumentTriageClassifier(provider=provider)

    await classifier.classify_document(
        "ambiguous customs document without clear invoice or transport signals",
        filename="unknown.pdf",
        language="bg",
    )

    call = provider.generate.await_args
    assert call is not None
    prompt = call.args[0]
    system = call.kwargs["system"]
    assert "Respond in Bulgarian" in prompt
    assert "Respond in Bulgarian" in system


@pytest.mark.asyncio
async def test_batch_ocr_extraction_prompt_includes_bulgarian_instruction() -> None:
    """Batch line-item OCR extraction should ask the LLM for Bulgarian prose fields."""

    provider = AsyncMock()
    provider.generate_with_image = AsyncMock(return_value='{"invoice_date": "", "items": []}')
    invoice = UploadedInvoice(
        filename="invoice.png",
        file_type="png",
        raw_content=b"image-bytes",
        language="bg",
    )

    with patch("customs_assistant.batch.ocr.get_llm_provider", return_value=provider):
        await DocumentExtractor().extract_items(invoice)

    call = provider.generate_with_image.await_args
    assert call is not None
    assert "Respond in Bulgarian" in call.args[0]


@pytest.mark.asyncio
async def test_supporting_context_prompt_includes_bulgarian_instruction() -> None:
    """Supporting-document context extraction should localize LLM-facing summaries."""

    provider = AsyncMock()
    provider.generate = AsyncMock(return_value="{}")

    with patch("customs_assistant.batch.valuation.get_llm_provider", return_value=provider):
        await BatchValuator().extract_supporting_context(
            "Certificate of origin and freight notes attached for the shipment.",
            language="bg",
        )

    call = provider.generate.await_args
    assert call is not None
    assert "Respond in Bulgarian" in call.args[0]


@pytest.mark.asyncio
async def test_non_preferential_origin_prompt_includes_bulgarian_instruction() -> None:
    """Non-preferential origin explanations should honor the workflow language."""

    provider = AsyncMock()
    provider.generate = AsyncMock(
        return_value=json.dumps(
            {
                "origin_country": "BG",
                "origin_country_name": "Bulgaria",
                "rule_applied": "Art. 60",
                "processing_assessment": "Substantial processing.",
                "is_substantial": True,
                "confidence": "medium",
                "confidence_reasoning": "Manufacturing details are sufficient.",
                "explanation": "Origin is Bulgaria.",
                "art_61_check": "Minimal operations were not identified.",
            }
        )
    )

    with patch("customs_assistant.origin.non_preferential_lite.get_llm_provider", return_value=provider):
        await determine_non_preferential_origin(
            product_description="Machined metal parts",
            hs_code="7326",
            manufacturing_description="Machining and finishing in Bulgaria.",
            language="bg",
        )

    call = provider.generate.await_args
    assert call is not None
    assert "Respond in Bulgarian" in call.kwargs["prompt"]
    assert "Respond in Bulgarian" in call.kwargs["system"]
