"""Reproduction tests for Ticket 4:
[UI/UX] Global Polish (Tabs & Scrollbars)

Verify:
1. Tab bar: no grey pill container, underline active state with #2563EB text.
2. Export button: 6px border-radius, #E2E8F0 border.
3. Custom scrollbars: 6px width, transparent track, #CBD5E1 thumb, 4px radius, #94A3B8 hover.
"""

from pathlib import Path

import pytest

CSS_PATH = Path(__file__).resolve().parents[2] / "app" / "assets" / "custom.css"


def _css():
    return CSS_PATH.read_text()


def _block(css: str, selector: str) -> str:
    start = css.index(selector)
    brace_start = css.index("{", start)
    brace_end = css.index("}", brace_start)
    return css[brace_start + 1 : brace_end]


class TestTabBarRefactor:
    """AC1: Tabs use underline active state, no grey pill container."""

    def test_tabs_list_no_grey_background(self):
        block = _block(_css(), ".vibe-tabs-list {")
        assert "rgba(226, 232, 240" not in block

    def test_tabs_list_no_pill_radius(self):
        block = _block(_css(), ".vibe-tabs-list {")
        assert "border-radius" not in block

    def test_tabs_list_no_padding(self):
        block = _block(_css(), ".vibe-tabs-list {")
        assert "padding" not in block

    def test_tab_btn_has_underline_border(self):
        block = _block(_css(), ".vibe-tab-btn {")
        assert "border-bottom: 2px solid transparent" in block

    def test_tab_btn_active_blue_text(self):
        block = _block(_css(), ".vibe-tab-btn.active {")
        assert "color: #2563EB" in block

    def test_tab_btn_active_blue_underline(self):
        block = _block(_css(), ".vibe-tab-btn.active {")
        assert "border-bottom-color: #2563EB" in block

    def test_tab_btn_active_no_white_bg(self):
        block = _block(_css(), ".vibe-tab-btn.active {")
        assert "background-color: white" not in block

    def test_tab_btn_active_no_box_shadow(self):
        block = _block(_css(), ".vibe-tab-btn.active {")
        assert "box-shadow" not in block or "box-shadow: none" in block

    def test_tab_btn_hover_underline(self):
        block = _block(_css(), ".vibe-tab-btn:hover {")
        assert "border-bottom-color" in block

    def test_tabs_bar_white_background(self):
        block = _block(_css(), ".vibe-tabs-bar {")
        assert "#FFFFFF" in block


class TestExportButton:
    """AC2: Export button has 6px border-radius and #E2E8F0 border."""

    def test_export_btn_border_radius_6px(self):
        block = _block(_css(), ".vibe-export-btn {")
        assert "border-radius: 6px" in block

    def test_export_btn_border_e2e8f0(self):
        block = _block(_css(), ".vibe-export-btn {")
        assert "border: 1px solid #E2E8F0" in block


class TestCustomScrollbars:
    """AC3: Cross-browser custom scrollbars for overflowing containers."""

    def test_scrollbar_width_6px(self):
        css = _css()
        scrollbar_block = css.split("::-webkit-scrollbar {")[1].split("}")[0]
        assert "width: 6px" in scrollbar_block

    def test_scrollbar_height_6px(self):
        css = _css()
        scrollbar_block = css.split("::-webkit-scrollbar {")[1].split("}")[0]
        assert "height: 6px" in scrollbar_block

    def test_scrollbar_track_transparent(self):
        css = _css()
        track_block = css.split("::-webkit-scrollbar-track {")[1].split("}")[0]
        assert "background: transparent" in track_block

    def test_scrollbar_thumb_cbd5e1(self):
        css = _css()
        thumb_block = css.split("::-webkit-scrollbar-thumb {")[1].split("}")[0]
        assert "#CBD5E1" in thumb_block

    def test_scrollbar_thumb_radius_4px(self):
        css = _css()
        thumb_block = css.split("::-webkit-scrollbar-thumb {")[1].split("}")[0]
        assert "border-radius: 4px" in thumb_block

    def test_scrollbar_thumb_hover_94a3b8(self):
        css = _css()
        hover_block = css.split("::-webkit-scrollbar-thumb:hover {")[1].split("}")[0]
        assert "#94A3B8" in hover_block

    def test_firefox_scrollbar_thin(self):
        css = _css()
        assert "scrollbar-width: thin" in css

    def test_firefox_scrollbar_color(self):
        css = _css()
        assert "scrollbar-color: #CBD5E1 transparent" in css


def main():
    pytest.main([__file__, "-v"])


if __name__ == "__main__":
    main()
