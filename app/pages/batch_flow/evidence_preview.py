"""Conservative source crops using existing OCR geometry and PDF rendering."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from customs_assistant.batch.ocr_quality import OcrLayoutArtifact


def render_evidence_crop(content: bytes, artifact: OcrLayoutArtifact, page_number: int, excerpt: str) -> bytes | None:
    """Render a uniquely anchored PDF region; abstain when geometry is uncertain."""
    import fitz

    page = next((p for p in artifact.pages if p.page_number == page_number), None)
    needle = " ".join(excerpt.casefold().split())
    if page is None or page.rotation_degrees or page.width <= 0 or page.height <= 0 or len(needle) < 8:
        return None
    regions = [*page.blocks, *(cell for table in page.tables for cell in table.cells)]
    matches = [
        region for region in regions if region.bbox is not None and needle == " ".join(region.text.casefold().split())
    ]
    boxes = {(r.bbox.x0, r.bbox.y0, r.bbox.x1, r.bbox.y1) for r in matches}
    if len(boxes) != 1:
        return None
    x0, y0, x1, y1 = boxes.pop()
    if not (0 <= x0 < x1 <= page.width and 0 <= y0 < y1 <= page.height):
        return None
    try:
        with fitz.open(stream=content, filetype="pdf") as pdf:
            if not 1 <= page_number <= len(pdf):
                return None
            source = pdf[page_number - 1]
            if source.rotation:
                return None
            width, height = source.rect.width, source.rect.height
            clip = fitz.Rect(
                max(0, x0 / page.width * width - 12),
                max(0, y0 / page.height * height - 18),
                min(width, x1 / page.width * width + 12),
                min(height, y1 / page.height * height + 18),
            )
            scale = min(2.0, 1400 / max(clip.width, clip.height))
            return source.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=clip, alpha=False).tobytes("png")
    except (RuntimeError, ValueError):
        return None
