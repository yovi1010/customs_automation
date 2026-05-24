"""Reproduce UI polish tickets from the layout and component audit."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
CHAT_ROUTES = ROOT / "app" / "pages" / "chat" / "fasthtml_routes.py"
CUSTOM_CSS = ROOT / "app" / "assets" / "custom.css"
MAIN_APP = ROOT / "app" / "main.py"


def _chat_source() -> str:
    return CHAT_ROUTES.read_text(encoding="utf-8")


def _css_source() -> str:
    return CUSTOM_CSS.read_text(encoding="utf-8")


def _main_source() -> str:
    return MAIN_APP.read_text(encoding="utf-8")


def test_ai_draft_banner_removed_from_chat_layout() -> None:
    """Chat layout must not render the yellow AI draft notice."""
    assert "responsibility_notice()" not in _chat_source()
    assert "show_demo_banner=False" in _main_source()


def test_results_panel_is_elevated_and_chat_panel_is_flat() -> None:
    """Right results panel is visually elevated while chat stays flat."""
    css = _css_source()
    assert ".vibe-chat-panel" in css
    assert "box-shadow: none !important;" in css
    assert ".vibe-results-panel" in css
    assert "box-shadow: 0 1px 2px 0 rgba(0, 0, 0, 0.05) !important;" in css
    assert "border-radius: 8px !important;" in css


def test_mobile_results_bottom_sheet_contract() -> None:
    """Mobile layout uses a bottom sheet instead of inline stacked results."""
    source = _chat_source()
    css = _css_source()
    assert "vibe-mobile-results-trigger" in source
    assert "vibeOpenResultsSheet" in source
    assert "vibeCloseResultsSheet" in source
    assert 'cls="vibe-panel vibe-results-panel"' in _main_source()
    assert "@media (max-width: 767.98px)" in css
    assert ".vibe-results-panel" in css
    assert "position: fixed !important;" in css
    assert "transform: translateY(110%) !important;" in css
    assert "transform: translateY(0) !important;" in css


def test_chat_strict_styling_contract() -> None:
    """Assistant bubbles, input radius, and send icon scale match the audit."""
    css = _css_source()
    assert ".vibe-assistant-bubble" in css
    assert "background-color: #FFFFFF !important;" in css
    assert "border: 1px solid #E2E8F0 !important;" in css
    assert "text-align: left !important;" in css
    assert ".vibe-input-wrapper" in css
    assert "border-radius: 6px !important;" in css
    assert ".vibe-send-btn i" in css
    assert "font-size: 0.875rem !important;" in css


def test_results_component_polish_contract() -> None:
    """TARIC, accordions, lineage, valuation table, and callouts use final specs."""
    source = _chat_source()
    css = _css_source()
    assert "vibe-lineage-grid" in source
    assert "vibe-lineage-key" in source
    assert "vibe-lineage-value" in source
    assert "vibe-valuation-table" in source
    assert "vibe-origin-banner" in source
    assert "font-size: 24px !important;" in css
    assert ".vibe-accordion-item" in css
    assert ".vibe-accordion-item + .vibe-accordion-item" not in css
    assert ".vibe-lineage-grid" in css
    assert "grid-template-columns: minmax(112px, auto) minmax(0, 1fr) !important;" in css
    assert ".vibe-valuation-table thead th" in css
    assert "height: 48px !important;" in css
    assert "background: #EFF6FF !important;" in css
