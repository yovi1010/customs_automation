"""Calibration and threshold gates for page-first document triage."""

from __future__ import annotations

import pytest

from customs_assistant.batch.document_intelligence.calibration import (
    CalibrationObservation,
    build_reliability_curve,
    expected_calibration_error,
    validate_family_threshold,
)


def test_reliability_curve_and_expected_calibration_error() -> None:
    observations = [
        CalibrationObservation(confidence=0.9, correct=True),
        CalibrationObservation(confidence=0.8, correct=True),
        CalibrationObservation(confidence=0.7, correct=False),
        CalibrationObservation(confidence=0.2, correct=False),
    ]

    bins = build_reliability_curve(observations, bin_count=2)
    assert [(item.count, item.mean_confidence, item.accuracy) for item in bins] == [
        (1, 0.2, 0.0),
        (3, 0.8, pytest.approx(2 / 3)),
    ]
    assert expected_calibration_error(observations, bin_count=2) == pytest.approx(0.15)


def test_threshold_rejects_under_sampled_or_low_precision_family() -> None:
    with pytest.raises(ValueError, match="under-sampled"):
        validate_family_threshold(
            [CalibrationObservation(confidence=0.95, correct=True)],
            threshold=0.9,
            minimum_samples=2,
            minimum_precision=0.95,
        )


def test_supporting_document_family_threshold_requires_held_out_precision() -> None:
    """Supporting-family auto-routing uses the same sampled precision gate."""

    observations = [
        CalibrationObservation(confidence=0.91, correct=True),
        CalibrationObservation(confidence=0.89, correct=True),
        CalibrationObservation(confidence=0.70, correct=False),
    ]

    assert validate_family_threshold(
        observations,
        threshold=0.85,
        minimum_samples=2,
        minimum_precision=1.0,
    ) == 1.0

    with pytest.raises(ValueError, match="precision"):
        validate_family_threshold(
            [
                CalibrationObservation(confidence=0.95, correct=True),
                CalibrationObservation(confidence=0.94, correct=False),
            ],
            threshold=0.9,
            minimum_samples=2,
            minimum_precision=0.95,
        )
