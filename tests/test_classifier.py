"""
Tests for TARIC classifier.
"""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from customs_assistant.classification.classifier import TARICClassifier
from customs_assistant.classification.context import (
    NO_CHAPTER_IDENTIFIED_MARKER,
    ClassificationContextText,
    ContextEngine,
)
from customs_assistant.core.models import ConfidenceLevel, Item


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

    def test_keyword_fallback_uses_word_boundaries(self):
        """German 'verzinkt' must not match the English keyword 'ink' (Chapter 32)."""
        engine = ContextEngine()
        assert engine.identify_likely_chapters("Schraubenmutter M8 verzinkt") == []
        assert "32" not in engine.identify_likely_chapters("Ersatzteile fuer Pumpen")
        assert "97" not in engine.identify_likely_chapters("Artikel 4711 spare parts")

    def test_keyword_fallback_has_no_default_chapter_set(self):
        """Unknown descriptions return an empty list instead of [84, 85, 39, 73]."""
        engine = ContextEngine()
        assert engine.identify_likely_chapters("spare parts") == []
        assert engine.identify_likely_chapters("") == []

    def test_keyword_fallback_still_matches_plurals(self):
        engine = ContextEngine()
        assert "39" in engine.identify_likely_chapters("plastics granules")
        assert "84" in engine.identify_likely_chapters("automatic machines")

    @pytest.mark.asyncio
    async def test_no_chapter_identified_marks_context_not_checked(self):
        """When LLM pre-pass fails and keywords match nothing, the prompt says so explicitly."""
        engine = ContextEngine()
        engine.hs_data = [
            {"roman_id": "XV", "title": "Base metals", "legal_notes": "Section XV notes.", "chapters": []},
        ]
        engine.identify_chapters_via_llm = AsyncMock(return_value=None)

        context = await engine.get_classification_context("Schraubenmutter M8 verzinkt")

        assert isinstance(context, ClassificationContextText)
        assert context.chapter_source == "none"
        assert context.chapters == []
        assert context.startswith(NO_CHAPTER_IDENTIFIED_MARKER)
        assert "Section XV notes." in context

    @pytest.mark.asyncio
    async def test_llm_identified_chapters_are_reported(self):
        engine = ContextEngine()
        engine.hs_data = [
            {
                "roman_id": "XVI",
                "title": "Machinery",
                "legal_notes": "Section XVI notes.",
                "chapters": [
                    {"number": "84", "title": "Machinery", "legal_notes": "Ch84 notes.", "explanatory_notes": "", "headings": []},
                ],
            },
        ]
        engine.identify_chapters_via_llm = AsyncMock(return_value=["84"])

        context = await engine.get_classification_context("hydraulic pump")

        assert context.chapter_source == "llm"
        assert context.chapters == ["84"]
        assert context.included_chapters == ["84"]
        assert context.omitted_chapters == []
        assert NO_CHAPTER_IDENTIFIED_MARKER not in context
        assert "## Chapter 84" in context


def _llm_json(code: str, confidence: str = "high") -> str:
    return json.dumps(
        {
            "taric_code": code,
            "description": "Fixture description",
            "confidence": confidence,
            "reasoning": "Fixture reasoning",
            "alternatives": [],
            "legal_notes_used": [],
            "needs_clarification": False,
        }
    )


def _build_wired_classifier(llm_response: str, context: str | ClassificationContextText) -> TARICClassifier:
    """Return a classifier whose external engines are stubbed and whose LLM records prompts."""

    llm = MagicMock()
    llm.generate = AsyncMock(return_value=llm_response)
    bti_engine = MagicMock()
    bti_engine.search_by_product.return_value = []
    bti_engine.search_by_code.return_value = []
    bti_engine.filter_active_decisions.side_effect = lambda decisions: decisions
    bti_engine.filter_code_compatible_decisions.side_effect = lambda decisions, *_args, **_kwargs: decisions
    bti_engine.corpus_version.return_value = "bti-fixture"
    ecj_engine = MagicMock()
    ecj_engine.search_pre_classification = AsyncMock(return_value=[])
    ecj_engine.search = AsyncMock(return_value=[])
    ecj_engine.filter_display_rulings.side_effect = lambda rulings: rulings
    ecj_engine.corpus_version.return_value = "ecj-fixture"
    with (
        patch("customs_assistant.classification.classifier.BTISearchEngine", return_value=bti_engine),
        patch("customs_assistant.classification.classifier.ECJSearchEngine", return_value=ecj_engine),
        patch("customs_assistant.classification.classifier.TaricDutyService") as duty_service_cls,
    ):
        duty_service_cls.return_value.check_declarable = AsyncMock(return_value=True)
        duty_service_cls.return_value.check_exists = AsyncMock(return_value=True)
        duty_service_cls.return_value.get_valid_children = AsyncMock(return_value=[])
        duty_service_cls.return_value.get_regulatory_warnings = MagicMock(return_value=[])
        classifier = TARICClassifier(llm_provider=llm)
    classifier.context_engine.get_classification_context = AsyncMock(return_value=context)
    classifier.context_engine.cn_data = {
        "8481": [{"codes": "8481", "note": "Taps, cocks, valves and similar appliances for pipes."}],
        "84818099": [{"codes": "84818099", "note": "Other valves: this subheading covers ball valves."}],
    }
    return classifier


class TestClassifyContextWiring:
    """Prompt-level wiring of CN notes, chapter diagnostics, and the context hash."""

    @pytest.mark.asyncio
    async def test_cn_notes_added_for_document_supplied_heading_only(self):
        from customs_assistant.costs.per_decision_estimator import decision_cache

        decision_cache.clear()
        with_code = _build_wired_classifier(_llm_json("8481809900"), "## Chapter 84")
        result = await with_code.classify(Item(description="brass ball valve DN25", taric_code="84818099"))
        prompt = with_code.llm.generate.call_args.kwargs["prompt"]
        assert "# CN Explanatory Notes (candidate headings)" in prompt
        assert "ball valves" in prompt
        assert result.debug_metadata["legal_context"]["cn_notes_included"] is True

        decision_cache.clear()
        without_code = _build_wired_classifier(_llm_json("8481809900"), "## Chapter 84")
        result = await without_code.classify(Item(description="brass ball valve DN25 (no code)"))
        prompt = without_code.llm.generate.call_args.kwargs["prompt"]
        assert "# CN Explanatory Notes (candidate headings)" not in prompt
        assert result.debug_metadata["legal_context"]["cn_notes_included"] is False

    @pytest.mark.asyncio
    async def test_dossier_candidate_codes_feed_cn_notes(self):
        from customs_assistant.costs.per_decision_estimator import decision_cache

        decision_cache.clear()
        classifier = _build_wired_classifier(_llm_json("8481809900"), "## Chapter 84")
        await classifier.classify(
            Item(description="valve assembly for compressors", candidate_codes=["8481.80.99", "8414"])
        )
        prompt = classifier.llm.generate.call_args.kwargs["prompt"]
        assert "**8481**: Taps, cocks, valves" in prompt

    @pytest.mark.asyncio
    async def test_not_checked_chapter_caps_confidence_and_records_metadata(self):
        from customs_assistant.costs.per_decision_estimator import decision_cache

        decision_cache.clear()
        context = ClassificationContextText(
            f"{NO_CHAPTER_IDENTIFIED_MARKER}\n\n# Section Legal Notes",
            chapters=[],
            included_chapters=[],
            omitted_chapters=[],
            chapter_source="none",
        )
        classifier = _build_wired_classifier(_llm_json("7318160000", confidence="high"), context)

        result = await classifier.classify(Item(description="Schraubenmutter M8 verzinkt"))

        assert result.confidence == ConfidenceLevel.MEDIUM
        assert result.debug_metadata["legal_context"]["chapter_identification"] == "not_checked"
        assert result.debug_metadata["classification_confidence_cap"]["reason"] in {
            "chapter_identification_not_checked",
            "evidence_comparison_requires_review",
            "schema_missing_attributes",
            "uncovered_sibling_distinction",
        }
        assert any("no HS chapter" in note for note in result.fact_validation_notes)

    @pytest.mark.asyncio
    async def test_omitted_chapters_recorded_in_debug_metadata(self):
        from customs_assistant.costs.per_decision_estimator import decision_cache

        decision_cache.clear()
        context = ClassificationContextText(
            "## Chapter 84\n[CHAPTER NOTES OMITTED: 85, 73 â€” budget exhausted]",
            chapters=["84", "85", "73"],
            included_chapters=["84"],
            omitted_chapters=["85", "73"],
            chapter_source="llm",
        )
        classifier = _build_wired_classifier(_llm_json("8481809900"), context)

        result = await classifier.classify(Item(description="valve"))

        legal_context = result.debug_metadata["legal_context"]
        assert legal_context["chapter_identification"] == "llm"
        assert legal_context["chapters_included"] == ["84"]
        assert legal_context["chapter_context_truncated"] == ["85", "73"]

    @pytest.mark.asyncio
    async def test_child_disambiguation_prompt_includes_heading_cn_notes(self):
        classifier = _build_wired_classifier(
            json.dumps({"selected_code": "8481809910", "reasoning": "fixture"}),
            "## Chapter 84",
        )
        classifier._children_cache["84818099:en"] = [
            ("8481809910", "Ball valves"),
            ("8481809990", "Other"),
        ]
        result = classifier._parse_response(_llm_json("8481809900"))

        await classifier._resolve_additional_digits(Item(description="brass ball valve", language="en"), result)

        prompt = classifier.llm.generate.call_args.kwargs["prompt"]
        assert "## Valid 10-digit TARIC children under this CN code" in prompt
        assert "# CN Explanatory Notes for 8481" in prompt
        assert "ball valves" in prompt

    @pytest.mark.asyncio
    async def test_context_sha_differs_per_dossier_while_prompt_sha_is_stable(self):
        from customs_assistant.costs.per_decision_estimator import decision_cache

        decision_cache.clear()
        first = _build_wired_classifier(_llm_json("8481809900"), "## Chapter 84")
        result_a = await first.classify(
            Item(description="brass ball valve", additional_context="Invoice: valve, brass, DN25")
        )
        decision_cache.clear()
        second = _build_wired_classifier(_llm_json("8481809900"), "## Chapter 84")
        result_b = await second.classify(
            Item(description="brass ball valve", additional_context="Invoice: valve, steel, DN50")
        )

        assert result_a.prompt_sha == result_b.prompt_sha
        assert len(result_a.context_sha) == 12
        assert result_a.context_sha != result_b.context_sha
        assert result_a.decision_id != result_b.decision_id

    @pytest.mark.asyncio
    async def test_cached_result_keeps_original_context_sha(self):
        from customs_assistant.costs.per_decision_estimator import decision_cache

        decision_cache.clear()
        classifier = _build_wired_classifier(_llm_json("8481809900"), "## Chapter 84")
        item = Item(description="brass ball valve cached", additional_context="Invoice: valve")
        first = await classifier.classify(item)
        classifier.llm.generate.reset_mock()

        second = await classifier.classify(item)

        classifier.llm.generate.assert_not_called()
        assert second.context_sha == first.context_sha
        assert second.context_sha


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
