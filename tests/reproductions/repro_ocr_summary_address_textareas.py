"""Reproduce the OCR summary address-field textarea contract."""

from __future__ import annotations

import re
import sys
from pathlib import Path

from fasthtml.core import to_xml

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import DocumentEvidencePanel


def _css_rule(css: str, selector: str) -> str:
    start = css.index(selector)
    end = css.index("}", start)
    return css[start:end]


def _assert_summary_address_textarea_contract() -> None:
    html = to_xml(
        DocumentEvidencePanel(
            "COMMERCIAL INVOICE\n"
            "Seller: 9378-6135 QUEBEC INC 4880 rue Bennett, Montreal, QC H1V 3N7, Canada\n"
            "Buyer: REBEL IMPEX 1 Belmeken Str, apt. 15, Burgas 8000, Bulgaria\n"
            "Invoice Number: RA-E19061103\n"
            "Invoice Date: 2019-06-11\n"
            "Currency CAD\n"
            "Item: Ford Fusion 2017 accidented vehicle\n"
            "Value: 2100.00 CAD\n"
            "Invoice Total, CAD 2100.00\n",
            filename="inv_1.pdf",
        )
    )
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")
    base_rule = _css_rule(css, ".vibe-doc-summary-input,\n.vibe-doc-summary-textarea,")
    textarea_rule = _css_rule(css, ".vibe-doc-summary-textarea {")

    assert re.search(r"<textarea[^>]*name=\"field_seller\"", html)
    assert re.search(r"<textarea[^>]*name=\"field_buyer\"", html)
    assert re.search(r"<textarea[^>]*name=\"field_seller\"[^>]*rows=\"4\"", html)
    assert re.search(r"<textarea[^>]*name=\"field_buyer\"[^>]*rows=\"4\"", html)
    assert not re.search(r"<input[^>]*name=\"field_seller\"", html)
    assert not re.search(r"<input[^>]*name=\"field_buyer\"", html)
    assert re.search(r"<input[^>]*name=\"field_invoice_number\"", html)
    assert "border: 1px solid #E2E8F0" in base_rule
    assert "border-radius: 6px" in base_rule
    assert "padding: 8px" in base_rule
    assert "resize: none" in textarea_rule
    assert "min-height: 96px" in textarea_rule
    assert "scrollbar-width: thin" in textarea_rule


if __name__ == "__main__":
    set_lang("en")
    _assert_summary_address_textarea_contract()
    print("OCR summary address textarea reproduction passed.")
