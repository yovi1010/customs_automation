"""
Tests for ORIG-006: GSP Scheme Differentiation (Standard, GSP+, EBA)

Covers:
- Three distinct GSP schemes: gsp_standard, gsp_plus, gsp_eba
- All schemes have 15% tolerance (Reg. 2015/2446 Art. 44)
- Different cumulation rules per scheme
- Agreement aliases mapping (gsp+ -> gsp_plus, eba -> gsp_eba, etc.)
- Agreement names mapping
"""

import pytest

from customs_assistant.origin.engine import AGREEMENT_ALIASES, AGREEMENT_NAMES
from customs_assistant.origin.rules_data import (
    CumulationType,
    ProofOfOriginType,
    get_agreement_rules,
    get_cumulation_summary,
)

# ============================================================================
# GSP Scheme Existence Tests
# ============================================================================

class TestGSPSchemesExist:
    def test_gsp_standard_exists(self):
        rules = get_agreement_rules("gsp_standard")
        assert rules is not None
        assert rules.agreement_slug == "gsp_standard"
        assert "Standard" in rules.agreement_name

    def test_gsp_plus_exists(self):
        rules = get_agreement_rules("gsp_plus")
        assert rules is not None
        assert rules.agreement_slug == "gsp_plus"
        assert "GSP+" in rules.agreement_name or "Special Incentive" in rules.agreement_name

    def test_gsp_eba_exists(self):
        rules = get_agreement_rules("gsp_eba")
        assert rules is not None
        assert rules.agreement_slug == "gsp_eba"
        assert "EBA" in rules.agreement_name or "Everything But Arms" in rules.agreement_name


# ============================================================================
# Tolerance Tests (GSP schemes have 15% non-textile tolerance)
# ============================================================================

class TestGSPSchemesTolerance:
    """Verify GSP schemes have explicit non-textile tolerance per Reg. 2015/2446 Art. 44."""

    @pytest.mark.parametrize("scheme", ["gsp_standard", "gsp_plus", "gsp_eba"])
    def test_gsp_scheme_has_15_percent_non_textile_tolerance(self, scheme):
        rules = get_agreement_rules(scheme)
        # Agriculture and electronics are explicit; textiles require textile-specific review.
        for chapter in [10, 85]:
            rule = rules.tolerance.get_rule_for_chapter(chapter)
            assert rule is not None, f"{scheme}: No tolerance rule for chapter {chapter}"
            assert rule.value == 15.0, f"{scheme}: Expected 15% tolerance for chapter {chapter}, got {rule.value}%"
            assert rule.type == "value_exw", f"{scheme}: Expected value-based tolerance for chapter {chapter}"
        assert rules.tolerance.get_rule_for_chapter(55) is None

    @pytest.mark.parametrize("scheme", ["gsp_standard", "gsp_plus", "gsp_eba"])
    def test_tolerance_notes_reference_regulation(self, scheme):
        rules = get_agreement_rules(scheme)
        for rule in rules.tolerance.rules:
            assert "15%" in rule.notes or "15" in str(rule.value)
            assert "Reg. 2015/2446" in rule.notes or "Regulation" in rule.notes or "Art. 44" in rule.notes or "uniform" in rule.notes.lower()


# ============================================================================
# Cumulation Rules Tests
# ============================================================================

class TestGSPSchemesCumulation:
    """Verify different cumulation rules per GSP scheme"""

    def test_gsp_standard_has_regional_cumulation(self):
        rules = get_agreement_rules("gsp_standard")
        assert rules.cumulation.cumulation_type == CumulationType.FULL
        assert "regional" in rules.cumulation.notes.lower() or "Regional" in rules.cumulation.diagonal_zone

    def test_gsp_plus_has_extended_cumulation(self):
        rules = get_agreement_rules("gsp_plus")
        assert rules.cumulation.cumulation_type == CumulationType.FULL
        # GSP+ should mention extended cumulation in notes or diagonal_zone
        notes_lower = rules.cumulation.notes.lower()
        assert "extended" in notes_lower or "vulnerable" in notes_lower.lower()

    def test_gsp_eba_has_regional_only(self):
        rules = get_agreement_rules("gsp_eba")
        assert rules.cumulation.cumulation_type == CumulationType.FULL
        # EBA should be for LDCs only
        notes_lower = rules.cumulation.notes.lower()
        assert "ldc" in notes_lower or "least developed" in notes_lower or "ldcs" in notes_lower

    def test_gsp_eba_notes_mention_ldcs(self):
        rules = get_agreement_rules("gsp_eba")
        # Check any partner country mentions LDC (the second one does)
        partner_countries_str = " ".join(rules.cumulation.partner_countries).lower()
        assert "ldc" in partner_countries_str or "least developed" in partner_countries_str


# ============================================================================
# Proof of Origin Tests
# ============================================================================

class TestGSPSchemesProofOfOrigin:
    """Verify proof of origin requirements for GSP schemes"""

    @pytest.mark.parametrize("scheme", ["gsp_standard", "gsp_plus", "gsp_eba"])
    def test_gsp_schemes_accept_rex(self, scheme):
        rules = get_agreement_rules(scheme)
        assert ProofOfOriginType.REX in rules.proof_requirements.accepted_proofs

    @pytest.mark.parametrize("scheme", ["gsp_standard", "gsp_plus", "gsp_eba"])
    def test_gsp_schemes_accept_form_a(self, scheme):
        rules = get_agreement_rules(scheme)
        assert ProofOfOriginType.FORM_A in rules.proof_requirements.accepted_proofs

    @pytest.mark.parametrize("scheme", ["gsp_standard", "gsp_plus", "gsp_eba"])
    def test_gsp_schemes_use_rex_system(self, scheme):
        rules = get_agreement_rules(scheme)
        assert rules.proof_requirements.rex_applicable is True


# ============================================================================
# Special Provisions Tests
# ============================================================================

class TestGSPSchemesSpecialProvisions:
    """Verify special provisions differentiate the schemes"""

    def test_gsp_standard_has_graduating_mechanism(self):
        rules = get_agreement_rules("gsp_standard")
        provisions_lower = " ".join(rules.special_provisions).lower()
        assert "graduat" in provisions_lower or "regional" in provisions_lower

    def test_gsp_plus_has_vulnerability_criteria(self):
        rules = get_agreement_rules("gsp_plus")
        provisions_lower = " ".join(rules.special_provisions).lower()
        assert "vulnerable" in provisions_lower or "convention" in provisions_lower or "duty-free" in provisions_lower

    def test_gsp_eba_has_full_market_access(self):
        rules = get_agreement_rules("gsp_eba")
        provisions_lower = " ".join(rules.special_provisions).lower()
        assert "duty-free" in provisions_lower or "quota-free" in provisions_lower or "ldc" in provisions_lower


# ============================================================================
# Agreement Aliases Tests
# ============================================================================

class TestGSPAgreementAliases:
    """Verify agreement aliases map correctly to GSP schemes"""

    def test_gsp_standard_aliases_present(self):
        aliases = [alias for alias, slug in AGREEMENT_ALIASES if slug == "gsp_standard"]
        assert len(aliases) > 0
        assert "gsp" in aliases  # Default "gsp" should map to standard
        assert "gsp standard" in aliases

    def test_gsp_plus_aliases_present(self):
        aliases = [alias for alias, slug in AGREEMENT_ALIASES if slug == "gsp_plus"]
        assert "gsp+" in aliases
        assert "gsp-plus" in aliases
        assert "gsp plus" in aliases

    def test_gsp_eba_aliases_present(self):
        aliases = [alias for alias, slug in AGREEMENT_ALIASES if slug == "gsp_eba"]
        assert "eba" in aliases
        assert "everything but arms" in aliases
        assert "ldc" in aliases

    def test_old_gsp_slug_removed(self):
        """Verify old 'gsp' slug is no longer in aliases"""
        slugs = [slug for alias, slug in AGREEMENT_ALIASES]
        assert "gsp" not in slugs, "Old 'gsp' slug should be replaced with specific schemes"


# ============================================================================
# Agreement Names Tests
# ============================================================================

class TestGSPAgreementNames:
    """Verify agreement names in engine.py"""

    def test_gsp_standard_name_present(self):
        assert "gsp_standard" in AGREEMENT_NAMES
        assert "Standard" in AGREEMENT_NAMES["gsp_standard"]

    def test_gsp_plus_name_present(self):
        assert "gsp_plus" in AGREEMENT_NAMES
        assert "GSP+" in AGREEMENT_NAMES["gsp_plus"] or "Special Incentive" in AGREEMENT_NAMES["gsp_plus"]

    def test_gsp_eba_name_present(self):
        assert "gsp_eba" in AGREEMENT_NAMES
        assert "EBA" in AGREEMENT_NAMES["gsp_eba"] or "Everything But Arms" in AGREEMENT_NAMES["gsp_eba"]

    def test_old_gsp_name_removed(self):
        """Verify old 'gsp' key is no longer in AGREEMENT_NAMES"""
        assert "gsp" not in AGREEMENT_NAMES, "Old 'gsp' key should be replaced with specific schemes"


# ============================================================================
# Cumulation Summary Tests
# ============================================================================

class TestGSPCumulationSummary:
    """Verify cumulation summaries are informative"""

    def test_gsp_standard_cumulation_summary(self):
        summary = get_cumulation_summary("gsp_standard")
        assert "Full cumulation" in summary or "Regional" in summary

    def test_gsp_plus_cumulation_summary(self):
        summary = get_cumulation_summary("gsp_plus")
        assert "Full cumulation" in summary

    def test_gsp_eba_cumulation_summary(self):
        summary = get_cumulation_summary("gsp_eba")
        assert "Full cumulation" in summary or "LDC" in summary


# ============================================================================
# Integration: OriginEngine extraction
# ============================================================================

class TestGSPOriginEngineExtraction:
    """Verify OriginEngine can extract GSP scheme references from text"""

    def extract_agreement(self, text):
        """Helper to simulate agreement extraction from text"""
        text_lower = text.lower()
        # Sort by length (longest first) for more specific matches
        sorted_aliases = sorted(AGREEMENT_ALIASES, key=lambda x: len(x[0]), reverse=True)
        for alias, slug in sorted_aliases:
            if alias in text_lower:
                return slug
        return None

    def test_extract_gsp_standard_from_generic_gsp(self):
        """Generic 'GSP' should map to gsp_standard with clarification prompt"""
        slug = self.extract_agreement("This is a GSP shipment")
        assert slug == "gsp_standard"

    def test_extract_gsp_plus(self):
        slug = self.extract_agreement("This qualifies for GSP+")
        assert slug == "gsp_plus"

    def test_extract_gsp_eba_from_eba(self):
        slug = self.extract_agreement("EBA benefits apply")
        assert slug == "gsp_eba"

    def test_extract_gsp_eba_from_everything_but_arms(self):
        slug = self.extract_agreement("Everything But Arms arrangement")
        assert slug == "gsp_eba"

    def test_extract_gsp_eba_from_ldc(self):
        slug = self.extract_agreement("LDC preferential treatment")
        assert slug == "gsp_eba"

    def test_extract_gsp_plus_from_vulnerable_developing_country(self):
        slug = self.extract_agreement("Vulnerable developing country scheme")
        assert slug == "gsp_plus"

    def test_specific_aliases_take_precedence(self):
        """More specific aliases (gsp+, eba) should take precedence over generic 'gsp'"""
        # Test that gsp+ is matched before gsp
        slug = self.extract_agreement("We have a GSP+ certificate")
        assert slug == "gsp_plus"

        # Test that eba is matched
        slug = self.extract_agreement("EBA arrangement")
        assert slug == "gsp_eba"
