
import pytest
from customs_assistant.valuation.calculator import ValuationCalculator
from customs_assistant.core.models import InvoiceData, ValuationResult

@pytest.fixture
def calculator():
    return ValuationCalculator()

def test_calculate_cif(calculator):
    """Test standard CIF case where no adjustments are needed."""
    invoice_data = InvoiceData(
        currency="EUR", 
        total_value=1000.0, 
        incoterm="CIF", 
        items=[]
    )
    result = calculator.calculate(invoice_data)
    
    assert result.customs_value == 1000.0
    assert result.transaction_value == 1000.0
    assert len(result.adjustments) == 0

def test_calculate_fob(calculator):
    """Test FOB case where freight and insurance must be added."""
    invoice_data = InvoiceData(
        currency="EUR", 
        total_value=1000.0, 
        incoterm="FOB", 
        items=[]
    )
    # Freight 100, Insurance 10
    result = calculator.calculate(
        invoice_data, 
        freight_cost=100.0, 
        insurance_cost=10.0
    )
    
    assert result.customs_value == 1110.0
    assert len(result.adjustments) == 2
    
    freight_adj = next(a for a in result.adjustments if "Freight" in a["description"])
    assert freight_adj["amount"] == 100.0
    
    ins_adj = next(a for a in result.adjustments if "Insurance" in a["description"])
    assert ins_adj["amount"] == 10.0

def test_calculate_exw(calculator):
    """Test EXW case where all transport costs are added."""
    invoice_data = InvoiceData(
        currency="USD", 
        total_value=500.0, 
        incoterm="EXW", 
        items=[]
    )
    result = calculator.calculate(
        invoice_data, 
        freight_cost=50.0, 
        insurance_cost=5.0
    )
    
    assert result.customs_value == 555.0
    assert result.adjustments[0]["description"] == "Freight (Ex Works to EU border)"

def test_calculate_cfr(calculator):
    """Test CFR case where only insurance is added."""
    invoice_data = InvoiceData(
        currency="EUR", 
        total_value=1000.0, 
        incoterm="CFR", 
        items=[]
    )
    result = calculator.calculate(
        invoice_data, 
        insurance_cost=50.0
    )
    
    # Freight is already in CFR price, so only insurance matches
    assert result.customs_value == 1050.0
    assert len(result.adjustments) == 1
    assert result.adjustments[0]["description"] == "Insurance"

def test_calculate_cpt(calculator):
    """Test CPT case (similar to CFR) where only insurance is added."""
    invoice_data = InvoiceData(
        currency="EUR", 
        total_value=2000.0, 
        incoterm="CPT", 
        items=[]
    )
    result = calculator.calculate(
        invoice_data, 
        freight_cost=500.0, # Should be IGNORED
        insurance_cost=20.0
    )
    
    # Freight ignored because CPT includes it to destination
    assert result.customs_value == 2020.0
    assert len(result.adjustments) == 1
    assert result.adjustments[0]["description"] == "Insurance"

def test_calculate_missing_inputs(calculator):
    """Test behavior when required costs are missing."""
    invoice_data = InvoiceData(
        currency="EUR", 
        total_value=1000.0, 
        incoterm="EXW", 
        items=[]
    )
    # User forgets to provide freight/insurance
    result = calculator.calculate(invoice_data)
    
    # Should default to adding 0, so value stays same (MVP behavior)
    assert result.customs_value == 1000.0
    assert len(result.adjustments) == 0

def test_calculate_duty(calculator):
    """Test basic duty calculation."""
    res = calculator.calculate_duty(
        customs_value=1000.0, 
        duty_rate=10.0
    )
    assert res["duty_amount"] == 100.0
    
    res2 = calculator.calculate_duty(
        customs_value=123.45, 
        duty_rate=5.0
    )
    # 123.45 * 0.05 = 6.1725 -> 6.17
    assert res2["duty_amount"] == 6.17
