"""Reproduce batch hierarchy descriptions and sticky-footer fit regressions."""

from __future__ import annotations

import sys
from pathlib import Path

from fasthtml.core import to_xml

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from app.i18n import set_lang  # noqa: E402
from app.pages.batch.fasthtml_routes import ItemDetailPanel  # noqa: E402

CUSTOM_CSS = ROOT_DIR / "app" / "assets" / "custom.css"


def _item_with_distinct_nomenclature() -> dict[str, object]:
    """Return a batch item where goods title differs from nomenclature text."""

    return {
        "line_number": 1,
        "description": "Ford Fusion 2017 Accidented Vehicle for Export",
        "taric_code": "8703239010",
        "taric_description": "Used",
        "invoice_value": 2100.0,
        "currency": "CAD",
        "origin_country": "CA",
        "duty_amount": 0.0,
        "status": "success",
        "classification_confidence": "medium",
        "classification_candidate_confirmed": True,
        "classification_workbench": {
            "confidence": "medium",
            "candidates": [
                {
                    "rank": 1,
                    "taric_code": "8703239010",
                    "description": "Used",
                    "source": "model_primary",
                    "reasoning": "Selected nomenclature text.",
                    "selected": True,
                },
            ],
        },
    }


def main() -> None:
    """Assert hierarchy and footer respect the reviewed UI contract."""

    set_lang("bg")
    html = to_xml(ItemDetailPanel("hierarchy-footer-fit", 0, _item_with_distinct_nomenclature()))
    css = CUSTOM_CSS.read_text(encoding="utf-8")

    hierarchy_html = html.split("hierarchy-hierarchy-footer-fit-0", 1)[1].split(
        "classification-workbench-hierarchy-footer-fit-0",
        1,
    )[0]
    assert "КН код 8703.23.90" in hierarchy_html
    assert "TARIC код 8703.23.90.10" in hierarchy_html
    assert "Ford Fusion 2017 Accidented Vehicle for Export" not in hierarchy_html
    assert "Used" in hierarchy_html

    footer_html = html.split("vibe-batch-detail-action-footer", 1)[1].split(
        "</footer>",
        1,
    )[0]
    assert '<i class="bi bi-floppy me-1"></i>Запази' in footer_html
    assert '<i class="bi bi-check-all me-1"></i>Одобри' in footer_html
    assert "Запази промените</button>" not in footer_html
    assert "Одобри артикула</button>" not in footer_html

    footer_button_rule = css.split(
        ".vibe-batch-detail-action-footer .vibe-batch-action-btn {",
        1,
    )[1].split("}", 1)[0]
    assert "flex: 1 1 104px !important;" in footer_button_rule
    assert "width: auto !important;" in footer_button_rule
    assert "overflow: visible !important;" in footer_button_rule
    assert "white-space: nowrap !important;" in footer_button_rule

    print("Batch hierarchy/footer fit reproduction passed.")


if __name__ == "__main__":
    main()
