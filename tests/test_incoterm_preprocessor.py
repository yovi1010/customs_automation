from datetime import date
from decimal import Decimal

import pytest

from customs_assistant.valuation.incoterm_preprocessor import IncotermPreprocessor
from customs_assistant.valuation.models import ValuationInput


@pytest.fixture
def base_input():
    return ValuationInput(
        base_price=Decimal("1000.00"),
        currency="EUR",
        invoice_date=date(2023, 1, 1),
    )

def test_exw_freight_insurance_provided(base_input):
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "EXW"
    base_input.freight_to_eu_border = Decimal("100.00")
    base_input.insurance_cost = Decimal("20.00")

    result = preprocessor.enrich(base_input)

    assert result.additions.transport_to_border == Decimal("100.00")
    assert result.additions.insurance == Decimal("20.00")
    assert result.insurance_estimated is False

def test_fob_freight_insurance_provided(base_input):
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "FOB"
    base_input.freight_to_eu_border = Decimal("100.00")
    base_input.insurance_cost = Decimal("20.00")

    result = preprocessor.enrich(base_input)

    assert result.additions.transport_to_border == Decimal("100.00")
    assert result.additions.insurance == Decimal("20.00")
    assert result.insurance_estimated is False

def test_exw_freight_only_insurance_estimated(base_input):
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "EXW"
    base_input.freight_to_eu_border = Decimal("100.00")
    # No insurance_cost provided

    result = preprocessor.enrich(base_input)

    assert result.additions.transport_to_border == Decimal("100.00")
    # Insurance estimated: 1000 * 0.003 = 3.00
    assert result.additions.insurance == Decimal("3.30")
    assert result.insurance_estimated is True
    assert any("fallback rate of 0.3%" in w.lower() for w in result.warnings)

def test_batch_filing_can_disable_missing_insurance_estimate(base_input):
    """Declaration/batch filing may surface missing insurance without adding an estimate."""

    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "FCA"
    base_input.freight_to_eu_border = Decimal("100.00")
    base_input.allow_insurance_estimate = False

    result = preprocessor.enrich(base_input)

    assert result.additions.transport_to_border == Decimal("100.00")
    assert result.additions.insurance == Decimal("0")
    assert result.insurance_estimated is False
    assert result.requires_human_review is True
    assert "insurance_cost_missing_no_estimate" in result.review_required_assumptions
    assert any("insurance_cost_missing_no_estimate" in w for w in result.warnings)

def test_fob_no_freight_insurance_estimated(base_input):
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "FOB"
    # No freight_to_eu_border provided
    # No insurance_cost provided

    result = preprocessor.enrich(base_input)

    assert result.additions.transport_to_border == Decimal("0") # No freight added
    # Insurance estimated: 1000 * 0.003 = 3.00
    assert result.additions.insurance == Decimal("3.00")
    assert result.insurance_estimated is True
    assert any("fallback rate of 0.3%" in w.lower() for w in result.warnings)

def test_cfr_insurance_estimated(base_input):
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "CFR"
    # No freight needed (included in CFR)
    # No insurance provided

    result = preprocessor.enrich(base_input)

    assert result.additions.transport_to_border == Decimal("0")
    # Insurance estimated: 1000 * 0.003 = 3.00
    assert result.additions.insurance == Decimal("3.00")
    assert result.insurance_estimated is True
    assert any("fallback rate of 0.3%" in w.lower() for w in result.warnings)

def test_cpt_insurance_provided(base_input):
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "CPT"
    base_input.insurance_cost = Decimal("15.00")

    result = preprocessor.enrich(base_input)

    assert result.additions.transport_to_border == Decimal("0")
    assert result.additions.insurance == Decimal("15.00")
    assert result.insurance_estimated is False

def test_cif_no_changes(base_input):
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "CIF"
    base_input.freight_to_eu_border = Decimal("100.00") # Should be ignored for additions logic?
    # Usually CIF includes insurance and freight.
    # If freight_to_eu_border provided, we might ignore it or user might have provided it mistakenly.
    # Preprocessor logic for CIF/CIP/DAP/DDP is to do nothing.

    result = preprocessor.enrich(base_input)

    assert result.additions.transport_to_border == Decimal("0")
    assert result.additions.insurance == Decimal("0")
    assert result.insurance_estimated is False

def test_dap_no_changes(base_input):
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "DAP"
    base_input.freight_to_eu_border = Decimal("100.00")

    result = preprocessor.enrich(base_input)

    assert result.additions.transport_to_border == Decimal("0")
    assert result.additions.insurance == Decimal("0")
    assert result.insurance_estimated is False

def test_missing_incoterm(base_input):
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = None

    result = preprocessor.enrich(base_input)

    assert result.additions.transport_to_border == Decimal("0")
    assert result.additions.insurance == Decimal("0")

def test_custom_insurance_rate(base_input):
    preprocessor = IncotermPreprocessor(default_insurance_rate=0.01) # 1%
    base_input.incoterm = "EXW"

    result = preprocessor.enrich(base_input)

    # 1000 * 0.01 = 10.00
    assert result.additions.insurance == Decimal("10.00")
    assert result.insurance_estimated is True
    assert any("fallback rate of 1%" in w.lower() for w in result.warnings)

def test_insurance_rounding(base_input):
    preprocessor = IncotermPreprocessor()
    base_input.base_price = Decimal("100.12")
    base_input.incoterm = "EXW"

    # 100.12 * 0.003 = 0.30036 -> 0.30

    result = preprocessor.enrich(base_input)

    assert result.additions.insurance == Decimal("0.30")
    assert result.insurance_estimated is True

def test_accumulation_with_existing_additions(base_input):
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "EXW"
    base_input.additions.transport_to_border = Decimal("50.00")
    base_input.freight_to_eu_border = Decimal("20.00")

    result = preprocessor.enrich(base_input)

    # 50 + 20 = 70
    assert result.additions.transport_to_border == Decimal("70.00")
    # Insurance estimated: 1000 * 0.003 = 3.00
    assert result.additions.insurance == Decimal("3.21")

@pytest.mark.parametrize("incoterm", ["FCA", "FAS"])
def test_fca_fas_logic(base_input, incoterm):
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = incoterm
    base_input.freight_to_eu_border = Decimal("100.00")

    result = preprocessor.enrich(base_input)

    assert result.additions.transport_to_border == Decimal("100.00")
    # Insurance estimated
    assert result.additions.insurance == Decimal("3.30")
    assert result.insurance_estimated is True
    assert any("fallback rate of 0.3%" in w.lower() for w in result.warnings)

@pytest.mark.parametrize("incoterm", ["CIP"])
def test_cip_logic(base_input, incoterm):
    """
    Verify CIP behavior:
    - Insurance is included in the price (UCC Art 71(1)(e)).
    - No automatic insurance addition is required.
    """
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = incoterm
    base_input.freight_to_eu_border = Decimal("100.00")

    result = preprocessor.enrich(base_input)

    # Should be no additions (similar to CIF)
    assert result.additions.transport_to_border == Decimal("0")
    assert result.additions.insurance == Decimal("0")
    assert result.insurance_estimated is False

@pytest.mark.parametrize("incoterm", ["DPU"])
def test_dpu_logic(base_input, incoterm):
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = incoterm
    base_input.freight_to_eu_border = Decimal("100.00")

    result = preprocessor.enrich(base_input)

    assert result.additions.transport_to_border == Decimal("0")
    assert result.additions.insurance == Decimal("0")
    assert result.insurance_estimated is False


def test_ddp_no_eu_duties_deduction_sets_flag_and_warning(base_input):
    """VAL-301: DDP without eu_duties_taxes deduction sets flag and warning."""
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "DDP"
    base_input.freight_to_eu_border = Decimal("100.00")

    result = preprocessor.enrich(base_input)

    assert result.ddp_deduction_pending is True
    assert any("DDP term detected" in w and "Art. 72(e)" in w for w in result.warnings)
    assert result.additions.transport_to_border == Decimal("0")
    assert result.additions.insurance == Decimal("0")
    assert result.insurance_estimated is False


def test_ddp_with_eu_duties_deduction_no_flag(base_input):
    """VAL-301: DDP with eu_duties_taxes already provided does NOT set flag."""
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "DDP"
    base_input.deductions.eu_duties_taxes = Decimal("50.00")

    result = preprocessor.enrich(base_input)

    assert result.ddp_deduction_pending is False
    assert not any("DDP term detected" in w for w in result.warnings)


def test_non_ddp_no_ddp_flag(base_input):
    """VAL-301: Non-DDP incoterms never set ddp_deduction_pending."""
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "CIF"

    result = preprocessor.enrich(base_input)

    assert result.ddp_deduction_pending is False

def test_fob_missing_freight_warning(base_input):
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "FOB"
    base_input.freight_to_eu_border = None

    result = preprocessor.enrich(base_input)

    assert "Freight cost required for FOB but not provided" in result.warnings
    assert any("fallback rate of 0.3%" in w.lower() for w in result.warnings)

def test_fca_missing_freight_warning(base_input):
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "FCA"
    base_input.freight_to_eu_border = None

    result = preprocessor.enrich(base_input)

    assert "Freight cost required for FCA but not provided" in result.warnings
    assert any("fallback rate of 0.3%" in w.lower() for w in result.warnings)

def test_fas_missing_freight_warning(base_input):
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "FAS"
    base_input.freight_to_eu_border = None

    result = preprocessor.enrich(base_input)

    assert "Freight cost required for FAS but not provided" in result.warnings
    assert any("fallback rate of 0.3%" in w.lower() for w in result.warnings)

def test_exw_missing_freight_warning(base_input):
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "EXW"
    base_input.freight_to_eu_border = None

    result = preprocessor.enrich(base_input)

    assert "Freight cost required for EXW but not provided" in result.warnings
    assert any("fallback rate of 0.3%" in w.lower() for w in result.warnings)

def test_fob_with_freight_no_warning(base_input):
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "FOB"
    base_input.freight_to_eu_border = Decimal("100.00")

    result = preprocessor.enrich(base_input)

    # No freight warning, but insurance fallback warning is still present
    assert not any("Freight cost required" in w for w in result.warnings)
    assert any("fallback rate of 0.3%" in w.lower() for w in result.warnings)


def test_exw_with_insurance_no_fallback_warning(base_input):
    """When actual insurance cost is provided, no fallback warning should appear."""
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "EXW"
    base_input.freight_to_eu_border = Decimal("100.00")
    base_input.insurance_cost = Decimal("25.00")

    result = preprocessor.enrich(base_input)

    assert result.insurance_estimated is False
    assert not any("fallback rate" in w.lower() for w in result.warnings)


# ============================================================================
# Freight split tests (transport invoice with pre-EU / intra-EU legs)
# ============================================================================

def test_fob_freight_split_both_legs(base_input):
    """FOB with split transport invoice: pre-EU leg → additions, intra-EU leg → deductions."""
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "FOB"
    base_input.freight_to_eu_border = Decimal("800.00")
    base_input.freight_internal_eu = Decimal("200.00")
    base_input.freight_split_detected = True
    base_input.insurance_cost = Decimal("10.00")

    result = preprocessor.enrich(base_input)

    assert result.additions.transport_to_border == Decimal("800.00")
    assert result.deductions.transport_internal_eu == Decimal("200.00")
    assert result.additions.insurance == Decimal("10.00")

def test_exw_freight_split_both_legs(base_input):
    """EXW with split: both legs present."""
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "EXW"
    base_input.freight_to_eu_border = Decimal("600.00")
    base_input.freight_internal_eu = Decimal("150.00")
    base_input.freight_split_detected = True

    result = preprocessor.enrich(base_input)

    assert result.additions.transport_to_border == Decimal("600.00")
    assert result.deductions.transport_internal_eu == Decimal("150.00")
    # Insurance estimated on (1000 + 600) * 0.003 = 4.80
    assert result.additions.insurance == Decimal("4.80")
    assert result.insurance_estimated is True

def test_dap_freight_internal_eu_deducted(base_input):
    """DAP with known intra-EU freight: should be deducted from customs value."""
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "DAP"
    base_input.freight_internal_eu = Decimal("300.00")
    base_input.freight_split_detected = True

    result = preprocessor.enrich(base_input)

    # DAP: no freight additions (price includes delivery)
    assert result.additions.transport_to_border == Decimal("0")
    # But intra-EU freight should be deducted
    assert result.deductions.transport_internal_eu == Decimal("300.00")

def test_ddp_freight_internal_eu_deducted(base_input):
    """DDP with known intra-EU freight: should be deducted."""
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "DDP"
    base_input.freight_internal_eu = Decimal("250.00")
    base_input.freight_split_detected = True

    result = preprocessor.enrich(base_input)

    assert result.additions.transport_to_border == Decimal("0")
    assert result.deductions.transport_internal_eu == Decimal("250.00")

def test_no_freight_split_no_internal_deduction(base_input):
    """Without freight_internal_eu, no deduction should be applied."""
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "FOB"
    base_input.freight_to_eu_border = Decimal("500.00")
    # freight_internal_eu is None (not split)

    result = preprocessor.enrich(base_input)

    assert result.additions.transport_to_border == Decimal("500.00")
    assert result.deductions.transport_internal_eu == Decimal("0")

def test_freight_internal_eu_zero_no_deduction(base_input):
    """If freight_internal_eu is 0, no deduction should be applied."""
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "FOB"
    base_input.freight_to_eu_border = Decimal("500.00")
    base_input.freight_internal_eu = Decimal("0")

    result = preprocessor.enrich(base_input)

    assert result.additions.transport_to_border == Decimal("500.00")
    assert result.deductions.transport_internal_eu == Decimal("0")

def test_cif_with_freight_internal_eu_deducted(base_input):
    """CIF with known intra-EU freight: no additions, but intra-EU should be deducted."""
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "CIF"
    base_input.freight_internal_eu = Decimal("175.00")
    base_input.freight_split_detected = True

    result = preprocessor.enrich(base_input)

    # CIF: no additions
    assert result.additions.transport_to_border == Decimal("0")
    assert result.additions.insurance == Decimal("0")
    # But intra-EU leg is deducted
    assert result.deductions.transport_internal_eu == Decimal("175.00")

def test_freight_split_accumulates_with_existing_deductions(base_input):
    """Intra-EU freight accumulates with pre-existing deductions."""
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "DAP"
    base_input.deductions.transport_internal_eu = Decimal("50.00")  # pre-existing
    base_input.freight_internal_eu = Decimal("200.00")

    result = preprocessor.enrich(base_input)

    # 50 + 200 = 250
    assert result.deductions.transport_internal_eu == Decimal("250.00")
