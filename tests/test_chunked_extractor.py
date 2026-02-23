import pytest
from unittest.mock import AsyncMock
from datetime import date
from customs_assistant.batch.chunked_extractor import ChunkedExtractor
from customs_assistant.batch.chunker import DocumentChunker

@pytest.mark.asyncio
async def test_chunked_extractor_best_header():
    mock_provider = AsyncMock()
    # Mock responses for 2 chunks
    mock_provider.generate.side_effect = [
        # Chunk 1: Has some header info
        '''{"header": {"invoice_number": "123", "currency": "USD"}, "items": []}''',
        # Chunk 2: Has better header info (more fields)
        '''{"header": {"invoice_number": "123", "currency": "USD", "invoice_date": "10-05-2023", "seller_name": "Acme Corp"}, "items": [{"description": "Item", "value": 10}]}'''
    ]
    
    chunker = DocumentChunker(max_chars_per_chunk=10)
    extractor = ChunkedExtractor(provider=mock_provider, chunker=chunker)
    
    # 2 pages of length > 10 each -> 2 chunks
    text = "A" * 15 + "\f" + "B" * 15
    items, inv_date = await extractor.extract_all(text, source="pypdf", additional_context="")
    
    assert len(items) == 1
    assert items[0]["currency"] == "USD" # Inherited from header
    assert inv_date == date(2023, 5, 10)
    assert mock_provider.generate.call_count == 2
