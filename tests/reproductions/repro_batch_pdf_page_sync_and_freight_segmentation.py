"""Reproduce page sync and invoice/freight segmentation for bundled OCR.

Run with:
    python tests/reproductions/repro_batch_pdf_page_sync_and_freight_segmentation.py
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

from customs_assistant.batch.document_intelligence import (  # noqa: E402
    DocumentTriageClassifier,
    DocumentType,
)


PAGES = [
    (
        "e-FATURA\nFatura No: DES2019000000187\n"
        "<table><tr><th>Sıra No</th><th>Mal Hizmet</th><th>Miktar</th>"
        "<th>Birim Fiyat</th><th>Mal Hizmet Tutarı</th></tr>"
        "<tr><td>1</td><td>DOMATES PEMBE</td><td>18.480kg</td>"
        "<td>1,2EUR</td><td>22.176,00EUR</td></tr></table>\n"
        "Mal Hizmet Toplam Tutarı 22.176,00EUR"
    ),
    (
        "FATURA / Invoice\nTARİH / DATE 26 02 2019\n"
        "PLAKA NO 31 AHV 84 / 31 AYY 85\n"
        "TR (ANTALYA / SVILENGRAD) SVILENGRAD / BULGARISTAN NAVLUN BEDELİ\n"
        "TOUR NO:6000228594\nYALNIZ / İKİBİNÜÇYÜZYETMİŞBEŞ EURO."
    ),
    (
        "BEYNELMILEL HAMULE SENEDI\nINTERNATIONALLER FRACHTBRIEF\n"
        "1) Gönderen DESPAK TARIM\n5) Ek dökümanlar / Beşefüğte dokumente\n"
        "INVOICE, EUR-1,\nPHYTOSANITARY CERTIFICATE"
    ),
    "BENELHILLI HAMILS SENKUS\nINTERNATIONALIUS PERUSTIUM\n23) Nakliyeci ve kişisel",
]


async def main() -> None:
    """Assert Turkish freight and CMR pages do not merge into the invoice."""

    triage = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_pages(
        PAGES,
        filename="1_4.pdf",
    )
    types = [decision.document_type for decision in triage.page_decisions]
    assert types[0] == DocumentType.COMMERCIAL_INVOICE
    assert types[1] == DocumentType.FREIGHT_INVOICE
    assert types[2] == DocumentType.CMR
    assert types[3] != DocumentType.COMMERCIAL_INVOICE
    assert [group.page_range for group in triage.groups][:3] == [[1], [2], [3]]


if __name__ == "__main__":
    asyncio.run(main())
