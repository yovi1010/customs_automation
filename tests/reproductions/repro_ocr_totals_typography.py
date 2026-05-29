"""Reproduce the totals reconciliation typography contract."""

from __future__ import annotations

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


def _assert_totals_typography_contract() -> None:
    html = to_xml(
        DocumentEvidencePanel(
            "COMMERCIAL INVOICE\n"
            "Invoice Number: RA-E19061103\n"
            "Currency CAD\n"
            "Item: Ford Fusion 2017 accidented vehicle\n"
            "Value: 2100.00 CAD\n"
            "Invoice Total, CAD 2100.00\n",
            filename="inv_1.pdf",
        )
    )
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")
    totals_card_rule = _css_rule(css, ".vibe-doc-totals-reconciliation {")
    label_rule = _css_rule(css, ".vibe-doc-totals-label {")
    value_rule = _css_rule(css, ".vibe-doc-totals-value {")
    missing_rule = _css_rule(css, ".vibe-doc-totals-value.missing {")
    mono_group = _css_rule(css, ".vibe-doc-summary-input.mono,")

    assert "vibe-doc-totals-reconciliation" in html
    assert 'class="vibe-doc-totals-value missing">Not detected' in html
    assert "width: 100%" in totals_card_rule
    assert "max-width: 100%" in totals_card_rule
    assert "max-width: 360px" not in totals_card_rule
    assert "font-size: 12px" in label_rule
    assert "font-weight: 500" in label_rule
    assert "color: #64748B" in label_rule
    assert "text-transform: uppercase" in label_rule
    assert "JetBrains Mono" not in label_rule
    assert "font-size: 14px" in value_rule
    assert "font-weight: 600" in value_rule
    assert "color: #0F172A" in value_rule
    assert "JetBrains Mono" in value_rule
    assert "font-size: 13px" in missing_rule
    assert "font-weight: 400" in missing_rule
    assert "color: #94A3B8" in missing_rule
    assert "text-transform: none" in missing_rule
    assert "JetBrains Mono" not in missing_rule
    assert "vibe-doc-totals-value" not in mono_group


if __name__ == "__main__":
    set_lang("en")
    _assert_totals_typography_contract()
    print("OCR totals typography reproduction passed.")
