"""
Tests for ORIG-002: Origin Determination Schema & System Prompt overhaul.

Covers:
- OriginResult.status tri-state field (replaces binary qualifies_preferential)
- Backward-compat computed property qualifies_preferential
- analysis_steps four mandatory keys
- missing_information populated iff status is requires_more_info
- _generate_answer prompt contains the four-step methodology
- Engine query() maps LLM status field to OriginResult.status
- Engine query() handles legacy "qualifies" bool in LLM response
- Engine fallback response uses new status schema
"""

import asyncio
import os
import sys
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.abspath("src"))

from customs_assistant.core.models import ConfidenceLevel, OriginResult

# ---------------------------------------------------------------------------
# OriginResult schema
# ---------------------------------------------------------------------------

class TestOriginResultStatus:
    """OriginResult.status is the canonical tri-state determination field."""

    def test_status_default_is_requires_more_info(self):
        result = OriginResult(
            hs_code="8471.30",
            agreement="PEM Convention",
            confidence=ConfidenceLevel.LOW,
            explanation="",
        )
        assert result.status == "requires_more_info"

    def test_status_likely_qualifies(self):
        result = OriginResult(
            hs_code="8471.30", agreement="PEM", status="likely_qualifies",
            confidence=ConfidenceLevel.HIGH, explanation="CTH met.",
        )
        assert result.status == "likely_qualifies"

    def test_status_likely_does_not_qualify(self):
        result = OriginResult(
            hs_code="8471.30", agreement="PEM", status="likely_does_not_qualify",
            confidence=ConfidenceLevel.HIGH, explanation="PSR not met.",
        )
        assert result.status == "likely_does_not_qualify"

    def test_invalid_status_raises(self):
        with pytest.raises(Exception):
            OriginResult(
                hs_code="8471.30", agreement="PEM", status="yes_it_qualifies",
                confidence=ConfidenceLevel.HIGH, explanation="",
            )


class TestQualifiesPreferentialBackwardCompat:
    """qualifies_preferential is a computed property derived from status."""

    def test_is_final_preferential_is_primary_property(self):
        r = OriginResult(
            hs_code="x", agreement="y", status="likely_qualifies",
            confidence=ConfidenceLevel.HIGH, explanation="",
        )
        assert r.is_final_preferential is True

    def test_likely_qualifies_maps_to_true(self):
        r = OriginResult(
            hs_code="x", agreement="y", status="likely_qualifies",
            confidence=ConfidenceLevel.HIGH, explanation="",
        )
        assert r.qualifies_preferential is True

    def test_likely_does_not_qualify_maps_to_false(self):
        r = OriginResult(
            hs_code="x", agreement="y", status="likely_does_not_qualify",
            confidence=ConfidenceLevel.HIGH, explanation="",
        )
        assert r.qualifies_preferential is False

    def test_requires_more_info_maps_to_none(self):
        r = OriginResult(
            hs_code="x", agreement="y", status="requires_more_info",
            confidence=ConfidenceLevel.LOW, explanation="",
        )
        assert r.qualifies_preferential is None

    def test_qualifies_preferential_in_serialized_dict(self):
        """Computed field must appear in model_dump() for UI dict access."""
        r = OriginResult(
            hs_code="x", agreement="y", status="likely_qualifies",
            confidence=ConfidenceLevel.HIGH, explanation="",
        )
        d = r.model_dump()
        assert "is_final_preferential" in d
        assert d["is_final_preferential"] is True
        assert "qualifies_preferential" in d
        assert d["qualifies_preferential"] is True

    def test_status_in_serialized_dict(self):
        r = OriginResult(
            hs_code="x", agreement="y", status="requires_more_info",
            confidence=ConfidenceLevel.LOW, explanation="",
        )
        d = r.model_dump()
        assert d["status"] == "requires_more_info"


class TestAnalysisSteps:
    """analysis_steps must always carry the four mandatory keys."""

    def test_default_analysis_steps_has_four_keys(self):
        r = OriginResult(
            hs_code="x", agreement="y",
            confidence=ConfidenceLevel.LOW, explanation="",
        )
        assert set(r.analysis_steps.keys()) == {
            "wholly_obtained_check",
            "insufficient_operations_check",
            "psr_check",
            "tolerance_check",
        }

    def test_custom_analysis_steps_accepted(self):
        steps = {
            "wholly_obtained_check": "Not WO.",
            "insufficient_operations_check": "No disqualifying ops.",
            "psr_check": "CTH met.",
            "tolerance_check": "Not reached — PSR passed.",
        }
        r = OriginResult(
            hs_code="6205", agreement="PEM", status="likely_qualifies",
            confidence=ConfidenceLevel.HIGH, explanation="", analysis_steps=steps,
        )
        assert r.analysis_steps["psr_check"] == "CTH met."


class TestMissingInformation:
    """missing_information lists specific data items needed."""

    def test_empty_by_default(self):
        r = OriginResult(
            hs_code="x", agreement="y",
            confidence=ConfidenceLevel.LOW, explanation="",
        )
        assert r.missing_information == []

    def test_populated_when_requires_more_info(self):
        r = OriginResult(
            hs_code="x", agreement="y", status="requires_more_info",
            missing_information=["HS codes of non-originating inputs", "EXW unit price"],
            confidence=ConfidenceLevel.LOW, explanation="",
        )
        assert len(r.missing_information) == 2
        assert "EXW unit price" in r.missing_information


# ---------------------------------------------------------------------------
# _generate_answer prompt content
# ---------------------------------------------------------------------------

class TestGenerateAnswerPrompt:
    """The new prompt must encode the four-step origin methodology."""

    @pytest.fixture()
    def engine(self, monkeypatch):
        monkeypatch.setattr(
            "customs_assistant.origin.engine.get_llm_provider",
            lambda config=None: MagicMock(),
        )
        monkeypatch.setattr(
            "customs_assistant.origin.engine.get_origin_config",
            lambda: MagicMock(provider=MagicMock(value="mock"), model="mock-model"),
        )
        from customs_assistant.origin.engine import OriginEngine
        return OriginEngine(db_path=":memory:")

    def _capture_prompt(self, engine, monkeypatch) -> str:
        """Run _generate_answer with a mock LLM and return the captured prompt."""
        captured = {}

        async def mock_generate(*args, **kwargs):
            captured["prompt"] = kwargs.get("prompt", args[0] if args else "")
            return (
                '```json\n{"status": "requires_more_info", '
                '"missing_information": [], '
                '"analysis_steps": {'
                '"wholly_obtained_check": "N/A", '
                '"insufficient_operations_check": "N/A", '
                '"psr_check": "Need BOM", '
                '"tolerance_check": "Not reached"}, '
                '"confidence": "low", "explanation": "test", "conditions": []}```'
            )

        engine.llm.generate = mock_generate
        asyncio.run(
            engine._generate_answer(
                hs_code="8471",
                question="Does it qualify under PEM?",
                agreement="pem_2023",
                context="No rules found.",
                language="en",
            )
        )
        return captured["prompt"]

    def test_prompt_contains_wholly_obtained_step(self, engine, monkeypatch):
        prompt = self._capture_prompt(engine, monkeypatch)
        assert "Wholly Obtained" in prompt or "wholly obtained" in prompt.lower()

    def test_prompt_contains_insufficient_operations_step(self, engine, monkeypatch):
        prompt = self._capture_prompt(engine, monkeypatch)
        assert "Insufficient Operations" in prompt or "insufficient operations" in prompt.lower()

    def test_prompt_contains_psr_step(self, engine, monkeypatch):
        prompt = self._capture_prompt(engine, monkeypatch)
        assert "PSR" in prompt or "Product-Specific Rule" in prompt

    def test_prompt_contains_tolerance_step(self, engine, monkeypatch):
        prompt = self._capture_prompt(engine, monkeypatch)
        assert "Tolerance" in prompt or "tolerance" in prompt.lower()

    def test_prompt_requests_status_field(self, engine, monkeypatch):
        """New prompt must ask for 'status' not 'qualifies'."""
        prompt = self._capture_prompt(engine, monkeypatch)
        assert '"status"' in prompt

    def test_prompt_requests_missing_information_field(self, engine, monkeypatch):
        prompt = self._capture_prompt(engine, monkeypatch)
        assert "missing_information" in prompt

    def test_prompt_requests_analysis_steps_field(self, engine, monkeypatch):
        prompt = self._capture_prompt(engine, monkeypatch)
        assert "analysis_steps" in prompt

    def test_prompt_language_bulgarian(self, engine, monkeypatch):
        captured = {}

        async def mock_generate(*args, **kwargs):
            captured["prompt"] = kwargs.get("prompt", "")
            return '{"status": "requires_more_info", "missing_information": [], "analysis_steps": {}, "confidence": "low", "explanation": "", "conditions": []}'

        engine.llm.generate = mock_generate
        asyncio.run(
            engine._generate_answer(
                hs_code="8471", question="q", agreement="pem_2023",
                context="", language="bg",
            )
        )
        assert "Bulgarian" in captured["prompt"]


# ---------------------------------------------------------------------------
# Engine query() — status mapping from LLM response
# ---------------------------------------------------------------------------

class TestQueryStatusMapping:
    """engine.query() must correctly map LLM JSON to OriginResult.status."""

    def _make_engine(self, monkeypatch):
        monkeypatch.setattr(
            "customs_assistant.origin.engine.get_llm_provider",
            lambda config=None: MagicMock(),
        )
        monkeypatch.setattr(
            "customs_assistant.origin.engine.get_origin_config",
            lambda: MagicMock(provider=MagicMock(value="mock"), model="mock-model"),
        )
        from customs_assistant.origin.engine import OriginEngine
        eng = OriginEngine(db_path=":memory:")
        _ = eng.core_store
        return eng

    def _run(self, coro):
        return asyncio.run(coro)

    def test_new_status_field_likely_qualifies(self, monkeypatch):
        eng = self._make_engine(monkeypatch)

        async def mock_generate(*args, **kwargs):
            return (
                '```json\n{"status": "likely_qualifies", '
                '"missing_information": [], '
                '"analysis_steps": {"wholly_obtained_check": "", '
                '"insufficient_operations_check": "", '
                '"psr_check": "CTH met", "tolerance_check": "Not reached"}, '
                '"confidence": "high", "explanation": "Qualifies.", '
                '"conditions": []}```'
            )

        eng.llm.generate = mock_generate
        result = self._run(
            eng.query("8471.30", "Does it qualify under PEM?")
        )
        assert result.status == "likely_qualifies"
        assert result.qualifies_preferential is True
        assert result.analysis_steps["psr_check"] == "CTH met"

    def test_new_status_field_requires_more_info(self, monkeypatch):
        eng = self._make_engine(monkeypatch)

        async def mock_generate(*args, **kwargs):
            return (
                '{"status": "requires_more_info", '
                '"missing_information": ["HS codes of inputs"], '
                '"analysis_steps": {"wholly_obtained_check": "", '
                '"insufficient_operations_check": "", '
                '"psr_check": "Need HS codes", "tolerance_check": "Not reached"}, '
                '"confidence": "low", "explanation": "Need more data.", "conditions": []}'
            )

        eng.llm.generate = mock_generate
        result = self._run(
            eng.query("8471.30", "Does it qualify under PEM?")
        )
        assert result.status == "requires_more_info"
        assert result.qualifies_preferential is None
        assert "HS codes of inputs" in result.missing_information

    def test_legacy_qualifies_true_maps_to_likely_qualifies(self, monkeypatch):
        """Engine handles old-style 'qualifies: true' LLM responses."""
        eng = self._make_engine(monkeypatch)

        async def mock_generate(*args, **kwargs):
            return '{"qualifies": true, "confidence": "high", "explanation": "Qualifies.", "conditions": []}'

        eng.llm.generate = mock_generate
        result = self._run(
            eng.query("8471.30", "Does it qualify under PEM?")
        )
        assert result.status == "likely_qualifies"
        assert result.qualifies_preferential is True

    def test_legacy_qualifies_false_maps_to_likely_does_not_qualify(self, monkeypatch):
        eng = self._make_engine(monkeypatch)

        async def mock_generate(*args, **kwargs):
            return '{"qualifies": false, "confidence": "high", "explanation": "No.", "conditions": []}'

        eng.llm.generate = mock_generate
        result = self._run(
            eng.query("8471.30", "Does it qualify under PEM?")
        )
        assert result.status == "likely_does_not_qualify"
        assert result.qualifies_preferential is False

    def test_legacy_qualifies_null_maps_to_requires_more_info(self, monkeypatch):
        eng = self._make_engine(monkeypatch)

        async def mock_generate(*args, **kwargs):
            return '{"qualifies": null, "confidence": "low", "explanation": "Unknown.", "conditions": []}'

        eng.llm.generate = mock_generate
        result = self._run(
            eng.query("8471.30", "Does it qualify under PEM?")
        )
        assert result.status == "requires_more_info"
        assert result.qualifies_preferential is None

    def test_unparseable_response_falls_back_to_requires_more_info(self, monkeypatch):
        eng = self._make_engine(monkeypatch)

        async def mock_generate(*args, **kwargs):
            return "Sorry I cannot determine this."

        eng.llm.generate = mock_generate
        result = self._run(
            eng.query("8471.30", "Does it qualify under PEM?")
        )
        assert result.status == "requires_more_info"
        assert result.qualifies_preferential is None


# ---------------------------------------------------------------------------
# Customs Union bypass — status field
# ---------------------------------------------------------------------------

class TestCustomsUnionStatus:
    """_build_customs_union_result must set status=likely_qualifies."""

    def _make_engine(self, monkeypatch):
        monkeypatch.setattr(
            "customs_assistant.origin.engine.get_llm_provider",
            lambda config=None: MagicMock(),
        )
        monkeypatch.setattr(
            "customs_assistant.origin.engine.get_origin_config",
            lambda: MagicMock(provider=MagicMock(value="mock"), model="mock-model"),
        )
        from customs_assistant.origin.engine import OriginEngine
        return OriginEngine(db_path=":memory:")

    def test_customs_union_result_status_is_likely_qualifies(self, monkeypatch):
        eng = self._make_engine(monkeypatch)
        result = asyncio.run(
            eng.query("8471.30", "Origin for machinery from Turkey under EU-Turkey customs union")
        )
        assert result.status == "likely_qualifies"
        assert result.qualifies_preferential is True

    def test_customs_union_result_has_analysis_steps(self, monkeypatch):
        eng = self._make_engine(monkeypatch)
        result = asyncio.run(
            eng.query("8471.30", "Origin for machinery from Turkey under EU-Turkey customs union")
        )
        assert set(result.analysis_steps.keys()) == {
            "wholly_obtained_check",
            "insufficient_operations_check",
            "psr_check",
            "tolerance_check",
        }
        # All steps should explain that customs union bypasses normal origin tests
        for step_text in result.analysis_steps.values():
            assert "not applicable" in step_text.lower() or "bypass" in step_text.lower() or "not apply" in step_text.lower()
