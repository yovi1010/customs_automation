"""Reproduce the desired invoice-shaped OCR verification workspace."""

from __future__ import annotations

import sys
from pathlib import Path

from fasthtml.core import to_xml

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import DocumentEvidencePanel


INVOICE_TEXT = """
COMMERCIAL INVOICE
Seller: 9378-6135 QUEBEC INC
Bill to Party: REBEL IMPEX
Invoice Number: RA-E19061103
Invoice Date: 11.06.2019
Terms of Delivery: CIF Burgas

| N | Make | Model | Year | VIN | Details | Amount, CAD |
| 1 | Ford | Fusion | 2017 | 3FA6P0LU4HR371331 | Accidented Vehicle for Export | 2,100.00 |
| 2 | Chevrolet | Volt | 2016 | 1G1RA6S53GU124758 | Accidented Vehicle for Export | 2,600.00 |

Subtotal 4,700.00
Invoice Total, CAD 4,700.00
"""


def _assert_invoice_workspace_contract() -> None:
    html = to_xml(DocumentEvidencePanel(INVOICE_TEXT, filename="inv_1.pdf"))
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert "vibe-doc-summary-grid" in html
    assert "Invoice number" in html
    assert "RA-E19061103" in html
    assert "vibe-doc-line-grid" in html
    assert "vibe-doc-line-grid-row" in html
    assert "vibe-doc-line-source-detail" in html
    assert "vibe-doc-line-cell amount" in html
    assert 'name="field_goods_candidate_1_quantity"' in html
    assert 'name="field_goods_candidate_1_origin_country"' in html
    assert "vibe-doc-totals-reconciliation" in html
    assert "Math matches" in html
    assert ".vibe-doc-line-grid" in css
    assert "grid-template-columns" in css
    assert ".vibe-doc-totals-reconciliation" in css
    assert "#DCFCE7" in css
    assert "#FEE2E2" in css


if __name__ == "__main__":
    set_lang("en")
    _assert_invoice_workspace_contract()
    print("OCR verify invoice workspace reproduction passed.")
