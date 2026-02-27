
import pytest
from unittest.mock import MagicMock, patch
from customs_assistant.batch.chunker import DocumentChunker

def test_document_chunker_uses_config_defaults():
    # Mock settings
    mock_settings = MagicMock()
    mock_settings.chunk_max_chars = 12345
    mock_settings.chunk_overlap_pages = 3

    with patch("customs_assistant.batch.chunker.get_settings", return_value=mock_settings):
        # Instantiate without arguments
        chunker = DocumentChunker()

        # Verify it uses mocked settings
        assert chunker.max_chars_per_chunk == 12345
        assert chunker.overlap_pages == 3

def test_document_chunker_respects_explicit_args():
    # Mock settings
    mock_settings = MagicMock()
    mock_settings.chunk_max_chars = 12345
    mock_settings.chunk_overlap_pages = 3

    with patch("customs_assistant.batch.chunker.get_settings", return_value=mock_settings):
        # Instantiate with explicit arguments
        chunker = DocumentChunker(max_chars_per_chunk=500, overlap_pages=1)

        # Verify it respects explicit arguments
        assert chunker.max_chars_per_chunk == 500
        assert chunker.overlap_pages == 1
