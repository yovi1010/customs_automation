"""
Tests for ORIG-007: PEM Parallel Rule Assessment

Covers:
- pem_original agreement rules exist and differ from pem_2023
- PEM_PARALLEL_SLUGS and PEM_PARALLEL_WARNING constants
- Parallel-rule context injection in _build_context
- Warning in OriginResult when pem_2023 or pem_original is used
- Alias resolution: 'pem original' -> pem_original, bare 'pem' -> pem_2023
- Default-to-2023 behaviour with warning
"""

import asyncio
from unittest.mock import MagicMock

import pytest

from customs_assistant.origin.rules_data import (
    AgreementRules,
    CumulationType,
    PEM_PARALLEL_SLUGS,
    PEM_PARALLEL_WARNING,
    ProofOfOriginType,
    get_agreement_rules,
    get_all_agreement_slugs,
)
from customs_assistant.origin.engine import (
    AGREEMENT_ALIASES,
    AGREEMENT_NAMES,
    OriginEngine,
)
from customs_assistant.core.models import ConfidenceLevel


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

class TestPEMParallelConstants:
    def test_pem_parallel_slugs_contains_both(self):
        assert "pem_2023" in PEM_PARALLEL_SLUGS
        assert "pem_original" in PEM_PARALLEL_SLUGS

    def test_pem_parallel_slugs_is_frozenset(self):
        assert isinstance(PEM_PARALLEL_SLUGS, frozenset)

    def test_pem_parallel_warning_template(self):
        formatted = PEM_PARALLEL_WARNING.format(requested_rule="PEM Convention (2023 Transitional Rules)")
        assert "Both Original PEM and 2023 Transitional rules are legally valid" in formatted
        assert "PEM Convention (2023 Transitional Rules)" in formatted
        assert "verify compatibility" in formatted

    def test_pem_parallel_warning_for_original(self):
        formatted = PEM_PARALLEL_WARNING.format(requested_rule="PEM Convention (Original)")
        assert "PEM Convention (Original)" in formatted


# ---------------------------------------------------------------------------
# pem_original Rules Data
# ---------------------------------------------------------------------------

class TestPEMOriginalRules:
    def test_pem_original_rules_exist(self):
        rules = get_agreement_rules("pem_original")
        assert rules is not None
        assert rules.agreement_slug == "pem_original"

    def test_pem_original_name(self):
        rules = get_agreement_rules("pem_original")
        assert "Original" in rules.agreement_name

    def test_pem_original_bilateral_cumulation(self):
        """Original PEM uses bilateral cumulation only (no diagonal)."""
        rules = get_agreement_rules("pem_original")
        assert rules.cumulation.cumulation_type == CumulationType.BILATERAL

    def test_pem_2023_diagonal_cumulation(self):
        """2023 Transitional PEM uses diagonal cumulation."""
        rules = get_agreement_rules("pem_2023")
        assert rules.cumulation.cumulation_type == CumulationType.DIAGONAL

    def test_pem_original_no_eur_med(self):
        """Original PEM does not support EUR-MED (no diagonal cumulation)."""
        rules = get_agreement_rules("pem_original")
        proof_types = [p.value for p in rules.proof_requirements.accepted_proofs]
        assert "EUR-MED" not in proof_types

    def test_pem_2023_has_eur_med(self):
        """2023 PEM supports EUR-MED for diagonal cumulation."""
        rules = get_agreement_rules("pem_2023")
        proof_types = [p.value for p in rules.proof_requirements.accepted_proofs]
        assert "EUR-MED" in proof_types

    def test_pem_original_in_all_slugs(self):
        slugs = get_all_agreement_slugs()
        assert "pem_original" in slugs

    def test_pem_original_tolerance_rules(self):
        """Tolerance thresholds are the same as pem_2023."""
        orig = get_agreement_rules("pem_original")
        trans = get_agreement_rules("pem_2023")
        # Textile tolerance should be the same
        orig_textile = orig.tolerance.get_rule_for_chapter(55)
        trans_textile = trans.tolerance.get_rule_for_chapter(55)
        assert orig_textile.value == trans_textile.value
        assert orig_textile.type == trans_textile.type

    def test_pem_original_special_provisions_mention_parallel(self):
        """Special provisions should mention parallel rules."""
        rules = get_agreement_rules("pem_original")
        provisions_text = " ".join(rules.special_provisions).lower()
        assert "parallel" in provisions_text or "2023" in provisions_text


# ---------------------------------------------------------------------------
# Alias Resolution
# ---------------------------------------------------------------------------

class TestPEMAliasResolution:
    def test_pem_original_alias(self):
        engine = _make_engine()
        result = engine._extract_agreement("origin under PEM original")
        slug = result[0] if isinstance(result, tuple) else result
        assert slug == "pem_original"

    def test_original_pem_alias(self):
        engine = _make_engine()
        result = engine._extract_agreement("original PEM convention rules")
        slug = result[0] if isinstance(result, tuple) else result
        assert slug == "pem_original"

    def test_pem_defaults_to_2023(self):
        """Bare 'pem' defaults to pem_2023."""
        engine = _make_engine()
        result = engine._extract_agreement("origin under PEM")
        slug = result[0] if isinstance(result, tuple) else result
        assert slug == "pem_2023"

    def test_pem_convention_defaults_to_2023(self):
        engine = _make_engine()
        result = engine._extract_agreement("PEM convention")
        slug = result[0] if isinstance(result, tuple) else result
        assert slug == "pem_2023"

    def test_pem_2023_alias(self):
        engine = _make_engine()
        result = engine._extract_agreement("PEM 2023 transitional")
        slug = result[0] if isinstance(result, tuple) else result
        assert slug == "pem_2023"

    def test_longest_alias_wins(self):
        """Longer alias should win over shorter one (e.g., 'pem original' over 'pem')."""
        engine = _make_engine()
        result = engine._extract_agreement("PEM original rules")
        slug = result[0] if isinstance(result, tuple) else result
        assert slug == "pem_original"

    def test_pem_original_alias_in_aliases_list(self):
        """Verify the aliases are in AGREEMENT_ALIASES."""
        alias_map = dict(AGREEMENT_ALIASES)
        assert alias_map.get("pem original") == "pem_original"
        assert alias_map.get("original pem") == "pem_original"


# ---------------------------------------------------------------------------
# _build_context Parallel Rule Injection
# ---------------------------------------------------------------------------

class TestBuildContextParallelInjection:
    def test_pem_2023_context_includes_parallel_advisory(self):
        engine = _make_engine()
        ctx = engine._build_context(
            hs_rules=[],
            articles=[],
            agreement_rules=get_agreement_rules("pem_2023"),
            hs_code="8501",
            agreement="pem_2023",
        )
        assert "PEM PARALLEL RULES ADVISORY" in ctx
        assert "legally valid" in ctx

    def test_pem_original_context_includes_parallel_advisory(self):
        engine = _make_engine()
        ctx = engine._build_context(
            hs_rules=[],
            articles=[],
            agreement_rules=get_agreement_rules("pem_original"),
            hs_code="8501",
            agreement="pem_original",
        )
        assert "PEM PARALLEL RULES ADVISORY" in ctx
        assert "legally valid" in ctx

    def test_uk_eu_context_no_parallel_advisory(self):
        """Non-PEM agreements should NOT have the parallel advisory."""
        engine = _make_engine()
        ctx = engine._build_context(
            hs_rules=[],
            articles=[],
            agreement_rules=get_agreement_rules("uk_eu"),
            hs_code="8501",
            agreement="uk_eu",
        )
        assert "PEM PARALLEL RULES ADVISORY" not in ctx

    def test_pem_2023_context_mentions_original(self):
        """When assessing under pem_2023, advisory should mention Original PEM."""
        engine = _make_engine()
        ctx = engine._build_context(
            hs_rules=[],
            articles=[],
            agreement_rules=get_agreement_rules("pem_2023"),
            hs_code="8501",
            agreement="pem_2023",
        )
        assert "Original" in ctx
        assert "diagonal cumulation" in ctx.lower()

    def test_pem_original_context_mentions_2023(self):
        """When assessing under pem_original, advisory should mention 2023 Transitional."""
        engine = _make_engine()
        ctx = engine._build_context(
            hs_rules=[],
            articles=[],
            agreement_rules=get_agreement_rules("pem_original"),
            hs_code="8501",
            agreement="pem_original",
        )
        assert "2023" in ctx
        assert "Bilateral cumulation only" in ctx

    def test_no_agreement_no_parallel_advisory(self):
        engine = _make_engine()
        ctx = engine._build_context(
            hs_rules=[],
            articles=[],
            agreement_rules=None,
            hs_code="8501",
            agreement=None,
        )
        assert "PEM PARALLEL RULES ADVISORY" not in ctx


# ---------------------------------------------------------------------------
# OriginResult Warnings
# ---------------------------------------------------------------------------

class TestOriginResultPEMWarnings:
    def test_pem_2023_result_includes_parallel_warning(self, monkeypatch):
        mock_llm = MagicMock()
        async def mock_generate(*args, **kwargs):
            return '{"status": "requires_more_info", "missing_information": ["HS code of input"], "analysis_steps": {"wholly_obtained_check": "No", "insufficient_operations_check": "No", "psr_check": "Need input HS codes", "tolerance_check": "Not reached"}, "confidence": "low", "explanation": "Need more info", "conditions": []}'

        mock_llm.generate = mock_generate
        monkeypatch.setattr(
            "customs_assistant.origin.engine.get_llm_provider",
            lambda config=None: mock_llm,
        )
        monkeypatch.setattr(
            "customs_assistant.origin.engine.get_origin_config",
            lambda: MagicMock(provider=MagicMock(value="mock"), model="mock-model"),
        )

        async def run():
            eng = OriginEngine(db_path=":memory:")
            _ = eng.core_store
            result = await eng.query(
                hs_code="8501",
                question="Origin under PEM 2023",
                language="en",
            )
            pem_warnings = [w for w in result.warnings if "PEM" in w and "legally valid" in w]
            assert len(pem_warnings) >= 1

        asyncio.run(run())

    def test_pem_original_result_includes_parallel_warning(self, monkeypatch):
        mock_llm = MagicMock()
        async def mock_generate(*args, **kwargs):
            return '{"status": "requires_more_info", "missing_information": [], "analysis_steps": {"wholly_obtained_check": "", "insufficient_operations_check": "", "psr_check": "", "tolerance_check": ""}, "confidence": "low", "explanation": "Need info", "conditions": []}'

        mock_llm.generate = mock_generate
        monkeypatch.setattr(
            "customs_assistant.origin.engine.get_llm_provider",
            lambda config=None: mock_llm,
        )
        monkeypatch.setattr(
            "customs_assistant.origin.engine.get_origin_config",
            lambda: MagicMock(provider=MagicMock(value="mock"), model="mock-model"),
        )

        async def run():
            eng = OriginEngine(db_path=":memory:")
            _ = eng.core_store
            result = await eng.query(
                hs_code="8501",
                question="Origin under PEM original",
                language="en",
            )
            pem_warnings = [w for w in result.warnings if "PEM" in w and "legally valid" in w]
            assert len(pem_warnings) >= 1

        asyncio.run(run())

    def test_non_pem_result_no_parallel_warning(self, monkeypatch):
        mock_llm = MagicMock()
        async def mock_generate(*args, **kwargs):
            return '{"status": "requires_more_info", "missing_information": [], "analysis_steps": {"wholly_obtained_check": "", "insufficient_operations_check": "", "psr_check": "", "tolerance_check": ""}, "confidence": "low", "explanation": "Need info", "conditions": []}'

        mock_llm.generate = mock_generate
        monkeypatch.setattr(
            "customs_assistant.origin.engine.get_llm_provider",
            lambda config=None: mock_llm,
        )
        monkeypatch.setattr(
            "customs_assistant.origin.engine.get_origin_config",
            lambda: MagicMock(provider=MagicMock(value="mock"), model="mock-model"),
        )

        async def run():
            eng = OriginEngine(db_path=":memory:")
            _ = eng.core_store
            result = await eng.query(
                hs_code="8501",
                question="Origin under EU-UK TCA",
                language="en",
            )
            pem_warnings = [w for w in result.warnings if "Both Original PEM and 2023" in w]
            assert len(pem_warnings) == 0

        asyncio.run(run())

    def test_default_pem_gets_2023_with_warning(self, monkeypatch):
        """When user says just 'PEM', default to pem_2023 with parallel warning."""
        mock_llm = MagicMock()
        async def mock_generate(*args, **kwargs):
            return '{"status": "requires_more_info", "missing_information": [], "analysis_steps": {"wholly_obtained_check": "", "insufficient_operations_check": "", "psr_check": "", "tolerance_check": ""}, "confidence": "low", "explanation": "Need info", "conditions": []}'

        mock_llm.generate = mock_generate
        monkeypatch.setattr(
            "customs_assistant.origin.engine.get_llm_provider",
            lambda config=None: mock_llm,
        )
        monkeypatch.setattr(
            "customs_assistant.origin.engine.get_origin_config",
            lambda: MagicMock(provider=MagicMock(value="mock"), model="mock-model"),
        )

        async def run():
            eng = OriginEngine(db_path=":memory:")
            _ = eng.core_store
            result = await eng.query(
                hs_code="8501",
                question="Origin under PEM",
                language="en",
            )
            # Should be assessed under 2023
            assert "2023" in result.agreement
            # Should have the parallel warning
            pem_warnings = [w for w in result.warnings if "Both Original PEM and 2023" in w]
            assert len(pem_warnings) >= 1

        asyncio.run(run())


# ---------------------------------------------------------------------------
# Agreement Names Mapping
# ---------------------------------------------------------------------------

class TestAgreementNamesMapping:
    def test_pem_original_in_names(self):
        assert "pem_original" in AGREEMENT_NAMES
        assert "Original" in AGREEMENT_NAMES["pem_original"]

    def test_pem_2023_in_names(self):
        assert "pem_2023" in AGREEMENT_NAMES
        assert "2023" in AGREEMENT_NAMES["pem_2023"]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_engine() -> OriginEngine:
    """Create an OriginEngine with mocked dependencies for unit tests."""
    import unittest.mock
    with unittest.mock.patch("customs_assistant.origin.engine.get_origin_config") as mock_config, \
         unittest.mock.patch("customs_assistant.origin.engine.get_llm_provider", return_value=MagicMock()):
        mock_config.return_value.provider.value = "mock"
        mock_config.return_value.model = "mock"
        engine = OriginEngine(db_path=":memory:", chroma_path=":memory:")
    return engine