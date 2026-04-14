import asyncio
import pytest
from unittest.mock import AsyncMock, patch
from customs_assistant.classification.context import ContextEngine

@pytest.mark.asyncio
async def test_identify_chapters_via_llm_success():
    # Mock LLM provider to return a valid list of chapters
    with patch('customs_assistant.classification.context.get_llm_provider') as mock_get_provider:
        mock_provider = AsyncMock()
        mock_provider.generate_json.return_value = ["96", "73", "39"]
        mock_get_provider.return_value = mock_provider

        engine = ContextEngine()
        chapters = await engine.identify_chapters_via_llm("stainless steel vacuum flask", "stainless steel", "drinkware")

        assert chapters == ["96", "73", "39"]
        assert "96" in chapters

@pytest.mark.asyncio
async def test_identify_chapters_via_llm_beef():
    with patch('customs_assistant.classification.context.get_llm_provider') as mock_get_provider:
        mock_provider = AsyncMock()
        mock_provider.generate_json.return_value = ["02", "05"]
        mock_get_provider.return_value = mock_provider

        engine = ContextEngine()
        chapters = await engine.identify_chapters_via_llm("fresh frozen beef cuts for retail", None, None)

        assert "02" in chapters
        assert "84" not in chapters
        assert "85" not in chapters

@pytest.mark.asyncio
async def test_identify_chapters_via_llm_clothing():
    with patch('customs_assistant.classification.context.get_llm_provider') as mock_get_provider:
        mock_provider = AsyncMock()
        mock_provider.generate_json.return_value = ["61", "62"]
        mock_get_provider.return_value = mock_provider

        engine = ContextEngine()
        chapters = await engine.identify_chapters_via_llm("cotton t-shirt printed", None, None)

        assert any(c in chapters for c in ["61", "62"])
        assert "84" not in chapters
        assert "85" not in chapters

@pytest.mark.asyncio
async def test_identify_chapters_via_llm_battery():
    with patch('customs_assistant.classification.context.get_llm_provider') as mock_get_provider:
        mock_provider = AsyncMock()
        mock_provider.generate_json.return_value = ["85"]
        mock_get_provider.return_value = mock_provider

        engine = ContextEngine()
        chapters = await engine.identify_chapters_via_llm("lithium-ion battery pack for EV", None, None)

        assert "85" in chapters

_MINIMAL_HS_DATA = [
    {
        "roman_id": "XV",
        "title": "Base Metals",
        "legal_notes": "Base metals section notes.",
        "chapters": [
            {
                "number": "72",
                "title": "Iron and steel",
                "legal_notes": "Iron and steel chapter notes.",
                "explanatory_notes": "",
                "headings": []
            },
            {
                "number": "73",
                "title": "Articles of iron or steel",
                "legal_notes": "",
                "explanatory_notes": "",
                "headings": []
            }
        ]
    }
]


@pytest.mark.asyncio
async def test_identify_chapters_fallback_invalid_json():
    # Simulate LLM returning invalid data (not a list) — must fall back to keyword method.
    with patch('customs_assistant.classification.context.get_llm_provider') as mock_get_provider:
        mock_provider = AsyncMock()
        mock_provider.generate_json.return_value = "not a list"
        mock_get_provider.return_value = mock_provider

        engine = ContextEngine()
        # Inject minimal HS data so chapter context is non-empty on keyword fallback.
        # "stainless steel vacuum flask" contains "steel" → keyword fallback picks Ch 72/73.
        engine.hs_data = _MINIMAL_HS_DATA

        context = await engine.get_classification_context("stainless steel vacuum flask")

        # Keyword fallback identified steel chapters → context contains their notes.
        assert context != ""
        assert "iron and steel" in context.lower() or "Iron and steel" in context


@pytest.mark.asyncio
async def test_identify_chapters_fallback_timeout():
    # Simulate LLM timeout — must fall back to keyword method without crashing.
    with patch('customs_assistant.classification.context.get_llm_provider') as mock_get_provider:
        mock_provider = AsyncMock()
        mock_provider.generate_json.side_effect = Exception("Timeout")
        mock_get_provider.return_value = mock_provider

        engine = ContextEngine()
        engine.hs_data = _MINIMAL_HS_DATA

        context = await engine.get_classification_context("stainless steel vacuum flask")

        assert context != ""
