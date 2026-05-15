"""Reproduction tests for Ticket 2:
[UI] Implement Flush Style Accordions

Verify:
1. No outer border or border-radius on accordion items.
2. Flush dividers: 1px solid bottom border #E2E8F0 between items, last item has none.
3. No grey background (#F8F9FA) — all accordion headers/bodies use #FFFFFF.
4. Typography: 14px Semi-Bold #0F172A titles, #64748B chevron.
5. Double-line rendering glitch is resolved (no border-bottom on the button/header).
"""

import pytest
from fasthtml.core import to_xml

from app.pages.batch.fasthtml_routes import FlushAccordion
from app.pages.chat.fasthtml_routes import Accordion


def _render_chat_accordion():
    acc = Accordion("Test Title", "Test Content", "test-acc")
    return to_xml(acc).lower()


def _render_batch_flush_accordion():
    from fasthtml.core import Div
    acc = FlushAccordion("Test Title", "test-batch-acc", Div("Test Content"), initially_open=False)
    return to_xml(acc).lower()


class TestChatAccordionFlushStyle:
    """Ticket 2 AC1-AC3: Chat Accordion must use flush style."""

    def test_no_grey_background(self):
        html = _render_chat_accordion()
        assert "background:#f8f9fa" not in html

    def test_white_background_on_wrapper(self):
        html = _render_chat_accordion()
        assert "background:#ffffff" in html

    def test_no_border_radius(self):
        html = _render_chat_accordion()
        assert "border-radius:0" in html

    def test_no_outer_border(self):
        html = _render_chat_accordion()
        assert "border:none" in html

    def test_bottom_divider_between_items(self):
        html = _render_chat_accordion()
        assert "border-bottom:1px solid #e2e8f0" in html

    def test_title_typography_14px(self):
        html = _render_chat_accordion()
        assert "font-size:14px" in html

    def test_title_color_slate_900(self):
        html = _render_chat_accordion()
        assert "color:#0f172a" in html

    def test_chevron_color_slate_500(self):
        html = _render_chat_accordion()
        assert "color:#64748b" in html

    def test_no_border_bottom_on_header_button(self):
        """AC: The double-line glitch is caused by border-bottom on the button.
        The button should only have border:none, not border-bottom."""
        html = _render_chat_accordion()
        button_section = html.split("<button")[1].split("</button>")[0] if "<button" in html else ""
        assert "border-bottom" not in button_section

    def test_content_has_white_background(self):
        html = _render_chat_accordion()
        assert "background:#ffffff" in html

    def test_content_has_overflow_wrap(self):
        html = _render_chat_accordion()
        assert "overflow-wrap:break-word" in html


class TestBatchFlushAccordionStyle:
    """Ticket 2 AC1-AC3: Batch FlushAccordion must use flush style."""

    def test_no_grey_background(self):
        html = _render_batch_flush_accordion()
        assert "background:#f8f9fa" not in html

    def test_white_background_on_wrapper(self):
        html = _render_batch_flush_accordion()
        assert "background:#ffffff" in html

    def test_no_border_radius(self):
        html = _render_batch_flush_accordion()
        assert "border-radius:0" in html

    def test_bottom_divider(self):
        html = _render_batch_flush_accordion()
        assert "border-bottom:1px solid #e2e8f0" in html

    def test_title_typography_14px(self):
        html = _render_batch_flush_accordion()
        assert "font-size:14px" in html

    def test_title_color_slate_900(self):
        html = _render_batch_flush_accordion()
        assert "color:#0f172a" in html

    def test_chevron_color_slate_500(self):
        html = _render_batch_flush_accordion()
        assert "color:#64748b" in html


class TestAccordionCssFlushRules:
    """Ticket 2: CSS .vibe-accordion rules enforce flush style."""

    def test_css_vibe_accordion_has_no_gap(self):
        from pathlib import Path
        css = (Path(__file__).resolve().parents[2] / "app" / "assets" / "custom.css").read_text()
        assert "gap: 0" in css or "gap:0" in css

    def test_css_vibe_accordion_item_has_white_bg(self):
        from pathlib import Path
        css = (Path(__file__).resolve().parents[2] / "app" / "assets" / "custom.css").read_text()
        assert "#FFFFFF" in css or "#ffffff" in css

    def test_css_vibe_accordion_item_last_child_no_border(self):
        from pathlib import Path
        css = (Path(__file__).resolve().parents[2] / "app" / "assets" / "custom.css").read_text()
        assert ".vibe-accordion-item:last-child" in css

    def test_css_vibe_accordion_header_is_14px(self):
        from pathlib import Path
        css = (Path(__file__).resolve().parents[2] / "app" / "assets" / "custom.css").read_text()
        assert "font-size: 14px" in css or "font-size:14px" in css


def main():
    pytest.main([__file__, "-v"])


if __name__ == "__main__":
    main()
