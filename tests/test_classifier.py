"""
Tests for TARIC classifier.
"""

import pytest
from unittest.mock import MagicMock, patch
from customs_assistant.core.models import Item, ConfidenceLevel
from customs_assistant.classification.classifier import TARICClassifier
from customs_assistant.classification.context import ContextEngine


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


class TestClassifierParsing:
    """Test response parsing."""
    
    @patch("customs_assistant.classification.classifier.get_llm_provider")
    @patch("customs_assistant.classification.classifier.BTISearchEngine")
    @patch("customs_assistant.classification.classifier.ECJSearchEngine")
    @patch("customs_assistant.classification.classifier.TaricDutyService")
    @patch("customs_assistant.classification.classifier.ContextEngine")
    def test_parse_valid_json(self, mock_llm, mock_bti, mock_ecj, mock_duty, mock_context):
        """Should parse valid JSON response."""
        from unittest.mock import MagicMock, patch
        with patch('customs_assistant.classification.classifier.BTISearchEngine'), \
             patch('customs_assistant.classification.classifier.ECJSearchEngine'):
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
    
    @patch("customs_assistant.classification.classifier.get_llm_provider")
    @patch("customs_assistant.classification.classifier.BTISearchEngine")
    @patch("customs_assistant.classification.classifier.ECJSearchEngine")
    @patch("customs_assistant.classification.classifier.TaricDutyService")
    @patch("customs_assistant.classification.classifier.ContextEngine")
    def test_parse_clarification_request(self, mock_llm, mock_bti, mock_ecj, mock_duty, mock_context):
        """Should detect clarification request."""
        from unittest.mock import MagicMock, patch
        with patch('customs_assistant.classification.classifier.BTISearchEngine'), \
             patch('customs_assistant.classification.classifier.ECJSearchEngine'):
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
