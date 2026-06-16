from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TypeAlias

import pytest

from customs_assistant.batch.ocr import DocumentExtractor, OcrResult
from customs_assistant.batch.ocr_quality import (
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
