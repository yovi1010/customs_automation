import pytest
from decimal import Decimal
from datetime import date

from customs_assistant.valuation.models import ValuationInput, Additions
from customs_assistant.valuation.incoterm_preprocessor import IncotermPreprocessor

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
    base_input.freight_cost = Decimal("100.00")
    base_input.insurance_cost = Decimal("20.00")

    result = preprocessor.enrich(base_input)

    assert result.additions.transport_to_border == Decimal("100.00")
    assert result.additions.insurance == Decimal("20.00")
    assert result.insurance_estimated is False

def test_fob_freight_insurance_provided(base_input):
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "FOB"
    base_input.freight_cost = Decimal("100.00")
    base_input.insurance_cost = Decimal("20.00")

    result = preprocessor.enrich(base_input)

    assert result.additions.transport_to_border == Decimal("100.00")
    assert result.additions.insurance == Decimal("20.00")
    assert result.insurance_estimated is False

def test_exw_freight_only_insurance_estimated(base_input):
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "EXW"
    base_input.freight_cost = Decimal("100.00")
    # No insurance_cost provided

    result = preprocessor.enrich(base_input)

    assert result.additions.transport_to_border == Decimal("100.00")
    # Insurance estimated: 1000 * 0.003 = 3.00
    assert result.additions.insurance == Decimal("3.30")
    assert result.insurance_estimated is True

def test_fob_no_freight_insurance_estimated(base_input):
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "FOB"
    # No freight_cost provided
    # No insurance_cost provided

    result = preprocessor.enrich(base_input)

    assert result.additions.transport_to_border == Decimal("0") # No freight added
    # Insurance estimated: 1000 * 0.003 = 3.00
    assert result.additions.insurance == Decimal("3.00")
    assert result.insurance_estimated is True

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
    base_input.freight_cost = Decimal("100.00") # Should be ignored for additions logic?
    # Usually CIF includes insurance and freight.
    # If freight_cost provided, we might ignore it or user might have provided it mistakenly.
    # Preprocessor logic for CIF/CIP/DAP/DDP is to do nothing.

    result = preprocessor.enrich(base_input)

    assert result.additions.transport_to_border == Decimal("0")
    assert result.additions.insurance == Decimal("0")
    assert result.insurance_estimated is False

def test_dap_no_changes(base_input):
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "DAP"
    base_input.freight_cost = Decimal("100.00")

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

def test_insurance_rounding(base_input):
    preprocessor = IncotermPreprocessor()
    base_input.base_price = Decimal("100.12")
    base_input.incoterm = "EXW"

    # 100.12 * 0.003 = 0.30036 -> 0.30

    result = preprocessor.enrich(base_input)

    assert result.additions.insurance == Decimal("0.30")

def test_accumulation_with_existing_additions(base_input):
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "EXW"
    base_input.additions.transport_to_border = Decimal("50.00")
    base_input.freight_cost = Decimal("20.00")

    result = preprocessor.enrich(base_input)

    # 50 + 20 = 70
    assert result.additions.transport_to_border == Decimal("70.00")
    # Insurance estimated: 1000 * 0.003 = 3.00
    assert result.additions.insurance == Decimal("3.21")

@pytest.mark.parametrize("incoterm", ["FCA", "FAS"])
def test_fca_fas_logic(base_input, incoterm):
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = incoterm
    base_input.freight_cost = Decimal("100.00")

    result = preprocessor.enrich(base_input)

    assert result.additions.transport_to_border == Decimal("100.00")
    # Insurance estimated
    assert result.additions.insurance == Decimal("3.30")
    assert result.insurance_estimated is True

@pytest.mark.parametrize("incoterm", ["CIP"])
def test_cip_logic(base_input, incoterm):
    """
    Verify CIP behavior:
    - Insurance is included in the price (UCC Art 71(1)(e)).
    - No automatic insurance addition is required.
    """
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = incoterm
    base_input.freight_cost = Decimal("100.00")

    result = preprocessor.enrich(base_input)

    # Should be no additions (similar to CIF)
    assert result.additions.transport_to_border == Decimal("0")
    assert result.additions.insurance == Decimal("0")
    assert result.insurance_estimated is False

@pytest.mark.parametrize("incoterm", ["DPU", "DDP"])
def test_dpu_ddp_logic(base_input, incoterm):
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = incoterm
    base_input.freight_cost = Decimal("100.00")

    result = preprocessor.enrich(base_input)

    # Should be no additions (similar to DAP)
    assert result.additions.transport_to_border == Decimal("0")
    assert result.additions.insurance == Decimal("0")
    assert result.insurance_estimated is False

def test_fob_missing_freight_warning(base_input):
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "FOB"
    base_input.freight_cost = None

    result = preprocessor.enrich(base_input)

    assert "Freight cost required for FOB but not provided" in result.warnings
    assert len(result.warnings) == 1

def test_fca_missing_freight_warning(base_input):
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "FCA"
    base_input.freight_cost = None

    result = preprocessor.enrich(base_input)

    assert "Freight cost required for FCA but not provided" in result.warnings
    assert len(result.warnings) == 1

def test_fas_missing_freight_warning(base_input):
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "FAS"
    base_input.freight_cost = None

    result = preprocessor.enrich(base_input)

    assert "Freight cost required for FAS but not provided" in result.warnings
    assert len(result.warnings) == 1

def test_exw_missing_freight_warning(base_input):
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "EXW"
    base_input.freight_cost = None

    result = preprocessor.enrich(base_input)

    assert "Freight cost required for EXW but not provided" in result.warnings
    assert len(result.warnings) == 1

def test_fob_with_freight_no_warning(base_input):
    preprocessor = IncotermPreprocessor()
    base_input.incoterm = "FOB"
    base_input.freight_cost = Decimal("100.00")

    result = preprocessor.enrich(base_input)

    assert not result.warnings
