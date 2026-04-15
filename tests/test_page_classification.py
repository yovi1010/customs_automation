"""
Tests for page-level classification of multi-document PDFs.
"""
import pytest
from unittest.mock import patch, MagicMock, AsyncMock
from customs_assistant.valuation.reconciliation import (
    classify_pages,
    classify_document,
    DocumentType,
)


class TestClassifyPages:
    """Tests for classify_pages() — grouping consecutive pages by document type."""

    @pytest.fixture(autouse=True)
    def mock_recheck(self):
        """Suppress _recheck_invoice so tests only exercise classify_document."""
        with patch(
            "customs_assistant.valuation.reconciliation._recheck_invoice",
            side_effect=lambda md: DocumentType.INVOICE,
        ):
            yield

    @patch("customs_assistant.valuation.reconciliation.classify_document")
    @pytest.mark.asyncio
    async def test_single_page_invoice(self, mock_classify):
        """Single-page document returns one group."""
        mock_classify.return_value = DocumentType.INVOICE
        groups = await classify_pages(["page 1 content"])

        assert len(groups) == 1
        doc_type, indices, md = groups[0]
        assert doc_type == DocumentType.INVOICE
        assert indices == [0]
        assert md == "page 1 content"

    @patch("customs_assistant.valuation.reconciliation.classify_document")
    @pytest.mark.asyncio
    async def test_multi_page_same_type(self, mock_classify):
        """Multiple pages of the same type are merged into one group."""
        mock_classify.return_value = DocumentType.INVOICE
        pages = ["page 1", "page 2", "page 3"]
        groups = await classify_pages(pages)

        assert len(groups) == 1
        doc_type, indices, md = groups[0]
        assert doc_type == DocumentType.INVOICE
        assert indices == [0, 1, 2]
        assert "page 1" in md
        assert "page 3" in md

    @patch("customs_assistant.valuation.reconciliation.classify_document")
    @pytest.mark.asyncio
    async def test_mixed_invoice_and_transport(self, mock_classify):
        """4-page PDF: pages 1-2 invoice, page 3 transport, page 4 invoice."""
        mock_classify.side_effect = [
            DocumentType.INVOICE,
            DocumentType.INVOICE,
            DocumentType.TRANSPORT_INVOICE,
            DocumentType.INVOICE,
        ]
        pages = ["inv page 1", "inv page 2", "transport page", "inv page 3"]
        groups = await classify_pages(pages)

        assert len(groups) == 3
        # Group 1: invoice pages 0-1
        assert groups[0][0] == DocumentType.INVOICE
        assert groups[0][1] == [0, 1]
        # Group 2: transport page 2
        assert groups[1][0] == DocumentType.TRANSPORT_INVOICE
        assert groups[1][1] == [2]
        # Group 3: invoice page 3
        assert groups[2][0] == DocumentType.INVOICE
        assert groups[2][1] == [3]

    @patch("customs_assistant.valuation.reconciliation.classify_document")
    @pytest.mark.asyncio
    async def test_invoice_then_packing_list(self, mock_classify):
        """2-page PDF: invoice then packing list."""
        mock_classify.side_effect = [
            DocumentType.INVOICE,
            DocumentType.PACKING_LIST,
        ]
        pages = ["invoice content", "packing content"]
        groups = await classify_pages(pages)

        assert len(groups) == 2
        assert groups[0][0] == DocumentType.INVOICE
        assert groups[1][0] == DocumentType.PACKING_LIST

    @patch("customs_assistant.valuation.reconciliation.classify_document")
    @pytest.mark.asyncio
    async def test_empty_pages(self, mock_classify):
        """Empty list returns empty groups."""
        groups = await classify_pages([])
        assert groups == []
        mock_classify.assert_not_called()

    @patch("customs_assistant.valuation.reconciliation.classify_document")
    @pytest.mark.asyncio
    async def test_all_transport(self, mock_classify):
        """All pages classified as transport → single group."""
        mock_classify.return_value = DocumentType.TRANSPORT_INVOICE
        pages = ["freight page 1", "freight page 2"]
        groups = await classify_pages(pages)

        assert len(groups) == 1
        assert groups[0][0] == DocumentType.TRANSPORT_INVOICE
        assert groups[0][1] == [0, 1]

    @patch("customs_assistant.valuation.reconciliation.classify_document")
    @pytest.mark.asyncio
    async def test_alternating_types(self, mock_classify):
        """Alternating page types produce one group per page."""
        mock_classify.side_effect = [
            DocumentType.INVOICE,
            DocumentType.TRANSPORT_INVOICE,
            DocumentType.INVOICE,
            DocumentType.TRANSPORT_INVOICE,
        ]
        pages = ["a", "b", "c", "d"]
        groups = await classify_pages(pages)

        assert len(groups) == 4
        assert [g[0] for g in groups] == [
            DocumentType.INVOICE,
            DocumentType.TRANSPORT_INVOICE,
            DocumentType.INVOICE,
            DocumentType.TRANSPORT_INVOICE,
        ]

    @patch("customs_assistant.valuation.reconciliation.classify_document")
    @pytest.mark.asyncio
    async def test_combined_markdown_has_page_separator(self, mock_classify):
        """Grouped pages are joined with double newline."""
        mock_classify.return_value = DocumentType.INVOICE
        pages = ["page A", "page B"]
        groups = await classify_pages(pages)

        combined = groups[0][2]
        assert combined == "page A\n\npage B"
