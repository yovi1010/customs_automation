"""Conservative source crops using existing OCR geometry and PDF rendering."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from customs_assistant.batch.ocr_quality import OcrLayoutArtifact


def render_evidence_region(
    content: bytes,
    artifact: OcrLayoutArtifact,
    page_number: int,
    *,
    source_region: str = "",
    table_id: str = "",
    row_number: int | None = None,
    cell_ids: tuple[str, ...] = (),
    excerpt: str = "",
) -> tuple[bytes, str] | None:
    """Render verified source geometry and label table-level evidence honestly."""
    import fitz

    page = next((p for p in artifact.pages if p.page_number == page_number), None)
    if page is None or page.rotation_degrees or page.width <= 0 or page.height <= 0:
        return None
    boxes: set[tuple[float, float, float, float]] = set()
    label = "verified source region"
    if source_region:
        block = next((block for block in page.blocks if block.block_id == source_region), None)
        if block is not None and block.bbox is not None:
            boxes.add((block.bbox.x0, block.bbox.y0, block.bbox.x1, block.bbox.y1))
        if not boxes:
            cell = next((cell for table in page.tables for cell in table.cells if cell.cell_id == source_region), None)
            if cell is not None and cell.bbox is not None:
                boxes.add((cell.bbox.x0, cell.bbox.y0, cell.bbox.x1, cell.bbox.y1))
    table = next((candidate for candidate in page.tables if table_id and candidate.table_id == table_id), None)
    if not boxes and table is not None:
        selected_cells = [cell for cell in table.cells if cell.cell_id in cell_ids and cell.bbox is not None]
        if not selected_cells and row_number is not None:
            selected_cells = [cell for cell in table.cells if cell.row_index == row_number - 1 and cell.bbox is not None]
        if selected_cells:
            boxes.add((
                min(cell.bbox.x0 for cell in selected_cells),
                min(cell.bbox.y0 for cell in selected_cells),
                max(cell.bbox.x1 for cell in selected_cells),
                max(cell.bbox.y1 for cell in selected_cells),
            ))
        elif table.bbox is not None:
            boxes.add((table.bbox.x0, table.bbox.y0, table.bbox.x1, table.bbox.y1))
            label = "table-level source"
    if not boxes and excerpt:
        needle = " ".join(excerpt.casefold().split())
        if len(needle) < 8:
            return None
        regions = [*page.blocks, *(cell for candidate in page.tables for cell in candidate.cells)]
        matches = [region for region in regions if region.bbox is not None and needle == " ".join(region.text.casefold().split())]
        boxes = {(region.bbox.x0, region.bbox.y0, region.bbox.x1, region.bbox.y1) for region in matches}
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
            return source.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=clip, alpha=False).tobytes("png"), label
    except (RuntimeError, ValueError):
        return None


def render_evidence_crop(content: bytes, artifact: OcrLayoutArtifact, page_number: int, excerpt: str) -> bytes | None:
    """Backward-compatible unique-excerpt crop renderer."""
    result = render_evidence_region(content, artifact, page_number, excerpt=excerpt)
    return result[0] if result is not None else None
