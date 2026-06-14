"""Tests for per-page OCR intake, routing, and quality metadata."""

from __future__ import annotations

import io

import pytest
from PIL import Image, ImageDraw
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from customs_assistant.batch.ocr import DocumentExtractor, OcrResult
from customs_assistant.batch.ocr_quality import (
    HAS_FITZ,
    ImagePreprocessor,
    OcrIntakePlanner,
    OcrPageKind,
    OcrPageQualityIssue,
    OcrSelectedSource,
)


def _text_pdf(*page_texts: str) -> bytes:
    """Return a small synthetic text PDF."""

    output = io.BytesIO()
    pdf = canvas.Canvas(output, pagesize=letter)
    for page_text in page_texts:
        text = pdf.beginText(72, 720)
        for line in page_text.splitlines() or [""]:
            text.textLine(line)
        pdf.drawText(text)
        pdf.showPage()
    pdf.save()
    return output.getvalue()


def _png_image(*, width: int = 500, height: int = 160, fill: str = "white") -> bytes:
    """Return a synthetic PNG with readable text."""

    image = Image.new("RGB", (width, height), fill)
    draw = ImageDraw.Draw(image)
    draw.text((24, 56), "SCANNED FREIGHT INVOICE TOTAL 120 EUR", fill="black")
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def _image_pdf() -> bytes:
    """Return a one-page image-only PDF."""

    output = io.BytesIO()
    pdf = canvas.Canvas(output, pagesize=letter)
    pdf.drawImage(ImageReader(io.BytesIO(_png_image())), 72, 600, width=360, height=120)
    pdf.showPage()
    pdf.save()
    return output.getvalue()


def _mixed_pdf() -> bytes:
    """Return text page + image page PDF."""

    output = io.BytesIO()
    pdf = canvas.Canvas(output, pagesize=letter)
    text = pdf.beginText(72, 720)
    text.textLine("COMMERCIAL INVOICE INV-100 seller buyer polypropylene granules")
    text.textLine("Goods commercial invoice with twenty cartons and total value EUR 1000")
    pdf.drawText(text)
    pdf.showPage()
    pdf.drawImage(ImageReader(io.BytesIO(_png_image())), 72, 600, width=360, height=120)
    pdf.showPage()
    pdf.save()
    return output.getvalue()


def test_pdf_intake_routes_reliable_text_page_to_embedded_text() -> None:
    """Reliable embedded PDF text should avoid provider OCR."""

    plan = OcrIntakePlanner().plan_document(
        _text_pdf(
            "COMMERCIAL INVOICE INV-100 seller buyer goods value currency origin "
            "quantity net weight gross weight incoterm total amount"
        ),
        "pdf",
    )

    assert len(plan.page_plans) == 1
    assert plan.page_plans[0].page_kind == OcrPageKind.EMBEDDED_TEXT
    assert plan.page_plans[0].selected_source == OcrSelectedSource.EMBEDDED_TEXT
    assert plan.routing_summary.embedded_text_pages == 1


@pytest.mark.skipif(not HAS_FITZ, reason="PyMuPDF is required for blank rendered-page detection.")
def test_pdf_intake_marks_blank_page_empty() -> None:
    """A rendered blank page should be explicit manual-review empty content."""

    plan = OcrIntakePlanner().plan_document(_text_pdf(""), "pdf")

    assert plan.page_plans[0].page_kind == OcrPageKind.EMPTY
    assert plan.page_plans[0].selected_source == OcrSelectedSource.MANUAL
    assert OcrPageQualityIssue.OCR_EMPTY in plan.page_plans[0].issues


def test_pdf_intake_routes_image_only_page_to_mistral() -> None:
    """Image-only PDF pages should route to Mistral OCR."""

    plan = OcrIntakePlanner().plan_document(_image_pdf(), "pdf")

    assert plan.page_plans[0].selected_source == OcrSelectedSource.MISTRAL_OCR
    assert plan.routing_summary.mistral_ocr_pages == 1


def test_image_preprocessor_records_low_contrast_and_rotation() -> None:
    """Image preprocessing should emit deterministic quality metadata."""

    low_contrast_image = Image.new("RGB", (500, 120), "#EEEEEE")
    draw = ImageDraw.Draw(low_contrast_image)
    draw.text((24, 48), "LOW CONTRAST TEXT", fill="#DDDDDD")
    output = io.BytesIO()
    low_contrast_image.save(output, format="PNG")

    result = ImagePreprocessor().preprocess_image(output.getvalue(), "image/png")

    assert "normalize_orientation" in result.preprocessing_actions
    assert "possible_rotation_detected" in result.preprocessing_actions
    assert "contrast_normalized" in result.preprocessing_actions
    assert OcrPageQualityIssue.POSSIBLE_ROTATION in result.issues
    assert OcrPageQualityIssue.LOW_CONTRAST in result.issues


@pytest.mark.asyncio
async def test_preview_routing_preserves_order_and_per_page_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    """Mixed PDFs should combine embedded and Mistral pages in page order."""

    async def fake_mistral(
        self: DocumentExtractor,
        content: bytes,
        max_retries: int = 3,
        file_type: str = "pdf",
        mime_type: str | None = None,
    ) -> OcrResult:
        return OcrResult(
            text="FREIGHT INVOICE OCR PAGE",
            source="mistral_ocr",
            provider="mistral",
            success=True,
            attempts=1,
            pages=1,
            page_texts=["FREIGHT INVOICE OCR PAGE"],
        )

    monkeypatch.setattr(DocumentExtractor, "_extract_with_mistral_ocr_result", fake_mistral)

    result = await DocumentExtractor().extract_ocr_preview_result(_mixed_pdf(), "pdf")

    assert result.success is True
    assert result.page_texts[0].startswith("COMMERCIAL INVOICE")
    assert result.page_texts[1] == "FREIGHT INVOICE OCR PAGE"
    assert [page.source for page in result.page_results] == ["embedded_text", "mistral_ocr"]
    assert result.routing_summary is not None
    assert result.routing_summary.mixed_sources is True


@pytest.mark.asyncio
async def test_pdf_render_failure_falls_back_to_single_page_pdf_ocr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PDF render failures should still attempt page-level Mistral OCR."""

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
            text="SCANNED FREIGHT INVOICE OCR PAGE",
            source="mistral_ocr",
            provider="mistral",
            success=True,
            attempts=1,
            pages=1,
            page_texts=["SCANNED FREIGHT INVOICE OCR PAGE"],
        )

    monkeypatch.setattr("customs_assistant.batch.ocr.render_pdf_page_to_png", fail_render)
    monkeypatch.setattr(DocumentExtractor, "_extract_with_mistral_ocr_result", fake_mistral)

    result = await DocumentExtractor().extract_ocr_preview_result(_image_pdf(), "pdf")

    assert result.success is True
    assert result.page_texts == ["SCANNED FREIGHT INVOICE OCR PAGE"]
    assert calls == [("pdf", b"%PDF-")]
    assert "single_page_pdf_fallback" in result.page_results[0].preprocessing_actions


@pytest.mark.asyncio
async def test_scanned_provider_failure_returns_manual_review_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """Mistral failure on scanned pages should not silently succeed."""

    async def fake_mistral(
        self: DocumentExtractor,
        content: bytes,
        max_retries: int = 3,
        file_type: str = "pdf",
        mime_type: str | None = None,
    ) -> OcrResult:
        return OcrResult(
            source="mistral_ocr",
            provider="mistral",
            success=False,
            error="mistral_unavailable",
            attempts=1,
        )

    monkeypatch.setattr(DocumentExtractor, "_extract_with_mistral_ocr_result", fake_mistral)

    result = await DocumentExtractor().extract_ocr_preview_result(_image_pdf(), "pdf")

    assert result.success is False
    assert "requires manual review" in result.text
    assert OcrPageQualityIssue.PROVIDER_FAILURE in result.page_results[0].issues
    assert any("provider failure" in warning for warning in result.quality_warnings)
