"""Test AG Grid Configuration Polish implementation for Ticket 1."""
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

def test_filters_disabled():
    """Test that filters are disabled on all columns."""
    print("\nTesting filter: false configuration...")
    
    try:
        routes_file = ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py"
        content = read_file(routes_file)
        
        # Check that filter: false is present for all columns
        assert "filter: false" in content, "filter: false not found in column definitions"
        
        # Count occurrences - should be at least 8 (one per column)
        filter_false_count = content.count("filter: false")
        assert filter_false_count >= 8, f"Expected at least 8 'filter: false' occurrences, found {filter_false_count}"
        
        # Check suppressMenu is enabled
        assert "suppressMenu: true" in content, "suppressMenu: true not found in column definitions"
        
        suppress_menu_count = content.count("suppressMenu: true")
        assert suppress_menu_count >= 8, f"Expected at least 8 'suppressMenu: true' occurrences, found {suppress_menu_count}"
        
        print(f"PASS: Filters disabled on {filter_false_count} columns with menu suppression on {suppress_menu_count} columns")
        return True
    except Exception as e:
        print(f"FAIL: Error checking filter configuration: {e}")
        return False

def test_editable_columns():
    """Test that specific columns have editable: true."""
    print("\nTesting editable columns configuration...")
    
    try:
        routes_file = ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py"
        content = read_file(routes_file)
        
        # Find the column definitions section
        assert "editable: true" in content, "editable: true not found in column definitions"
        
        # Count editable columns - should be 3 (Description, Origin, Value)
        editable_count = content.count("editable: true")
        assert editable_count >= 3, f"Expected at least 3 'editable: true' occurrences, found {editable_count}"
        
        print(f"PASS: {editable_count} columns configured with editable: true")
        return True
    except Exception as e:
        print(f"FAIL: Error checking editable configuration: {e}")
        return False

def test_cell_editor_css():
    """Test that cell editor CSS follows DESIGN.md typography."""
    print("\nTesting cell editor CSS styling...")
    
    try:
        css_file = ROOT_DIR / "app" / "assets" / "custom.css"
        content = read_file(css_file)
        
        # Check for cell editor styling (AG Grid's actual class is ag-input-field-input)
        assert ".ag-input-field-input" in content, ".ag-input-field-input class not found"
        
        # Check typography per DESIGN.md (14px / Regular / Slate-700)
        assert "font-size: 14px" in content, "Cell editor font size not 14px"
        assert "font-weight: 400" in content, "Cell editor font weight not 400 (Regular)"
        
        # Check for Slate-700 color (#334155)
        assert "#334155" in content, "Cell editor color not Slate-700 (#334155)"
        
        print("PASS: Cell editor CSS follows DESIGN.md typography")
        return True
    except Exception as e:
        print(f"FAIL: Error checking cell editor CSS: {e}")
        return False

def test_no_filter_icons():
    """Test that filter icons are suppressed via suppressMenu."""
    print("\nTesting filter icon suppression...")
    
    try:
        routes_file = ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py"
        content = read_file(routes_file)
        
        # Verify suppressMenu is set on all columns
        lines = content.split('\n')
        
        # Find column definition blocks
        suppress_menu_found = False
        for line in lines:
            if 'suppressMenu: true' in line:
                suppress_menu_found = True
                break
        
        assert suppress_menu_found, "suppressMenu: true not found in any column"
        
        print("PASS: Filter menu suppression is configured")
        return True
    except Exception as e:
        print(f"FAIL: Error checking filter icon suppression: {e}")
        return False

def test_editable_column_fields():
    """Test that the correct fields are marked as editable."""
    print("\nTesting specific editable field configuration...")
    
    try:
        routes_file = ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py"
        content = read_file(routes_file)
        
        # Extract the columnDefs section
        start_idx = content.find("const columnDefs = [")
        end_idx = content.find("];", start_idx)
        column_defs = content[start_idx:end_idx]
        
        # Check that DESCRIPTION column has editable: true
        desc_section = column_defs[column_defs.find("headerName: 'DESCRIPTION'"):column_defs.find("headerName: 'TARIC'")]
        assert "editable: true" in desc_section, "DESCRIPTION column not editable"
        
        # Check that ORIGIN column has editable: true
        origin_section = column_defs[column_defs.find("headerName: 'ORIGIN'"):column_defs.find("headerName: 'VALUE'")]
        assert "editable: true" in origin_section, "ORIGIN column not editable"
        
        # Check that VALUE column has editable: true
        value_section = column_defs[column_defs.find("headerName: 'VALUE'"):column_defs.find("headerName: 'DUTY")]
        assert "editable: true" in value_section, "VALUE column not editable"
        
        print("PASS: Description, Origin, and Value columns are editable")
        return True
    except Exception as e:
        print(f"FAIL: Error checking specific editable fields: {e}")
        return False

def test_default_col_def():
    """Test that defaultColDef also has filter disabled."""
    print("\nTesting defaultColDef filter configuration...")

    try:
        routes_file = ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py"
        content = read_file(routes_file)

        default_start = content.find("defaultColDef:")
        default_end = content.find("}},", default_start)
        default_section = content[default_start:default_end]

        assert "filter: false" in default_section, "defaultColDef does not have filter: false"
        assert "suppressMenu: true" in default_section, "defaultColDef does not have suppressMenu: true"
        assert "filter: true" not in default_section, "defaultColDef still has filter: true"

        print("PASS: defaultColDef has filter: false and suppressMenu: true")
        return True
    except Exception as e:
        print(f"FAIL: Error checking defaultColDef: {e}")
        return False


def main():
    print("=" * 60)
    print("AG Grid Configuration Polish - Ticket 1 Tests")
    print("=" * 60)

    all_passed = True

    all_passed &= test_filters_disabled()
    all_passed &= test_editable_columns()
    all_passed &= test_cell_editor_css()
    all_passed &= test_no_filter_icons()
    all_passed &= test_editable_column_fields()
    all_passed &= test_default_col_def()
    
    print("\n" + "=" * 60)
    if all_passed:
        print("SUCCESS: All tests passed!")
    else:
        print("FAILURE: Some tests failed")
    print("=" * 60)
    
    return 0 if all_passed else 1

if __name__ == "__main__":
    sys.exit(main())
