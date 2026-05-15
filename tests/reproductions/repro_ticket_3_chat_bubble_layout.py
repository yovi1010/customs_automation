"""Reproduction tests for Ticket 3:
[UI] Refactor Chat Bubble Layout & Styling

Verify:
1. User bubble: Action Blue #2563EB bg, white #FFFFFF text, 8px border-radius.
2. Avatar aligns to top of bubble (flex-start), not centered.
3. Assistant bubble: exactly 16px (1rem) padding, 1px solid #E2E8F0 border.
"""

from pathlib import Path

import pytest
from fasthtml.core import to_xml

from app.pages.chat.fasthtml_routes import ChatMessage

CSS_PATH = Path(__file__).resolve().parents[2] / "app" / "assets" / "custom.css"


def _user_html():
    msg = {"id": "test-u1", "role": "user", "content": "Cotton T-shirt", "data": None}
    return to_xml(ChatMessage(msg)).lower()


def _assistant_html():
    msg = {"id": "test-a1", "role": "assistant", "content": "Hello world", "data": None}
    return to_xml(ChatMessage(msg)).lower()


class TestUserBubbleStyling:
    """AC1: User bubble has Action Blue bg, white text, 8px border-radius."""

    def test_user_bubble_action_blue_bg(self):
        css = CSS_PATH.read_text()
        assert "#2563EB" in css

    def test_user_bubble_white_text(self):
        css = CSS_PATH.read_text()
        assert "#FFFFFF" in css

    def test_user_bubble_8px_radius(self):
        css = CSS_PATH.read_text()
        assert "border-radius: 8px" in css or "border-radius:8px" in css

    def test_user_bubble_class_rendered(self):
        html = _user_html()
        assert "vibe-user-bubble" in html

    def test_user_bubble_no_box_shadow(self):
        css = CSS_PATH.read_text()
        user_bubble_block = css.split(".vibe-user-bubble {")[1].split("}")[0]
        assert "box-shadow" not in user_bubble_block

    def test_user_bubble_16px_padding(self):
        css = CSS_PATH.read_text()
        user_bubble_block = css.split(".vibe-user-bubble {")[1].split("}")[0]
        assert "1rem" in user_bubble_block


class TestAvatarAlignment:
    """AC2: Avatar aligned to top/bottom of bubble, not floating center."""

    def test_msg_flex_start_alignment(self):
        css = CSS_PATH.read_text()
        msg_block = css.split(".vibe-msg {")[1].split("}")[0]
        assert "align-items: flex-start" in msg_block or "align-items:flex-start" in msg_block

    def test_user_msg_row_reverse(self):
        html = _user_html()
        assert "vibe-msg-user" in html

    def test_assistant_msg_default_direction(self):
        html = _assistant_html()
        assert "vibe-msg" in html
        assert "vibe-msg-user" not in html

    def test_user_avatar_different_style(self):
        css = CSS_PATH.read_text()
        assert ".vibe-msg-user .vibe-avatar" in css


class TestAssistantBubbleStyling:
    """AC3: Assistant bubble has 16px padding, 1px solid #E2E8F0 border."""

    def test_assistant_bubble_16px_padding(self):
        css = CSS_PATH.read_text()
        asst_block = css.split(".vibe-assistant-bubble {")[1].split("}")[0]
        assert "1rem" in asst_block

    def test_assistant_bubble_1px_slate_border(self):
        css = CSS_PATH.read_text()
        asst_block = css.split(".vibe-assistant-bubble {")[1].split("}")[0]
        assert "1px solid #E2E8F0" in asst_block or "1px solid #e2e8f0" in asst_block.lower()

    def test_assistant_bubble_white_background(self):
        css = CSS_PATH.read_text()
        asst_block = css.split(".vibe-assistant-bubble {")[1].split("}")[0]
        assert "#FFFFFF" in asst_block or "#ffffff" in asst_block.lower()

    def test_assistant_bubble_class_rendered(self):
        html = _assistant_html()
        assert "vibe-assistant-bubble" in html

    def test_assistant_bubble_no_box_shadow(self):
        css = CSS_PATH.read_text()
        asst_block = css.split(".vibe-assistant-bubble {")[1].split("}")[0]
        assert "box-shadow" not in asst_block


class TestBubbleBaseClass:
    """Verify base .vibe-bubble has 16px padding and no box-shadow."""

    def test_bubble_base_16px_padding(self):
        css = CSS_PATH.read_text()
        bubble_block = css.split(".vibe-bubble {")[1].split("}")[0]
        assert "1rem" in bubble_block

    def test_bubble_base_no_shadow(self):
        css = CSS_PATH.read_text()
        bubble_block = css.split(".vibe-bubble {")[1].split("}")[0]
        assert "box-shadow" not in bubble_block


def main():
    pytest.main([__file__, "-v"])


if __name__ == "__main__":
    main()
