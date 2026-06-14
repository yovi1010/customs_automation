"""Reproduce Batch OCR quality-pipeline gaps with synthetic documents.

Run:
    python -m pytest tests/reproductions/repro_batch_ocr_quality_pipeline.py

Before the OCR quality pipeline, these scenarios failed because a bundled PDF
was treated as one whole-file OCR result, empty/scanned pages carried no
quality metadata, and confirmed processing had no central validation report.
"""

from __future__ import annotations

import io

from PIL import Image, ImageDraw
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from customs_assistant.batch.document_intelligence import (
    DocumentBundle,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    DocumentValidationEngine,
    DocumentValidationStatus,
)
from customs_assistant.batch.ocr_quality import (
    OcrIntakePlanner,
    OcrPageKind,
    OcrPageQualityIssue,
    OcrSelectedSource,
)


def _synthetic_mixed_pdf() -> bytes:
    """Return a two-page PDF: embedded commercial invoice + scanned support doc."""

    image = Image.new("RGB", (500, 160), "white")
    draw = ImageDraw.Draw(image)
    draw.text((24, 56), "SCANNED CMR TRANSPORT DOCUMENT", fill="black")
    image_bytes = io.BytesIO()
    image.save(image_bytes, format="PNG")

    output = io.BytesIO()
    pdf = canvas.Canvas(output, pagesize=letter)
    text = pdf.beginText(72, 720)
    text.textLine("COMMERCIAL INVOICE INV-100 seller buyer product goods value EUR 100")
    text.textLine("This first page contains reliable embedded text for a goods invoice.")
    pdf.drawText(text)
    pdf.showPage()
    pdf.drawImage(ImageReader(io.BytesIO(image_bytes.getvalue())), 72, 600, width=360, height=120)
    pdf.showPage()
    pdf.save()
    return output.getvalue()


def _blank_pdf() -> bytes:
    """Return a blank one-page PDF."""

    output = io.BytesIO()
    pdf = canvas.Canvas(output, pagesize=letter)
    pdf.showPage()
    pdf.save()
    return output.getvalue()


def test_repro_mixed_pdf_is_planned_per_page_not_whole_file() -> None:
    """A mixed bundle must produce page-level routing decisions."""

    plan = OcrIntakePlanner().plan_document(_synthetic_mixed_pdf(), "pdf")

    assert len(plan.page_plans) == 2
    assert plan.page_plans[0].selected_source == OcrSelectedSource.EMBEDDED_TEXT
    assert plan.page_plans[1].selected_source == OcrSelectedSource.MISTRAL_OCR
    assert plan.routing_summary.mixed_sources is True


def test_repro_blank_page_carries_quality_issue_metadata() -> None:
    """Blank pages must not pass as normal OCR text."""

    plan = OcrIntakePlanner().plan_document(_blank_pdf(), "pdf")

    assert plan.page_plans[0].page_kind == OcrPageKind.EMPTY
    assert OcrPageQualityIssue.OCR_EMPTY in plan.page_plans[0].issues
    assert plan.requires_human_review is True


def test_repro_downstream_has_central_validation_block() -> None:
    """A bundle without confirmed goods commercial invoice must block."""

    report = DocumentValidationEngine().validate(
        DocumentBundle(
            documents=[
                DocumentRecord(
                    filename="service.pdf",
                    document_type=DocumentType.SERVICE_INVOICE,
                    role=DocumentRole.PRIMARY_GOODS_INVOICE,
                )
            ],
            primary_goods_document="service.pdf",
        )
    )

    assert report.status == DocumentValidationStatus.BLOCKED
    assert report.requires_primary_invoice_confirmation is True
