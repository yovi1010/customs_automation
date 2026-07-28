"""Regression coverage for the upload origin-mode toggle layout."""

from pathlib import Path

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import BatchOriginControls


ROOT = Path(__file__).resolve().parents[1]


def test_origin_toggle_card_has_one_horizontal_label_and_switch() -> None:
    set_lang("bg")
    html = to_xml(BatchOriginControls())

    card = html.split('id="batch-origin-mode-box"', 1)[1].split(
        'id="batch-regulatory-context-fields"', 1
    )[0]
    assert "Автоматично извличане на данните за произход" in card
    assert 'id="batch-origin-auto-copy"' in card
    assert 'id="batch-origin-auto-detect"' in card
    assert "Регулаторен контекст на декларацията" not in card
    assert "vibe-batch-origin-toggle-row" not in card


def test_origin_toggle_card_css_reserves_width_for_copy_and_switch() -> None:
    css = (ROOT / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert "#batch-origin-mode-box" in css
    assert "display: flex !important;" in css
    assert "justify-content: space-between !important;" in css
    assert "width: 100% !important;" in css
    assert "flex: 1 1 auto !important;" in css
    assert "padding-right: 24px !important;" in css
