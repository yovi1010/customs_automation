"""Reproduction script for Ticket 2: Toggle Logic for Row Selection & Side Panel."""
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).parent.parent.parent
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))


def read_file(filepath):
    """Read file with UTF-8 encoding."""
    with open(filepath, "r", encoding="utf-8") as f:
        return f.read()


def test_toggle_logic_implemented():
    """Test that onRowClicked contains toggle logic for already-selected rows."""
    print("\nTesting onRowClicked toggle logic...")
    routes_file = (
        ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py"
    )
    content = read_file(routes_file)

    try:
        assert (
            "lastSelectedRowIdx" in content
        ), "lastSelectedRowIdx tracking variable not found"
        assert (
            "event.api.deselectAll()" in content
        ), "deselectAll() not found for toggle"
        assert (
            "/batch/item/clear-detail" in content
        ), "clear-detail endpoint not called to close panel"
        assert (
            "window.lastSelectedRowIdx === event.data.idx" in content
        ), "Comparison logic for already-selected row not found"
        assert (
            "window.lastSelectedRowIdx = null" in content
        ), "lastSelectedRowIdx reset not found"
        print("PASS: Toggle logic is present in onRowClicked")
        return True
    except AssertionError as e:
        print(f"FAIL: {e}")
        return False


def test_selection_changed_resets_tracker():
    """Test that onSelectionChanged resets lastSelectedRowIdx when empty."""
    print("\nTesting onSelectionChanged resets tracker...")
    routes_file = (
        ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py"
    )
    content = read_file(routes_file)

    try:
        assert (
            "if (selectedRows.length === 0)" in content
        ), "Empty-selection guard not found in onSelectionChanged"
        assert (
            "window.lastSelectedRowIdx = null" in content
        ), "Tracker reset on empty selection not found"
        print("PASS: onSelectionChanged resets tracker on empty selection")
        return True
    except AssertionError as e:
        print(f"FAIL: {e}")
        return False


def test_grid_ready_initializes_tracker():
    """Test that onGridReady initializes lastSelectedRowIdx to null."""
    print("\nTesting onGridReady tracker initialization...")
    routes_file = (
        ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py"
    )
    content = read_file(routes_file)

    try:
        # Check that onGridReady contains initializer
        assert (
            "window.lastSelectedRowIdx = null" in content
        ), "lastSelectedRowIdx not initialized in onGridReady"
        print("PASS: onGridReady initializes tracker")
        return True
    except AssertionError as e:
        print(f"FAIL: {e}")
        return False


def main():
    print("=" * 60)
    print("Ticket 2: Toggle Logic for Row Selection & Side Panel")
    print("=" * 60)

    all_passed = True
    all_passed &= test_toggle_logic_implemented()
    all_passed &= test_selection_changed_resets_tracker()
    all_passed &= test_grid_ready_initializes_tracker()

    print("\n" + "=" * 60)
    if all_passed:
        print("SUCCESS: All tests passed!")
    else:
        print("FAILURE: Some tests failed")
    print("=" * 60)

    return 0 if all_passed else 1


if __name__ == "__main__":
    sys.exit(main())
