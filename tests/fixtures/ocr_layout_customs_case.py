"""Synthetic OCR layout fixtures for customs document regression tests."""

from __future__ import annotations

from types import SimpleNamespace


def invoice_layout_payload() -> dict[str, object]:
    """Return a sanitized commercial-invoice OCR layout payload."""

    return {
        "document_id": "fixture-commercial-invoice",
        "provider": "mistral",
        "source": "mistral_ocr",
        "normalized_text": (
            "Commercial Invoice\n"
            "Description Quantity Unit price Amount\n"
            "PE-HDPE PIPE - HOSTALEN CRP100 BLACK 23.375 MT EUR 1,100.00 EUR 25,712.50"
        ),
        "provider_metadata": {
            "model": "mistral-ocr-latest",
            "table_format": "html",
            "pages_processed": 1,
        },
        "raw_provider_payload": {
            "pages": [
                {
                    "index": 0,
                    "markdown": "Commercial Invoice\n[table-1](table-1)",
                    "tables": [{"id": "table-1"}],
                }
            ]
        },
        "pages": [
            {
                "page_number": 1,
                "width": 1240,
                "height": 1754,
                "unit": "pixel",
                "source_provider": "mistral",
                "confidence": 0.94,
                "blocks": [
                    {
                        "block_id": "p1-b-title",
                        "kind": "title",
                        "text": "Commercial Invoice",
                        "bbox": {"x0": 80, "y0": 64, "x1": 430, "y1": 112},
                        "confidence": 0.98,
                    }
                ],
                "tokens": [
                    {
                        "text": "Commercial",
                        "bbox": {"x0": 80, "y0": 64, "x1": 254, "y1": 112},
                        "confidence": 0.99,
                    },
                    {
                        "text": "Invoice",
                        "bbox": {"x0": 268, "y0": 64, "x1": 430, "y1": 112},
                        "confidence": 0.98,
                    },
                ],
                "tables": [
                    {
                        "table_id": "table-1",
                        "bbox": {"x0": 72, "y0": 420, "x1": 1160, "y1": 606},
                        "confidence": 0.93,
                        "columns": ["description", "quantity", "unit_price", "amount"],
                        "cells": [
                            {
                                "row_index": 0,
                                "column_index": 0,
                                "column_name": "description",
                                "text": "Description",
                                "bbox": {"x0": 84, "y0": 432, "x1": 520, "y1": 470},
                                "confidence": 0.97,
                            },
                            {
                                "row_index": 0,
                                "column_index": 1,
                                "column_name": "quantity",
                                "text": "Quantity",
                                "bbox": {"x0": 536, "y0": 432, "x1": 690, "y1": 470},
                                "confidence": 0.96,
                            },
                            {
                                "row_index": 0,
                                "column_index": 2,
                                "column_name": "unit_price",
                                "text": "Unit price",
                                "bbox": {"x0": 706, "y0": 432, "x1": 900, "y1": 470},
                                "confidence": 0.96,
                            },
                            {
                                "row_index": 0,
                                "column_index": 3,
                                "column_name": "amount",
                                "text": "Amount",
                                "bbox": {"x0": 918, "y0": 432, "x1": 1136, "y1": 470},
                                "confidence": 0.96,
                            },
                            {
                                "row_index": 1,
                                "column_index": 0,
                                "column_name": "description",
                                "text": "PE-HDPE PIPE - HOSTALEN CRP100 BLACK",
                                "bbox": {"x0": 84, "y0": 490, "x1": 520, "y1": 546},
                                "confidence": 0.95,
                            },
                            {
                                "row_index": 1,
                                "column_index": 1,
                                "column_name": "quantity",
                                "text": "23.375 MT",
                                "bbox": {"x0": 536, "y0": 490, "x1": 690, "y1": 546},
                                "confidence": 0.93,
                            },
                            {
                                "row_index": 1,
                                "column_index": 2,
                                "column_name": "unit_price",
                                "text": "EUR 1,100.00/MT",
                                "bbox": {"x0": 706, "y0": 490, "x1": 900, "y1": 546},
                                "confidence": 0.94,
                            },
                            {
                                "row_index": 1,
                                "column_index": 3,
                                "column_name": "amount",
                                "text": "EUR 25,712.50",
                                "bbox": {"x0": 918, "y0": 490, "x1": 1136, "y1": 546},
                                "confidence": 0.95,
                            },
                        ],
                    }
                ],
                "form_fields": [],
            }
        ],
    }


def atr_form_layout_payload() -> dict[str, object]:
    """Return a sanitized A.TR form OCR layout payload with box provenance."""

    return {
        "document_id": "fixture-atr-form",
        "provider": "mistral",
        "source": "mistral_ocr",
        "normalized_text": "A.TR Movement Certificate\nBox 1 Exporter\nBox 2 Consignee",
        "provider_metadata": {"model": "mistral-ocr-latest", "pages_processed": 1},
        "raw_provider_payload": {"pages": [{"index": 0, "markdown": "A.TR Movement Certificate"}]},
        "pages": [
            {
                "page_number": 1,
                "width": 1240,
                "height": 1754,
                "unit": "pixel",
                "source_provider": "mistral",
                "confidence": 0.92,
                "blocks": [
                    {
                        "block_id": "p1-title",
                        "kind": "title",
                        "text": "A.TR Movement Certificate",
                        "bbox": {"x0": 420, "y0": 72, "x1": 820, "y1": 126},
                        "confidence": 0.98,
                    }
                ],
                "tokens": [
                    {
                        "text": "A.TR",
                        "bbox": {"x0": 420, "y0": 72, "x1": 512, "y1": 126},
                        "confidence": 0.99,
                    }
                ],
                "tables": [],
                "form_fields": [
                    {
                        "field_key": "title",
                        "label": "Form title",
                        "value": "A.TR Movement Certificate",
                        "page_number": 1,
                        "box_id": "title",
                        "bbox": {"x0": 420, "y0": 72, "x1": 820, "y1": 126},
                        "confidence": 0.98,
                    },
                    {
                        "field_key": "exporter",
                        "label": "Box 1 Exporter",
                        "value": "Sanitized Exporter Ltd.",
                        "page_number": 1,
                        "box_id": "box_1",
                        "bbox": {"x0": 88, "y0": 208, "x1": 560, "y1": 330},
                        "confidence": 0.88,
                    },
                ],
            }
        ],
    }


def certificate_origin_layout_payload() -> dict[str, object]:
    """Return a sanitized certificate-of-origin layout payload."""

    return {
        "document_id": "fixture-certificate-origin",
        "provider": "mistral",
        "source": "mistral_ocr",
        "normalized_text": "Certificate of Origin\nIssuing Authority\nCountry of origin: TR",
        "provider_metadata": {"model": "mistral-ocr-latest", "pages_processed": 1},
        "raw_provider_payload": {"pages": [{"index": 0, "markdown": "Certificate of Origin"}]},
        "pages": [
            {
                "page_number": 1,
                "width": 1240,
                "height": 1754,
                "unit": "pixel",
                "source_provider": "mistral",
                "confidence": 0.91,
                "blocks": [
                    {
                        "block_id": "p1-title",
                        "kind": "title",
                        "text": "Certificate of Origin",
                        "bbox": {"x0": 386, "y0": 72, "x1": 854, "y1": 126},
                        "confidence": 0.98,
                    }
                ],
                "tokens": [
                    {
                        "text": "Certificate",
                        "bbox": {"x0": 386, "y0": 72, "x1": 612, "y1": 126},
                        "confidence": 0.99,
                    }
                ],
                "tables": [],
                "form_fields": [
                    {
                        "field_key": "title",
                        "label": "Form title",
                        "value": "Certificate of Origin",
                        "page_number": 1,
                        "box_id": "title",
                        "bbox": {"x0": 386, "y0": 72, "x1": 854, "y1": 126},
                        "confidence": 0.98,
                    },
                    {
                        "field_key": "issuing_authority",
                        "label": "Issuing Authority",
                        "value": "Sanitized Chamber of Commerce",
                        "page_number": 1,
                        "box_id": "issuing_authority",
                        "bbox": {"x0": 88, "y0": 208, "x1": 620, "y1": 314},
                        "confidence": 0.89,
                    },
                ],
            }
        ],
    }


def mistral_page_with_table_placeholder() -> SimpleNamespace:
    """Return a fake Mistral page object with markdown table placeholder."""

    return SimpleNamespace(
        markdown="Commercial Invoice\n[table-1](table-1)",
        header="",
        footer="",
        dimensions=SimpleNamespace(width=1240, height=1754),
        tables=[
            SimpleNamespace(
                id="table-1",
                content=(
                    "<table><tr><th>Description</th><th>Quantity</th>"
                    "<th>Unit price</th><th>Amount</th></tr>"
                    "<tr><td>PE-HDPE PIPE - HOSTALEN CRP100 BLACK</td>"
                    "<td>23.375 MT</td><td>EUR 1,100.00/MT</td>"
                    "<td>EUR 25,712.50</td></tr></table>"
                ),
                cells=[
                    SimpleNamespace(
                        row_index=0,
                        column_index=0,
                        text="Description",
                        bbox=SimpleNamespace(x0=84, y0=432, x1=520, y1=470),
                        confidence=0.97,
                    ),
                    SimpleNamespace(
                        row_index=1,
                        column_index=0,
                        text="PE-HDPE PIPE - HOSTALEN CRP100 BLACK",
                        bbox=SimpleNamespace(x0=84, y0=490, x1=520, y1=546),
                        confidence=0.95,
                    ),
                    SimpleNamespace(
                        row_index=1,
                        column_index=1,
                        text="23.375 MT",
                        bbox=SimpleNamespace(x0=536, y0=490, x1=690, y1=546),
                        confidence=0.93,
                    ),
                    SimpleNamespace(
                        row_index=1,
                        column_index=2,
                        text="EUR 1,100.00/MT",
                        bbox=SimpleNamespace(x0=706, y0=490, x1=900, y1=546),
                        confidence=0.94,
                    ),
                    SimpleNamespace(
                        row_index=1,
                        column_index=3,
                        text="EUR 25,712.50",
                        bbox=SimpleNamespace(x0=918, y0=490, x1=1136, y1=546),
                        confidence=0.95,
                    ),
                ],
            )
        ],
    )
