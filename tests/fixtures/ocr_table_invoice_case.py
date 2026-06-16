"""Sanitized OCR table fixtures for OCR-002 invoice extraction tests."""

from __future__ import annotations

from customs_assistant.batch.ocr_quality import (
    OcrBoundingBox,
    OcrLayoutArtifact,
    OcrLayoutBlock,
    OcrLayoutTable,
    OcrLayoutToken,
    OcrPageLayout,
    OcrTableCell,
)

INVOICE_FILENAME = "commercial_invoice.pdf"
EXPECTED_INVOICE = {
    "invoice_number": "PAT20240000000118",
    "invoice_date": "09.02.2024",
    "seller": "PLASMAR",
    "buyer": "SAIPOL",
    "incoterm": "DAP",
    "incoterm_named_place": "Sofia",
    "incoterms_version": "Incoterms 2020",
    "currency": "EUR",
    "invoice_total": "25,712.50 EUR",
}
EXPECTED_GOODS_LINE = {
    "description": "PE-HDPE PIPE - HOSTALEN CRP100 BLACK",
    "quantity": 23.375,
    "unit": "MT",
    "unit_price": 1100.0,
    "line_value": 25712.5,
    "currency": "EUR",
    "source_excerpt": (
        "PE-HDPE PIPE - HOSTALEN CRP100 BLACK | 23.375 | MT | "
        "EUR 1,100.00/MT | EUR 25,712.50"
    ),
}


def commercial_invoice_markdown_text(*, include_service_rows: bool = False) -> str:
    """Return sanitized OCR markdown for the audited commercial invoice."""

    rows = [
        "| Line | Description | Quantity | Unit | Unit Price | Amount |",
        "| --- | --- | ---: | --- | ---: | ---: |",
        (
            "| 1 | PE-HDPE PIPE - HOSTALEN CRP100 BLACK | 23.375 | MT | "
            "EUR 1,100.00/MT | EUR 25,712.50 |"
        ),
    ]
    if include_service_rows:
        rows.extend(
            [
                "| 2 | Freight service charge | | | | EUR 150.00 |",
                "| 3 | Customs clearance service | | | | EUR 80.00 |",
            ]
        )
    return "\n".join(
        [
            "COMMERCIAL INVOICE",
            "Invoice No: PAT20240000000118",
            "Invoice Date: 09.02.2024",
            "Seller: PLASMAR",
            "Buyer / Consignee: SAIPOL",
            "Delivery Terms: DAP Sofia Incoterms 2020",
            "Currency: EUR",
            *rows,
            "Goods value EUR 25,712.50",
            "Invoice total EUR 25,712.50",
        ]
    )


def commercial_invoice_layout_artifact(
    *,
    include_service_rows: bool = False,
) -> OcrLayoutArtifact:
    """Return a layout artifact with structured OCR table cells."""

    cells = [
        *_table_row(
            row_index=0,
            values=["Line", "Description", "Quantity", "Unit", "Unit Price", "Amount"],
            y0=426,
            confidence=0.98,
        ),
        *_table_row(
            row_index=1,
            values=[
                "1",
                "PE-HDPE PIPE - HOSTALEN CRP100 BLACK",
                "23.375",
                "MT",
                "EUR 1,100.00/MT",
                "EUR 25,712.50",
            ],
            y0=482,
            confidence=0.95,
        ),
    ]
    if include_service_rows:
        cells.extend(
            [
                *_table_row(
                    row_index=2,
                    values=["2", "Freight service charge", "", "", "", "EUR 150.00"],
                    y0=538,
                    confidence=0.92,
                ),
                *_table_row(
                    row_index=3,
                    values=["3", "Customs clearance service", "", "", "", "EUR 80.00"],
                    y0=594,
                    confidence=0.92,
                ),
            ]
        )
    return OcrLayoutArtifact(
        document_id="fixture-ocr-002-commercial-invoice",
        provider="synthetic",
        source="synthetic_ocr_layout",
        normalized_text=commercial_invoice_markdown_text(
            include_service_rows=include_service_rows
        ),
        provider_metadata={"fixture_ticket": "OCR-002"},
        raw_provider_payload={"source": "sanitized synthetic layout fixture"},
        confidence=0.95,
        pages=[
            OcrPageLayout(
                page_number=1,
                width=1240,
                height=1754,
                source_provider="synthetic",
                confidence=0.95,
                blocks=[
                    OcrLayoutBlock(
                        block_id="title",
                        kind="title",
                        text="COMMERCIAL INVOICE",
                        bbox=_bbox(90, 70, 530, 126),
                        confidence=0.98,
                    ),
                    OcrLayoutBlock(
                        block_id="terms",
                        kind="field",
                        text="Delivery Terms: DAP Sofia Incoterms 2020",
                        bbox=_bbox(90, 320, 720, 354),
                        confidence=0.96,
                    ),
                ],
                tables=[
                    OcrLayoutTable(
                        table_id="commercial-invoice-lines",
                        raw_provider_id="table-1",
                        bbox=_bbox(74, 420, 1158, 654),
                        confidence=0.95,
                        columns=[
                            "line_no",
                            "description",
                            "quantity",
                            "unit",
                            "unit_price",
                            "amount",
                        ],
                        cells=cells,
                    )
                ],
            )
        ],
    )


def commercial_invoice_token_layout_artifact() -> OcrLayoutArtifact:
    """Return a layout artifact with tokens but no provider table cells."""

    tokens = [
        _token("Description", 114, 428, 300, 462),
        _token("Quantity", 560, 428, 686, 462),
        _token("Unit", 710, 428, 760, 462),
        _token("Unit", 818, 428, 866, 462),
        _token("Price", 872, 428, 944, 462),
        _token("Amount", 1004, 428, 1112, 462),
        _token("PE-HDPE", 114, 486, 214, 520),
        _token("PIPE", 222, 486, 284, 520),
        _token("-", 292, 486, 304, 520),
        _token("HOSTALEN", 312, 486, 438, 520),
        _token("CRP100", 446, 486, 548, 520),
        _token("BLACK", 556, 486, 636, 520),
        _token("23.375", 560, 486, 650, 520),
        _token("MT", 710, 486, 750, 520),
        _token("EUR", 818, 486, 868, 520),
        _token("1,100.00/MT", 878, 486, 998, 520),
        _token("EUR", 1004, 486, 1054, 520),
        _token("25,712.50", 1064, 486, 1150, 520),
    ]
    return OcrLayoutArtifact(
        document_id="fixture-ocr-002-token-invoice",
        provider="synthetic",
        source="synthetic_ocr_layout",
        normalized_text="\n".join(
            [
                "COMMERCIAL INVOICE",
                "Invoice No: PAT20240000000118",
                "Invoice Date: 09.02.2024",
                "Seller: PLASMAR",
                "Buyer / Consignee: SAIPOL",
                "Delivery Terms: DAP Sofia Incoterms 2020",
                "Description Quantity Unit Unit Price Amount",
                (
                    "PE-HDPE PIPE - HOSTALEN CRP100 BLACK 23.375 MT "
                    "EUR 1,100.00/MT EUR 25,712.50"
                ),
                "Invoice total EUR 25,712.50",
            ]
        ),
        provider_metadata={"fixture_ticket": "OCR-002", "table_cells": "absent"},
        raw_provider_payload={"source": "sanitized synthetic token fixture"},
        confidence=0.91,
        pages=[
            OcrPageLayout(
                page_number=1,
                width=1240,
                height=1754,
                source_provider="synthetic",
                confidence=0.91,
                blocks=[
                    OcrLayoutBlock(
                        block_id="header-row",
                        kind="line",
                        text="Description Quantity Unit Unit Price Amount",
                        bbox=_bbox(114, 428, 1112, 462),
                        confidence=0.93,
                    ),
                    OcrLayoutBlock(
                        block_id="goods-row-1",
                        kind="line",
                        text=(
                            "PE-HDPE PIPE - HOSTALEN CRP100 BLACK 23.375 MT "
                            "EUR 1,100.00/MT EUR 25,712.50"
                        ),
                        bbox=_bbox(114, 486, 1150, 520),
                        confidence=0.91,
                    ),
                ],
                tokens=tokens,
                tables=[],
            )
        ],
    )


def _table_row(
    *,
    row_index: int,
    values: list[str],
    y0: float,
    confidence: float,
) -> list[OcrTableCell]:
    columns = ["line_no", "description", "quantity", "unit", "unit_price", "amount"]
    x_bands = [(82, 112), (126, 536), (560, 672), (704, 770), (812, 984), (1002, 1152)]
    return [
        OcrTableCell(
            row_index=row_index,
            column_index=column_index,
            column_name=columns[column_index],
            text=value,
            bbox=_bbox(x0, y0, x1, y0 + 38),
            confidence=confidence,
            page_number=1,
        )
        for column_index, (value, (x0, x1)) in enumerate(zip(values, x_bands, strict=True))
    ]


def _token(text: str, x0: float, y0: float, x1: float, y1: float) -> OcrLayoutToken:
    return OcrLayoutToken(
        text=text,
        bbox=_bbox(x0, y0, x1, y1),
        confidence=0.92,
    )


def _bbox(x0: float, y0: float, x1: float, y1: float) -> OcrBoundingBox:
    return OcrBoundingBox(x0=x0, y0=y0, x1=x1, y1=y1)
