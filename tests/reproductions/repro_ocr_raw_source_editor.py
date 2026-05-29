"""Reproduce the OCR raw source code-editor textarea contract."""

from __future__ import annotations

import re
import sys
from pathlib import Path

from fasthtml.core import to_xml

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import OcrTextPanel


def _css_rule(css: str, selector: str) -> str:
    start = css.index(selector)
    end = css.index("}", start)
    return css[start:end]


def _assert_raw_source_editor_contract() -> None:
    html = to_xml(
        OcrTextPanel(
            "COMMERCIAL INVOICE\nSeller: Example Ltd.\nInvoice Total: 9,100.00 CAD",
            filename="inv_1.pdf",
            file_id=1,
        )
    )
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")
    raw_textarea_rule = _css_rule(css, "#raw-view .extracted-text-area {")

    raw_textarea = re.search(r"<textarea[^>]*id=\"ocr-text-raw\"[^>]*>", html)
    assert raw_textarea is not None
    assert 'spellcheck="false"' in raw_textarea.group(0)
    assert "padding: 16px" in raw_textarea_rule
    assert "JetBrains Mono" in raw_textarea_rule
    assert "font-size: 12px" in raw_textarea_rule
    assert "line-height: 1.5" in raw_textarea_rule
    assert "resize: none" in raw_textarea_rule


if __name__ == "__main__":
    set_lang("en")
    _assert_raw_source_editor_contract()
    print("OCR raw source editor reproduction passed.")
