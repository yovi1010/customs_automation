"""Tests for separating machine candidates from reviewed facts."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from customs_assistant.core.observations import (
    Observation,
    ObservationCandidate,
    ObservationSource,
    ReviewedObservationFact,
)


def _observation() -> Observation:
    return Observation.create(
        source=ObservationSource(
            artifact_id="artifact-1",
            artifact_sha256="a" * 64,
            document_id="doc-1",
            page_id="page-1",
            page_number=1,
            character_span=(0, 3),
            source_text_length=3,
        ),
        field_key="invoice.currency",
        raw_value="EUR",
        normalized_value="EUR",
        confidence="0.9",
        extractor="invoice_fields",
        extractor_version="1.0.0",
        config_sha256="b" * 64,
    )


def test_machine_candidate_does_not_mutate_source_observation() -> None:
    source = _observation()
    candidate = ObservationCandidate(
        candidate_id="candidate-1",
        field_key="invoice.currency",
        proposed_value="USD",
        observation_ids=[source.observation_id],
        confidence="0.6",
    )

    assert source.normalized_value == "EUR"
    assert candidate.proposed_value == "USD"


def test_reviewed_fact_must_cite_known_observation() -> None:
    source = _observation()
    fact = ReviewedObservationFact.promote(
        fact_id="fact-1",
        field_key="invoice.currency",
        value="EUR",
        observation_ids=[source.observation_id],
        observations=[source],
        reviewer_command_id="command-1",
    )

    assert fact.observation_ids == (source.observation_id,)
    with pytest.raises(ValidationError, match="unknown observation"):
        ReviewedObservationFact.promote(
            fact_id="fact-2",
            field_key="invoice.currency",
            value="EUR",
            observation_ids=["obs-unknown"],
            observations=[source],
            reviewer_command_id="command-2",
        )
