"""
Reproduction script for ORIG-004: Handle "ex" Headings in HS Code Matching.

Tests:
1. _extract_base_code extracts the correct base code from 'ex' rules
2. _query_hs_rules returns ONLY 'ex' rule + general rule when 'ex' matches
3. HSRuleSource model has is_ex_rule field
4. Context building includes 'ex' rule guidance
"""

import sqlite3
import threading
from unittest.mock import MagicMock, patch

import pytest

from customs_assistant.core.models import HSRuleSource
from customs_assistant.origin.engine import OriginEngine


class TestExtractBaseCode:
    """Test the _extract_base_code helper method."""

    def test_extract_base_code_from_ex_heading(self):
        """Should extract base code from 'ex 8501 10' style rules."""
        engine = OriginEngine(db_path=":memory:")
        assert engine._extract_base_code("ex 8501 10") == "8501"
        assert engine._extract_base_code("ex 8501") == "8501"
        assert engine._extract_base_code("ex 6203 42") == "6203"

    def test_extract_base_code_from_no_space(self):
        """Should extract base code from 'ex850110' style rules."""
        engine = OriginEngine(db_path=":memory:")
        assert engine._extract_base_code("ex850110") == "8501"
        assert engine._extract_base_code("ex620342") == "6203"

    def test_extract_base_code_from_general_code(self):
        """Should handle regular codes without 'ex'."""
        engine = OriginEngine(db_path=":memory:")
        assert engine._extract_base_code("8501") == "8501"
        assert engine._extract_base_code("850110") == "8501"
        assert engine._extract_base_code("6203") == "6203"

    def test_extract_base_code_short_code(self):
        """Should handle short codes gracefully."""
        engine = OriginEngine(db_path=":memory:")
        assert engine._extract_base_code("ex 85") == "85"
        assert engine._extract_base_code("85") == "85"


class TestHSRuleSourceModel:
    """Test the HSRuleSource model has is_ex_rule field."""

    def test_is_ex_rule_defaults_to_false(self):
        """is_ex_rule should default to False."""
        rule = HSRuleSource(
            agreement="PEM Convention",
            hs_range="8501",
            rule_text="CTH; or MaxNOM 45%",
        )
        assert rule.is_ex_rule is False

    def test_is_ex_rule_can_be_set_true(self):
        """is_ex_rule can be set to True."""
        rule = HSRuleSource(
            agreement="PEM Convention",
            hs_range="ex 8501 10",
            rule_text="Specific process for electric motors",
            is_ex_rule=True,
        )
        assert rule.is_ex_rule is True


class TestQueryHSRulesWithExRules:
    """Test _query_hs_rules handles 'ex' rules correctly."""

    @pytest.fixture()
    def engine_with_ex_rules(self):
        """Create an engine with sample rules including 'ex' rules."""
        with patch('customs_assistant.origin.engine.get_llm_provider') as mock_llm, \
             patch('customs_assistant.origin.engine.get_origin_config') as mock_config:
            mock_llm.return_value = MagicMock()
            mock_config.return_value = MagicMock(provider=MagicMock(value="mock"), model="mock-model")

            engine = OriginEngine(db_path=":memory:")

            # Insert test rules
            with engine._lock:
                # General rule for chapter 85
                engine.db.execute(
                    """INSERT OR REPLACE INTO hs_rules
                    (agreement_slug, code, desc, rule, is_ex_rule) VALUES (?, ?, ?, ?, ?)""",
                    ("pem_2023", "8501", "Electric motors", "CTH; or MaxNOM 45%", 0)
                )
                # General rule for heading 8501
                engine.db.execute(
                    """INSERT OR REPLACE INTO hs_rules
                    (agreement_slug, code, desc, rule, is_ex_rule) VALUES (?, ?, ?, ?, ?)""",
                    ("pem_2023", "8501.10", "AC motors", "CTH; or MaxNOM 40%", 0)
                )
                # 'ex' rule - specific exception
                engine.db.execute(
                    """INSERT OR REPLACE INTO hs_rules
                    (agreement_slug, code, desc, rule, is_ex_rule) VALUES (?, ?, ?, ?, ?)""",
                    ("pem_2023", "ex 8501 10", "High-efficiency AC motors over 750W",
                     "CTH; CC; or MaxNOM 35%", 1)
                )
                # Another general rule for different heading
                engine.db.execute(
                    """INSERT OR REPLACE INTO hs_rules
                    (agreement_slug, code, desc, rule, is_ex_rule) VALUES (?, ?, ?, ?, ?)""",
                    ("pem_2023", "8502", "Generators", "CTH", 0)
                )
                engine.db.commit()

            return engine

    def test_query_returns_ex_and_general_when_ex_matches(self, engine_with_ex_rules):
        """When HS code matches an 'ex' rule, return both ex + general rule."""
        engine = engine_with_ex_rules
        rules = engine._query_hs_rules("850110", agreement="pem_2023")

        # Should have at least the ex rule and the general 8501.10 rule
        ex_rules = [r for r in rules if r.is_ex_rule]
        general_rules = [r for r in rules if not r.is_ex_rule]

        assert len(ex_rules) >= 1, "Should have at least one 'ex' rule"
        assert len(general_rules) >= 1, "Should have at least one general rule"

        # Check the ex rule is correctly tagged
        ex_rule = ex_rules[0]
        assert "ex" in ex_rule.hs_range.lower()
        assert ex_rule.is_ex_rule is True

    def test_query_returns_only_general_when_no_ex_match(self, engine_with_ex_rules):
        """When no 'ex' rule matches, return only general rules."""
        engine = engine_with_ex_rules
        rules = engine._query_hs_rules("8502", agreement="pem_2023")

        # Should only have general rules
        ex_rules = [r for r in rules if r.is_ex_rule]
        general_rules = [r for r in rules if not r.is_ex_rule]

        assert len(ex_rules) == 0, "Should have no 'ex' rules for 8502"
        assert len(general_rules) >= 1, "Should have general rules for 8502"

    def test_ex_rule_has_correct_structure(self, engine_with_ex_rules):
        """Ex rules should have all required fields including is_ex_rule."""
        engine = engine_with_ex_rules
        rules = engine._query_hs_rules("850110", agreement="pem_2023")

        ex_rules = [r for r in rules if r.is_ex_rule]
        assert len(ex_rules) > 0

        for rule in ex_rules:
            assert rule.agreement is not None
            assert rule.hs_range is not None
            assert rule.rule_text is not None
            assert rule.is_ex_rule is True


class TestBuildContextWithExRules:
    """Test that _build_context includes 'ex' rule guidance."""

    @pytest.fixture()
    def engine(self):
        with patch('customs_assistant.origin.engine.get_llm_provider') as mock_llm, \
             patch('customs_assistant.origin.engine.get_origin_config') as mock_config:
            mock_llm.return_value = MagicMock()
            mock_config.return_value = MagicMock(provider=MagicMock(value="mock"), model="mock-model")
            eng = OriginEngine(db_path=":memory:")
            _ = eng.core_store  # Force initialization
            return eng

    def test_context_includes_ex_rule_guidance(self, engine):
        """Context should include guidance about 'ex' rules when they are present."""
        ex_rule = HSRuleSource(
            agreement="PEM Convention",
            hs_range="ex 8501 10",
            rule_text="Specific process for high-efficiency motors",
            is_ex_rule=True,
        )
        general_rule = HSRuleSource(
            agreement="PEM Convention",
            hs_range="8501.10",
            rule_text="CTH; or MaxNOM 40%",
            is_ex_rule=False,
        )

        ctx = engine._build_context(
            hs_rules=[ex_rule, general_rule],
            articles=[],
            agreement_rules=None,
            hs_code="850110",
            agreement="pem_2023",
        )

        assert "'ex' Rule Guidance" in ctx or "ex rule" in ctx.lower()
        assert "SPECIFIC" in ctx or "specific" in ctx.lower()
        assert "[EX RULE" in ctx
        assert "[GENERAL RULE]" in ctx

    def test_context_does_not_include_ex_guidance_when_no_ex_rules(self, engine):
        """Context should NOT include 'ex' rule guidance when no ex rules present."""
        general_rule = HSRuleSource(
            agreement="PEM Convention",
            hs_range="8501.10",
            rule_text="CTH; or MaxNOM 40%",
            is_ex_rule=False,
        )

        ctx = engine._build_context(
            hs_rules=[general_rule],
            articles=[],
            agreement_rules=None,
            hs_code="850110",
            agreement="pem_2023",
        )

        assert "'ex' Rule Guidance" not in ctx


class TestCodeMatches:
    """Test the _code_matches method with various patterns."""

    def test_exact_match(self):
        engine = OriginEngine(db_path=":memory:")
        assert engine._code_matches("850110", "850110") is True

    def test_prefix_match(self):
        engine = OriginEngine(db_path=":memory:")
        assert engine._code_matches("850110", "8501") is True
        assert engine._code_matches("850110", "85") is True

    def test_range_match(self):
        engine = OriginEngine(db_path=":memory:")
        assert engine._code_matches("850150", "8501-8502") is True
        assert engine._code_matches("850050", "8501-8502") is False

    def test_ex_code_match(self):
        """Ex codes should match based on the actual digits."""
        engine = OriginEngine(db_path=":memory:")
        # "ex 8501 10" should match user code "850110" specifically
        assert engine._code_matches("850110", "ex 8501 10") is True
        # "ex 8501 10" is specific to subheading 8501.10, not 8501.20
        assert engine._code_matches("850120", "ex 8501 10") is False


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
