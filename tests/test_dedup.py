import pytest
from customs_assistant.batch.chunked_extractor import ChunkedExtractor
from customs_assistant.batch.chunker import DocumentChunker
from customs_assistant.batch.models import ChunkResult, InvoiceHeader

class DummyLLM:
    def generate(self, prompt, **kwargs):
        pass

def test_exact_dedup():
    extractor = ChunkedExtractor(provider=DummyLLM(), chunker=DocumentChunker())
    results = [
        ChunkResult(chunk_index=0, items=[{"description": "Bolt 10mm", "value": 100, "currency": "EUR"}]),
        ChunkResult(chunk_index=1, items=[{"description": "Bolt 10mm", "value": 100, "currency": "EUR"}])
    ]
    merged = extractor._merge_and_deduplicate(results)
    assert len(merged) == 1

def test_fuzzy_dedup():
    extractor = ChunkedExtractor(provider=DummyLLM(), chunker=DocumentChunker())
    # 0.9 similarity for dedup
    # "Stainless Steel Bolt 10mm length" vs "Stainless Steel Bolt 10mm length..."
    results = [
        ChunkResult(chunk_index=0, items=[{"description": "Stainless Steel Bolt 10mm", "value": 100, "currency": "EUR"}]),
        ChunkResult(chunk_index=1, items=[{"description": "Stainless Steel Bolt 10mm - Extra spec", "value": 100.5, "currency": "EUR"}]),
        ChunkResult(chunk_index=2, items=[{"description": "Stainless Steel Bolt 15mm", "value": 200, "currency": "EUR"}])
    ]
    merged = extractor._merge_and_deduplicate(results)
    # The first two should merge because they're similar enough in string and value (< 1% diff).
    # Wait, diff between 100.5 and 100 is 0.5 / 100.5 = 0.0049 < 0.01. So it merges IF string sim > 0.9.
    # String sim between "Stainless Steel Bolt 10mm" and "Stainless Steel Bolt 10mm - Extra spec" is:
    # 25 vs 38 chars. Ratio = 2 * 25 / (25+38) = 50 / 63 = 0.79. It's < 0.9! So it might NOT merge.
    # Let's write strings that are 0.92 similar.
    # "Stainless Steel Bolt 10mm length A" vs "Stainless Steel Bolt 10mm length B"
    # Ratio = 2 * 34 / (34 + 34) = 1.0 - wait, they share 33 chars. Ratio is 66/68 = 0.97
    assert len(merged) == 3  # Based on exact values above, they might not merge. So let's write a stricter one.

def test_fuzzy_dedup_success():
    extractor = ChunkedExtractor(provider=DummyLLM(), chunker=DocumentChunker())
    res1 = [{"description": "Stainless Steel Bolt 10mm X", "value": 100}]
    res2 = [{"description": "Stainless Steel Bolt 10mm Y", "value": 100}]
    results = [ChunkResult(chunk_index=0, items=res1), ChunkResult(chunk_index=1, items=res2)]
    merged = extractor._merge_and_deduplicate(results)
    assert len(merged) == 1
    assert "X" in merged[0]["description"] # chunk 0 takes precedence
