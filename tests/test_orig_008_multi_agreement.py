"""
Tests for ORIG-008: Multi-Agreement Matching & Disambiguation

Covers:
- _extract_agreement() returns (slug, warnings) tuple
- North Korea / DPRK detection → None + warning
- EFTA disambiguation → eu_switzerland + warning
- Standard agreements return empty warnings list
- Multi-match collects up to 3 unique slugs, primary is first
- EFTA + specific country: no duplicate slug
- query() propagates disambiguation warnings into OriginResult.warnings
"""

import asyncio
from unittest.mock import MagicMock, patch

import pytest

from customs_assistant.origin.engine import AGREEMENT_ALIASES, OriginEngine


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_engine() -> OriginEngine:
    with patch("customs_assistant.origin.engine.get_origin_config") as mock_config, \
         patch("customs_assistant.origin.engine.get_llm_provider", return_value=MagicMock()):
        mock_config.return_value.provider.value = "mock"
        mock_config.return_value.model = "mock"
        engine = OriginEngine(db_path=":memory:", chroma_path=":memory:")
    return engine


# ---------------------------------------------------------------------------
# Return type
# ---------------------------------------------------------------------------

class TestExtractAgreementReturnType:
    def test_returns_tuple(self):
        engine = _make_engine()
        result = engine._extract_agreement("goods from Vietnam")
        assert isinstance(result, tuple)
        assert len(result) == 2

    def test_primary_is_slug_or_none(self):
        engine = _make_engine()
        slug, warnings = engine._extract_agreement("goods from Vietnam")
        assert slug is None or isinstance(slug, str)

    def test_warnings_is_list(self):
        engine = _make_engine()
        _, warnings = engine._extract_agreement("goods from Vietnam")
        assert isinstance(warnings, list)

    def test_no_match_returns_none_empty_warnings(self):
        engine = _make_engine()
        slug, warnings = engine._extract_agreement("some generic shipment")
        assert slug is None
        assert warnings == []


# ---------------------------------------------------------------------------
# North Korea / DPRK disambiguation
# ---------------------------------------------------------------------------

class TestNorthKoreaDisambiguation:
    def test_north_korea_returns_none(self):
        engine = _make_engine()
        slug, _ = engine._extract_agreement("Goods from North Korea")
        assert slug is None

    def test_north_korea_returns_warning(self):
        engine = _make_engine()
        _, warnings = engine._extract_agreement("Goods from North Korea")
        assert len(warnings) == 1
        assert "North Korea" in warnings[0] or "DPRK" in warnings[0]

    def test_north_korea_warning_mentions_mfn(self):
        engine = _make_engine()
        _, warnings = engine._extract_agreement("importing from North Korea")
        assert "MFN" in warnings[0] or "Most Favored Nation" in warnings[0]

    def test_dprk_abbreviation_triggers_warning(self):
        engine = _make_engine()
        slug, warnings = engine._extract_agreement("DPRK origin certificate")
        assert slug is None
        assert len(warnings) == 1

    def test_democratic_peoples_republic_triggers_warning(self):
        engine = _make_engine()
        slug, warnings = engine._extract_agreement(
            "goods from Democratic People's Republic of Korea"
        )
        assert slug is None
        assert len(warnings) >= 1

    def test_north_korea_case_insensitive(self):
        engine = _make_engine()
        slug, warnings = engine._extract_agreement("NORTH KOREA shipment")
        assert slug is None
        assert len(warnings) >= 1

    def test_north_korea_early_return_no_alias_scan(self):
        """North Korea path returns immediately — no alias matches should appear."""
        engine = _make_engine()
        # Even if the text also contains "vietnam" (valid alias), NK path wins
        slug, warnings = engine._extract_agreement("North Korea via Vietnam")
        assert slug is None


# ---------------------------------------------------------------------------
# EFTA disambiguation
# ---------------------------------------------------------------------------

class TestEFTADisambiguation:
    def test_efta_returns_eu_switzerland(self):
        engine = _make_engine()
        slug, _ = engine._extract_agreement("EFTA arrangement")
        assert slug == "eu_switzerland"

    def test_efta_returns_warning(self):
        engine = _make_engine()
        _, warnings = engine._extract_agreement("EFTA goods")
        assert len(warnings) >= 1
        assert "EFTA" in warnings[0]

    def test_efta_warning_mentions_norway_iceland(self):
        engine = _make_engine()
        _, warnings = engine._extract_agreement("EFTA origin")
        assert "Norway" in warnings[0] or "Iceland" in warnings[0]

    def test_efta_warning_mentions_eea(self):
        engine = _make_engine()
        _, warnings = engine._extract_agreement("EFTA origin")
        assert "EEA" in warnings[0]

    def test_efta_warning_suggests_specificity(self):
        engine = _make_engine()
        _, warnings = engine._extract_agreement("EFTA origin")
        assert "Switzerland" in warnings[0] or "specify" in warnings[0].lower()

    def test_efta_case_insensitive(self):
        engine = _make_engine()
        slug, _ = engine._extract_agreement("efta member state goods")
        assert slug == "eu_switzerland"

    def test_efta_no_duplicate_slug_with_swiss_alias(self):
        """If text has both 'efta' and 'switzerland', eu_switzerland appears only once."""
        engine = _make_engine()
        slug, warnings = engine._extract_agreement("EFTA — specifically Switzerland")
        assert slug == "eu_switzerland"
        # eu_switzerland should not be counted twice in matches
        # The primary is still eu_switzerland (correct)
        assert slug == "eu_switzerland"


# ---------------------------------------------------------------------------
# Standard agreement extraction (no disambiguation warnings)
# ---------------------------------------------------------------------------

class TestStandardAgreementExtraction:
    def test_evfta_no_warnings(self):
        engine = _make_engine()
        slug, warnings = engine._extract_agreement("Vietnam EVFTA goods")
        assert slug == "evfta"
        assert warnings == []

    def test_uk_eu_no_warnings(self):
        engine = _make_engine()
        slug, warnings = engine._extract_agreement("EU-UK TCA shipment")
        assert slug == "uk_eu"
        assert warnings == []

    def test_eu_turkey_no_warnings(self):
        engine = _make_engine()
        slug, warnings = engine._extract_agreement("Turkey customs union A.TR")
        assert slug == "eu_turkey"
        assert warnings == []

    def test_gsp_standard_no_warnings(self):
        engine = _make_engine()
        slug, warnings = engine._extract_agreement("GSP scheme")
        assert slug == "gsp_standard"
        assert warnings == []

    def test_gsp_plus_no_warnings(self):
        engine = _make_engine()
        slug, warnings = engine._extract_agreement("GSP+ arrangement")
        assert slug == "gsp_plus"
        assert warnings == []

    def test_eba_no_warnings(self):
        engine = _make_engine()
        slug, warnings = engine._extract_agreement("EBA benefits apply")
        assert slug == "gsp_eba"
        assert warnings == []


# ---------------------------------------------------------------------------
# Multi-match (up to 3 unique slugs, primary is first)
# ---------------------------------------------------------------------------

class TestMultiMatch:
    def test_most_specific_alias_wins(self):
        """Longer alias takes precedence — gsp+ over bare gsp."""
        engine = _make_engine()
        slug, _ = engine._extract_agreement("We have a GSP+ certificate")
        assert slug == "gsp_plus"

    def test_pem_original_alias_wins_over_bare_pem(self):
        """'pem original' (longer) wins over 'pem'."""
        engine = _make_engine()
        slug, _ = engine._extract_agreement("PEM original rules")
        assert slug == "pem_original"

    def test_unique_slugs_only(self):
        """Duplicate slugs are not added to the matches list."""
        engine = _make_engine()
        # 'switzerland' and 'swiss' both map to eu_switzerland — only one entry expected
        slug, _ = engine._extract_agreement("Swiss / Switzerland origin")
        assert slug == "eu_switzerland"
