"""Reproduce usable invoice rows being lost by malformed schema payload shape."""

from __future__ import annotations

import json

from customs_assistant.batch.document_intelligence import DocumentType
from customs_assistant.batch.document_intelligence.review_schemas import get_review_schema
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)


def main() -> None:
    """Assert schema extraction keeps valid line items from a drifted payload."""

    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)
    payload: dict[str, object] = {
        "document_type": "commercial_invoice",
        "role": "primary_goods_invoice",
        "fields": {
            "key": "invoice.invoice_number",
            "value": "PAT2024000000118",
            "source_excerpt": "PAT2024000000118",
            "confidence": "high",
        },
        "line_items": {
            "description": "PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
            "quantity": 23.375,
            "unit": "MT",
            "unit_price": 1100.0,
            "line_value": 25712.50,
            "currency": "EUR",
            "source_excerpt": (
                "PE - HDPE PIPE - HOSTALEN CRP100 BLACK 23,375 MT "
                "EUR 1.100,00 /MT EUR 25.712,50"
            ),
            "confidence": "high",
        },
        "totals": {
            "invoice.total_amount": {
                "value": "EUR 25.712,50",
                "source_excerpt": "EUR 25.712,50",
                "confidence": "medium",
            }
        },
        "confidence": "high",
    }

    result = agent._parse_response(
        json.dumps(payload),
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
    )

    assert result is not None
    assert len(result.fields) == 1
    assert len(result.line_items) == 1
    assert result.line_items[0].description == "PE - HDPE PIPE - HOSTALEN CRP100 BLACK"
    assert result.line_items[0].line_value == 25712.50


if __name__ == "__main__":
    main()
