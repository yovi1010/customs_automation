"""Reproduction script for Ticket 4: Redesign Processing Loading State."""
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).parent.parent.parent
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))


def read_file(filepath):
    with open(filepath, "r", encoding="utf-8") as f:
        return f.read()


def test_processing_card_css():
    """AC1/2: Card uses 8px radius, white bg, standard shadow, vertically centered content."""
    print("\nTesting processing card CSS...")
    css = read_file(ROOT_DIR / "app" / "assets" / "custom.css")
    try:
        assert ".vibe-processing-card {" in css, ".vibe-processing-card rule missing"
        assert "border-radius: 8px" in css, "8px radius missing"
        assert "background: white" in css, "white background missing"
        assert "box-shadow:" in css, "box-shadow missing"
        assert "align-self: center" in css, "align-self: center missing (card won't center in flex column)"
        assert ".vibe-processing-card-content {" in css, ".vibe-processing-card-content rule missing"
        print("PASS: Card CSS has 8px radius, white bg, shadow, and align-self:center")
        return True
    except AssertionError as e:
        print(f"FAIL: {e}")
        return False


def test_spinner_css():
    """AC3: Primary Action Blue (#2563EB) loading spinner with animation."""
    print("\nTesting spinner CSS...")
    css = read_file(ROOT_DIR / "app" / "assets" / "custom.css")
    try:
        assert ".vibe-processing-spinner {" in css, ".vibe-processing-spinner rule missing"
        assert "border-top-color: #2563EB" in css, "Action Blue #2563EB not set on spinner"
        assert "animation: spin" in css, "spin animation missing on spinner"
        assert "@keyframes spin {" in css, "@keyframes spin not defined — spinner won't animate"
        print("PASS: Spinner uses Action Blue #2563EB with spin animation")
        return True
    except AssertionError as e:
        print(f"FAIL: {e}")
        return False


def test_typography():
    """AC4/5: Correct title and subtitle typography."""
    print("\nTesting typography CSS...")
    css = read_file(ROOT_DIR / "app" / "assets" / "custom.css")
    try:
        assert ".vibe-processing-title {" in css, ".vibe-processing-title rule missing"
        assert "font-size: 16px" in css, "Title font-size 16px missing"
        assert "font-weight: 600" in css, "Title font-weight 600 (semi-bold) missing"
        assert "color: #0F172A" in css, "Slate-900 title color missing"
        assert ".vibe-processing-subtitle {" in css, ".vibe-processing-subtitle rule missing"
        assert "font-size: 14px" in css, "Subtitle font-size 14px missing"
        assert "color: #64748B" in css, "Slate-500 subtitle color missing"
        print("PASS: Title is Slate-900 16px semi-bold; subtitle is Slate-500 14px")
        return True
    except AssertionError as e:
        print(f"FAIL: {e}")
        return False


def test_progress_bar_css():
    """AC6 (optional): Determinate progress bar CSS present."""
    print("\nTesting progress bar CSS...")
    css = read_file(ROOT_DIR / "app" / "assets" / "custom.css")
    try:
        assert ".vibe-processing-progress-track {" in css, ".vibe-processing-progress-track missing"
        assert ".vibe-processing-progress-fill {" in css, ".vibe-processing-progress-fill missing"
        assert "background: #2563EB" in css, "Action Blue fill color missing"
        print("PASS: Determinate progress bar CSS is present")
        return True
    except AssertionError as e:
        print(f"FAIL: {e}")
        return False


def test_card_placement_in_routes():
    """AC1: Processing card replaces summary-bar entirely (not buried inside summary-bar-left)."""
    print("\nTesting card placement in ReviewTable...")
    routes = read_file(ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py")
    try:
        # Card must be at the top level of the processing branch, not inside summary-bar-left
        assert "vibe-processing-card" in routes, "vibe-processing-card not used in routes"
        # "Summary:" span must NOT appear alongside the processing card
        # (it should only be in the complete state)
        # Find the processing card context — make sure "Summary:" isn't a sibling
        processing_section = routes.split("vibe-processing-card")[1].split("summary-bar")[0]
        assert "Summary:" not in processing_section, (
            '"Summary:" label renders alongside the processing card — card is not standalone/centered'
        )
        # Content checks
        assert '"Processing Documents..."' in routes, "Title text 'Processing Documents...' missing"
        assert "Extracted" in routes and "items." in routes, "Progress text 'Extracted X of Y items.' missing"
        print("PASS: Processing card is standalone (not inside summary-bar-left)")
        return True
    except AssertionError as e:
        print(f"FAIL: {e}")
        return False


def main():
    print("=" * 60)
    print("Ticket 4: Redesign Processing Loading State")
    print("=" * 60)

    results = [
        test_processing_card_css(),
        test_spinner_css(),
        test_typography(),
        test_progress_bar_css(),
        test_card_placement_in_routes(),
    ]

    print("\n" + "=" * 60)
    if all(results):
        print("SUCCESS: All tests passed!")
    else:
        print("FAILURE: Some tests failed")
    print("=" * 60)

    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
