import logging
import re

from customs_assistant.batch.models import DocumentChunk, PageInfo
from customs_assistant.core.config import get_settings
from customs_assistant.observability import TelemetryStatus, emit_event, metrics_registry

logger = logging.getLogger(__name__)


class ChunkCoverageError(RuntimeError):
    """Raised when generated chunks do not cover every source page exactly by range."""


class DocumentChunker:
    """Splits document text into chunks respecting page boundaries."""

    def __init__(
        self,
        max_chars_per_chunk: int | None = None,
        overlap_pages: int | None = None,
    ):
        """
        Args:
            max_chars_per_chunk: Soft limit per chunk. Defaults to config if None.
            overlap_pages: Number of pages to repeat at chunk boundaries. Defaults to config if None.
        """
        settings = get_settings()
        self.max_chars_per_chunk = max_chars_per_chunk if max_chars_per_chunk is not None else settings.chunk_max_chars
        self.overlap_pages = overlap_pages if overlap_pages is not None else settings.chunk_overlap_pages

    def needs_chunking(self, text: str) -> bool:
        """Returns True if len(text) exceeds max_chars_per_chunk."""
        return len(text) > self.max_chars_per_chunk

    def split_pages(self, text: str, source: str) -> list[PageInfo]:
        """
        Split text into pages depending on source.
        Always returns at least one page.
        """
        pages_text = []

        if source == "mistral_ocr":
            # Mistral outputs markdown with page separators ---
            parts = re.split(r"\n+---\n+", text)
            if len(parts) == 1:
                parts = re.split(r"<!-- page \d+ -->", text)
            pages_text = [p.strip() for p in parts if p.strip()]

        elif source == "pypdf":
            # pypdf inserts form-feed characters (\f) between pages
            if "\f" in text:
                pages_text = [p.strip() for p in text.split("\f") if p.strip()]
            else:
                # fall back to splitting on double-blank-line, targeting ~3000 chars
                paragraphs = re.split(r"\n\n\n+", text)
                current_page: list[str] = []
                current_len = 0
                for p in paragraphs:
                    if current_len + len(p) > 3000 and current_page:
                        pages_text.append("\n\n".join(current_page))
                        current_page = [p]
                        current_len = len(p)
                    else:
                        current_page.append(p)
                        current_len += len(p)
                if current_page:
                    pages_text.append("\n\n".join(current_page))

        elif source == "excel":
            parts = re.split(r"=== Sheet:.*?===", text)
            pages_text = [p.strip() for p in parts if p.strip()]

        else:
            # csv, ocr_verified, default text
            lines = text.split("\n")
            for i in range(0, len(lines), 200):
                chunk_lines = lines[i : i + 200]
                pages_text.append("\n".join(chunk_lines).strip())

        # Ensure we return at least one page even if text is empty
        if not pages_text:
            pages_text = [text.strip() if text.strip() else ""]

        return [PageInfo(page_num=i + 1, text=p, char_count=len(p), source=source) for i, p in enumerate(pages_text)]

    def _make_chunk(self, index: int, pages: list[PageInfo]) -> DocumentChunk:
        return DocumentChunk(
            chunk_index=index,
            total_chunks=0,
            pages=list(pages),
            start_page=pages[0].page_num,
            end_page=pages[-1].page_num,
            is_overlap_start=False,
            is_overlap_end=False,
        )

    def create_chunks(self, pages: list[PageInfo]) -> list[DocumentChunk]:
        """Group pages into chunks, respecting max_chars_per_chunk."""
        if not pages:
            return []

        chunks: list[DocumentChunk] = []
        current_chunk_pages: list[PageInfo] = []

        i = 0
        while i < len(pages):
            page = pages[i]

            if not current_chunk_pages:
                current_chunk_pages.append(page)
                i += 1
                continue

            current_chars = sum(p.char_count for p in current_chunk_pages)
            if current_chars + page.char_count > self.max_chars_per_chunk:
                # Flush current
                chunks.append(self._make_chunk(len(chunks), current_chunk_pages))

                # Start new chunk with overlap
                overlap_count = min(self.overlap_pages, len(current_chunk_pages))
                # Ensure we consumed at least one page that is NOT in overlap, so that we advance
                if overlap_count == len(current_chunk_pages):
                    overlap_count = max(0, len(current_chunk_pages) - 1)

                if overlap_count > 0:
                    current_chunk_pages = current_chunk_pages[len(current_chunk_pages) - overlap_count :]
                else:
                    current_chunk_pages = []

                current_chars = sum(p.char_count for p in current_chunk_pages)
                # If the new `page` still doesn't fit with overlaps, we must just add it,
                # so that next round we flush it and make progress.
                if current_chars + page.char_count > self.max_chars_per_chunk:
                    current_chunk_pages.append(page)
                    i += 1
            else:
                current_chunk_pages.append(page)
                i += 1

        if current_chunk_pages:
            chunks.append(self._make_chunk(len(chunks), current_chunk_pages))

        # Update total chunks & overlap flags
        for idx, chunk in enumerate(chunks):
            chunk.total_chunks = len(chunks)
            chunk.is_overlap_start = idx > 0 and self.overlap_pages > 0
            chunk.is_overlap_end = idx < len(chunks) - 1 and self.overlap_pages > 0

        self._validate_page_coverage(chunks, total_pages=len(pages))
        self._emit_chunk_telemetry(chunks, pages)

        return chunks

    def _validate_page_coverage(
        self,
        chunks: list[DocumentChunk],
        *,
        total_pages: int,
    ) -> None:
        """Raise an explicit exception if chunk ranges miss any source page.

        Args:
            chunks: Generated chunks to validate.
            total_pages: Count of one-based source pages expected.

        Returns:
            None.

        Raises:
            ChunkCoverageError: If generated chunk ranges do not cover every
                source page from 1 through ``total_pages``.
        """

        all_covered: set[int] = set()
        for chunk in chunks:
            all_covered.update(range(chunk.start_page, chunk.end_page + 1))

        expected_pages = set(range(1, total_pages + 1))
        if all_covered != expected_pages:
            raise ChunkCoverageError(
                f"Page coverage gap. Expected pages 1-{total_pages}; covered page numbers: {sorted(all_covered)}"
            )

    def _emit_chunk_telemetry(
        self,
        chunks: list[DocumentChunk],
        pages: list[PageInfo],
    ) -> None:
        """Emit safe chunk metrics without document text or commercial data.

        Args:
            chunks: Generated chunks.
            pages: Source page metadata.

        Returns:
            None.
        """

        source_type = self._source_type(pages)
        pages_per_chunk = [len(chunk.pages) for chunk in chunks]
        chars_per_chunk = [chunk.char_count for chunk in chunks]
        warnings_count = sum(1 for page in pages if page.char_count > self.max_chars_per_chunk)

        metrics_registry.increment("chunker.chunk_count", len(chunks))
        metrics_registry.increment(f"chunker.source.{source_type}.chunk_count", len(chunks))
        if warnings_count:
            metrics_registry.increment("chunker.warning_count", warnings_count)

        emit_event(
            "chunker.chunks.created",
            status=TelemetryStatus.SUCCESS,
            metadata={
                "domain": "chunker",
                "source_type": source_type,
                "chunk_count": len(chunks),
                "pages_per_chunk": ",".join(str(value) for value in pages_per_chunk),
                "chars_per_chunk": ",".join(str(value) for value in chars_per_chunk),
                "overlap_pages_used": self.overlap_pages,
                "warnings_count": warnings_count,
            },
        )

    @staticmethod
    def _source_type(pages: list[PageInfo]) -> str:
        """Return a safe low-cardinality source type label.

        Args:
            pages: Source page metadata.

        Returns:
            Single source label or ``mixed`` when pages disagree.
        """

        sources = {page.source or "unknown" for page in pages}
        if len(sources) == 1:
            return sources.pop()
        return "mixed"
