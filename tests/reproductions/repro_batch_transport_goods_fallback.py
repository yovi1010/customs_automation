"""Reproduce transport-invoice product descriptor extraction.

Run from the repository root:
    python tests/reproductions/repro_batch_transport_goods_fallback.py
"""

import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from customs_assistant.batch.models import UploadedInvoice
from customs_assistant.batch.ocr import DocumentExtractor


TRANSPORT_INVOICE_TEXT = """
<table>
<tr><td>Produkt</td><td>0 EWP Zitrusfrüchte</td><td>Gewicht 0 / 0</td><td></td></tr>
<tr><td>Fracht</td><td></td><td></td><td>1.850,00 EUR o</td></tr>
</table>
<table>
<tr><td>Produkt 33 EWP Zitrusfrüchte Gewicht 0 / 0 750,00 EUR o</td></tr>
<tr><td>Fracht</td></tr>
</table>
"""


async def main() -> None:
    """Assert that transport invoices still yield goods descriptors."""

    provider = MagicMock()
    provider.generate = AsyncMock(
        return_value=json.dumps({"invoice_date": "12-03-2019", "items": []})
    )
    extractor = DocumentExtractor()
    invoice = UploadedInvoice(
        filename="inv_4.pdf",
        file_type="pdf",
        raw_content=b"unused",
        additional_context=TRANSPORT_INVOICE_TEXT,
        ocr_verified=True,
    )

    with (
        patch("customs_assistant.batch.ocr.get_llm_provider", return_value=provider),
        patch("customs_assistant.batch.ocr.get_valuation_config"),
    ):
        items, _invoice_date = await extractor.extract_items(invoice)

    assert len(items) == 1, items
    assert "Zitrus" in items[0]["description"], items
    assert items[0]["value"] is None, items
    assert "Commercial invoice value" in " ".join(items[0]["missing_information"]), items


if __name__ == "__main__":
    asyncio.run(main())
