"""Reproduce Origin side-panel tab and inline prompt state regressions."""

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
    _detail_tabs_script,
)


def _item() -> dict[str, object]:
    """Return an item that has Origin blockers but should open on Classification."""

    return {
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
        "requires_proof_review": True,
        "missing_information": [
            "country_of_origin",
            "origin evidence",
        ],
    }


def main() -> None:
    """Assert row open defaults to Classification and Origin actions stay local."""

    set_lang("bg")
    default_panel = to_xml(ItemDetailPanel("tab-state", 0, _item()))
    classification_button = default_panel.split('data-detail-tab="classification"', 1)[1].split(
        "</button>",
        1,
    )[0]
    origin_button = default_panel.split('data-detail-tab="origin"', 1)[1].split(
        "</button>",
        1,
    )[0]
    assert "is-active" in classification_button
    assert "is-active" not in origin_button

    origin_panel = to_xml(ItemDetailPanel("tab-state", 0, _item(), active_tab="origin"))
    assert 'name="active_tab"' in origin_panel
    assert 'value="origin"' in origin_panel
    assert "detail-inline-action-bar-tab-state-0" in origin_panel

    tab_script = to_xml(_detail_tabs_script("tab-state", 0))
    assert "active-tab-tab-state-0" in tab_script
    assert "activeInput.value = tab" in tab_script

    banner = to_xml(OriginBulkApplyBanner("tab-state", 0, "IE", 3))
    assert 'id="detail-inline-action-bar-tab-state-0"' in banner
    assert "batch-inline-action-bar" not in banner

    footer = origin_panel.split("vibe-batch-detail-action-footer", 1)[1]
    assert "vibe-origin-risk-popover" in footer
    assert footer.index("origin-risk-modal-tab-state-0") < footer.index(
        "vibe-detail-footer-action-row"
    )
    risk_submit = footer.split('id="origin-risk-submit-tab-state-0"', 1)[1].split(
        "</button>",
        1,
    )[0]
    assert "disabled" not in risk_submit


if __name__ == "__main__":
    main()
