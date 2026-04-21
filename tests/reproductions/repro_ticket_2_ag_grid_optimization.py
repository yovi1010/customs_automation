"""Test AG Grid optimization implementation for Ticket 2."""
import sys
from pathlib import Path

# Add paths
ROOT_DIR = Path(__file__).parent.parent.parent
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

def read_file(filepath):
    """Read file with UTF-8 encoding."""
    with open(filepath, 'r', encoding='utf-8') as f:
        return f.read()

def test_ag_grid_column_defs():
    """Test that AG Grid column definitions include required features."""
    print("\nTesting AG Grid column definitions...")
    
    try:
        routes_file = ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py"
        content = read_file(routes_file)
        
        # Check for resizable columns
        assert 'resizable: true' in content, "resizable: true not found in column definitions"
        assert 'resizable: false' in content, "resizable: false not found for checkbox column"
        
        # Check for flex layout
        assert 'flex: 3' in content, "flex: 3 not found for Description column"
        assert 'width: 120' in content or 'width: 100' in content, "Fixed widths not found"
        
        # Check for tooltip
        assert 'tooltipField' in content, "tooltipField not found"
        assert 'enableBrowserTooltips' in content, "enableBrowserTooltips not found"
        assert 'tooltipShowDelay' in content, "tooltipShowDelay not found"
        
        # Check for AG Grid initialization
        assert 'new agGrid.Grid' in content, "AG Grid initialization not found"
        assert 'ag-theme-alpine' in content, "ag-theme-alpine class not found"
        
        print("PASS: AG Grid column definitions are properly configured")
        return True
    except Exception as e:
        print(f"FAIL: Error checking AG Grid column definitions: {e}")
        return False

def test_ag_grid_styling():
    """Test that AG Grid CSS styling follows DESIGN.md."""
    print("\nTesting AG Grid CSS styling...")
    
    try:
        css_file = ROOT_DIR / "app" / "assets" / "custom.css"
        content = read_file(css_file)
        
        # Check for header styling per DESIGN.md
        assert '--ag-header-background-color: #F8FAFC' in content, "Header background color not set to #F8FAFC"
        assert 'font-size: 12px' in content, "Header font size not 12px"
        assert 'font-weight: 600' in content, "Header font weight not 600 (Semi-Bold)"
        assert 'text-transform: uppercase' in content, "Header text not uppercase"
        assert '#64748B' in content or '#64748b' in content, "Header text color not Slate-500 (#64748B)"
        
        # Check for review table specific styling
        assert '.ag-grid-container' in content, "ag-grid-container class not found"
        assert '.ag-grid-container .ag-theme-alpine' in content, "Review table AG Grid theme not found"
        
        # Check for column resize styling
        assert 'cursor: col-resize' in content, "Column resize cursor not set"
        assert '.ag-header-cell-resize' in content, "Resize handle styling not found"
        
        print("PASS: AG Grid CSS styling follows DESIGN.md")
        return True
    except Exception as e:
        print(f"FAIL: Error checking AG Grid CSS: {e}")
        return False

def test_description_column_config():
    """Test Description column specific configuration."""
    print("\nTesting Description column configuration...")
    
    try:
        routes_file = ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py"
        content = read_file(routes_file)
        
        # Find Description column definition
        assert 'headerName: \'DESCRIPTION\'' in content, "DESCRIPTION header name not found"
        assert 'field: \'description\'' in content, "description field not found"
        assert 'flex: 3' in content, "Description column flex not set to 3"
        assert 'minWidth: 250' in content, "Description column minWidth not set"
        assert "tooltipField: 'description'" in content, "Description column tooltip not enabled"
        assert 'cellClass: \'cell-description\'' in content, "Description cell class not set"
        
        print("PASS: Description column is properly configured")
        return True
    except Exception as e:
        print(f"FAIL: Error checking Description column: {e}")
        return False

def test_fixed_width_columns():
    """Test that numeric columns have fixed widths."""
    print("\nTesting fixed width columns...")
    
    try:
        routes_file = ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py"
        content = read_file(routes_file)
        
        # Check fixed width columns
        assert "headerName: 'TARIC'" in content, "TARIC column not found"
        assert "headerName: 'ORIGIN'" in content, "ORIGIN column not found"
        assert "headerName: 'VALUE'" in content, "VALUE column not found"
        assert "headerName: 'DUTY €'" in content or "headerName: 'DUTY" in content, "DUTY column not found"
        
        # Check width values exist
        assert 'width: 120' in content or 'width: 100' in content or 'width: 200' in content, "Fixed widths not found"
        
        print("PASS: Fixed width columns are configured")
        return True
    except Exception as e:
        print(f"FAIL: Error checking fixed width columns: {e}")
        return False

def test_ag_grid_sse_integration():
    """Test that SSE script is updated to work with AG Grid API."""
    print("\nTesting AG Grid SSE integration...")
    
    try:
        routes_file = ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py"
        content = read_file(routes_file)
        
        # Check for AG Grid API usage in SSE
        assert 'window.reviewGridApi' in content, "window.reviewGridApi not found in SSE script"
        assert 'getRowNode' in content, "getRowNode not found in SSE script"
        assert 'flashCells' in content, "flashCells not found for visual feedback"
        
        print("PASS: AG Grid SSE integration is properly configured")
        return True
    except Exception as e:
        print(f"FAIL: Error checking AG Grid SSE integration: {e}")
        return False

def main():
    print("=" * 60)
    print("AG Grid Optimization Implementation Tests")
    print("=" * 60)
    
    all_passed = True
    
    all_passed &= test_ag_grid_column_defs()
    all_passed &= test_ag_grid_styling()
    all_passed &= test_description_column_config()
    all_passed &= test_fixed_width_columns()
    all_passed &= test_ag_grid_sse_integration()
    
    print("\n" + "=" * 60)
    if all_passed:
        print("SUCCESS: All tests passed!")
    else:
        print("FAILURE: Some tests failed")
    print("=" * 60)
    
    return 0 if all_passed else 1

if __name__ == "__main__":
    sys.exit(main())
