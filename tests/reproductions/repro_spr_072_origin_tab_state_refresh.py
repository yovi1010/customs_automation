"""Reproduce SPR-072 Origin tab stale-state regressions."""

from __future__ import annotations

import sys
from pathlib import Path

from fasthtml.core import to_xml

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "src"
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(SRC_DIR))

from app.i18n import set_lang  # noqa: E402
from app.pages.batch.fasthtml_routes import (  # noqa: E402
    ItemDetailPanel,
    _build_review_grid_script,
)
from customs_assistant.batch.models import (  # noqa: E402
    ItemStatus,
    OriginEvidenceAttachment,
    ProcessedLineItem,
)


def _origin_proof_item() -> ProcessedLineItem:
    """Return a line with current product-origin and A.TR evidence."""

    return ProcessedLineItem(
        line_number=1,
        description="HDPE pipe",
        taric_code="3901209000",
        origin_country="DE",
        status=ItemStatus.SUCCESS,
        origin_flow_status="review_required",
        origin_reasoning="Country of origin extracted from certificate evidence.",
        proof_of_origin="Certificate of origin",
        origin_evidence=[
            "Certificate of origin: European Union (Germany) from certificat_origin.pdf",
            "A.TR evidence is movement/free-circulation evidence, not product-origin proof.",
        ],
        origin_citations=[
            "certificat_origin.pdf#pages=1 field=origin.proof_type",
            "atr.pdf#pages=1 field=origin.movement_certificate_type",
        ],
        origin_evidence_attachments=[
            OriginEvidenceAttachment(
                attachment_id="att-spr-072",
                filename="certificat_origin.pdf",
                sha256="a" * 64,
                mime_type="application/pdf",
                size_bytes=2048,
                extraction_status="extracted",
                extracted_origin_country="DE",
                proof_type="certificate_of_origin",
                summary_lines=["Country of Origin: Germany"],
                applied_to_row_indices=[0],
            )
        ],
    )


def main() -> None:
    """Assert Origin tab evidence renders and live row updates refresh open details."""

    set_lang("en")
    item = _origin_proof_item()
    html = to_xml(ItemDetailPanel("spr-072", 0, item, active_tab="origin"))
    assert "certificat_origin.pdf" in html
    assert "certificate_of_origin" in html
    assert "DE" in html
    assert "Digital proof extracted" in html
    assert "movement/free-circulation evidence, not product-origin proof" in html

    review_script = str(_build_review_grid_script("spr-072", [item], is_progressive=True))
    assert (
        "'/batch/item/spr-072/' + index + '/detail?active_tab=' + "
        "encodeURIComponent(activeTab)"
    ) in review_script
    assert "active-tab-spr-072-' + index" in review_script
    assert "detail-panel-container" in review_script


if __name__ == "__main__":
    main()
