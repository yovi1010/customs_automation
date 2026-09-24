"""Vertical regression coverage for lossless Set 8 invoice OCR handoff."""

from __future__ import annotations

import io
from decimal import Decimal
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from customs_assistant.batch.document_intelligence import DocumentReconciler
from customs_assistant.batch.ocr import DocumentExtractor, OcrResult


def _cell(
    row_index: int,
    column_index: int,
    text: str,
    *,
    row_span: int = 1,
    column_span: int = 1,
) -> SimpleNamespace:
    """Return one provider-shaped Mistral table cell."""

    return SimpleNamespace(
        row_index=row_index,
        column_index=column_index,
        text=text,
        row_span=row_span,
        column_span=column_span,
        confidence=0.98,
        bbox=None,
    )


def _set8_mistral_response() -> SimpleNamespace:
    """Return a sanitized Mistral response matching the reported invoice shape."""

    table_html = """
    <table>
      <tr><th>DESCRIPTION OF GOODS</th><th>QUANTITY</th><th>UNIT PRICE</th><th>AMOUNT</th></tr>
      <tr>
        <td rowspan="2">PHOSPHORIC ACID 85% FOOD GRADE</td>
        <td>13.3MT/380DRUMS</td>
        <td>USD810/MT CIF VARNA,BULGARIA</td>
        <td>USD 10,773.00</td>
      </tr>
      <tr>
        <td>39.6MT/24 IBC DRUMS</td>
        <td>USD785/MT CIF VARNA,BULGARIA</td>
        <td>USD 31,086.00</td>
      </tr>
      <tr><td>TOTAL</td><td>52.9MT/404 DRUMS</td><td></td><td>USD 41,859.00</td></tr>
      <tr><td colspan="4">TOTAL:SAY US DOLLARS FORTY ONE THOUSAND EIGHT HUNDRED AND FIFTY NINE ONLY.</td></tr>
    </table>
    """
    cells = [
        _cell(0, 0, "DESCRIPTION OF GOODS"),
        _cell(0, 1, "QUANTITY"),
        _cell(0, 2, "UNIT PRICE"),
        _cell(0, 3, "AMOUNT"),
        _cell(1, 0, "PHOSPHORIC ACID 85% FOOD GRADE", row_span=2),
        _cell(1, 1, "13.3MT/380DRUMS"),
        _cell(1, 2, "USD810/MT CIF VARNA,BULGARIA"),
        _cell(1, 3, "USD 10,773.00"),
        _cell(2, 1, "39.6MT/24 IBC DRUMS"),
        _cell(2, 2, "USD785/MT CIF VARNA,BULGARIA"),
        _cell(2, 3, "USD 31,086.00"),
        _cell(3, 0, "TOTAL"),
        _cell(3, 1, "52.9MT/404 DRUMS"),
        _cell(3, 2, ""),
        _cell(3, 3, "USD 41,859.00"),
        _cell(
            4,
            0,
            "TOTAL:SAY US DOLLARS FORTY ONE THOUSAND EIGHT HUNDRED AND FIFTY NINE ONLY.",
            column_span=4,
        ),
    ]
    page = SimpleNamespace(
        markdown=(
            "# COMMERCIAL INVOICE\n"
            "INVOICE NO.: 200702-CY-B124\n"
            "DATE: AUG.10,2020\n"
            "[table-1](table-1)"
        ),
        header="",
        footer="",
        dimensions=SimpleNamespace(width=1240, height=1754),
        tables=[
            SimpleNamespace(
                id="table-1",
                content=table_html,
                cells=cells,
                confidence=0.98,
                bbox=None,
            )
        ],
        blocks=[],
        tokens=[],
    )
    return SimpleNamespace(
        model="mistral-ocr-latest",
        pages=[page],
        usage_info=SimpleNamespace(pages_processed=1, doc_size_bytes=4096),
    )


def _jsonable_provider_payload(value: object) -> object:
    """Convert the sanitized SDK-shaped fixture into its HTTP JSON shape."""

    if isinstance(value, SimpleNamespace):
        return {key: _jsonable_provider_payload(item) for key, item in vars(value).items()}
    if isinstance(value, list):
        return [_jsonable_provider_payload(item) for item in value]
    if isinstance(value, dict):
        return {key: _jsonable_provider_payload(item) for key, item in value.items()}
    return value


def _synthetic_invoice_png() -> bytes:
    """Return a local image that forces the public preview OCR route."""

    image = Image.new("RGB", (900, 500), "white")
    draw = ImageDraw.Draw(image)
    draw.text((30, 30), "COMMERCIAL INVOICE", fill="black")
    draw.text((30, 80), "PHOSPHORIC ACID 85% FOOD GRADE", fill="black")
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


async def _provider_result(monkeypatch: pytest.MonkeyPatch) -> OcrResult:
    """Run the real Mistral response adapter against sanitized provider data."""

    import httpx

    from customs_assistant.batch import mistral_ocr_client

    response = _set8_mistral_response()
    monkeypatch.setattr(
        "customs_assistant.batch.ocr.get_settings",
        lambda: SimpleNamespace(mistral_api_key="synthetic-test-key"),
    )
    original_init = mistral_ocr_client.MistralOcrClient.__init__

    def mocked_init(self, api_key, *, timeout_seconds=110.0, transport=None):
        return original_init(
            self,
            api_key,
            timeout_seconds=timeout_seconds,
            transport=httpx.MockTransport(
                lambda _request: httpx.Response(
                    200,
                    json=_jsonable_provider_payload(response),
                )
            ),
        )

    monkeypatch.setattr(mistral_ocr_client.MistralOcrClient, "__init__", mocked_init)
    return await DocumentExtractor()._extract_with_mistral_ocr_result(
        b"synthetic-image-bytes",
        file_type="png",
        mime_type="image/png",
    )


@pytest.mark.asyncio
async def test_set8_mistral_rows_survive_provider_preview_and_reconciliation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep both invoice rows and their structured source evidence through preview."""

    provider_result = await _provider_result(monkeypatch)
    assert provider_result.layout_artifact is not None

    async def fake_provider_call(
        _self: DocumentExtractor,
        _content: bytes,
        max_retries: int = 3,
        file_type: str = "pdf",
        mime_type: str | None = None,
    ) -> OcrResult:
        _ = (max_retries, file_type, mime_type)
        return provider_result

    monkeypatch.setattr(
        DocumentExtractor,
        "_extract_with_mistral_ocr_result",
        fake_provider_call,
    )
    preview = await DocumentExtractor().extract_ocr_preview_result(
        _synthetic_invoice_png(),
        "png",
        mime_type="image/png",
    )
    bundle = DocumentReconciler().reconcile_text(
        preview.text,
        filename="COMMERCIAL INVOICE.pdf",
        source_type="synthetic_mistral_ocr",
    )

    table = provider_result.layout_artifact.pages[0].tables[0]
    description_cell = next(
        (
            cell
            for cell in table.cells
            if cell.row_index == 1 and cell.column_index == 0
        ),
        None,
    )
    total_words_cell = next(
        (cell for cell in table.cells if cell.row_index == 4 and cell.column_index == 0),
        None,
    )
    actual_lines = [
        (candidate.description, candidate.quantity, candidate.unit, candidate.value)
        for candidate in bundle.goods_candidates
    ]
    actual_exact_values = [
        (
            candidate.exact_quantity.value if candidate.exact_quantity else None,
            candidate.exact_unit_price.value if candidate.exact_unit_price else None,
            candidate.exact_value.value if candidate.exact_value else None,
        )
        for candidate in bundle.goods_candidates
    ]
    failures: list[str] = []
    if table.columns != ["description", "quantity", "unit_price", "amount"]:
        failures.append(f"provider columns were not canonicalized: {table.columns!r}")
    if description_cell is None or description_cell.row_span != 2:
        failures.append("provider rowspan metadata was not preserved")
    if total_words_cell is None or total_words_cell.column_span != 4:
        failures.append("provider column-span metadata was not preserved")
    if preview.layout_artifact is None:
        failures.append("preview result dropped the provider layout artifact")
    if actual_lines != [
        ("PHOSPHORIC ACID 85% FOOD GRADE", 13.3, "MT", 10773.0),
        ("PHOSPHORIC ACID 85% FOOD GRADE", 39.6, "MT", 31086.0),
    ]:
        failures.append(f"reconciled goods rows differ: {actual_lines!r}")
    if actual_exact_values != [
        (Decimal("13.3"), Decimal("810"), Decimal("10773")),
        (Decimal("39.6"), Decimal("785"), Decimal("31086")),
    ]:
        failures.append(f"exact candidate values differ: {actual_exact_values!r}")

    assert not failures, "; ".join(failures)
