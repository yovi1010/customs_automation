"""Reproduce batch Origin panel polish and action feedback regressions."""

from __future__ import annotations

from pathlib import Path
import sys

from fasthtml.core import to_xml


ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from app.i18n import set_lang  # noqa: E402
from app.pages.batch.fasthtml_routes import (  # noqa: E402
    ItemDetailPanel,
    OriginBulkApplyBanner,
    _manual_override_script,
)


def main() -> None:
    """Assert origin actions give visible, localized, bounded feedback."""

    set_lang("bg")
    item_data = {
        "line_number": 1,
        "description": "Ford Fusion 2017 Accidented Vehicle for Export",
        "taric_code": "8703239000",
        "origin_country": "",
        "invoice_value": 2100.0,
        "currency": "CAD",
        "status": "success",
        "classification_confidence": "medium",
        "classification_candidate_confirmed": True,
        "origin_flow_status": "review_required",
        "origin_reasoning": (
            "Partner country (origin) is required to determine the applicable agreement."
        ),
        "requires_proof_review": True,
        "missing_information": [
            "partner_country",
            "country_of_origin",
            "origin evidence",
        ],
        "origin_evidence": [
            "Country of dispatch: CA",
            "Exporter country: CA",
            "Direct transport hint: Canada → Burgas",
            "BOM component: Ford Fusion 2017 value 2,100.00 CAD",
        ],
        "origin_citations": ["inv_1.pdf"],
    }

    html = to_xml(ItemDetailPanel("origin-polish", 0, item_data))
    origin_tab = html.split("vibe-detail-tab-panel-origin", 1)[1].split(
        "vibe-detail-tab-panel-valuation",
        1,
    )[0]
    override_script = to_xml(_manual_override_script("origin-polish", 0))
    banner = to_xml(OriginBulkApplyBanner("origin-polish", 0, "CA", 3))
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert "vibe-origin-assessment-content" in origin_tab
    assert "Partner country (origin)" not in origin_tab
    assert "Държава на изпращане: CA" in origin_tab
    assert "Държава на износителя: CA" in origin_tab
    assert "Компонент от BOM:" in origin_tab
    assert "vibe-origin-list" in origin_tab
    assert "Избери файл" in origin_tab
    assert "Няма избран файл" in origin_tab
    assert "Анализиране на документа" in origin_tab
    assert "data-batch-loading-button" in html
    assert "Одобри с резерви" not in html or "white-space: nowrap" in css
    assert "vibe-batch-origin-toast" in banner
    assert "#EFF6FF" in css
    assert "#2563EB" in css
    assert "color: #1E293B !important;" in css
    assert "flex: 1 1 0% !important;" in css
    assert "max-width: none !important;" in css
    assert "Още 3 реда без произход" in banner
    assert "Времето за изчакване изтече" in override_script
    assert "15000" in override_script


if __name__ == "__main__":
    main()
