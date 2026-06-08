"""Reproduce result-panel desync when handoffs start Origin from Classification."""

from __future__ import annotations

from pathlib import Path

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.chat.fasthtml_routes import ChatLoading

ROOT = Path(__file__).resolve().parents[2]
CHAT_ROUTES = ROOT / "app" / "pages" / "chat" / "fasthtml_routes.py"
MAIN_ROUTES = ROOT / "app" / "main.py"


def test_chat_loading_oob_switches_whole_results_panel_to_origin() -> None:
    """Origin handoff loading should not leave the Classification shell active."""

    try:
        set_lang("bg")
        html = to_xml(ChatLoading(42, "origin"))
    finally:
        set_lang("en")

    assert 'id="results-panel"' in html
    assert 'data-panel-tab="origin"' in html
    assert 'hx-swap-oob="true"' in html
    assert "Произход" in html
    assert "vibe-tab-btn active" in html


def test_chat_message_routes_pass_active_tab_to_loading_panel() -> None:
    """Both text and upload chat paths should scope loading OOB to the active tab."""

    source = MAIN_ROUTES.read_text(encoding="utf-8")

    assert 'ChatLoading(assistant_placeholder["id"], active_tab)' in source
    assert 'ChatLoading(assistant_placeholder["id"], upload_module)' in source


def test_suggested_action_handoff_activates_destination_panel_before_post() -> None:
    """Suggested action pills should visually move the result panel before sending."""

    source = CHAT_ROUTES.read_text(encoding="utf-8")
    start = source.index("function vibeSendSuggestedAction")
    end = source.index("// ---- Auto-scroll ----", start)
    block = source[start:end]

    assert "vibeSwitchResultTab(tab);" in block
    assert block.index("vibeSwitchResultTab(tab);") < block.index("vibeSendMessage();")


def test_tab_switch_updates_visible_results_title() -> None:
    """The right-panel title should not remain on Classification during handoff."""

    source = CHAT_ROUTES.read_text(encoding="utf-8")
    start = source.index("function vibeSwitchResultTab")
    end = source.index("function vibeShowSkeleton", start)
    block = source[start:end]

    assert "window._vibeTabLabels" in source
    assert "title.textContent = labels[tabKey];" in block
