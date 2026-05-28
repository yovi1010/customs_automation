"""Reproduce OCR verify text population through the batch extractor."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parents[2]

import sys

os.environ.setdefault("CUSTOMS_USE_MOCK_LLM", "true")
os.environ.setdefault("OPENAI_API_KEY", "test-key")

if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
src_dir = ROOT_DIR / "src"
if str(src_dir) not in sys.path:
    sys.path.insert(0, str(src_dir))

import app.main as app_main  # noqa: E402
from customs_assistant.batch.ocr import OcrResult  # noqa: E402


class _ExplodingValuationIngestion:
    """Old valuation OCR path should not be used by batch verification."""

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        raise ValueError("MISTRAL_API_KEY required")


class _PreviewExtractor:
    """Return stable markdown without calling live OCR."""

    async def extract_ocr_preview_result(
        self,
        content: bytes,
        file_type: str,
        mime_type: str | None = None,
    ) -> OcrResult:
        return OcrResult(
            text="COMMERCIAL INVOICE\nInvoice Number: INV-42\n| Item | Amount |\n| Widget | 42.00 EUR |",
            source="mistral_ocr",
            provider="mistral",
            success=True,
            attempts=1,
            pages=1,
            page_texts=["COMMERCIAL INVOICE\nInvoice Number: INV-42"],
        )


async def _run() -> None:
    row = {
        "id": 4242,
        "filename": "invoice.pdf",
        "content": b"%PDF-1.4\nfixture",
        "mime_type": "application/pdf",
    }
    app_main._ocr_cache.pop(4242, None)
    app_main._triage_cache.pop(4242, None)
    app_main._session_file_map.pop(4242, None)

    triage_calls: list[list[str] | None] = []

    async def _fake_triage(
        _row: object,
        _text_data: str,
        per_page_texts: list[str] | None,
        _session_id: str,
    ) -> None:
        triage_calls.append(per_page_texts)

    with (
        patch("app.main.DocumentExtractor", _PreviewExtractor, create=True),
        patch("app.main._triage_ocr_text_for_file", _fake_triage),
        patch(
            "customs_assistant.valuation.ingestion.DocumentIngestion",
            _ExplodingValuationIngestion,
        ),
    ):
        text = await app_main._ocr_and_triage_batch_file(row, "repro-session")

    assert "COMMERCIAL INVOICE" in text
    assert "MISTRAL_API_KEY required" not in text
    assert triage_calls == [["COMMERCIAL INVOICE\nInvoice Number: INV-42"]]
    assert app_main._ocr_cache[4242] == text


if __name__ == "__main__":
    asyncio.run(_run())
    print("repro passed")
