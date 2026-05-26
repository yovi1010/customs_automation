"""
Tests for ORIG-005: Restructure Tolerance Data — Chapter-Specific Rules.

Covers:
- ChapterToleranceRule model structure
- ToleranceRules.get_rule_for_chapter() logic
- Agreement rules updated with chapter-specific tolerances
- OriginEngine dynamically selects tolerance based on HS chapter
- LLM context receives correct chapter-specific tolerance string
"""

from unittest.mock import MagicMock

import pytest

from customs_assistant.core.models import ChapterToleranceInfo
from customs_assistant.origin.rules_data import (
    ChapterToleranceRule,
    ToleranceRules,
    get_agreement_rules,
    get_tolerance_summary,
)

# ---------------------------------------------------------------------------
# ChapterToleranceRule Model Tests
# ---------------------------------------------------------------------------

class TestChapterToleranceRuleModel:
    def test_create_valid_rule(self):
        rule = ChapterToleranceRule(
            chapters=["01-24"],
            type="value_exw",
            value=15.0,
            notes="GSP/EBA — Reg. 2015/2446 Art. 44"
        )
        assert rule.chapters == ["01-24"]
        assert rule.type == "value_exw"
        assert rule.value == 15.0
        assert rule.notes == "GSP/EBA — Reg. 2015/2446 Art. 44"

    def test_create_rule_with_multiple_chapters(self):
        rule = ChapterToleranceRule(
            chapters=["25-49", "64-97"],
            type="value_exw",
            value=10.0,
            notes="General manufactured goods"
        )
        assert len(rule.chapters) == 2
        assert "25-49" in rule.chapters
        assert "64-97" in rule.chapters


# ---------------------------------------------------------------------------
# ToleranceRules Model Tests
# ---------------------------------------------------------------------------

class TestToleranceRulesModel:
    def test_create_tolerance_rules(self):
        rules = ToleranceRules(
            rules=[
                ChapterToleranceRule(chapters=["01-24"], type="value_exw", value=15.0),
                ChapterToleranceRule(chapters=["50-63"], type="weight", value=8.0),
            ],
            notes="Test tolerance rules"
        )
        assert len(rules.rules) == 2
        assert rules.notes == "Test tolerance rules"

    def test_get_rule_for_chapter_in_range(self):
        rules = ToleranceRules(
            rules=[
                ChapterToleranceRule(chapters=["01-24"], type="value_exw", value=15.0),
                ChapterToleranceRule(chapters=["50-63"], type="weight", value=8.0),
                ChapterToleranceRule(chapters=["25-49", "64-97"], type="value_exw", value=10.0),
            ],
            notes="Test"
        )
        # Chapter 15 should match "01-24"
        rule = rules.get_rule_for_chapter(15)
        assert rule is not None
        assert rule.value == 15.0
        assert rule.type == "value_exw"

    def test_get_rule_for_chapter_textile(self):
        rules = ToleranceRules(
            rules=[
                ChapterToleranceRule(chapters=["01-24"], type="value_exw", value=15.0),
                ChapterToleranceRule(chapters=["50-63"], type="weight", value=8.0),
                ChapterToleranceRule(chapters=["25-49", "64-97"], type="value_exw", value=10.0),
            ],
            notes="Test"
        )
        # Chapter 55 should match "50-63" (textiles)
        rule = rules.get_rule_for_chapter(55)
        assert rule is not None
        assert rule.value == 8.0
        assert rule.type == "weight"

    def test_get_rule_for_chapter_general(self):
        rules = ToleranceRules(
            rules=[
                ChapterToleranceRule(chapters=["01-24"], type="value_exw", value=15.0),
                ChapterToleranceRule(chapters=["50-63"], type="weight", value=8.0),
                ChapterToleranceRule(chapters=["25-49", "64-97"], type="value_exw", value=10.0),
            ],
            notes="Test"
        )
        # Chapter 85 should match "64-97"
        rule = rules.get_rule_for_chapter(85)
        assert rule is not None
        assert rule.value == 10.0
        assert rule.type == "value_exw"

    def test_get_rule_for_chapter_not_found(self):
        rules = ToleranceRules(
            rules=[
                ChapterToleranceRule(chapters=["01-24"], type="value_exw", value=15.0),
            ],
            notes="Test"
        )
        # Chapter 99 is not covered
        rule = rules.get_rule_for_chapter(99)
        assert rule is None

    def test_chapter_boundary_start(self):
        rules = ToleranceRules(
            rules=[
                ChapterToleranceRule(chapters=["01-24"], type="value_exw", value=15.0),
            ],
            notes="Test"
        )
        # Test boundary chapters
        assert rules.get_rule_for_chapter(1) is not None
        assert rules.get_rule_for_chapter(24) is not None
        assert rules.get_rule_for_chapter(0) is None
        assert rules.get_rule_for_chapter(25) is None

    def test_chapter_boundary_textile(self):
        rules = ToleranceRules(
            rules=[
                ChapterToleranceRule(chapters=["50-63"], type="weight", value=8.0),
            ],
            notes="Test"
        )
        # Test textile boundary chapters
        assert rules.get_rule_for_chapter(50) is not None
        assert rules.get_rule_for_chapter(63) is not None
        assert rules.get_rule_for_chapter(49) is None
        assert rules.get_rule_for_chapter(64) is None


# ---------------------------------------------------------------------------
# Agreement Rules Integration Tests
# ---------------------------------------------------------------------------

class TestAgreementRulesChapterSpecific:
    def test_pem_2023_has_chapter_rules(self):
        rules = get_agreement_rules("pem_2023")
        assert rules is not None
        assert hasattr(rules.tolerance, 'rules')
        assert len(rules.tolerance.rules) > 0

    def test_pem_2023_textile_rule_is_weight_based(self):
        rules = get_agreement_rules("pem_2023")
        textile_rule = rules.tolerance.get_rule_for_chapter(55)
        assert textile_rule is not None
        assert textile_rule.type == "weight"
        assert textile_rule.value == 8.0

    def test_pem_2023_agriculture_rule_is_value_based(self):
        rules = get_agreement_rules("pem_2023")
        agri_rule = rules.tolerance.get_rule_for_chapter(10)
        assert agri_rule is not None
        assert agri_rule.type == "value_exw"
        assert agri_rule.value == 15.0

    def test_uk_eu_has_chapter_rules(self):
        rules = get_agreement_rules("uk_eu")
        assert rules is not None
        assert len(rules.tolerance.rules) > 0

    def test_ceta_textile_has_no_default_value_tolerance(self):
        """CETA textile chapters do not inherit generic value tolerance."""
        rules = get_agreement_rules("ceta")
        textile_rule = rules.tolerance.get_rule_for_chapter(55)
        assert textile_rule is None

    def test_gsp_standard_has_15_percent_tolerance(self):
        """GSP Standard has explicit agri/general tolerance without textile value default."""
        rules = get_agreement_rules("gsp_standard")
        # Check agriculture
        agri_rule = rules.tolerance.get_rule_for_chapter(10)
        assert agri_rule is not None
        assert agri_rule.value == 15.0
        # Check textiles
        textile_rule = rules.tolerance.get_rule_for_chapter(55)
        assert textile_rule is None

    def test_gsp_plus_has_15_percent_tolerance(self):
        """GSP+ has explicit agri/general tolerance without textile value default."""
        rules = get_agreement_rules("gsp_plus")
        # Check agriculture
        agri_rule = rules.tolerance.get_rule_for_chapter(10)
        assert agri_rule is not None
        assert agri_rule.value == 15.0
        # Check textiles
        textile_rule = rules.tolerance.get_rule_for_chapter(55)
        assert textile_rule is None

    def test_gsp_eba_has_15_percent_tolerance(self):
        """EBA has explicit agri/general tolerance without textile value default."""
        rules = get_agreement_rules("gsp_eba")
        # Check agriculture
        agri_rule = rules.tolerance.get_rule_for_chapter(10)
        assert agri_rule is not None
        assert agri_rule.value == 15.0
        # Check textiles
        textile_rule = rules.tolerance.get_rule_for_chapter(55)
        assert textile_rule is None

    def test_uk_eu_agriculture_rule_has_same_heading_restriction(self):
        """UK-EU chapter 20 tolerance carries the configured agri restriction."""
        rules = get_agreement_rules("uk_eu")
        agri_rule = rules.tolerance.get_rule_for_chapter(20)
        assert agri_rule is not None
        assert agri_rule.agricultural_chapters_permitted is True
        assert agri_rule.restriction == "same_heading_only"


# ---------------------------------------------------------------------------
# get_tolerance_summary Function Tests
# ---------------------------------------------------------------------------

class TestGetToleranceSummary:
    def test_summary_with_chapter(self):
        summary = get_tolerance_summary("pem_2023", chapter=55)
        assert "Chapter 55" in summary or "Ch. 55" in summary
        assert "8" in summary or "8.0%" in summary

    def test_summary_without_chapter_shows_all(self):
        summary = get_tolerance_summary("pem_2023")
        assert "Tolerances:" in summary or "tolerance" in summary.lower()

    def test_summary_unknown_agreement(self):
        summary = get_tolerance_summary("unknown_agreement")
        assert "Agreement not found" in summary


# ---------------------------------------------------------------------------
# OriginEngine Integration Tests
# ---------------------------------------------------------------------------

class TestOriginEngineChapterSpecificTolerance:
    """
    Verify that OriginEngine dynamically selects tolerance based on HS chapter.
    """

    @pytest.fixture()
    def engine(self, monkeypatch):
        from customs_assistant.origin.engine import OriginEngine
        monkeypatch.setattr(
            "customs_assistant.origin.engine.get_llm_provider",
            lambda config=None: MagicMock(),
        )
        monkeypatch.setattr(
            "customs_assistant.origin.engine.get_origin_config",
            lambda: MagicMock(provider=MagicMock(value="mock"), model="mock-model"),
        )
        eng = OriginEngine(db_path=":memory:")
        # Force core_store initialisation and seeding
        _ = eng.core_store
        return eng

    def test_get_hs_chapter_method_exists(self, engine):
        """Verify the _get_hs_chapter helper method exists."""
        assert hasattr(engine, '_get_hs_chapter')

    def test_get_hs_chapter_extract_correct(self, engine):
        """Verify _get_hs_chapter extracts correct 2-digit chapter."""
        assert engine._get_hs_chapter("0101") == 1
        assert engine._get_hs_chapter("8501") == 85
        assert engine._get_hs_chapter("6205.20.00.10") == 62
        assert engine._get_hs_chapter("5007.20.00") == 50
        assert engine._get_hs_chapter(None) is None
        assert engine._get_hs_chapter("") is None

    def test_build_context_includes_chapter_specific_tolerance(self, engine):
        """Verify _build_context includes chapter-specific tolerance."""
        from customs_assistant.origin.rules_data import get_agreement_rules

        # Test with textile chapter (55)
        ctx = engine._build_context(
            hs_rules=[],
            articles=[],
            agreement_rules=get_agreement_rules("pem_2023"),
            hs_code="5509",  # Chapter 55 - textiles
            agreement="pem_2023",
        )
        assert "Tolerance" in ctx
        # Should mention the specific tolerance for textiles (8%)
        assert "8" in ctx  # 8% tolerance for textiles

    def test_build_context_agriculture_tolerance(self, engine):
        """Verify agriculture products get correct tolerance."""
        from customs_assistant.origin.rules_data import get_agreement_rules

        ctx = engine._build_context(
            hs_rules=[],
            articles=[],
            agreement_rules=get_agreement_rules("pem_2023"),
            hs_code="0703",  # Chapter 07 - vegetables
            agreement="pem_2023",
        )
        assert "Tolerance" in ctx
        # Should mention 15% for agriculture
        assert "15" in ctx

    def test_build_context_general_manufactured_tolerance(self, engine):
        """Verify general manufactured products get correct tolerance."""
        from customs_assistant.origin.rules_data import get_agreement_rules

        ctx = engine._build_context(
            hs_rules=[],
            articles=[],
            agreement_rules=get_agreement_rules("pem_2023"),
            hs_code="8501",  # Chapter 85 - electrical machinery
            agreement="pem_2023",
        )
        assert "Tolerance" in ctx
        # Should mention 10% for general manufactured goods
        assert "10" in ctx

    def test_tolerance_info_populated_with_rules(self, monkeypatch):
        """Verify OriginResult includes chapter-specific tolerance rules."""
        import asyncio

        from customs_assistant.origin.engine import OriginEngine

        # Mock LLM to return valid JSON (async)
        async def mock_generate(*args, **kwargs):
            return '{"qualifies": true, "confidence": "high", "explanation": "Product qualifies", "conditions": []}'

        mock_llm = MagicMock()
        mock_llm.generate = mock_generate

        monkeypatch.setattr(
            "customs_assistant.origin.engine.get_llm_provider",
            lambda config=None: mock_llm,
        )
        monkeypatch.setattr(
            "customs_assistant.origin.engine.get_origin_config",
            lambda: MagicMock(provider=MagicMock(value="mock"), model="mock-model"),
        )

        async def run_test():
            eng = OriginEngine(db_path=":memory:")
            _ = eng.core_store

            result = await eng.query(
                hs_code="6205",  # Chapter 62 - men's shirts (textiles)
                question="Does this product qualify for preferential origin under PEM?",
                language="en",
            )

            assert result.tolerance is not None
            assert len(result.tolerance.rules) > 0
            assert result.tolerance.applicable_rule is not None
            # Textile should be weight-based
            assert result.tolerance.applicable_rule.type == "weight"
            assert result.tolerance.applicable_rule.rule_text

        asyncio.run(run_test())

    def test_tolerance_info_different_chapters(self, monkeypatch):
        """Verify different HS chapters get different tolerance rules."""
        import asyncio

        from customs_assistant.origin.engine import OriginEngine

        # Mock LLM to return valid JSON (async)
        async def mock_generate(*args, **kwargs):
            return '{"qualifies": true, "confidence": "high", "explanation": "Product qualifies", "conditions": []}'

        mock_llm = MagicMock()
        mock_llm.generate = mock_generate

        monkeypatch.setattr(
            "customs_assistant.origin.engine.get_llm_provider",
            lambda config=None: mock_llm,
        )
        monkeypatch.setattr(
            "customs_assistant.origin.engine.get_origin_config",
            lambda: MagicMock(provider=MagicMock(value="mock"), model="mock-model"),
        )

        async def run_test():
            eng = OriginEngine(db_path=":memory:")
            _ = eng.core_store

            # Test textile chapter (55)
            result_textile = await eng.query(
                hs_code="5509",
                question="Does this qualify under PEM?",
                language="en",
            )
            # Test electronics chapter (85)
            result_electronics = await eng.query(
                hs_code="8501",
                question="Does this qualify under PEM?",
                language="en",
            )

            # Both should have tolerance info
            assert result_textile.tolerance is not None
            assert result_electronics.tolerance is not None

            # But applicable rules should differ
            assert result_textile.tolerance.applicable_rule is not None
            assert result_electronics.tolerance.applicable_rule is not None

            # Textile should be weight-based, electronics value-based
            assert result_textile.tolerance.applicable_rule.type == "weight"
            assert result_electronics.tolerance.applicable_rule.type == "value_exw"

        asyncio.run(run_test())


# ---------------------------------------------------------------------------
# ChapterToleranceInfo Model Tests
# ---------------------------------------------------------------------------

class TestChapterToleranceInfoModel:
    def test_create_info(self):
        info = ChapterToleranceInfo(
            chapters=["50-63"],
            type="weight",
            value=8.0,
            notes="Textile materials"
        )
        assert info.chapters == ["50-63"]
        assert info.type == "weight"
        assert info.value == 8.0
        assert info.notes == "Textile materials"
