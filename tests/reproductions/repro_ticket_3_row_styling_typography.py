"""Reproduction script for Ticket 3: Fix Row Selection Styling & Typography Deviations."""
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).parent.parent.parent
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))


def read_file(filepath):
    """Read file with UTF-8 encoding."""
    with open(filepath, "r", encoding="utf-8") as f:
        return f.read()


def test_row_selection_border_removed():
    """Test that the default AG Grid blue border is removed and background is #EFF6FF."""
    print("\nTesting row selection border removal...")
    css_file = ROOT_DIR / "app" / "assets" / "custom.css"
    content = read_file(css_file)

    try:
        assert (
            "background-color: #EFF6FF !important" in content
        ), "Selected row background #EFF6FF not found"
        assert (
            "border-left: 3px solid #2563EB" not in content
        ), "Blue left border still present in selected row"
        assert (
            "border: none !important" in content
        ), "border: none not applied to selected row"
        assert (
            "outline: none !important" in content
        ), "outline: none not applied to selected row"
        assert (
            "box-shadow: none !important" in content
        ), "box-shadow: none not applied to selected row"
        assert (
            "--ag-cell-focus-border: transparent" in content
        ), "Cell focus border not transparent"
        print("PASS: Default AG Grid blue borders removed, #EFF6FF background set")
        return True
    except AssertionError as e:
        print(f"FAIL: {e}")
        return False


def test_taric_typography():
    """Test TARIC code typography uses font-weight 500 and font-size 16px."""
    print("\nTesting TARIC code typography...")
    routes_file = ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py"
    content = read_file(routes_file)

    try:
        assert (
            "font-size:16px; font-weight:500; color:#0F172A" in content
        ), "TARIC code does not use font-size:16px font-weight:500"
        assert (
            "font-family:'JetBrains Mono', 'SF Mono', ui-monospace, monospace" in content
        ), "TARIC code JetBrains Mono font-family missing"
        print("PASS: TARIC typography uses JetBrains Mono, 500 weight, 16px")
        return True
    except AssertionError as e:
        print(f"FAIL: {e}")
        return False


def test_top_header_alignment():
    """Test that H3 title, chips, and button share the same flex row (summary-bar)."""
    print("\nTesting top header alignment...")
    css_file = ROOT_DIR / "app" / "assets" / "custom.css"
    routes_file = ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py"
    css_content = read_file(css_file)
    routes_content = read_file(routes_file)

    try:
        assert ".summary-bar {" in css_content, ".summary-bar CSS rule not found"
        assert "align-items: center !important" in css_content, "align-items: center missing in .summary-bar"
        # H3 heading must live inside summary-bar-left, not in a separate header section
        assert (
            "summary-bar-left" in routes_content and "h5 font-semibold mb-0 me-3" in routes_content
        ), "H3 heading not found inside summary-bar-left"
        # _build_progress_header must NOT render H3 when complete (no separate title section)
        assert (
            'Review {total} Extracted Items"' not in routes_content.split("def _build_progress_header")[1].split("def ")[0]
        ), "H3 heading still rendered in _build_progress_header (should be in summary-bar)"
        print("PASS: H3 title, chips, and button are in the same summary-bar flex row")
        return True
    except AssertionError as e:
        print(f"FAIL: {e}")
        return False


def main():
    print("=" * 60)
    print("Ticket 3: Fix Row Selection Styling & Typography Deviations")
    print("=" * 60)

    all_passed = True
    all_passed &= test_row_selection_border_removed()
    all_passed &= test_taric_typography()
    all_passed &= test_top_header_alignment()

    print("\n" + "=" * 60)
    if all_passed:
        print("SUCCESS: All tests passed!")
    else:
        print("FAILURE: Some tests failed")
    print("=" * 60)

    return 0 if all_passed else 1


if __name__ == "__main__":
    sys.exit(main())
