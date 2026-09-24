from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TypeAlias

import pytest

from customs_assistant.batch.ocr import DocumentExtractor, OcrResult
from customs_assistant.batch.ocr_quality import (
    OcrIntakePlan,
    OcrPageQualityIssue,
    OcrPageResult,
    OcrRoutingSummary,
)
from tests.fixtures.ocr_layout_customs_case import (
    atr_form_layout_payload,
    certificate_origin_layout_payload,
    invoice_layout_payload,
    mistral_page_with_table_placeholder,
)

JsonObject: TypeAlias = Mapping[str, object]


def _get(container: object, key: str) -> object:
    """Return a field from either a mapping or model-like object."""

    if isinstance(container, Mapping):
        return container[key]
    return getattr(container, key)


def _as_sequence(value: object) -> Sequence[object]:
    """Return value as a sequence for fixture/model traversal."""

    assert isinstance(value, Sequence)
    return value


def _require_layout_model() -> type[object]:
    """Return the future canonical OCR layout artifact model."""

    from customs_assistant.batch import ocr, ocr_quality
    from customs_assistant.batch.document_intelligence import models

    for module in (ocr, ocr_quality, models):
        for name in ("OcrLayoutArtifact", "OcrDocumentLayout", "OcrLayoutResult"):
            candidate = getattr(module, name, None)
            if isinstance(candidate, type):
                return candidate
    pytest.fail("A canonical OCR layout artifact model must be exposed.")


def _validate_model(model: type[object], payload: JsonObject) -> object:
    """Validate a payload with a Pydantic-style model."""

    validator = getattr(model, "model_validate", None)
    if callable(validator):
        return validator(payload)
    return model(**dict(payload))  # type: ignore[call-arg]


def _dump_model(instance: object) -> JsonObject:
    """Dump a Pydantic-style model to a JSON-safe mapping."""

    dumper = getattr(instance, "model_dump", None)
    if not callable(dumper):
        pytest.fail("OCR-001 layout artifact model must support model_dump().")
    dumped = dumper(mode="json")
    assert isinstance(dumped, Mapping)
    return dumped


def _first_page(artifact: object) -> object:
    """Return the first page from a layout artifact."""

    pages = _as_sequence(_get(artifact, "pages"))
    assert pages
    return pages[0]


def _first_table(page: object) -> object:
    """Return the first table from a layout page."""

    tables = _as_sequence(_get(page, "tables"))
    assert tables
    return tables[0]


def _cells_by_column(table: object) -> dict[str, list[str]]:
    """Index table-cell text by canonical column name."""

    cells_by_column: dict[str, list[str]] = {}
    for cell in _as_sequence(_get(table, "cells")):
        column_name = str(_get(cell, "column_name"))
        cells_by_column.setdefault(column_name, []).append(str(_get(cell, "text")))
    return cells_by_column


def test_ocr_result_backward_compatible_fields_still_serialize() -> None:
    """Current OCR result fields must remain usable when layout is added later."""

    page_result = OcrPageResult(
        page_number=1,
        source="mistral_ocr",
        text="Commercial Invoice\nDescription Quantity Unit price Amount",
        quality_score=0.82,
        issues=[OcrPageQualityIssue.TABLE_FRAGMENTED],
    )
    routing_summary = OcrRoutingSummary(
        embedded_text_pages=0,
        mistral_ocr_pages=1,
        manual_review_pages=0,
        unsupported_pages=0,
        mixed_sources=False,
    )

    result = OcrResult(
        text=page_result.text,
        source="mistral_ocr",
        provider="mistral",
        success=True,
        attempts=1,
        pages=1,
        page_texts=[page_result.text],
        page_results=[page_result],
        quality_warnings=["Synthetic warning retained for review."],
        routing_summary=routing_summary,
    )
    dumped = result.model_dump(mode="json")

    assert result.text.startswith("Commercial Invoice")
    assert result.page_texts == [page_result.text]
    assert result.page_results[0].page_number == 1
    assert result.quality_warnings == ["Synthetic warning retained for review."]
    assert result.routing_summary == routing_summary
    assert dumped["page_results"][0]["issues"] == ["table_fragmented"]
    assert dumped["routing_summary"]["mistral_ocr_pages"] == 1


def test_synthetic_invoice_layout_fixture_has_required_table_columns() -> None:
    """Commercial invoice fixture must preserve structured table evidence."""

    payload = invoice_layout_payload()
    page = _as_sequence(payload["pages"])[0]
    table = _as_sequence(_get(page, "tables"))[0]
    cells_by_column = _cells_by_column(table)

    assert _get(table, "columns") == ["description", "quantity", "unit_price", "amount"]
    assert "PE-HDPE PIPE - HOSTALEN CRP100 BLACK" in cells_by_column["description"]
    assert "23.375 MT" in cells_by_column["quantity"]
    assert "EUR 1,100.00/MT" in cells_by_column["unit_price"]
    assert "EUR 25,712.50" in cells_by_column["amount"]


@pytest.mark.parametrize(
    "payload",
    [atr_form_layout_payload(), certificate_origin_layout_payload()],
)
def test_synthetic_form_layout_fixture_retains_page_box_provenance(payload: JsonObject) -> None:
    """Form fixtures must retain page, box, and bounding-box provenance."""

    page = _as_sequence(payload["pages"])[0]
    form_fields = _as_sequence(_get(page, "form_fields"))
    assert form_fields
    for field in form_fields:
        assert _get(field, "page_number") == 1
        assert str(_get(field, "box_id"))
        bbox = _get(field, "bbox")
        assert isinstance(bbox, Mapping)
        assert {"x0", "y0", "x1", "y1"} <= set(bbox)
        assert float(bbox["x1"]) > float(bbox["x0"])
        assert float(bbox["y1"]) > float(bbox["y0"])


def test_layout_artifact_model_round_trips_page_tables_blocks_and_provider_metadata() -> None:
    """The canonical OCR layout artifact should serialize/deserialize cleanly."""

    model = _require_layout_model()
    artifact = _validate_model(model, invoice_layout_payload())
    dumped = _dump_model(artifact)
    round_tripped = _validate_model(model, dumped)
    page = _first_page(round_tripped)
    table = _first_table(page)
    block = _as_sequence(_get(page, "blocks"))[0]
    token = _as_sequence(_get(page, "tokens"))[0]

    assert _get(round_tripped, "normalized_text")
    assert _get(round_tripped, "provider") == "mistral"
    assert _get(round_tripped, "provider_metadata")
    assert _get(round_tripped, "raw_provider_payload")
    assert _get(page, "page_number") == 1
    assert _get(page, "width") == 1240
    assert _get(page, "height") == 1754
    assert _get(page, "source_provider") == "mistral"
    assert _get(block, "bbox")
    assert _get(token, "bbox")
    assert _cells_by_column(table)["amount"] == ["Amount", "EUR 25,712.50"]


def test_ocr_result_exposes_layout_artifact_alongside_legacy_text_fields() -> None:
    """OcrResult should carry normalized text and structured page layout."""

    layout_model = _require_layout_model()
    layout_artifact = _validate_model(layout_model, invoice_layout_payload())
    layout_field = next(
        (
            name
            for name in ("layout_artifact", "layout", "page_layouts")
            if name in getattr(OcrResult, "model_fields", {})
        ),
        "",
    )
    assert layout_field == "layout_artifact"

    result = OcrResult(
        text=str(_get(layout_artifact, "normalized_text")),
        source="mistral_ocr",
        provider="mistral",
        success=True,
        attempts=1,
        pages=1,
        page_texts=[str(_get(layout_artifact, "normalized_text"))],
        page_results=[
            OcrPageResult(page_number=1, source="mistral_ocr", text=str(_get(layout_artifact, "normalized_text")))
        ],
        **{layout_field: layout_artifact},
    )

    assert result.text.startswith("Commercial Invoice")
    assert getattr(result, layout_field) is not None
    assert _get(_first_page(getattr(result, layout_field)), "page_number") == 1


def test_mistral_table_placeholder_replacement_is_not_only_table_representation() -> None:
    """Mistral table pages must expose structured cells, not only markdown HTML."""

    extractor = DocumentExtractor()
    page = mistral_page_with_table_placeholder()
    markdown = extractor._page_markdown_with_tables(page)

    assert "<!-- TABLE: table-1 -->" in markdown
    assert "PE-HDPE PIPE - HOSTALEN CRP100 BLACK" in markdown
    converter = getattr(extractor, "_page_layout_from_mistral_page", None)
    assert callable(converter)

    layout_page = converter(page, page_number=1, source_provider="mistral")
    table = _first_table(layout_page)
    cells_by_column = _cells_by_column(table)

    assert "PE-HDPE PIPE - HOSTALEN CRP100 BLACK" in cells_by_column["description"]
    assert "23.375 MT" in cells_by_column["quantity"]
    assert "EUR 1,100.00/MT" in cells_by_column["unit_price"]
    assert "EUR 25,712.50" in cells_by_column["amount"]


def test_sanitized_mistral_response_retains_physical_page_and_spanned_html_grid() -> None:
    """Actual JSON response keys preserve page geometry and merged HTML cells."""

    import json
    from pathlib import Path

    payload = json.loads(
        (Path(__file__).parent / "fixtures" / "mistral_ocr_response_sanitized.json").read_text(
            encoding="utf-8"
        )
    )
    extractor = DocumentExtractor()
    source_page = payload["pages"][0]
    page_number = extractor._mistral_physical_page_number(source_page, 1)
    page = extractor._page_layout_from_mistral_page(
        source_page, page_number=page_number, source_provider="mistral"
    )
    table = extractor._layout_table_from_mistral_table(
        source_page["tables"][0], page_number=page_number
    )

    assert page.page_number == 1
    assert page.provider_metadata["provider_page_index"] == 0
    assert (page.width, page.height) == (1240, 1754)
    assert len(page.blocks) == 17
    assert all(block.bbox is not None for block in page.blocks)
    assert page.blocks[0].bbox is not None and page.blocks[0].bbox.x1 == 640
    assert "provider_confidence_missing" in page.extraction_warnings
    assert page.provider_metadata["header"] == "NORTHSTAR EXPORTS"
    assert page.provider_metadata["footer"] == "Page 1 of 1"
    assert table.html_content.startswith("<table>")
    assert any(cell.row_span == 2 for cell in table.cells)
    assert any(cell.column_span == 2 for cell in table.cells)
    assert all(cell.bbox is None for cell in table.cells)
    assert table.confidence_available is False
    assert all(cell.confidence_available is False for cell in table.cells)


def test_multi_page_layout_combination_retains_page_and_table_ids() -> None:
    """Combining page artifacts must retain every source identity."""

    from customs_assistant.batch.ocr_artifacts import combine_layout_artifacts

    first = invoice_layout_payload()
    second = invoice_layout_payload()
    second["document_id"] = "fixture-commercial-invoice-page-2"
    second_page = second["pages"][0]  # type: ignore[index]
    second_page["page_number"] = 2  # type: ignore[index]
    second_page["page_id"] = "page-2"  # type: ignore[index]
    second_page["tables"][0]["table_id"] = "table-2"  # type: ignore[index]

    combined = combine_layout_artifacts(
        [_validate_model(_require_layout_model(), first), _validate_model(_require_layout_model(), second)],
        source_content=b"synthetic-two-page-pdf",
        run_id="run-combine",
    )

    assert [page.page_number for page in combined.pages] == [1, 2]
    assert [page.page_id for page in combined.pages] == ["page-1", "page-2"]
    assert [page.tables[0].table_id for page in combined.pages] == ["table-1", "table-2"]
    assert len({page.page_id for page in combined.pages}) == 2


def test_preview_combination_rebases_provider_local_page_and_cell_ids() -> None:
    """Per-page provider artifacts must retain unique source-page identities."""

    from customs_assistant.batch.ocr_artifacts import combine_layout_artifacts

    extractor = DocumentExtractor()
    first = _validate_model(_require_layout_model(), invoice_layout_payload())
    second = _validate_model(_require_layout_model(), invoice_layout_payload())
    rebased_second = extractor._rebase_preview_layout_artifact(
        second,
        page_number=2,
    )

    assert rebased_second is not None
    combined = combine_layout_artifacts(
        [first, rebased_second],
        source_content=b"synthetic-two-page-preview",
        run_id="run-preview",
        normalized_text="selected page one\fselected page two",
    )

    assert combined.normalized_text == "selected page one\fselected page two"
    assert [page.page_number for page in combined.pages] == [1, 2]
    assert [page.page_id for page in combined.pages] == ["page-1", "page-2"]
    assert len({page.tables[0].table_id for page in combined.pages}) == 2
    assert combined.pages[1].tables[0].raw_provider_id == "table-1"
    assert {cell.page_number for cell in combined.pages[1].tables[0].cells} == {2}
    assert all(
        cell.cell_id.startswith(combined.pages[1].tables[0].table_id)
        for cell in combined.pages[1].tables[0].cells
    )


def test_multi_page_combination_retains_failed_page_warning() -> None:
    """A failed page remains explicit instead of disappearing from a packet."""

    from customs_assistant.batch.ocr_artifacts import combine_layout_artifacts

    model = _require_layout_model()
    first = _validate_model(model, invoice_layout_payload())
    failed_payload = {
        "document_id": "failed-page",
        "provider": "mistral",
        "source": "mistral_ocr",
        "normalized_text": "",
        "pages": [
            {
                "page_number": 2,
                "page_id": "page-2",
                "source_provider": "mistral",
                "extraction_warnings": ["provider_failure"],
            }
        ],
        "extraction_warnings": ["page_2_provider_failure"],
    }
    failed = _validate_model(model, failed_payload)

    combined = combine_layout_artifacts(
        [first, failed],
        source_content=b"synthetic-partial-pdf",
        run_id="run-partial",
    )

    assert [page.page_id for page in combined.pages] == ["page-1", "page-2"]
    assert combined.pages[1].extraction_warnings == ["provider_failure"]
    assert "page_2_provider_failure" in combined.extraction_warnings
    assert combined.layout_capability == "partial"


@pytest.mark.parametrize("retryable", [False, True])
def test_partial_preview_preserves_page_text_and_transient_retry_state(retryable: bool) -> None:
    """Failed-page retry metadata must not erase successful neighboring pages."""

    extractor = DocumentExtractor()
    result = extractor._combine_preview_page_results(
        [
            OcrPageResult(
                page_number=1,
                source="embedded_text",
                text="Readable neighboring page",
            ),
            OcrPageResult(
                page_number=2,
                source="mistral_ocr",
                text="[Page 2 requires manual review.]",
                issues=[OcrPageQualityIssue.PROVIDER_FAILURE],
                debug_metadata={"retryable": retryable},
            ),
        ],
        layout_artifacts=[],
        source_content=b"partial-pdf",
        plan=OcrIntakePlan(file_type="pdf"),
        attempts=1,
        provider_failures=1,
    )

    assert result.success is False
    assert result.retryable is retryable
    assert result.page_texts[0] == "Readable neighboring page"
    assert result.page_results[1].page_number == 2
