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
    OcrPageImageMetadata,
    OcrPageKind,
    OcrPageQualityIssue,
    OcrPageResult,
    OcrSelectedSource,
    assess_text_lexical_quality,
    detect_page_quality_issues,
    embedded_text_quality_issues,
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


def _text_and_image_pdf(page_text: str) -> bytes:
    """Return a PDF page with embedded text over image content."""

    output = io.BytesIO()
    pdf = canvas.Canvas(output, pagesize=letter)
    text = pdf.beginText(72, 720)
    for line in page_text.splitlines() or [""]:
        text.textLine(line)
    pdf.drawText(text)
    pdf.drawImage(ImageReader(io.BytesIO(_png_image())), 72, 600, width=360, height=120)
    pdf.showPage()
    pdf.save()
    return output.getvalue()


def _quality_issue_values(issues: list[OcrPageQualityIssue]) -> set[str]:
    """Return issue enum values for assertions that allow future issue types."""

    return {str(getattr(issue, "value", issue)) for issue in issues}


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


def test_pdf_intake_routes_greek_invoice_text_to_embedded_text() -> None:
    """Clean uncovered-script invoice text should not be force-routed to OCR."""

    greek_invoice = (
        "ΕΜΠΟΡΙΚΟ ΤΙΜΟΛΟΓΙΟ Αριθμός 1001 πωλητής αγοραστής "
        "περιγραφή εμπορευμάτων πολυπροπυλένιο κόκκοι ποσότητα "
        "20 κιβώτια καθαρό βάρος 100 kg συνολική αξία 1000 EUR "
        "χώρα προέλευσης Ελλάδα όροι παράδοσης πληρωμής μονάδα"
    )
    metrics = assess_text_lexical_quality(greek_invoice)
    issues = embedded_text_quality_issues(greek_invoice)
    planner = OcrIntakePlanner()
    reliable = planner._is_reliable_text(
        greek_invoice,
        len(greek_invoice.strip()),
        metrics.token_count,
        lexical_metrics=metrics,
        lexical_issues=issues,
    )
    plan = planner._plan_pdf_without_fitz([greek_invoice])

    assert metrics.script_family == "other"
    assert metrics.quality_score >= 0.65
    assert issues == []
    assert reliable is True
    assert plan.page_plans[0].selected_source == OcrSelectedSource.EMBEDDED_TEXT
    assert OcrPageQualityIssue.LOW_CONFIDENCE_EMBEDDED_TEXT not in plan.page_plans[0].issues
    assert OcrPageQualityIssue.GARBAGE_TEXT not in plan.page_plans[0].issues


def test_pdf_intake_routes_turkish_invoice_text_to_embedded_text() -> None:
    """Clean Turkish invoice text should remain on the reliable-text path."""

    turkish_invoice = (
        "TICARI FATURA No 1001 satici alici mal tanimi polipropilen granül "
        "miktar 20 koli net 100 kg toplam 1000 EUR mensei ulke teslimat DAP "
        "odeme birim fiyat gumruk degeri sevkiyat 12 karton"
    )
    plan = OcrIntakePlanner().plan_document(_text_pdf(turkish_invoice), "pdf")

    assert plan.page_plans[0].selected_source == OcrSelectedSource.EMBEDDED_TEXT
    assert OcrPageQualityIssue.LOW_CONFIDENCE_EMBEDDED_TEXT not in plan.page_plans[0].issues


def test_pdf_intake_routes_dense_mojibake_embedded_text_to_ocr() -> None:
    """High-volume corrupt embedded text should not bypass rendered OCR."""

    corrupt_line = (
        "Ã�Â¤Â¿Â±Â§ Â�Â�Â� ÐƒÐƒÐƒ ǣǣǣ "
        "xqzv qzxqv zzzqx 111 222 ###"
    )
    plan = OcrIntakePlanner().plan_document(
        _text_pdf("\n".join([corrupt_line] * 10)),
        "pdf",
    )

    assert plan.page_plans[0].selected_source == OcrSelectedSource.MISTRAL_OCR
    assert OcrPageQualityIssue.GARBAGE_TEXT in plan.page_plans[0].issues
    assert plan.routing_summary.mistral_ocr_pages == 1


@pytest.mark.skipif(not HAS_FITZ, reason="PyMuPDF is required for image-aware routing.")
def test_pdf_intake_routes_sparse_suspicious_embedded_text_over_image_to_ocr() -> None:
    """A sparse corrupt text layer over scanned content should not suppress OCR."""

    sparse_corrupt_text = """
    Jзм· er
    G!onulink% Ltd.
    $ PozttarФ Str.
    нrн $oft� .•. auI11ar111
    Phcme: +359 2. 9t!O щн21 +ЩiЭ 2 эsо S4 t'7
    Fы:; +359 2. !НИ .05 Э6
    """

    plan = OcrIntakePlanner().plan_document(_text_and_image_pdf(sparse_corrupt_text), "pdf")

    assert plan.page_plans[0].selected_source == OcrSelectedSource.MISTRAL_OCR
    assert plan.page_plans[0].issues
    assert plan.routing_summary.mistral_ocr_pages == 1


def test_sparse_suspicious_embedded_text_is_low_confidence() -> None:
    """Short mojibake-like embedded text should not be treated as reliable."""

    sparse_corrupt_text = """
    Jзм· er
    G!onulink% Ltd.
    $ PozttarФ Str.
    нrн $oft� .•. auI11ar111
    Phcme: +359 2. 9t!O щн21 +ЩiЭ 2 эsо S4 t'7
    Fы:; +359 2. !НИ .05 Э6
    """

    issues = embedded_text_quality_issues(sparse_corrupt_text)

    assert OcrPageQualityIssue.LOW_CONFIDENCE_EMBEDDED_TEXT in issues


def test_page_quality_flags_dense_mojibake_embedded_text() -> None:
    """Quality reports should expose garbage embedded-text findings."""

    page_result = OcrPageResult(
        page_number=1,
        source="embedded_text",
        text="\n".join(["Ã�Â¤Â¿Â±Â§ Â�Â�Â� ÐƒÐƒÐƒ xqzv qzxqv 111 ###"] * 8),
        quality_score=0.93,
    )

    report = detect_page_quality_issues(page_result=page_result)

    assert OcrPageQualityIssue.GARBAGE_TEXT in report.issues
    assert report.quality_score is not None
    assert report.quality_score <= 0.35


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


def test_zero_contrast_metadata_flags_flat_or_empty_image() -> None:
    """A flat rendered image should not bypass low-quality review."""

    page_result = OcrPageResult(
        page_number=1,
        source="mistral_ocr",
        text="",
        quality_score=0.95,
        image_metadata=OcrPageImageMetadata(
            width=900,
            height=1200,
            contrast_stddev=0.0,
        ),
    )

    report = detect_page_quality_issues(page_result=page_result)
    issue_values = _quality_issue_values(report.issues)

    assert issue_values & {
        OcrPageQualityIssue.LOW_CONTRAST.value,
        OcrPageQualityIssue.OCR_EMPTY.value,
        "blank_or_flat_image",
    }
    assert report.quality_score is not None
    assert report.quality_score <= 0.6


def test_low_nonzero_contrast_metadata_flags_low_contrast() -> None:
    """Very low non-zero contrast should remain a low-contrast warning."""

    page_result = OcrPageResult(
        page_number=1,
        source="mistral_ocr",
        text="FAINT OCR TEXT",
        quality_score=0.95,
        image_metadata=OcrPageImageMetadata(
            width=900,
            height=1200,
            contrast_stddev=12.0,
        ),
    )

    report = detect_page_quality_issues(page_result=page_result)

    assert OcrPageQualityIssue.LOW_CONTRAST in report.issues
    assert report.quality_score is not None
    assert report.quality_score <= 0.6


def test_healthy_contrast_metadata_does_not_flag_low_contrast() -> None:
    """Healthy page contrast should not produce a low-contrast warning."""

    page_result = OcrPageResult(
        page_number=1,
        source="mistral_ocr",
        text="READABLE OCR TEXT",
        quality_score=0.92,
        image_metadata=OcrPageImageMetadata(
            width=900,
            height=1200,
            contrast_stddev=45.0,
        ),
    )

    report = detect_page_quality_issues(page_result=page_result)

    assert OcrPageQualityIssue.LOW_CONTRAST not in report.issues
    assert report.quality_score == pytest.approx(0.92)


@pytest.mark.parametrize(
    ("width", "height", "rotation"),
    [
        (1600, 900, 90),
        (900, 1600, 270),
    ],
)
def test_pdf_metadata_rotation_is_not_manual_rotation_issue(
    width: int,
    height: int,
    rotation: int,
) -> None:
    """PDF rotation metadata should not look like an uncorrected scan rotation."""

    page_result = OcrPageResult(
        page_number=1,
        source="embedded_text",
        text="OCEAN BILL OF LADING LANDSCAPE PAGE",
        quality_score=0.94,
        image_metadata=OcrPageImageMetadata(
            width=width,
            height=height,
            rotation_degrees=rotation,
            contrast_stddev=45.0,
        ),
    )

    report = detect_page_quality_issues(page_result=page_result)
    rotation_warnings = [
        warning
        for warning in report.warnings
        if "rotation" in warning.casefold()
    ]

    assert OcrPageQualityIssue.POSSIBLE_ROTATION not in report.issues
    assert all(
        "metadata" in warning.casefold()
        and "manual" not in warning.casefold()
        and "correction" not in warning.casefold()
        for warning in rotation_warnings
    )


def test_small_skew_angle_metadata_still_flags_skew_detected() -> None:
    """Small real skew should remain a reviewable OCR quality issue."""

    page_result = OcrPageResult(
        page_number=1,
        source="mistral_ocr",
        text="SKEWED OCR TEXT",
        quality_score=0.88,
        image_metadata=OcrPageImageMetadata(
            width=900,
            height=1200,
            skew_angle_degrees=3.0,
            contrast_stddev=45.0,
        ),
    )

    report = detect_page_quality_issues(page_result=page_result)

    assert OcrPageQualityIssue.SKEW_DETECTED in report.issues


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
async def test_preview_routing_uses_ocr_when_embedded_text_is_mojibake(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A visually readable invoice with corrupt embedded text should use OCR text."""

    async def fake_mistral(
        self: DocumentExtractor,
        content: bytes,
        max_retries: int = 3,
        file_type: str = "pdf",
        mime_type: str | None = None,
    ) -> OcrResult:
        return OcrResult(
            text=(
                "Commercial Invoice\n"
                "Soap Noodles 80/20 22000 kg 18,581.20 USD\n"
                "Country of origin Turkey"
            ),
            source="mistral_ocr",
            provider="mistral",
            success=True,
            attempts=1,
            pages=1,
            page_texts=[
                "Commercial Invoice\n"
                "Soap Noodles 80/20 22000 kg 18,581.20 USD\n"
                "Country of origin Turkey"
            ],
        )

    monkeypatch.setattr(DocumentExtractor, "_extract_with_mistral_ocr_result", fake_mistral)
    corrupt_line = "Ã�Â¤Â¿Â±Â§ Â�Â�Â� ÐƒÐƒÐƒ xqzv qzxqv zzzqx 111 222 ###"

    result = await DocumentExtractor().extract_ocr_preview_result(
        _text_pdf("\n".join([corrupt_line] * 10)),
        "pdf",
    )

    assert result.success is True
    assert "Soap Noodles 80/20" in result.text
    assert result.page_results[0].source in {"mistral_ocr", "hybrid"}
    assert OcrPageQualityIssue.GARBAGE_TEXT in result.page_results[0].issues
    assert any("embedded_text_rejected" in action for action in result.page_results[0].preprocessing_actions)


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
