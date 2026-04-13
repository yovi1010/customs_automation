"""
Tests for TARIC classifier.
"""

import pytest
from unittest.mock import MagicMock, patch, AsyncMock
from customs_assistant.core.models import Item, ConfidenceLevel
from customs_assistant.classification.classifier import TARICClassifier
from customs_assistant.classification.context import ContextEngine


import asyncio

class TestContextEngine:
    """Test context retrieval."""
    
    def test_identify_chapters_meat(self):
        """Should identify Chapter 02 for meat products."""
        engine = ContextEngine()
        chapters = engine.identify_likely_chapters("frozen boneless beef cuts")
        assert "02" in chapters
    
    def test_identify_chapters_electronics(self):
        """Should identify Chapter 84/85 for electronics."""
        engine = ContextEngine()
        chapters = engine.identify_likely_chapters("laptop computer")
        assert "84" in chapters or "85" in chapters
    
    def test_identify_chapters_clothing(self):
        """Should identify Chapter 61/62 for clothing."""
        engine = ContextEngine()
        chapters = engine.identify_likely_chapters("cotton t-shirt")
        assert "61" in chapters or "62" in chapters

    @pytest.mark.asyncio
    async def test_identify_chapters_via_llm_vacuum_flask(self):
        mock_llm = MagicMock()
        mock_llm.generate = AsyncMock(return_value='["96"]')
        engine = ContextEngine(llm_provider=mock_llm)
        chapters = await engine.identify_chapters_via_llm("stainless steel vacuum flask")
        assert "96" in chapters

    @pytest.mark.asyncio
    async def test_identify_chapters_via_llm_beef(self):
        mock_llm = MagicMock()
        mock_llm.generate = AsyncMock(return_value='["02"]')
        engine = ContextEngine(llm_provider=mock_llm)
        chapters = await engine.identify_chapters_via_llm("fresh frozen beef cuts for retail")
        assert "02" in chapters
        assert "84" not in chapters
        assert "85" not in chapters

    @pytest.mark.asyncio
    async def test_identify_chapters_via_llm_clothing(self):
        mock_llm = MagicMock()
        mock_llm.generate = AsyncMock(return_value='["61", "62"]')
        engine = ContextEngine(llm_provider=mock_llm)
        chapters = await engine.identify_chapters_via_llm("cotton t-shirt printed")
        assert "61" in chapters or "62" in chapters
        assert "84" not in chapters
        assert "85" not in chapters

    @pytest.mark.asyncio
    async def test_identify_chapters_via_llm_battery(self):
        mock_llm = MagicMock()
        mock_llm.generate = AsyncMock(return_value='["85"]')
        engine = ContextEngine(llm_provider=mock_llm)
        chapters = await engine.identify_chapters_via_llm("lithium-ion battery pack for EV")
        assert "85" in chapters

    @pytest.mark.asyncio
    async def test_identify_chapters_via_llm_invalid_json(self):
        mock_llm = MagicMock()
        mock_llm.generate = AsyncMock(return_value="This is not JSON")
        engine = ContextEngine(llm_provider=mock_llm)
        # Should fallback to identify_likely_chapters which defaults to ["84", "85", "39", "73"] for unknown
        chapters = await engine.identify_chapters_via_llm("unknown product")
        assert "84" in chapters or len(chapters) > 0

    @pytest.mark.asyncio
    async def test_identify_chapters_via_llm_timeout(self):
        mock_llm = MagicMock()
        async def slow_generate(*args, **kwargs):
            await asyncio.sleep(4.0)
            return '["96"]'
        mock_llm.generate.side_effect = slow_generate
        engine = ContextEngine(llm_provider=mock_llm)
        chapters = await engine.identify_chapters_via_llm("unknown product")
        assert len(chapters) > 0


class TestClassifierParsing:
    """Test response parsing."""
    
    @patch("customs_assistant.classification.classifier.BTISearchEngine")
    @patch("customs_assistant.classification.classifier.ECJSearchEngine")
    def test_parse_valid_json(self, mock_ecj, mock_bti):
        """Should parse valid JSON response."""
        classifier = TARICClassifier(llm_provider=MagicMock())
        
        response = '''```json
{
    "taric_code": "0202305090",
    "description": "Frozen boneless beef",
    "confidence": "high",
    "reasoning": "Based on Chapter 2 notes...",
    "alternatives": [],
    "legal_notes_used": ["Chapter 2 Note 1"],
    "needs_clarification": false
}
```'''
        
        result = classifier._parse_response(response)
        
        assert result.taric_code == "0202305090"
        assert result.taric_code_formatted == "0202.30.50.90"
        assert result.confidence == ConfidenceLevel.HIGH
        assert not result.needs_clarification
    
    @patch("customs_assistant.classification.classifier.BTISearchEngine")
    @patch("customs_assistant.classification.classifier.ECJSearchEngine")
    def test_parse_clarification_request(self, mock_ecj, mock_bti):
        """Should detect clarification request."""
        classifier = TARICClassifier(llm_provider=MagicMock())
        
        response = '''```json
{
    "needs_clarification": true,
    "clarification_question": "Is the product fresh or frozen?",
    "clarification_reason": "The classification depends on preservation method"
}
```'''
        
        result = classifier._parse_response(response)
        
        assert result.needs_clarification
        assert "fresh or frozen" in result.clarification_question


@pytest.mark.asyncio
async def test_classifier_end_to_end():
    """Integration test for full classification (requires API key)."""
    pytest.skip("Requires API key - run manually")
    
    classifier = TARICClassifier()
    item = Item(description="frozen boneless beef cuts for retail sale")
    
    result = await classifier.classify(item)
    
    assert result.taric_code.startswith("0202")
    assert result.confidence in [ConfidenceLevel.HIGH, ConfidenceLevel.MEDIUM]
