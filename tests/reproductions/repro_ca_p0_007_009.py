"""Reproduce Epic D OCR date and fact-merge reliability failures."""

from __future__ import annotations

import asyncio
import json
from datetime import date
from pathlib import Path
from sys import path
from unittest.mock import AsyncMock, MagicMock, patch

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = PROJECT_ROOT / "src"
if str(PROJECT_ROOT) not in path:
    path.insert(0, str(PROJECT_ROOT))
if str(SRC_ROOT) not in path:
    path.insert(0, str(SRC_ROOT))

from customs_assistant.batch.document_intelligence import (  # noqa: E402
    DocumentInput,
    DocumentReconciler,
)
from customs_assistant.batch.models import UploadedInvoice  # noqa: E402
from customs_assistant.batch.ocr import DocumentExtractor  # noqa: E402


async def _extract_iso_invoice_date() -> date | None:
    provider = MagicMock()
    provider.generate = AsyncMock(
        return_value=json.dumps(
            {
                "invoice_date": "2026-05-26",
                "items": [{"description": "Widgets", "value": 100, "currency": "EUR"}],
            }
        )
    )
    extractor = DocumentExtractor()
    invoice = UploadedInvoice(
        filename="invoice.pdf",
        file_type="pdf",
        raw_content=b"unused",
        additional_context="Commercial Invoice\nInvoice Date: 2026-05-26",
        ocr_verified=True,
    )
    with patch("customs_assistant.batch.ocr.get_llm_provider", return_value=provider), patch(
        "customs_assistant.batch.ocr.get_valuation_config"
    ):
        _items, invoice_date = await extractor.extract_items(invoice)
    return invoice_date


def _selected_origin_for_order(filenames: list[str]) -> str | None:
    texts = {
        "invoice.pdf": """
        Commercial Invoice
        Product Widgets
        Goods value 100.00 EUR
        Country of origin: China
        """,
        "eur1.pdf": """
        Movement Certificate EUR.1
        Country of origin: Norway
        """,
    }
    bundle = DocumentReconciler().reconcile_documents(
        [DocumentInput(filename=name, text=texts[name]) for name in filenames]
    )
    fact = bundle.declaration_facts.countries.origin_country
    return str(fact.value) if fact else None


async def main() -> None:
    invoice_date = await _extract_iso_invoice_date()
    assert invoice_date == date(2026, 5, 26), invoice_date

    invoice_first = _selected_origin_for_order(["invoice.pdf", "eur1.pdf"])
    proof_first = _selected_origin_for_order(["eur1.pdf", "invoice.pdf"])
    assert invoice_first == proof_first == "Norway", (invoice_first, proof_first)


if __name__ == "__main__":
    asyncio.run(main())
