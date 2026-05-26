import json
import logging

import pytest

from customs_assistant.batch.chunker import ChunkCoverageError, DocumentChunker
from customs_assistant.batch.models import PageInfo
from customs_assistant.observability import metrics_registry


def test_chunker_basic():
    chunker = DocumentChunker(max_chars_per_chunk=30)
    pages = [
        PageInfo(page_num=1, text="AAAAA", char_count=5, source="test"),  # 5
        PageInfo(page_num=2, text="BBBBB", char_count=5, source="test"),  # 10
        PageInfo(page_num=3, text="CCCCC", char_count=5, source="test"),  # 15
        PageInfo(page_num=4, text="DDDDD", char_count=5, source="test"),  # 20
        PageInfo(page_num=5, text="EEEEE", char_count=5, source="test"),  # 25 -> Chunk 1: [1..6] if page 6 fits.
        PageInfo(page_num=6, text="FFFFF", char_count=5, source="test"),  # 30 -> Chunk 1: [1..6].
        PageInfo(page_num=7, text="GGGGG", char_count=5, source="test"),  # 35 -> Does not fit.
    ]
    chunks = chunker.create_chunks(pages)

    assert len(chunks) > 1
    assert chunks[0].start_page == 1
    assert chunks[0].end_page == 6
    assert chunks[0].pages[-1].page_num == 6

    # Next chunk starts with overlap. overlap_pages=1, so page 6 is included again.
    assert chunks[1].start_page == 6
    assert chunks[1].pages[0].page_num == 6
    assert chunks[1].pages[1].page_num == 7
    assert chunks[1].end_page == 7


def test_chunker_large_page():
    chunker = DocumentChunker(max_chars_per_chunk=30, overlap_pages=1)
    pages = [
        PageInfo(page_num=1, text="A" * 10, char_count=10, source="test"),
        PageInfo(page_num=2, text="B" * 40, char_count=40, source="test"),  # exceeds limit
        PageInfo(page_num=3, text="C" * 10, char_count=10, source="test"),
    ]

    chunks = chunker.create_chunks(pages)

    # Chunk 1: [1] (len 10)
    # Chunk 2: [2] (len 40)
    # Chunk 3: [3] (len 10)
    assert len(chunks) == 3
    assert chunks[0].end_page == 1
    assert chunks[1].start_page == 2
    assert chunks[1].end_page == 2
    assert chunks[2].start_page == 3
    assert chunks[2].end_page == 3


def test_split_mistral_pages():
    text = "Page 1 Content\n\n---\n\nPage 2 Content"
    chunker = DocumentChunker()
    pages = chunker.split_pages(text, source="mistral_ocr")
    assert len(pages) == 2
    assert "Page 1 Content" in pages[0].text
    assert "Page 2 Content" in pages[1].text


def test_chunker_raises_explicit_exception_on_coverage_gap():
    chunker = DocumentChunker(max_chars_per_chunk=30)
    pages = [
        PageInfo(page_num=1, text="AAAAA", char_count=5, source="test"),
        PageInfo(page_num=3, text="CCCCC", char_count=5, source="test"),
    ]

    with pytest.raises(ChunkCoverageError, match="Page coverage gap"):
        chunker._validate_page_coverage(
            [chunker._make_chunk(0, [pages[0]])],
            total_pages=3,
        )


def test_chunker_telemetry_emits_metrics_without_raw_text(caplog):
    metrics_registry.reset()
    text = "SECRET Supplier Ltd invoice value 999 EUR\f" + ("B" * 45)
    chunker = DocumentChunker(max_chars_per_chunk=30, overlap_pages=0)
    pages = chunker.split_pages(text, source="pypdf")

    try:
        with caplog.at_level(logging.INFO, logger="customs_assistant.observability"):
            chunks = chunker.create_chunks(pages)
        snapshot = metrics_registry.snapshot()
    finally:
        metrics_registry.reset()

    assert len(chunks) == 2
    assert snapshot.counters["chunker.chunk_count"] == 2
    assert snapshot.counters["chunker.source.pypdf.chunk_count"] == 2
    assert snapshot.counters["chunker.warning_count"] == 2
    assert caplog.records
    emitted = json.loads(caplog.records[-1].message)
    assert emitted["event_name"] == "chunker.chunks.created"
    metadata_blob = json.dumps(emitted["metadata"], sort_keys=True)
    assert "SECRET" not in metadata_blob
    assert "Supplier" not in metadata_blob
    assert "999" not in metadata_blob
