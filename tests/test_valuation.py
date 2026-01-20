
import pytest
from customs_assistant.valuation.calculator import ValuationCalculator
from customs_assistant.core.models import Adjustment, InvoiceData, ValuationResult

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
    
    freight_adj = next(a for a in result.adjustments if "Freight" in a.description)
    assert freight_adj.amount == 100.0
    
    ins_adj = next(a for a in result.adjustments if "Insurance" in a.description)
    assert ins_adj.amount == 10.0
    assert ins_adj.is_estimated == False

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
    assert result.adjustments[0].description == "Freight (Ex Works to EU border)"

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
    assert result.adjustments[0].description == "Insurance"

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
    assert result.adjustments[0].description == "Insurance"

def test_calculate_missing_insurance_estimates(calculator):
    """Test that missing insurance is estimated at 0.3%."""
    invoice_data = InvoiceData(
        currency="EUR", 
        total_value=1000.0, 
        incoterm="EXW", 
        items=[]
    )
    # User forgets to provide insurance
    result = calculator.calculate(invoice_data)
    
    # Should estimate insurance at 0.3% of 1000 = 3.0
    assert result.customs_value == 1003.0
    assert len(result.adjustments) == 1
    assert result.adjustments[0].is_estimated == True
    assert "estimated" in result.adjustments[0].description.lower()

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

def test_related_party_flag(calculator):
    """Test related party is flagged in result."""
    invoice_data = InvoiceData(
        currency="EUR", 
        total_value=1000.0, 
        incoterm="CIF",
        is_related_party=True,
        items=[]
    )
    result = calculator.calculate(invoice_data)
    
    assert result.is_related_party == True
    assert any("RELATED PARTY" in note for note in result.notes)

def test_article_71_royalties(calculator):
    """Test Article 71 royalty additions."""
    invoice_data = InvoiceData(
        currency="EUR", 
        total_value=1000.0, 
        incoterm="CIF",
        royalties_and_license_fees=50.0,
        items=[]
    )
    result = calculator.calculate(invoice_data)
    
    assert result.customs_value == 1050.0
    royalty_adj = next(a for a in result.adjustments if "Royalties" in a.description)
    assert royalty_adj.amount == 50.0
    assert royalty_adj.article_reference == "Article 71(1)(c) UCC"

def test_article_71_assists(calculator):
    """Test Article 71 assists additions."""
    invoice_data = InvoiceData(
        currency="EUR", 
        total_value=1000.0, 
        incoterm="CIF",
        assists_value=200.0,
        items=[]
    )
    result = calculator.calculate(invoice_data)
    
    assert result.customs_value == 1200.0
    assists_adj = next(a for a in result.adjustments if "Assists" in a.description)
    assert assists_adj.amount == 200.0
    assert assists_adj.article_reference == "Article 71(1)(b) UCC"

def test_article_72_deductions_dap(calculator):
    """Test Article 72 deductions for DAP terms."""
    invoice_data = InvoiceData(
        currency="EUR", 
        total_value=1500.0, 
        incoterm="DAP",
        post_import_transport=100.0,
        construction_costs=50.0,
        items=[]
    )
    result = calculator.calculate(invoice_data)
    
    # 1500 - 100 - 50 = 1350
    assert result.customs_value == 1350.0
    
    transport_adj = next(a for a in result.adjustments if "Post-import" in a.description)
    assert transport_adj.type == "deduction"
    assert transport_adj.amount == 100.0
    assert transport_adj.article_reference == "Article 72(a) UCC"

def test_configurable_insurance_rate():
    """Test that insurance rate is configurable."""
    calc_custom = ValuationCalculator(default_insurance_rate=0.005)  # 0.5%
    
    invoice_data = InvoiceData(
        currency="EUR", 
        total_value=1000.0, 
        incoterm="FOB",
        items=[]
    )
    result = calc_custom.calculate(invoice_data)
    
    # Should estimate insurance at 0.5% of 1000 = 5.0
    ins_adj = next(a for a in result.adjustments if "Insurance" in a.description)
    assert ins_adj.amount == 5.0
    assert ins_adj.is_estimated == True
