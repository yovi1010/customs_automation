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

@pytest.mark.asyncio
async def test_identify_chapters_fallback_invalid_json():
    # Simulate LLM returning invalid data (not a list)
    with patch('customs_assistant.classification.context.get_llm_provider') as mock_get_provider:
        mock_provider = AsyncMock()
        mock_provider.generate_json.return_value = "not a list"
        mock_get_provider.return_value = mock_provider

        engine = ContextEngine()
        # We use get_classification_context which implements the fallback
        context = await engine.get_classification_context("stainless steel vacuum flask")

        # Since identify_chapters_via_llm returns None for invalid JSON,
        # get_classification_context should fall back to identify_likely_chapters.
        # "stainless steel vacuum flask" contains "steel", so it matches "72" and "73".
        assert context != ""

@pytest.mark.asyncio
async def test_identify_chapters_fallback_timeout():
    # Simulate LLM timeout/exception
    with patch('customs_assistant.classification.context.get_llm_provider') as mock_get_provider:
        mock_provider = AsyncMock()
        mock_provider.generate_json.side_effect = Exception("Timeout")
        mock_get_provider.return_value = mock_provider

        engine = ContextEngine()
        context = await engine.get_classification_context("stainless steel vacuum flask")

        assert context != ""
