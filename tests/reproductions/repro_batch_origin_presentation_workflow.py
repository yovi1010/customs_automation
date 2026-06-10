"""Reproduce batch Origin tab presentation and workflow affordance regressions."""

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
    _manual_override_script,
)


def main() -> None:
    """Assert Origin tab stays origin-scoped and exposes exception workflows."""

    set_lang("bg")
    item_data = {
        "line_number": 1,
        "description": "Ford Fusion 2017 Accidented Vehicle for Export",
        "taric_code": "8703239000",
        "origin_country": "CZ",
        "invoice_value": 2100.0,
        "currency": "CAD",
        "status": "success",
        "classification_confidence": "medium",
        "classification_candidate_confirmed": True,
        "origin_flow_status": "review_required",
        "origin_reasoning": "Partner country (origin) is required to determine the applicable agreement.",
        "requires_proof_review": True,
        "required_documents": ["Statement on origin"],
        "missing_information": [
            "country_of_origin",
            "Country of origin is required for duty calculation",
            "origin evidence",
            "Incoterm named place",
            "Duty rate",
            "Необходимо е място по Incoterm, преди митническата стойност да бъде финализирана.",
            "Необходима е потвърдена митническа ставка, преди крайната стойност да бъде финална.",
        ],
        "origin_evidence": [
            "Claimed origin country: CZ",
            "Country of dispatch: CA",
            "Exporter country: CA",
        ],
        "origin_citations": [
            {
                "title": "Origin citation",
                "source_family": "origin_treaty",
                "legal_weight": "binding_law",
                "citation_anchor": "inv_1.pdf",
                "excerpt": "inv_1.pdf",
            },
            {
                "title": "Origin citation",
                "source_family": "origin_treaty",
                "legal_weight": "binding_law",
                "citation_anchor": "inv_1.pdf",
                "excerpt": "inv_1.pdf",
            },
        ],
    }

    html = to_xml(ItemDetailPanel("origin-workflow", 0, item_data))
    origin_tab = html.split("vibe-detail-tab-panel-origin", 1)[1].split(
        "vibe-detail-tab-panel-valuation",
        1,
    )[0]
    script = to_xml(_manual_override_script("origin-workflow", 0))

    assert "Incoterm named place" not in origin_tab
    assert "Duty rate" not in origin_tab
    assert "митническата стойност" not in origin_tab
    assert "митническа ставка" not in origin_tab
    assert "Държава на произход</li>" not in origin_tab
    assert "Доказателство за произход" in origin_tab
    assert origin_tab.count("inv_1.pdf") == 1
    assert "source-citation-card" not in origin_tab
    assert "Документи за произход" in origin_tab
    assert "Качи доказателство за произход" in origin_tab
    assert "Само този артикул" in origin_tab
    assert "Всички артикули без доказателство" in origin_tab
    assert "Одобри с резерви" in html
    assert "поемам отговорност" in html
    assert "setTimeout" in script
    assert "Времето за изчакване изтече" in script
    assert "Приложи" in script and "за всички" in script


if __name__ == "__main__":
    main()
