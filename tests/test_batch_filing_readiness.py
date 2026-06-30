"""Expected contract for strict batch filing-readiness gates."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from customs_assistant.batch.filing_readiness import evaluate_batch_line_filing_readiness
from customs_assistant.batch.models import BatchReviewerOverrideRecord, ProcessedLineItem
from customs_assistant.core.models import ConfidenceLevel


def _ready_line() -> ProcessedLineItem:
    """Return a processed line whose display fields look declaration-ready.

    Returns:
        Batch line with apparent classification, origin, and valuation outputs.
    """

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
        invoice_value=1000.0,
        currency="EUR",
        customs_value=1000.0,
        duty_rate=0.0,
        duty_amount=0.0,
        valuation_method_used="Method A - Transaction Value",
        valuation_confidence=ConfidenceLevel.HIGH,
    )


def _set_structured_field(item: ProcessedLineItem, field_name: str, value: object) -> None:
    """Attach expected future structured fields without production model edits.

    Args:
        item: Batch line under test.
        field_name: Expected future field name.
        value: Value to expose via ``getattr``.

    Returns:
        None.
    """

    object.__setattr__(item, field_name, value)


def _evaluate(item: ProcessedLineItem) -> object:
    """Evaluate filing readiness through the intended production API.

    Args:
        item: Batch line under test.

    Returns:
        Structured filing-readiness result.

    Raises:
        AssertionError: If the readiness result shape is invalid.
    """

    return evaluate_batch_line_filing_readiness(item)


def _ready_flag(readiness: object) -> bool:
    """Return the filing-ready boolean from a Pydantic model or dict."""

    for field_name in ("is_declaration_ready", "declaration_ready", "can_file", "ready"):
        if hasattr(readiness, field_name):
            return bool(getattr(readiness, field_name))
    if isinstance(readiness, dict):
        for field_name in ("is_declaration_ready", "declaration_ready", "can_file", "ready"):
            if field_name in readiness:
                return bool(readiness[field_name])
    raise AssertionError("readiness result must expose a structured ready flag")


def _status_value(readiness: object) -> str:
    """Return the readiness status value from a model or dict."""

    status = readiness.get("status") if isinstance(readiness, dict) else getattr(readiness, "status", None)
    if hasattr(status, "value"):
        return str(status.value)
    return str(status)


def _blocker_keys(readiness: object) -> set[str]:
    """Return structured blocker keys from a readiness result."""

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


def _blocking_reasons(readiness: object) -> list[str]:
    """Return flattened structured blocker reasons from a readiness result."""

    if isinstance(readiness, dict):
        return [str(value) for value in readiness.get("blocking_reasons", [])]
    return [str(value) for value in getattr(readiness, "blocking_reasons", [])]


def _required_evidence(readiness: object) -> list[str]:
    """Return flattened structured required evidence from a readiness result."""

    if isinstance(readiness, dict):
        return [str(value) for value in readiness.get("required_evidence", [])]
    return [str(value) for value in getattr(readiness, "required_evidence", [])]


def _assert_not_declaration_ready(readiness: object, expected_blocker: str) -> None:
    """Assert a line is not declaration-ready for a structured reason."""

    assert _ready_flag(readiness) is False
    assert _status_value(readiness) != "filing_ready"
    assert expected_blocker in _blocker_keys(readiness)


def _assert_declaration_ready(readiness: object) -> None:
    """Assert a line is declaration-ready with no structured blockers."""

    assert _ready_flag(readiness) is True
    assert _status_value(readiness) == "filing_ready"
    assert _blocker_keys(readiness) == set()


def test_valuation_requires_input_finality_blocks_batch_filing_readiness() -> None:
    """Valuation finality, not display amounts, controls valuation readiness."""

    item = _ready_line()
    _set_structured_field(item, "valuation_finality", "requires_input")

    _assert_not_declaration_ready(_evaluate(item), "valuation.finality")


def test_fca_fallback_insurance_blocks_batch_filing_readiness_until_reviewed() -> None:
    """Fallback FCA insurance is not confirmed document evidence for filing."""

    item = _ready_line()
    item.incoterm = "FCA"
    item.valuation_cascade_review = {
        "selected_method_code": "A",
        "selected_method": "Transaction value",
        "incoterm": {"incoterm": "FCA", "review_required": True},
        "additions": [
            {
                "key": "transport_to_border",
                "label": "Transport to EU border",
                "category": "addition",
                "article": "UCC Art. 71(1)(e)",
                "amount": Decimal("0"),
                "currency": "EUR",
                "status": "missing",
                "source": "missing",
                "source_state": "missing",
            },
            {
                "key": "insurance",
                "label": "Insurance to EU border",
                "category": "addition",
                "article": "UCC Art. 71(1)(e)",
                "amount": Decimal("62.10"),
                "currency": "EUR",
                "status": "needs_review",
                "source": "estimate",
                "source_state": "fallback_estimate",
            },
        ],
    }

    readiness = _evaluate(item)

    _assert_not_declaration_ready(readiness, "valuation.finality")
    assert any("Transport to EU border" in reason for reason in _blocking_reasons(readiness))
    assert any("Insurance to EU border" in reason for reason in _blocking_reasons(readiness))
    assert "valuation_fca_freight_insurance_review" in _required_evidence(readiness)


def test_origin_unsupported_rule_blocks_batch_filing_readiness() -> None:
    """Unsupported PSRs and manual legal review block declaration readiness."""

    item = _ready_line()
    _set_structured_field(item, "origin_status", "unsupported_rule")
    _set_structured_field(item, "origin_finality", "requires_review")
    item.missing_information.append("manual legal review of unsupported PSR text")

    readiness = _evaluate(item)

    _assert_not_declaration_ready(readiness, "origin.finality")
    assert "manual legal review of unsupported PSR text" in _required_evidence(readiness)
    assert any(
        "manual legal review" in reason.casefold()
        for reason in _blocking_reasons(readiness)
    )


def test_origin_unsupported_psr_reviewer_override_clears_batch_filing_blocker() -> None:
    """Audited manual legal review can clear an unsupported-PSR filing blocker."""

    item = _ready_line()
    item.origin_decision_id = "origin-decision-unsupported-psr-001"
    _set_structured_field(item, "origin_status", "unsupported_rule")
    _set_structured_field(item, "origin_finality", "final")
    item.origin_override_records.append(
        BatchReviewerOverrideRecord(
            override_id="origin-override-unsupported-psr-001",
            field_path="origin.unsupported_psr_manual_legal_review",
            old_value="unsupported_rule",
            new_value="manual_legal_review_complete",
            reviewer_identity="legal-reviewer@example.test",
            recorded_at=datetime(2026, 6, 15, 12, 0, tzinfo=UTC),
            reason=(
                "Manual legal review completed for unsupported appendix condition 7 "
                "PSR and approved filing use on this line."
            ),
            recalculation_status="completed",
        )
    )

    _assert_declaration_ready(_evaluate(item))


def test_missing_regulatory_review_fields_block_batch_filing_readiness() -> None:
    """Structured TARIC regulatory review fields must be complete before filing."""

    item = _ready_line()
    item.regulatory_measure_type_ids = [552]
    item.regulatory_warnings = ["anti-dumping measure type 552"]

    assert item.missing_regulatory_review_fields()
    _assert_not_declaration_ready(_evaluate(item), "regulatory.review")


def test_unconfirmed_classification_blocks_batch_filing_readiness() -> None:
    """Final classification candidate confirmation is a structured filing gate."""

    item = _ready_line()
    item.classification_candidate_confirmed = False

    assert item.missing_classification_confirmation()
    _assert_not_declaration_ready(_evaluate(item), "classification.confirmation")


def test_all_domains_final_and_no_missing_review_fields_is_batch_filing_ready() -> None:
    """A line is filing-ready only when all structured domain gates are clear."""

    item = _ready_line()
    _set_structured_field(item, "valuation_finality", "final")
    _set_structured_field(item, "origin_finality", "final")

    assert item.classification_confirmation_complete()
    assert item.regulatory_review_complete()
    _assert_declaration_ready(_evaluate(item))


def test_clarification_needed_alone_is_not_the_batch_filing_gate() -> None:
    """Legacy clarification text alone must not block otherwise final lines."""

    item = _ready_line()
    item.clarification_needed = "Reviewer note retained from an earlier UI step."
    _set_structured_field(item, "valuation_finality", "final")
    _set_structured_field(item, "origin_finality", "final")

    assert item.classification_confirmation_complete()
    assert item.regulatory_review_complete()
    _assert_declaration_ready(_evaluate(item))
