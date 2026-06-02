"""Reproduce chat localization and duplicate request guard issues."""

from __future__ import annotations

import json
from pathlib import Path

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.chat.fasthtml_routes import ExamplePrompts, WelcomeCard

ROOT = Path(__file__).resolve().parents[2]
CHAT_ROUTES = ROOT / "app" / "pages" / "chat" / "fasthtml_routes.py"
MAIN_APP = ROOT / "app" / "main.py"


def _source(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_welcome_cards_follow_active_bulgarian_language() -> None:
    """Classification, Origin, and Valuation welcome cards should localize."""

    try:
        set_lang("bg")

        classification_html = to_xml(WelcomeCard("classification"))
        origin_html = to_xml(WelcomeCard("origin"))
        valuation_html = to_xml(WelcomeCard("valuation"))

        assert "Нека класифицираме вашия продукт." in classification_html
        assert "Нека определим преференциалния произход." in origin_html
        assert "Нека изчислим митническата стойност и митата." in valuation_html
        assert "Let's classify your product." not in classification_html
        assert "Let's determine the preferential origin." not in origin_html
        assert "Let's calculate the customs value and duties." not in valuation_html
    finally:
        set_lang("en")


def test_example_prompt_labels_and_payloads_follow_active_language() -> None:
    """Example buttons should display and submit text in the selected language."""

    try:
        set_lang("en")
        english_html = to_xml(ExamplePrompts("classification"))

        assert "Wooden Pallets" in english_html
        assert "Flat wooden pallets for transport" in english_html
        assert "Дървени палети" not in english_html

        set_lang("bg")
        bulgarian_html = to_xml(ExamplePrompts("classification"))

        assert "Дървени палети" in bulgarian_html
        assert json.dumps("Дървени палети за транспорт, плоски") in bulgarian_html
        assert "Wooden Pallets" not in bulgarian_html
    finally:
        set_lang("en")


def test_chat_js_disables_submission_until_processing_finishes() -> None:
    """The browser should reject rapid duplicate sends while a turn is in flight."""

    source = _source(CHAT_ROUTES)

    assert "window._vibeMessageInFlight" in source
    assert "function vibeSetMessageBusy" in source
    assert "if (window._vibeMessageInFlight) return;" in source
    assert "'/chat/process/'" in source


def test_chat_message_route_has_recent_pending_backend_guard() -> None:
    """The server should refuse duplicate turns while a recent placeholder is pending."""

    source = _source(MAIN_APP)

    assert "def _chat_has_recent_pending_response" in source
    assert "_chat_has_recent_pending_response(session_id, active_tab)" in source
    assert "ChatBusyNotice(active_tab)" in source
