"""Standard confidence explanation contracts."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field

from customs_assistant.core.models import ConfidenceLevel


class ConfidenceSource(StrEnum):
    """Source family behind a confidence label."""

    MODEL = "model"
    DETERMINISTIC = "deterministic"
    MIXED = "mixed"
    REVIEWER = "reviewer"


class ConfidenceExplanation(BaseModel):
    """Calibrated confidence explanation for reviewer-facing surfaces.

    Args:
        domain: Workflow domain that produced the confidence label.
        label: High, medium, or low confidence.
        calibrated_meaning: Stable product meaning for the label.
        downgrade_reasons: Missing or ambiguous facts that lowered confidence.
        source: Whether the score is model, deterministic, mixed, or reviewer-set.
        explanation: Domain-specific explanation text.
    """

    domain: Literal["classification", "origin", "valuation", "batch"]
    label: ConfidenceLevel
    calibrated_meaning: str
    downgrade_reasons: tuple[str, ...] = Field(default_factory=tuple)
    source: ConfidenceSource = ConfidenceSource.MIXED
    explanation: str = ""


def build_confidence_explanation(
    *,
    domain: Literal["classification", "origin", "valuation", "batch"],
    label: ConfidenceLevel | str | None,
    explanation: str = "",
    downgrade_reasons: list[str] | tuple[str, ...] | None = None,
    source: ConfidenceSource | str = ConfidenceSource.MIXED,
) -> ConfidenceExplanation:
    """Build a calibrated confidence explanation.

    Args:
        domain: Workflow domain.
        label: Confidence label to normalize.
        explanation: Domain-specific explanation text.
        downgrade_reasons: Missing or ambiguous facts lowering confidence.
        source: Source family for the confidence label.

    Returns:
        Standard confidence explanation.
    """

    level = _level(label)
    source_value = source if isinstance(source, ConfidenceSource) else ConfidenceSource(source)
    return ConfidenceExplanation(
        domain=domain,
        label=level,
        calibrated_meaning=_meaning(level),
        downgrade_reasons=tuple(_dedupe(downgrade_reasons or ())),
        source=source_value,
        explanation=explanation.strip(),
    )


def _level(value: ConfidenceLevel | str | None) -> ConfidenceLevel:
    if isinstance(value, ConfidenceLevel):
        return value
    try:
        return ConfidenceLevel(str(value or "").lower())
    except ValueError:
        return ConfidenceLevel.LOW


def _meaning(level: ConfidenceLevel) -> str:
    if level is ConfidenceLevel.HIGH:
        return "Evidence is specific, consistent, and sufficient for reviewer confirmation."
    if level is ConfidenceLevel.MEDIUM:
        return "Evidence supports a likely answer, but one or more material facts should be reviewed."
    return "Evidence is incomplete, conflicting, or model-dependent; reviewer confirmation is required."


def _dedupe(values: list[str] | tuple[str, ...]) -> list[str]:
    results: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in results:
            results.append(text)
    return results
