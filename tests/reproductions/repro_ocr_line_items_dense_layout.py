"""Reproduce the dense OCR line-item layout contract."""

from __future__ import annotations

import sys
from pathlib import Path

from fasthtml.core import to_xml

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import _line_item_grid_item, _line_items_grid
from customs_assistant.batch.document_intelligence.models import GoodsLineCandidate


def _css_rule(css: str, selector: str) -> str:
    start = css.index(selector)
    end = css.index("}", start)
    return css[start:end]


def _assert_dense_line_items_contract() -> None:
    candidate = GoodsLineCandidate(
        description=(
            "Industrial timing controller with extra long commercial "
            "description for clipping"
        ),
        quantity=None,
        unit="Not detected",
        origin_country="Not detected",
        value=1288.4,
        currency="EUR",
    )
    html = to_xml(_line_items_grid([_line_item_grid_item(1, candidate)], True))
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert html.count("vibe-doc-line-header-cell") == 3
    assert "ITEM" in html
    assert "QTY / UNIT" in html
    assert "TOTAL" in html
    assert "Not detected" not in html
    assert "—" in html
    assert "data-toggle-goods-source" in html
    assert "vibe-doc-source-toggle" in html
    assert 'style="display:none;height:0;overflow:hidden;"' in html
    assert "vibe-doc-line-subinput" in html
    assert "name=\"field_goods_candidate_1_origin_country\"" in html
    assert "name=\"field_goods_candidate_1_quantity\"" in html
    line_grid_rule = _css_rule(css, ".vibe-doc-line-grid {")
    line_row_rule = _css_rule(css, ".vibe-doc-line-grid-header,\n.vibe-doc-line-grid-row")
    line_item_rule = _css_rule(css, ".vibe-doc-line-grid-item {")
    assert "overflow-x: auto" not in line_grid_rule
    assert "min-width: 736px" not in line_row_rule
    assert "min-width: 736px" not in line_item_rule
    assert "grid-template-columns: minmax(0, 1fr) 80px 112px" in css
    assert ".vibe-doc-line-grid-item > .vibe-doc-line-source-detail:not([open])" in css
    assert ".vibe-doc-source-toggle" in css

    routes_source = (ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py").read_text(
        encoding="utf-8"
    )
    assert "sanitizeDenseLineValue" in routes_source
    assert "syncDenseSourceToggle" in routes_source
    assert "detail.style.display = isOpen ? '' : 'none'" in routes_source
    assert "document.addEventListener('toggle'" in routes_source
    assert "input.hasAttribute('data-goods-candidate-input')" in routes_source


if __name__ == "__main__":
    set_lang("en")
    _assert_dense_line_items_contract()
    print("OCR line-item dense layout reproduction passed.")
