"""Tests for immutable, content-addressed document observations."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from customs_assistant.core.observations import (
    ExtractionSourceRowIdentity,
    Observation,
    ObservationDerivation,
    ObservationSource,
    build_extraction_candidate_id,
    build_extraction_observation_id,
    build_extraction_source_row_id,
)


def _source(**overrides: object) -> ObservationSource:
    values: dict[str, object] = {
        "artifact_id": "artifact-1",
        "artifact_sha256": "a" * 64,
        "document_id": "doc-1",
        "page_id": "page-1",
        "page_number": 1,
        "token_ids": ["tok-1"],
        "character_span": (0, 6),
        "source_text_length": 10,
        "polygon": ((0.1, 0.2), (0.5, 0.2), (0.5, 0.3), (0.1, 0.3)),
    }
    values.update(overrides)
    return ObservationSource.model_validate(values)


def test_observation_id_and_hash_are_deterministic_and_immutable() -> None:
    created_at = datetime(2026, 7, 11, tzinfo=UTC)
    first = Observation.create(
        source=_source(),
        field_key="invoice.currency",
        raw_value=" EUR ",
        normalized_value="EUR",
        confidence="0.98",
        extractor="invoice_fields",
        extractor_version="2.1.0",
        config_sha256="b" * 64,
        created_at=created_at,
    )
    second = Observation.create(
        source=_source(),
        field_key="invoice.currency",
        raw_value=" EUR ",
        normalized_value="EUR",
        confidence="0.98",
        extractor="invoice_fields",
        extractor_version="2.1.0",
        config_sha256="b" * 64,
        created_at=created_at,
    )

    assert first.observation_id == second.observation_id
    assert first.content_sha256 == second.content_sha256
    assert first.model_dump(mode="json") == second.model_dump(mode="json")
    with pytest.raises(ValidationError):
        first.raw_value = "USD"  # type: ignore[misc]


def test_source_rejects_out_of_bounds_span_and_geometry() -> None:
    with pytest.raises(ValidationError, match="character_span"):
        _source(character_span=(4, 11))
    with pytest.raises(ValidationError, match="polygon"):
        _source(polygon=((0.1, 0.2), (1.1, 0.2), (0.5, 0.3)))


def test_derivation_and_supersession_are_explicit() -> None:
    derivation = ObservationDerivation(
        parent_observation_ids=["obs-parent"],
        operation="locale_decimal_normalization",
        version="1.0.0",
    )
    observation = Observation.create(
        source=_source(),
        field_key="invoice.total",
        raw_value="1.234,56",
        normalized_value="1234.56",
        confidence="0.90",
        extractor="number_parser",
        extractor_version="1.0.0",
        config_sha256="c" * 64,
        derivation=derivation,
        superseded_by="obs-reviewed-correction",
    )

    assert observation.derivation == derivation
    assert observation.superseded_by == "obs-reviewed-correction"


def _extraction_row_identity(**overrides: object) -> ExtractionSourceRowIdentity:
    values: dict[str, object] = {
        "document_id": "doc-1",
        "segment_id": "seg-1",
        "page_id": "page-2",
        "page_number": 2,
        "table_id": "table-1",
        "row_number": 7,
        "line_number": 19,
    }
    values.update(overrides)
    return ExtractionSourceRowIdentity.model_validate(values)


def test_extraction_row_ids_are_deterministic_source_identities() -> None:
    first = _extraction_row_identity()
    repeated = _extraction_row_identity()

    assert build_extraction_source_row_id(first) == build_extraction_source_row_id(repeated)
    assert build_extraction_observation_id(first) == build_extraction_observation_id(repeated)
    assert build_extraction_candidate_id(
        first,
        candidate_kind="goods_line",
    ) == build_extraction_candidate_id(
        repeated,
        candidate_kind="goods_line",
    )


def test_extraction_row_ids_change_with_physical_row_identity() -> None:
    first = _extraction_row_identity(row_number=7, line_number=19)
    next_row = _extraction_row_identity(row_number=8, line_number=20)

    assert build_extraction_source_row_id(first) != build_extraction_source_row_id(next_row)
    assert build_extraction_observation_id(first) != build_extraction_observation_id(next_row)
    assert build_extraction_candidate_id(
        first,
        candidate_kind="goods_line",
    ) != build_extraction_candidate_id(
        next_row,
        candidate_kind="goods_line",
    )


def test_extraction_row_identity_rejects_unknown_source_position() -> None:
    with pytest.raises(ValidationError, match="stable row position"):
        ExtractionSourceRowIdentity(document_id="doc-1")
