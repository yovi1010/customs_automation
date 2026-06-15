"""Reproduce missing structured batch filing-readiness gate.

This script intentionally targets the batch-level gate that should decide
whether a processed line is declaration-ready. Until production code exposes
``customs_assistant.batch.filing_readiness.evaluate_batch_line_filing_readiness``,
running this script exits non-zero with a REPRODUCED message.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Protocol

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = PROJECT_ROOT / "src"
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from customs_assistant.batch.models import ProcessedLineItem  # noqa: E402
from customs_assistant.core.models import ConfidenceLevel  # noqa: E402


class FilingReadinessEvaluator(Protocol):
    """Callable contract expected from the batch filing readiness module."""

    def __call__(self, item: ProcessedLineItem) -> object:
        """Evaluate one processed batch line for declaration readiness."""


def _load_evaluator() -> FilingReadinessEvaluator:
    """Load the intended production gate.

    Returns:
        Batch line filing readiness evaluator.

    Raises:
        SystemExit: If the gate is not implemented yet.
    """

    try:
        from customs_assistant.batch.filing_readiness import (  # type: ignore[import-not-found]
            evaluate_batch_line_filing_readiness,
        )
    except ImportError as exc:
        raise SystemExit(
            "REPRODUCED: structured batch filing-readiness gate is missing "
            "(expected customs_assistant.batch.filing_readiness."
            "evaluate_batch_line_filing_readiness)."
        ) from exc
    return evaluate_batch_line_filing_readiness


def _ready_line() -> ProcessedLineItem:
    """Return a line whose display fields look filing-ready."""

    return ProcessedLineItem(
        line_number=1,
        description="Portable computer",
        taric_code="8471300000",
        taric_description="Portable automatic data-processing machines",
        classification_candidate_confirmed=True,
        classification_confidence=ConfidenceLevel.HIGH,
        origin_country="VN",
        preference_eligible=False,
        origin_flow_status="non_preferential",
        invoice_value=DecimalSafe.float("1000"),
        currency="EUR",
        customs_value=DecimalSafe.float("1000"),
        duty_rate=0.0,
        duty_amount=0.0,
        valuation_method_used="Method A - Transaction Value",
        valuation_confidence=ConfidenceLevel.HIGH,
    )


class DecimalSafe:
    """Tiny helper to keep fixture numeric intent explicit."""

    @staticmethod
    def float(value: str) -> float:
        """Convert a numeric string to float for ProcessedLineItem fields."""

        return float(value)


def _set_structured_field(item: ProcessedLineItem, field_name: str, value: object) -> None:
    """Attach expected future structured fields without changing production models."""

    object.__setattr__(item, field_name, value)


def _ready_flag(readiness: object) -> bool:
    """Read the boolean filing-ready flag from the result."""

    for field_name in ("is_declaration_ready", "declaration_ready", "can_file", "ready"):
        if hasattr(readiness, field_name):
            return bool(getattr(readiness, field_name))
    if isinstance(readiness, dict):
        for field_name in ("is_declaration_ready", "declaration_ready", "can_file", "ready"):
            if field_name in readiness:
                return bool(readiness[field_name])
    raise AssertionError("readiness result must expose a structured ready flag")


def _status_value(readiness: object) -> str:
    """Read the filing readiness status value."""

    status = readiness.get("status") if isinstance(readiness, dict) else getattr(readiness, "status", None)
    if hasattr(status, "value"):
        return str(status.value)
    return str(status)


def _blocker_keys(readiness: object) -> set[str]:
    """Return structured blocker field keys from a readiness result."""

    raw_blockers = readiness.get("blockers", []) if isinstance(readiness, dict) else getattr(readiness, "blockers", [])
    keys: set[str] = set()
    for blocker in raw_blockers:
        if isinstance(blocker, dict):
            key = blocker.get("field_key") or blocker.get("key")
        else:
            key = getattr(blocker, "field_key", None) or getattr(blocker, "key", None)
        if key:
            keys.add(str(key))
    return keys


def _assert_ready(readiness: object) -> None:
    """Assert a readiness result is filing-ready."""

    if not _ready_flag(readiness):
        raise AssertionError(f"expected filing-ready result, got blockers={_blocker_keys(readiness)}")
    if _status_value(readiness) != "filing_ready":
        raise AssertionError(f"expected filing_ready status, got {_status_value(readiness)}")


def _assert_not_ready(readiness: object, expected_key: str) -> None:
    """Assert a readiness result is blocked by a specific structured key."""

    if _ready_flag(readiness):
        raise AssertionError("line was marked declaration-ready despite a structured blocker")
    if _status_value(readiness) == "filing_ready":
        raise AssertionError("filing_ready status was returned despite a structured blocker")
    if expected_key not in _blocker_keys(readiness):
        raise AssertionError(
            f"expected blocker {expected_key!r}, got {sorted(_blocker_keys(readiness))}"
        )


def main() -> None:
    """Run all reproduction scenarios."""

    evaluate = _load_evaluator()

    valuation_blocked = _ready_line()
    _set_structured_field(valuation_blocked, "valuation_finality", "requires_input")
    _assert_not_ready(evaluate(valuation_blocked), "valuation.finality")

    origin_blocked = _ready_line()
    _set_structured_field(origin_blocked, "origin_status", "unsupported_rule")
    _set_structured_field(origin_blocked, "origin_finality", "requires_review")
    origin_blocked.missing_information.append("manual legal review of unsupported PSR text")
    _assert_not_ready(evaluate(origin_blocked), "origin.finality")

    regulatory_blocked = _ready_line()
    regulatory_blocked.regulatory_measure_type_ids = [552]
    regulatory_blocked.regulatory_warnings = ["anti-dumping measure type 552"]
    _assert_not_ready(evaluate(regulatory_blocked), "regulatory.review")

    classification_blocked = _ready_line()
    classification_blocked.classification_candidate_confirmed = False
    _assert_not_ready(evaluate(classification_blocked), "classification.confirmation")

    ready = _ready_line()
    _set_structured_field(ready, "valuation_finality", "final")
    _set_structured_field(ready, "origin_finality", "final")
    _assert_ready(evaluate(ready))

    clarification_only = _ready_line()
    clarification_only.clarification_needed = "Reviewer note retained from an earlier UI step."
    _set_structured_field(clarification_only, "valuation_finality", "final")
    _set_structured_field(clarification_only, "origin_finality", "final")
    _assert_ready(evaluate(clarification_only))

    print("PASS: structured batch filing-readiness gate enforces finality and blockers")


if __name__ == "__main__":
    main()
