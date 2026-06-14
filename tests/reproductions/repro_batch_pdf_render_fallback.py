"""Reproduce PDF render failure fallback for Batch OCR preview.

Run:
    python -m pytest tests/reproductions/repro_batch_pdf_render_fallback.py

The logged failure for ``1_4.pdf`` showed each page being replaced with
``PDF page rendering failed`` placeholder text before document triage. This
reproduction forces the page-render step to fail and verifies the preview path
still OCRs a single-page PDF fallback.
"""

from __future__ import annotations

import io
import os
from pathlib import Path

import pytest
from PIL import Image, ImageDraw
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from customs_assistant.batch.ocr import DocumentExtractor, OcrResult
from customs_assistant.batch.ocr_quality import render_pdf_page_to_png


def _image_pdf() -> bytes:
    """Return a one-page image-only PDF that must route through OCR."""

    image = Image.new("RGB", (500, 160), "white")
    draw = ImageDraw.Draw(image)
    draw.text((24, 56), "SCANNED COMMERCIAL INVOICE INV-100", fill="black")
    image_bytes = io.BytesIO()
    image.save(image_bytes, format="PNG")

    output = io.BytesIO()
    pdf = canvas.Canvas(output, pagesize=letter)
    pdf.drawImage(ImageReader(io.BytesIO(image_bytes.getvalue())), 72, 600, width=360, height=120)
    pdf.showPage()
    pdf.save()
    return output.getvalue()


@pytest.mark.asyncio
async def test_repro_render_failure_uses_single_page_pdf_mistral_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A render failure must not become placeholder OCR text."""

    calls: list[tuple[str, bytes]] = []

    def fail_render(_content: bytes, _page_number: int) -> bytes:
        raise RuntimeError("forced_render_failure")

    async def fake_mistral(
        self: DocumentExtractor,
        content: bytes,
        max_retries: int = 3,
        file_type: str = "pdf",
        mime_type: str | None = None,
    ) -> OcrResult:
        calls.append((file_type, content[:5]))
        return OcrResult(
            text="COMMERCIAL INVOICE INV-100 OCR TEXT",
            source="mistral_ocr",
            provider="mistral",
            success=True,
            attempts=1,
            pages=1,
            page_texts=["COMMERCIAL INVOICE INV-100 OCR TEXT"],
        )

    monkeypatch.setattr("customs_assistant.batch.ocr.render_pdf_page_to_png", fail_render)
    monkeypatch.setattr(DocumentExtractor, "_extract_with_mistral_ocr_result", fake_mistral)

    result = await DocumentExtractor().extract_ocr_preview_result(_image_pdf(), "pdf")

    assert result.success is True
    assert result.text == "COMMERCIAL INVOICE INV-100 OCR TEXT"
    assert "PDF page rendering failed" not in result.text
    assert calls == [("pdf", b"%PDF-")]
    assert result.page_results[0].preprocessing_actions[-1] == "single_page_pdf_fallback"


def test_local_fixture_pdf_pages_render_when_available() -> None:
    """Optional local check for the reported PDF without committing it."""

    fixture_path = os.getenv("BATCH_OCR_RENDER_FIXTURE")
    if not fixture_path:
        pytest.skip("Set BATCH_OCR_RENDER_FIXTURE to run this local fixture check.")

    content = Path(fixture_path).read_bytes()
    first_page_png = render_pdf_page_to_png(content, 1)

    assert first_page_png.startswith(b"\x89PNG")
    assert len(first_page_png) > 1000
