"""
Test script for origin module improvements.

Run with:
    python -m customs_assistant.origin.test_rules_data
    
Or from e2e directory:
    python src/customs_assistant/origin/test_rules_data.py
"""

from customs_assistant.origin.rules_data import (
    get_agreement_rules,
    get_all_agreement_slugs,
    get_cumulation_summary,
    get_tolerance_summary,
    get_proof_summary,
    AGREEMENT_RULES,
    CumulationType,
)
from customs_assistant.core.models import (
    CumulationInfo,
    ToleranceInfo,
    ProofOfOriginInfo,
    OriginResult,
    ConfidenceLevel,
)


def test_agreement_rules_data():
    """Test that all agreements have complete rules data."""
    print("=" * 60)
    print("TEST 1: Agreement Rules Data Completeness")
    print("=" * 60)
    
    slugs = get_all_agreement_slugs()
    print(f"\n✓ Found {len(slugs)} agreements: {slugs}")
    
    for slug in slugs:
        rules = get_agreement_rules(slug)
        assert rules is not None, f"Missing rules for {slug}"
        assert rules.cumulation is not None, f"Missing cumulation for {slug}"
        assert rules.tolerance is not None, f"Missing tolerance for {slug}"
        assert len(rules.proof_requirements.accepted_proofs) > 0, f"Missing proof types for {slug}"
        assert len(rules.insufficient_operations) > 0, f"Missing insufficient ops for {slug}"
        print(f"  ✓ {slug}: cumulation={rules.cumulation.cumulation_type.value}, "
              f"tolerance={len(rules.tolerance.rules)} chapter rules, "
              f"proofs={len(rules.proof_requirements.accepted_proofs)}")
    
    print("\n✓ All agreements have complete data")


def test_cumulation_types():
    """Test cumulation type coverage."""
    print("\n" + "=" * 60)
    print("TEST 2: Cumulation Types")
    print("=" * 60)
    
    cumulation_types_found = set()
    
    for slug, rules in AGREEMENT_RULES.items():
        ctype = rules.cumulation.cumulation_type
        cumulation_types_found.add(ctype)
        
        if ctype == CumulationType.DIAGONAL:
            assert len(rules.cumulation.partner_countries) > 2, \
                f"{slug} diagonal should have >2 partners"
            print(f"  ✓ {slug}: DIAGONAL with {len(rules.cumulation.partner_countries)} partners")
            if rules.cumulation.diagonal_zone:
                print(f"    Zone: {rules.cumulation.diagonal_zone}")
        else:
            print(f"  ✓ {slug}: {ctype.value}")
    
    print(f"\n✓ Cumulation types covered: {[t.value for t in cumulation_types_found]}")


def test_tolerance_textile_rules():
    """Test chapter-specific tolerance rules."""
    print("\n" + "=" * 60)
    print("TEST 3: Tolerance / De Minimis Rules")
    print("=" * 60)

    for slug, rules in AGREEMENT_RULES.items():
        tol = rules.tolerance
        assert len(tol.rules) > 0, f"{slug}: must have at least one chapter tolerance rule"

        for rule in tol.rules:
            assert rule.type in ("value_exw", "weight"), \
                f"{slug}: invalid tolerance type '{rule.type}'"
            assert rule.value >= 0, f"{slug}: tolerance value must be non-negative"

        # Every agreement must cover chapter 85 (electronics — common query)
        rule_85 = tol.get_rule_for_chapter(85)
        assert rule_85 is not None, f"{slug}: must have a rule covering Ch. 85"

        basis = "by weight" if tol.get_rule_for_chapter(55) and tol.get_rule_for_chapter(55).type == "weight" else "by value"
        print(f"  ✓ {slug}: {len(tol.rules)} rule(s), Ch.85={rule_85.value}%, textiles={basis}")

    print("\n✓ All tolerance rules valid")


def test_proof_of_origin_types():
    """Test proof of origin coverage."""
    print("\n" + "=" * 60)
    print("TEST 4: Proof of Origin Types")
    print("=" * 60)
    
    all_proof_types = set()
    
    for slug, rules in AGREEMENT_RULES.items():
        proofs = [p.value for p in rules.proof_requirements.accepted_proofs]
        all_proof_types.update(proofs)
        print(f"  ✓ {slug}: {proofs}")
        if rules.proof_requirements.approved_exporter_threshold_eur:
            print(f"    Approved exporter threshold: {rules.proof_requirements.approved_exporter_threshold_eur}€")
        if rules.proof_requirements.rex_applicable:
            print(f"    REX system applicable")
    
    print(f"\n✓ Proof types covered: {all_proof_types}")


def test_insufficient_operations():
    """Test insufficient operations lists."""
    print("\n" + "=" * 60)
    print("TEST 5: Insufficient Operations")
    print("=" * 60)
    
    for slug, rules in AGREEMENT_RULES.items():
        ops = rules.insufficient_operations
        print(f"  ✓ {slug}: {len(ops)} operations defined")
        
        # Check for common ones that should be in all agreements
        ops_lower = [o.lower() for o in ops]
        assert any('packaging' in o or 'packing' in o for o in ops_lower), \
            f"{slug} should include packaging operations"
    
    print("\n✓ All insufficient operations lists valid")


def test_summary_functions():
    """Test the summary helper functions."""
    print("\n" + "=" * 60)
    print("TEST 6: Summary Functions")
    print("=" * 60)
    
    for slug in get_all_agreement_slugs():
        cum_sum = get_cumulation_summary(slug)
        tol_sum = get_tolerance_summary(slug)
        proof_sum = get_proof_summary(slug)
        
        assert len(cum_sum) > 0, f"Empty cumulation summary for {slug}"
        assert len(tol_sum) > 0, f"Empty tolerance summary for {slug}"
        assert len(proof_sum) > 0, f"Empty proof summary for {slug}"
        
        print(f"\n  {slug}:")
        print(f"    Cumulation: {cum_sum[:80]}...")
        print(f"    Tolerance: {tol_sum[:80]}...")
        print(f"    Proof: {proof_sum[:80]}...")
    
    print("\n✓ All summary functions work")


def test_model_instantiation():
    """Test that the new model classes can be instantiated."""
    print("\n" + "=" * 60)
    print("TEST 7: Model Instantiation")
    print("=" * 60)
    
    # Test CumulationInfo
    cum = CumulationInfo(
        type="diagonal",
        partner_countries=["Norway", "Switzerland", "Turkey"],
        zone="PEM zone",
        notes="Diagonal cumulation applies"
    )
    print(f"  ✓ CumulationInfo: {cum.type}, {len(cum.partner_countries)} partners")
    
    # Test ToleranceInfo
    tol = ToleranceInfo(
        general_percent=10.0,
        textile_percent=8.0,
        applies_to_product=True,
        notes="Standard de minimis"
    )
    print(f"  ✓ ToleranceInfo: {len(tol.rules)} chapter rules, notes='{tol.notes}'")
    
    # Test ProofOfOriginInfo
    proof = ProofOfOriginInfo(
        accepted_proofs=["EUR.1", "EUR-MED", "Origin statement on invoice"],
        threshold_eur=6000,
        requires_approved_exporter=False,
        notes="EUR.1 for shipments over 6000 EUR"
    )
    print(f"  ✓ ProofOfOriginInfo: {len(proof.accepted_proofs)} proofs, threshold={proof.threshold_eur}")
    
    # Test full OriginResult with new fields (ORIG-002: use status instead of qualifies_preferential)
    result = OriginResult(
        hs_code="8703.23",
        agreement="EU-UK TCA",
        status="likely_qualifies",
        confidence=ConfidenceLevel.MEDIUM,
        explanation="Product qualifies under CTH rule",
        cumulation=cum,
        tolerance=tol,
        proof_of_origin=proof,
        insufficient_operations=["Simple assembly", "Repackaging"],
        warnings=["Verify supplier declarations for non-originating materials"],
        is_preliminary=True,
    )
    print(f"  ✓ OriginResult: {result.hs_code}, {result.agreement}")
    print(f"    - cumulation: {result.cumulation.type if result.cumulation else 'N/A'}")
    print(f"    - tolerance: {len(result.tolerance.rules)} chapter rules")
    print(f"    - proof_of_origin: {len(result.proof_of_origin.accepted_proofs)} types")
    print(f"    - insufficient_operations: {len(result.insufficient_operations)} items")
    print(f"    - warnings: {len(result.warnings)} items")
    print(f"    - is_preliminary: {result.is_preliminary}")
    
    print("\n✓ All models instantiate correctly")


def main():
    """Run all tests."""
    print("\n" + "=" * 60)
    print("ORIGIN MODULE TEST SUITE")
    print("=" * 60)
    
    try:
        test_agreement_rules_data()
        test_cumulation_types()
        test_tolerance_textile_rules()
        test_proof_of_origin_types()
        test_insufficient_operations()
        test_summary_functions()
        test_model_instantiation()
        
        print("\n" + "=" * 60)
        print("✅ ALL TESTS PASSED")
        print("=" * 60 + "\n")
        
    except AssertionError as e:
        print(f"\n❌ TEST FAILED: {e}")
        raise
    except Exception as e:
        print(f"\n❌ ERROR: {e}")
        raise


if __name__ == "__main__":
    main()
