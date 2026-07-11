"""Deterministic calibration metrics and promotion gates for document triage."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class _CalibrationModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CalibrationObservation(_CalibrationModel):
    """One held-out confidence/correctness observation."""

    confidence: float = Field(ge=0.0, le=1.0)
    correct: bool


class ReliabilityBin(_CalibrationModel):
    """One stable reliability-curve bin."""

    lower_bound: float
    upper_bound: float
    count: int
    mean_confidence: float
    accuracy: float


def build_reliability_curve(
    observations: list[CalibrationObservation],
    *,
    bin_count: int = 10,
) -> list[ReliabilityBin]:
    """Return non-empty equal-width confidence bins in ascending order."""

    if bin_count <= 0:
        raise ValueError("bin_count must be positive")
    buckets: list[list[CalibrationObservation]] = [[] for _ in range(bin_count)]
    for observation in observations:
        index = min(int(observation.confidence * bin_count), bin_count - 1)
        buckets[index].append(observation)
    result: list[ReliabilityBin] = []
    for index, bucket in enumerate(buckets):
        if not bucket:
            continue
        result.append(
            ReliabilityBin(
                lower_bound=index / bin_count,
                upper_bound=(index + 1) / bin_count,
                count=len(bucket),
                mean_confidence=round(
                    sum(item.confidence for item in bucket) / len(bucket),
                    12,
                ),
                accuracy=sum(item.correct for item in bucket) / len(bucket),
            )
        )
    return result


def expected_calibration_error(
    observations: list[CalibrationObservation],
    *,
    bin_count: int = 10,
) -> float | None:
    """Return weighted absolute accuracy/confidence gap or not-checked."""

    if not observations:
        return None
    bins = build_reliability_curve(observations, bin_count=bin_count)
    return sum((item.count / len(observations)) * abs(item.accuracy - item.mean_confidence) for item in bins)


def validate_family_threshold(
    observations: list[CalibrationObservation],
    *,
    threshold: float,
    minimum_samples: int,
    minimum_precision: float,
) -> float:
    """Validate that an auto-accept threshold is sufficiently sampled and safe."""

    accepted = [item for item in observations if item.confidence >= threshold]
    if len(accepted) < minimum_samples:
        raise ValueError("family threshold is under-sampled")
    precision = sum(item.correct for item in accepted) / len(accepted)
    if precision < minimum_precision:
        raise ValueError("family threshold does not meet minimum precision")
    return precision
