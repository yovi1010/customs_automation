"""Reproduce bundled PDF OCR segmentation requirements.

Run with:
    python tests/reproductions/repro_batch_bundled_pdf_segmentation.py
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "src"
for path in (ROOT_DIR, SRC_DIR):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from app.main import (
    _build_verified_documents_context,
    _primary_verified_invoice_text,
    _shipment_has_confirmed_primary_invoice,
)
from customs_assistant.batch.document_intelligence import (
    DocumentTriageClassifier,
    DocumentType,
)


PAGES = [
    "SERVICE INVOICE\nCustoms representation service\nTotal 95.00 BGN",
    (
        "COMMERCIAL INVOICE\nInvoice No INV-100\nSeller: Plasmar\nBuyer: BG Importer\n"
        "Description Quantity Unit Price Line Total\nPolypropylene granules 1000 kg 1.20 EUR 1200.00 EUR\n"
        "Goods value 1200.00 EUR"
    ),
    "A.TR MOVEMENT CERTIFICATE\nDOLAŞIM BELGESI\nExporter Plasmar",
    "PAYMENT ORDER\nAllianz Bank Bulgaria\nPayment confirmation",
]


async def main() -> None:
    """Assert bundled OCR is split and primary extraction uses only invoice pages."""

    triage = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_pages(
        PAGES,
        filename="bundle.pdf",
    )
    assert [decision.document_type for decision in triage.page_decisions] == [
        DocumentType.SERVICE_INVOICE,
        DocumentType.COMMERCIAL_INVOICE,
        DocumentType.ATR_MOVEMENT_CERTIFICATE,
        DocumentType.PAYMENT_ORDER,
    ]

    files = [{"id": 501, "filename": "bundle.pdf", "is_primary": True}]
    form = {"document_file_id": "501", "document_filename": "bundle.pdf"}
    full_text = "\n\n".join(PAGES)
    _context, _active_file_id, bundle = _build_verified_documents_context(
        files,
        form,
        full_text,
        {501: full_text},
        {501: triage},
        {501: PAGES},
    )

    assert _shipment_has_confirmed_primary_invoice(bundle)
    assert bundle.primary_goods_document == "bundle.pdf#pages=2"
    primary_text = _primary_verified_invoice_text(
        files,
        active_file_id=501,
        active_ocr_text=full_text,
        ocr_cache={501: full_text},
        shipment_bundle=bundle,
        ocr_page_text_cache={501: PAGES},
        triage_cache={501: triage},
        form=form,
    )
    assert "COMMERCIAL INVOICE" in primary_text
    assert "SERVICE INVOICE" not in primary_text
    assert "PAYMENT ORDER" not in primary_text


if __name__ == "__main__":
    asyncio.run(main())
