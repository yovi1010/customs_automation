"""Acceptance tests for the authoritative invoice coverage evaluator."""

from __future__ import annotations

from decimal import Decimal, localcontext

import pytest

from customs_assistant.batch.document_intelligence.extraction_coverage import (
    evaluate_invoice_line_coverage,
)
from customs_assistant.batch.document_intelligence.models import (
    DETERMINISTIC_ROW_DISPOSITION_PROOF_VERSION,
    ExtractionRowInventoryItem,
    ExtractionRunStatus,
    FieldValueOrigin,
    FieldVerificationVerdict,
    GoodsLineCandidate,
    InvoiceCoverageAmountSource,
    InvoiceCoverageEvaluationInput,
    InvoiceCoverageEvaluationResult,
    InvoiceLineCandidateAlternative,
    InvoiceLineExtractionState,
    stamp_goods_candidate_source_identity,
)
from customs_assistant.core.models import EvidenceProvenance
from customs_assistant.core.observations import (
    ExactCustomsNumber,
    ExtractionSourceRowIdentity,
    build_extraction_observation_id,
    build_extraction_source_row_id,
)

_DOCUMENT_ID = "document-set8-coverage"
_SEGMENT_ID = "segment-set8-invoice"
_TABLE_ID = "table-set8-lines"


def _exact(value: str, *, currency: str | None = None) -> ExactCustomsNumber:
    """Return an exact source number for deterministic arithmetic."""

    return ExactCustomsNumber.parse(value, locale="en", currency=currency)


def _identity(row_number: int) -> ExtractionSourceRowIdentity:
    """Return the stable physical identity for one synthetic SET_8 row."""

    return ExtractionSourceRowIdentity(
        document_id=_DOCUMENT_ID,
        segment_id=_SEGMENT_ID,
        page_id="page-1",
        page_number=1,
        table_id=_TABLE_ID,
        row_number=row_number,
        line_number=row_number + 10,
    )


def _candidate(
    *,
    row_number: int,
    description: str,
    quantity: str,
    value: str,
    unit_price: str | None,
    currency: str = "USD",
) -> tuple[GoodsLineCandidate, ExtractionRowInventoryItem]:
    """Return one exact, source-anchored candidate and its inventory row."""

    identity = _identity(row_number)
    excerpt = " | ".join(
        part
        for part in (
            description,
            f"{quantity} MT",
            f"{unit_price} {currency}/MT" if unit_price is not None else "",
            f"{value} {currency}",
        )
        if part
    )
    candidate = GoodsLineCandidate(
        description=description,
        quantity=float(Decimal(quantity)),
        exact_quantity=_exact(quantity),
        unit="MT",
        unit_price=(float(Decimal(unit_price)) if unit_price is not None else None),
        exact_unit_price=(_exact(unit_price, currency=currency) if unit_price is not None else None),
        value=float(Decimal(value)),
        exact_value=_exact(value, currency=currency),
        currency=currency,
        provenance=[
            EvidenceProvenance(
                source_document="SET_8_synthetic_invoice.pdf",
                source_document_id=_DOCUMENT_ID,
                source_segment_id=_SEGMENT_ID,
                source_type="synthetic_layout",
                page_id="page-1",
                page_number=1,
                table_id=_TABLE_ID,
                row_number=row_number,
                line_number=row_number + 10,
                excerpt=excerpt,
            )
        ],
    )
    inventory = stamp_goods_candidate_source_identity(
        candidate,
        document_id=_DOCUMENT_ID,
        segment_id=_SEGMENT_ID,
        source_sequence=row_number,
        force_recompute=True,
    )
    assert inventory is not None
    assert candidate.candidate_id
    assert candidate.observation_ids == [build_extraction_observation_id(identity)]
    return candidate, inventory


def _non_goods_inventory(
    *,
    row_number: int,
    disposition: str = "excluded",
    reason_code: str,
    proven: bool = True,
) -> ExtractionRowInventoryItem:
    """Return a source row deliberately not promoted as invoice goods."""

    identity = _identity(row_number)
    return ExtractionRowInventoryItem(
        source_row_id=build_extraction_source_row_id(identity),
        source_sequence=row_number,
        candidate_ids=(),
        source_observation_ids=(build_extraction_observation_id(identity),),
        disposition=disposition,
        reason_codes=(reason_code,),
        disposition_proof_origin=("deterministic_source_semantics" if proven and disposition == "excluded" else None),
        disposition_proof_version=(
            DETERMINISTIC_ROW_DISPOSITION_PROOF_VERSION if proven and disposition == "excluded" else ""
        ),
    )


def _set8_input(
    *,
    first_value: str = "10773.00",
    declared_total: str = "41859.00",
    declared_subtotal: str = "41859.00",
    first_unit_price: str | None = "810.00",
    include_unresolved_row: bool = False,
    reverse_inputs: bool = False,
    currency: str = "USD",
) -> InvoiceCoverageEvaluationInput:
    """Return the exact two-row SET_8 coverage input."""

    first, first_inventory = _candidate(
        row_number=2,
        description="phosphoric acid 85 pct",
        quantity="13.3",
        unit_price=first_unit_price,
        value=first_value,
        currency=currency,
    )
    second, second_inventory = _candidate(
        row_number=3,
        description="phosphoric acid 85 pct",
        quantity="39.6",
        unit_price="785.00",
        value="31086.00",
        currency=currency,
    )
    inventory = [
        _non_goods_inventory(
            row_number=1,
            reason_code="table_header",
        ),
        first_inventory,
        second_inventory,
        _non_goods_inventory(
            row_number=4,
            reason_code="repeated_table_header",
        ),
    ]
    if include_unresolved_row:
        inventory.append(
            _non_goods_inventory(
                row_number=5,
                disposition="unresolved",
                reason_code="row_content_ambiguous",
            )
        )
    inventory.append(
        _non_goods_inventory(
            row_number=6 if include_unresolved_row else 5,
            reason_code="subtotal_row",
        )
    )
    candidates = [first, second]
    if reverse_inputs:
        candidates.reverse()
        inventory.reverse()
    return InvoiceCoverageEvaluationInput(
        document_id=_DOCUMENT_ID,
        segment_id=_SEGMENT_ID,
        candidates=tuple(candidates),
        row_inventory=tuple(inventory),
        candidate_alternatives=(),
        invoice_signal_count=5,
        source_table_count=1,
        declared_total=_exact(declared_total, currency=currency),
        declared_subtotal=_exact(declared_subtotal, currency=currency),
        transaction_currency=currency,
        explicit_currency_conversion=False,
        allow_negative_rows=False,
        required_line_fields=("description", "line_value", "currency"),
        material_line_fields=("description", "line_value"),
        prior_gap_codes=(),
        cross_document_warning_codes=(),
        legacy_coverage=None,
        legacy_coverage_invariants_passed=False,
    )


def _issue(result: InvoiceCoverageEvaluationResult, code: str):
    """Return the one stable coverage issue with ``code``."""

    matches = [issue for issue in result.coverage.issues if issue.code == code]
    assert len(matches) == 1
    return matches[0]


def test_exact_set8_rows_pass_every_coverage_invariant() -> None:
    """Exact source rows and total form a complete authoritative extraction."""

    coverage_input = _set8_input()

    result = evaluate_invoice_line_coverage(coverage_input)

    assert result.coverage.line_state is InvoiceLineExtractionState.COMPLETE
    assert result.coverage.status.value == "complete"
    assert result.coverage_invariants_passed is True
    assert result.coverage.issues == ()
    assert result.coverage.source_row_signal_count == 5
    assert result.coverage.candidate_row_count == 2
    assert result.coverage.accepted_row_count == 2
    assert result.coverage.quantity_price_checks_passed is True
    assert result.coverage.line_total_check_passed is True
    assert result.coverage.currency_check_passed is True
    assert [candidate.exact_value.value for candidate in result.candidates] == [
        Decimal("10773.00"),
        Decimal("31086.00"),
    ]


def test_one_cent_row_variation_fails_with_row_field_and_source_references() -> None:
    """A one-cent row error cannot pass an exact quantity-price equation."""

    result = evaluate_invoice_line_coverage(_set8_input(first_value="10773.01"))
    first = result.candidates[0]
    issue = _issue(result, "quantity_price_reconciliation_failed")

    assert result.coverage_invariants_passed is False
    assert result.coverage.line_state is not InvoiceLineExtractionState.COMPLETE
    assert result.coverage.quantity_price_checks_passed is False
    assert issue.affected_candidate_ids == (first.candidate_id,)
    assert issue.field_keys == (f"line_items[{first.candidate_id}].line_value",)
    assert issue.source_observation_ids == tuple(first.observation_ids)
    assert issue.suggested_action.strip()


def test_one_cent_invoice_total_variation_fails_with_total_and_row_references() -> None:
    """A one-cent total difference is not hidden by a tolerance boundary."""

    result = evaluate_invoice_line_coverage(_set8_input(declared_total="41859.01"))
    issue = _issue(result, "invoice_total_unreconciled")
    expected_ids = tuple(sorted(candidate.candidate_id for candidate in result.candidates))
    expected_observations = tuple(
        sorted(observation_id for candidate in result.candidates for observation_id in candidate.observation_ids)
    )

    assert result.coverage_invariants_passed is False
    assert result.coverage.line_total_check_passed is False
    assert issue.affected_candidate_ids == expected_ids
    assert issue.field_keys == ("invoice.total_amount",)
    assert issue.source_observation_ids == expected_observations
    assert issue.suggested_action.strip()


def test_invoice_total_issue_retains_amount_source_lineage() -> None:
    """A total mismatch cites both row evidence and the printed total row."""

    total_identity = _identity(9)
    total_observation_id = build_extraction_observation_id(total_identity)
    amount_source = InvoiceCoverageAmountSource(
        amount_field="declared_total",
        source_identities=(total_identity,),
        observation_ids=(total_observation_id,),
    )
    coverage_input = _set8_input(declared_total="41859.01").model_copy(
        update={"amount_sources": (amount_source,)},
        deep=True,
    )

    result = evaluate_invoice_line_coverage(coverage_input)
    issue = _issue(result, "invoice_total_unreconciled")

    assert issue.source_row_ids == (build_extraction_source_row_id(total_identity),)
    assert total_observation_id in issue.source_observation_ids
    assert set(observation_id for candidate in result.candidates for observation_id in candidate.observation_ids) < set(
        issue.source_observation_ids
    )
    assert total_observation_id in result.coverage.input_observation_ids
    assert coverage_input.content_sha256 != _set8_input(declared_total="41859.01").content_sha256
    second_identity = _identity(10)
    forward_source = InvoiceCoverageAmountSource(
        amount_field="declared_total",
        source_identities=(total_identity, second_identity),
        observation_ids=(
            total_observation_id,
            build_extraction_observation_id(second_identity),
        ),
    )
    reversed_source = InvoiceCoverageAmountSource(
        amount_field="declared_total",
        source_identities=tuple(reversed(forward_source.source_identities)),
        observation_ids=tuple(reversed(forward_source.observation_ids)),
    )
    assert (
        coverage_input.model_copy(
            update={"amount_sources": (forward_source,)},
            deep=True,
        ).content_sha256
        == coverage_input.model_copy(
            update={"amount_sources": (reversed_source,)},
            deep=True,
        ).content_sha256
    )


def test_generic_adjustment_gap_cites_every_available_adjustment_source() -> None:
    """A generic replay gap points to all positioned adjustment evidence."""

    discount_identity = _identity(9)
    freight_identity = _identity(10)
    amount_sources = tuple(
        InvoiceCoverageAmountSource(
            amount_field=amount_field,
            source_identities=(identity,),
            observation_ids=(build_extraction_observation_id(identity),),
        )
        for amount_field, identity in (
            ("discount_amount", discount_identity),
            ("freight_amount", freight_identity),
        )
    )
    coverage_input = _set8_input().model_copy(
        update={
            "amount_sources": amount_sources,
            "prior_gap_codes": ("invoice_total_adjustment_currency_unsupported",),
        },
        deep=True,
    )

    result = evaluate_invoice_line_coverage(coverage_input)
    issue = _issue(
        result,
        "invoice_total_adjustment_currency_unsupported",
    )

    assert set(issue.field_keys) == {
        "invoice.discount_amount",
        "invoice.credit_amount",
        "invoice.tax_amount",
        "valuation.freight_amount",
        "valuation.insurance_amount",
    }
    assert set(issue.source_row_ids) == {
        build_extraction_source_row_id(discount_identity),
        build_extraction_source_row_id(freight_identity),
    }
    assert set(issue.source_observation_ids) == {
        build_extraction_observation_id(discount_identity),
        build_extraction_observation_id(freight_identity),
    }


@pytest.mark.parametrize(
    ("field_name", "quantity", "unit_price"),
    [
        ("quantity", "-13.3", "810.00"),
        ("unit_price", "13.3", "-810.00"),
    ],
)
def test_credit_policy_never_allows_negative_quantity_or_unit_price(
    field_name: str,
    quantity: str,
    unit_price: str,
) -> None:
    """Negative-row authorization applies only to a credit line value."""

    coverage_input = _set8_input()
    first = coverage_input.candidates[0].model_copy(
        update={
            "quantity": float(Decimal(quantity)),
            "exact_quantity": _exact(quantity),
            "unit_price": float(Decimal(unit_price)),
            "exact_unit_price": _exact(unit_price, currency="USD"),
            "value": -10773.0,
            "exact_value": _exact("-10773.00", currency="USD"),
        },
        deep=True,
    )
    coverage_input = coverage_input.model_copy(
        update={
            "candidates": (first, coverage_input.candidates[1]),
            "declared_total": _exact("20313.00", currency="USD"),
            "declared_subtotal": _exact("20313.00", currency="USD"),
            "allow_negative_rows": True,
        },
        deep=True,
    )

    result = evaluate_invoice_line_coverage(coverage_input)
    issue = _issue(result, "negative_invoice_row_not_allowed")

    assert result.coverage.line_state is InvoiceLineExtractionState.BLOCKED
    assert issue.affected_candidate_ids == (first.candidate_id,)
    assert issue.field_keys == (f"line_items[{first.candidate_id}].{field_name}",)


def test_zero_rows_with_invoice_table_and_amount_signals_is_blocked() -> None:
    """A readable invoice shell cannot claim success after yielding no rows."""

    coverage_input = InvoiceCoverageEvaluationInput(
        document_id=_DOCUMENT_ID,
        segment_id=_SEGMENT_ID,
        candidates=(),
        row_inventory=(
            _non_goods_inventory(row_number=1, reason_code="table_header"),
            _non_goods_inventory(row_number=2, reason_code="subtotal_row"),
        ),
        candidate_alternatives=(),
        invoice_signal_count=4,
        source_table_count=1,
        declared_total=_exact("41859.00", currency="USD"),
        declared_subtotal=_exact("41859.00", currency="USD"),
        transaction_currency="USD",
        explicit_currency_conversion=False,
        allow_negative_rows=False,
        required_line_fields=("description", "line_value", "currency"),
        material_line_fields=("description", "line_value"),
        prior_gap_codes=(),
        cross_document_warning_codes=(),
        legacy_coverage=None,
        legacy_coverage_invariants_passed=False,
    )

    result = evaluate_invoice_line_coverage(coverage_input)
    issue = _issue(result, "invoice_rows_missing")

    assert result.coverage.line_state is InvoiceLineExtractionState.BLOCKED
    assert result.coverage.status.value == "blocked"
    assert result.coverage_invariants_passed is False
    assert result.candidates == ()
    assert issue.affected_candidate_ids == ()
    assert issue.source_observation_ids
    assert issue.suggested_action.strip()


def test_missing_unit_price_is_calculated_but_requires_review() -> None:
    """Only printed quantity and line value may create a calculated unit price."""

    result = evaluate_invoice_line_coverage(_set8_input(first_unit_price=None))
    first = result.candidates[0]
    issue = _issue(result, "unit_price_calculated_requires_confirmation")

    assert first.unit_price == 810.0
    assert first.exact_unit_price is not None
    assert first.exact_unit_price.value == Decimal("810.0")
    assert first.unit_price_origin is FieldValueOrigin.CALCULATED
    assert first.requires_confirmation is True
    decision = next(
        decision
        for decision in result.coverage.field_decisions
        if decision.field_key == f"line_items[{first.candidate_id}].unit_price"
    )
    assert decision.origin is FieldValueOrigin.CALCULATED
    assert decision.value_present is True
    assert decision.requires_confirmation is True
    assert decision.observation_ids == tuple(first.observation_ids)
    assert result.coverage.line_state is InvoiceLineExtractionState.AMBIGUOUS_NEEDS_REVIEW
    assert result.coverage_invariants_passed is False
    assert issue.affected_candidate_ids == (first.candidate_id,)
    assert issue.field_keys == (f"line_items[{first.candidate_id}].unit_price",)
    assert issue.source_observation_ids == tuple(first.observation_ids)
    assert issue.suggested_action.strip()
    assert not any(key == f"line_items[{first.candidate_id}].unit_price" for key in result.not_found_keys)


def test_imprecise_source_numbers_do_not_create_a_calculated_unit_price() -> None:
    """Legacy-float evidence cannot be relabelled as an exact calculation."""

    coverage_input = _set8_input(first_unit_price=None)
    first = coverage_input.candidates[0].model_copy(
        update={
            "exact_quantity": ExactCustomsNumber.from_legacy_float(
                13.3,
                emit_warning=False,
            )
        },
        deep=True,
    )
    coverage_input = coverage_input.model_copy(
        update={
            "candidates": (first, coverage_input.candidates[1]),
            "material_line_fields": ("description", "line_value", "unit_price"),
        },
        deep=True,
    )

    result = evaluate_invoice_line_coverage(coverage_input)

    evaluated = result.candidates[0]
    assert evaluated.unit_price is None
    assert evaluated.exact_unit_price is None
    assert evaluated.unit_price_origin is FieldValueOrigin.PRINTED
    assert "invoice_line_material_field_missing" in (result.coverage.unresolved_gap_codes)


@pytest.mark.parametrize("field_name", ["quantity", "line_value"])
@pytest.mark.parametrize("review_kind", ["migrated", "source_review"])
def test_unverified_row_numbers_are_inferred_and_cannot_prove_arithmetic(
    field_name: str,
    review_kind: str,
) -> None:
    """Unverified numeric precision stays reviewable and outside equations."""

    coverage_input = _set8_input()
    first = coverage_input.candidates[0]
    if field_name == "quantity":
        printed = first.exact_quantity
        assert printed is not None
        replacement = (
            ExactCustomsNumber.from_legacy_float(
                float(printed.value),
                emit_warning=False,
            )
            if review_kind == "migrated"
            else printed.model_copy(update={"requires_review": True}, deep=True)
        )
        first = first.model_copy(
            update={"exact_quantity": replacement},
            deep=True,
        )
    else:
        printed = first.exact_value
        assert printed is not None
        replacement = (
            ExactCustomsNumber.from_legacy_float(
                float(printed.value),
                currency="USD",
                emit_warning=False,
            )
            if review_kind == "migrated"
            else printed.model_copy(update={"requires_review": True}, deep=True)
        )
        first = first.model_copy(
            update={"exact_value": replacement},
            deep=True,
        )
    coverage_input = coverage_input.model_copy(
        update={
            "candidates": (first, coverage_input.candidates[1]),
            "material_line_fields": ("quantity",),
        },
        deep=True,
    )

    result = evaluate_invoice_line_coverage(coverage_input)
    issue = _issue(result, "invoice_line_number_source_precision_unverified")
    scoped_key = f"line_items[{result.candidates[0].candidate_id}].{field_name}"
    decision = next(item for item in result.coverage.field_decisions if item.field_key == scoped_key)

    assert result.coverage.line_state is InvoiceLineExtractionState.AMBIGUOUS_NEEDS_REVIEW
    assert result.coverage.quantity_price_checks_passed is None
    assert result.coverage.line_total_check_passed is (None if field_name == "line_value" else True)
    assert decision.origin is FieldValueOrigin.INFERRED
    assert decision.requires_confirmation is True
    assert issue.field_keys == (scoped_key,)
    assert issue.source_observation_ids == tuple(result.candidates[0].observation_ids)
    assert issue.suggested_action.strip()


def test_verified_printed_row_numbers_keep_printed_origin_and_exact_checks() -> None:
    """Trusted exact source tokens retain the normal complete path."""

    coverage_input = _set8_input().model_copy(
        update={"material_line_fields": ("quantity", "unit_price")},
        deep=True,
    )

    result = evaluate_invoice_line_coverage(coverage_input)
    numeric_decisions = [
        decision
        for decision in result.coverage.field_decisions
        if decision.field_key.endswith((".quantity", ".unit_price", ".line_value"))
    ]

    assert result.coverage.line_state is InvoiceLineExtractionState.COMPLETE
    assert result.coverage.quantity_price_checks_passed is True
    assert result.coverage.line_total_check_passed is True
    assert numeric_decisions
    assert all(
        decision.origin is FieldValueOrigin.PRINTED and not decision.requires_confirmation
        for decision in numeric_decisions
    )


def test_explicit_candidate_confirmation_blocks_complete_and_marks_all_decisions() -> None:
    """A candidate-level review flag cannot disappear behind printed fields."""

    coverage_input = _set8_input().model_copy(
        update={
            "candidates": (
                _set8_input()
                .candidates[0]
                .model_copy(
                    update={"requires_confirmation": True},
                    deep=True,
                ),
                _set8_input().candidates[1],
            ),
            "material_line_fields": (
                "currency",
                "description",
                "line_value",
                "quantity",
                "unit_price",
            ),
        },
        deep=True,
    )

    result = evaluate_invoice_line_coverage(coverage_input)
    candidate = result.candidates[0]
    issue = _issue(result, "candidate_confirmation_required")
    decisions = [
        decision for decision in result.coverage.field_decisions if decision.candidate_id == candidate.candidate_id
    ]

    assert result.coverage.line_state is InvoiceLineExtractionState.AMBIGUOUS_NEEDS_REVIEW
    assert result.coverage_invariants_passed is False
    assert decisions
    assert all(decision.requires_confirmation for decision in decisions)
    assert issue.affected_candidate_ids == (candidate.candidate_id,)
    assert issue.source_observation_ids == tuple(candidate.observation_ids)
    assert issue.field_keys == tuple(sorted(decision.field_key for decision in decisions))


@pytest.mark.parametrize(
    ("verdict", "issue_code"),
    [
        (FieldVerificationVerdict.DISPUTED, "candidate_verification_disputed"),
        (FieldVerificationVerdict.AMBIGUOUS, "candidate_verification_ambiguous"),
        (FieldVerificationVerdict.MISSING, "candidate_verification_missing"),
    ],
)
def test_non_accepting_candidate_verdict_prevents_complete_with_citations(
    verdict: FieldVerificationVerdict,
    issue_code: str,
) -> None:
    """Material verifier failures remain source-cited coverage review issues."""

    coverage_input = _set8_input()
    first = coverage_input.candidates[0].model_copy(
        update={"verification_status": verdict},
        deep=True,
    )
    coverage_input = coverage_input.model_copy(
        update={"candidates": (first, coverage_input.candidates[1])},
        deep=True,
    )

    result = evaluate_invoice_line_coverage(coverage_input)
    issue = _issue(result, issue_code)

    assert result.coverage.line_state is InvoiceLineExtractionState.AMBIGUOUS_NEEDS_REVIEW
    assert result.coverage_invariants_passed is False
    assert issue.affected_candidate_ids == (first.candidate_id,)
    assert issue.field_keys == (f"line_items[{first.candidate_id}]",)
    assert issue.source_observation_ids == tuple(first.observation_ids)
    verdict_decisions = [
        decision for decision in result.coverage.field_decisions if decision.candidate_id == first.candidate_id
    ]
    assert verdict_decisions
    assert all(decision.requires_confirmation for decision in verdict_decisions)


def test_not_checked_candidate_verdict_remains_extraction_neutral() -> None:
    """A verifier that has not run does not by itself fail extraction coverage."""

    coverage_input = _set8_input()
    assert all(
        candidate.verification_status is FieldVerificationVerdict.NOT_CHECKED for candidate in coverage_input.candidates
    )

    result = evaluate_invoice_line_coverage(coverage_input)

    assert result.coverage.line_state is InvoiceLineExtractionState.COMPLETE
    assert not any(issue.code.startswith("candidate_verification_") for issue in result.coverage.issues)


def test_unresolved_source_inventory_row_forces_partial_recovery() -> None:
    """A source row without a disposition cannot disappear behind valid totals."""

    result = evaluate_invoice_line_coverage(_set8_input(include_unresolved_row=True))
    unresolved = next(item for item in result.row_inventory if item.disposition == "unresolved")
    issue = _issue(result, "source_row_unresolved")

    assert result.coverage.line_state is InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY
    assert result.coverage_invariants_passed is False
    assert result.coverage.source_row_signal_count == 6
    assert issue.affected_candidate_ids == ()
    assert issue.source_row_ids == (unresolved.source_row_id,)
    assert issue.source_observation_ids == unresolved.source_observation_ids
    assert issue.suggested_action.strip()


def test_repeated_header_and_subtotal_are_excluded_not_counted_as_goods() -> None:
    """Accounted non-goods rows remain visible without inflating accepted rows."""

    result = evaluate_invoice_line_coverage(_set8_input())

    excluded = [item for item in result.row_inventory if item.disposition == "excluded"]
    assert [item.reason_codes for item in excluded] == [
        ("table_header",),
        ("repeated_table_header",),
        ("subtotal_row",),
    ]
    assert all(not item.candidate_ids for item in excluded)
    assert result.coverage.source_row_signal_count == 5
    assert result.coverage.accepted_row_count == 2
    assert [candidate.description for candidate in result.candidates] == [
        "phosphoric acid 85 pct",
        "phosphoric acid 85 pct",
    ]
    assert not {
        "table_header",
        "repeated_table_header",
        "subtotal_row",
    } & set(result.coverage.unresolved_gap_codes)


def test_evaluation_is_deterministic_order_independent_and_does_not_mutate_input() -> None:
    """Versioned input produces stable output without modifying candidate evidence."""

    coverage_input = _set8_input(first_value="10773.01")
    reversed_input = _set8_input(
        first_value="10773.01",
        reverse_inputs=True,
    )
    before = coverage_input.model_dump(mode="json")

    first = evaluate_invoice_line_coverage(coverage_input)
    second = evaluate_invoice_line_coverage(coverage_input)
    reversed_result = evaluate_invoice_line_coverage(reversed_input)

    assert coverage_input.model_dump(mode="json") == before
    assert first.model_dump(mode="json") == second.model_dump(mode="json")
    assert first.model_dump(mode="json") == reversed_result.model_dump(mode="json")
    assert first.coverage.evaluator_version == coverage_input.evaluator_version
    assert [issue.issue_id for issue in first.coverage.issues] == sorted(
        issue.issue_id for issue in first.coverage.issues
    )


def test_reused_candidate_identity_across_inventory_rows_is_reviewable_not_fatal() -> None:
    """One accepted/duplicate ID collision preserves inventory without crashing."""

    coverage_input = _set8_input()
    first = coverage_input.candidates[0]
    duplicate_identity = _identity(7)
    reused_identity_row = ExtractionRowInventoryItem(
        source_row_id=build_extraction_source_row_id(duplicate_identity),
        source_sequence=7,
        candidate_ids=(first.candidate_id,),
        source_observation_ids=(build_extraction_observation_id(duplicate_identity),),
        disposition="duplicate",
        reason_codes=("exact_source_duplicate",),
    )
    coverage_input = coverage_input.model_copy(
        update={
            "row_inventory": (*coverage_input.row_inventory, reused_identity_row),
        },
        deep=True,
    )
    input_before = coverage_input.model_dump(mode="json")

    first_result = evaluate_invoice_line_coverage(coverage_input)
    second_result = evaluate_invoice_line_coverage(coverage_input)
    round_tripped = InvoiceCoverageEvaluationResult.model_validate_json(first_result.model_dump_json())
    issue = _issue(first_result, "candidate_inventory_ownership_conflict")
    original_owner = next(item for item in coverage_input.row_inventory if first.candidate_id in item.candidate_ids)

    assert coverage_input.model_dump(mode="json") == input_before
    assert first_result.model_dump(mode="json") == second_result.model_dump(mode="json")
    assert round_tripped == first_result
    assert first_result.coverage.line_state is InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY
    assert first_result.coverage_invariants_passed is False
    assert {item.source_row_id for item in first_result.row_inventory} == {
        item.source_row_id for item in coverage_input.row_inventory
    }
    assert {
        observation_id for item in first_result.row_inventory for observation_id in item.source_observation_ids
    } == {observation_id for item in coverage_input.row_inventory for observation_id in item.source_observation_ids}
    normalized_repeated_owner = next(
        item for item in first_result.row_inventory if item.source_row_id == reused_identity_row.source_row_id
    )
    assert normalized_repeated_owner.candidate_ids == ()
    assert normalized_repeated_owner.conflicting_candidate_ids == (first.candidate_id,)
    assert normalized_repeated_owner.disposition == "unresolved"
    assert "candidate_inventory_ownership_conflict" in (normalized_repeated_owner.reason_codes)
    assert first_result.coverage.accepted_candidate_ids.count(first.candidate_id) == 1
    assert first.candidate_id not in first_result.coverage.duplicate_candidate_ids
    assert issue.affected_candidate_ids == (first.candidate_id,)
    assert issue.source_row_ids == tuple(sorted((original_owner.source_row_id, reused_identity_row.source_row_id)))
    assert issue.source_observation_ids == tuple(
        sorted(
            (
                *original_owner.source_observation_ids,
                *reused_identity_row.source_observation_ids,
            )
        )
    )

    replay_input = coverage_input.model_copy(
        update={
            "candidates": first_result.candidates,
            "row_inventory": first_result.row_inventory,
        },
        deep=True,
    )
    replay = evaluate_invoice_line_coverage(replay_input)
    assert replay.model_dump(mode="json") == first_result.model_dump(mode="json")


def test_accepted_owner_wins_duplicate_ownership_conflict_regardless_of_order() -> None:
    """An earlier duplicate representation cannot demote its accepted source row."""

    coverage_input = _set8_input()
    first = coverage_input.candidates[0]
    accepted_owner = next(item for item in coverage_input.row_inventory if first.candidate_id in item.candidate_ids)
    early_duplicate = coverage_input.row_inventory[0].model_copy(
        update={
            "candidate_ids": (first.candidate_id,),
            "disposition": "duplicate",
            "reason_codes": ("exact_source_duplicate",),
        },
        deep=True,
    )
    coverage_input = coverage_input.model_copy(
        update={
            "row_inventory": (
                early_duplicate,
                *tuple(
                    item for item in coverage_input.row_inventory if item.source_row_id != early_duplicate.source_row_id
                ),
            )
        },
        deep=True,
    )

    result = evaluate_invoice_line_coverage(coverage_input)
    accepted = next(item for item in result.row_inventory if first.candidate_id in item.candidate_ids)
    conflict = next(item for item in result.row_inventory if first.candidate_id in item.conflicting_candidate_ids)

    assert accepted.source_row_id == accepted_owner.source_row_id
    assert accepted.disposition == "accepted"
    assert conflict.source_row_id == early_duplicate.source_row_id
    assert "candidate_inventory_ownership_conflict" in result.coverage.unresolved_gap_codes
    assert "invoice_total_unreconciled" not in result.coverage.unresolved_gap_codes


def test_proven_duplicate_is_accounted_but_excluded_from_invoice_arithmetic() -> None:
    """A source-proven duplicate must not double the accepted goods total."""

    coverage_input = _set8_input()
    duplicate, duplicate_inventory = _candidate(
        row_number=7,
        description="phosphoric acid 85 pct",
        quantity="13.3",
        unit_price="810.00",
        value="10773.00",
    )
    accepted_representation = coverage_input.candidates[0]
    shared_provenance = accepted_representation.provenance[0].model_copy(deep=True)
    duplicate.provenance.append(shared_provenance)
    duplicate.observation_ids = list(
        dict.fromkeys(
            [
                *duplicate.observation_ids,
                *accepted_representation.observation_ids,
            ]
        )
    )
    duplicate_inventory = duplicate_inventory.model_copy(
        update={
            "source_observation_ids": tuple(duplicate.observation_ids),
            "disposition": "duplicate",
            "reason_codes": ("exact_source_duplicate",),
        },
        deep=True,
    )
    coverage_input = coverage_input.model_copy(
        update={
            "candidates": (*coverage_input.candidates, duplicate),
            "row_inventory": (*coverage_input.row_inventory, duplicate_inventory),
        },
        deep=True,
    )

    result = evaluate_invoice_line_coverage(coverage_input)

    assert result.coverage.line_state is InvoiceLineExtractionState.COMPLETE
    assert result.coverage.accepted_row_count == 2
    assert result.coverage.duplicate_candidate_count == 1
    assert set(result.coverage.accepted_candidate_ids).isdisjoint(result.coverage.duplicate_candidate_ids)
    assert duplicate.candidate_id in result.coverage.duplicate_candidate_ids
    assert "candidate_inventory_ownership_conflict" not in (result.coverage.unresolved_gap_codes)
    assert result.coverage.line_total_check_passed is True
    assert "invoice_total_unreconciled" not in result.coverage.unresolved_gap_codes


def test_duplicate_reason_code_cannot_exclude_distinct_positioned_goods() -> None:
    """A duplicate label alone cannot remove a separately evidenced goods row."""

    coverage_input = _set8_input()
    distinct_goods, distinct_inventory = _candidate(
        row_number=7,
        description="unrelated high value goods",
        quantity="1",
        unit_price="999999.00",
        value="999999.00",
    )
    distinct_inventory = distinct_inventory.model_copy(
        update={
            "disposition": "duplicate",
            "reason_codes": ("exact_source_duplicate",),
        },
        deep=True,
    )
    coverage_input = coverage_input.model_copy(
        update={
            "candidates": (*coverage_input.candidates, distinct_goods),
            "row_inventory": (*coverage_input.row_inventory, distinct_inventory),
        },
        deep=True,
    )

    result = evaluate_invoice_line_coverage(coverage_input)
    issue = _issue(result, "duplicate_identity_unproven")

    assert result.coverage.line_state is InvoiceLineExtractionState.AMBIGUOUS_NEEDS_REVIEW
    assert result.coverage_invariants_passed is False
    assert issue.affected_candidate_ids == (distinct_goods.candidate_id,)
    assert issue.source_row_ids == (distinct_inventory.source_row_id,)
    assert issue.source_observation_ids == distinct_inventory.source_observation_ids


def test_distinct_alternative_observations_are_preserved_for_conflict_issue() -> None:
    """Alternative citations remain valid coverage source references."""

    coverage_input = _set8_input()
    selected = coverage_input.candidates[0]
    alternative_observation = "obs-alternative-distinct"
    alternative_candidate = selected.model_copy(
        update={
            "description": "phosphoric acid technical grade",
            "observation_ids": [alternative_observation],
        },
        deep=True,
    )
    alternative = InvoiceLineCandidateAlternative(
        alternative_id="alternative-description-1",
        selected_candidate_id=selected.candidate_id,
        input_candidate_id="input-description-1",
        candidate=alternative_candidate,
        conflicting_fields=("description",),
    )
    coverage_input = coverage_input.model_copy(
        update={"candidate_alternatives": (alternative,)},
        deep=True,
    )

    result = evaluate_invoice_line_coverage(coverage_input)
    issue = _issue(result, "candidate_material_conflict")

    assert result.coverage.line_state is InvoiceLineExtractionState.AMBIGUOUS_NEEDS_REVIEW
    assert alternative_observation in result.coverage.input_observation_ids
    assert issue.source_observation_ids == (alternative_observation,)


def test_existing_calculated_unit_price_remains_review_required_on_reevaluation() -> None:
    """Re-evaluation cannot silently promote an unconfirmed calculated value."""

    coverage_input = _set8_input(first_unit_price=None)
    first = evaluate_invoice_line_coverage(coverage_input)
    replay_input = coverage_input.model_copy(
        update={
            "candidates": first.candidates,
            "row_inventory": first.row_inventory,
            "legacy_coverage": first.coverage,
        },
        deep=True,
    )

    replay = evaluate_invoice_line_coverage(replay_input)
    issue = _issue(replay, "unit_price_calculated_requires_confirmation")

    assert replay.coverage.line_state is InvoiceLineExtractionState.AMBIGUOUS_NEEDS_REVIEW
    assert replay.candidates[0].unit_price_origin is FieldValueOrigin.CALCULATED
    assert replay.candidates[0].requires_confirmation is True
    assert issue.affected_candidate_ids == (replay.candidates[0].candidate_id,)


def test_calculated_unit_price_evaluation_is_replay_idempotent() -> None:
    """Persisting evaluator-derived confirmation state cannot add new issues."""

    coverage_input = _set8_input(first_unit_price=None)
    first = evaluate_invoice_line_coverage(coverage_input)
    replay_input = coverage_input.model_copy(
        update={
            "candidates": first.candidates,
            "row_inventory": first.row_inventory,
        },
        deep=True,
    )

    replay = evaluate_invoice_line_coverage(replay_input)

    assert replay.model_dump(mode="json") == first.model_dump(mode="json")


def test_existing_inferred_unit_price_is_forced_to_remain_review_required() -> None:
    """Inferred values cannot become printed merely by passing through coverage."""

    coverage_input = _set8_input()
    inferred = coverage_input.candidates[0].model_copy(
        update={
            "unit_price_origin": FieldValueOrigin.INFERRED,
            "requires_confirmation": False,
        },
        deep=True,
    )
    coverage_input = coverage_input.model_copy(
        update={"candidates": (inferred, coverage_input.candidates[1])},
        deep=True,
    )

    result = evaluate_invoice_line_coverage(coverage_input)
    issue = _issue(result, "unit_price_inferred_requires_confirmation")

    assert result.coverage.line_state is InvoiceLineExtractionState.AMBIGUOUS_NEEDS_REVIEW
    assert result.candidates[0].requires_confirmation is True
    assert issue.field_keys == (f"line_items[{result.candidates[0].candidate_id}].unit_price",)


def test_declared_total_currency_mismatch_is_reviewable_not_arithmetic_success() -> None:
    """Equal digits in different currencies do not reconcile an invoice."""

    coverage_input = _set8_input().model_copy(
        update={
            "declared_subtotal": None,
            "declared_total": _exact("41859.00", currency="EUR"),
        },
        deep=True,
    )

    result = evaluate_invoice_line_coverage(coverage_input)
    issue = _issue(result, "currency_reconciliation_failed")

    assert result.coverage.line_state is InvoiceLineExtractionState.AMBIGUOUS_NEEDS_REVIEW
    assert result.coverage.currency_check_passed is False
    assert issue.field_keys == ("invoice.total_amount",)
    assert issue.source_observation_ids


def test_unusable_declared_total_is_not_reported_as_a_passed_check() -> None:
    """A migrated binary float cannot act as exact declared-total evidence."""

    coverage_input = _set8_input().model_copy(
        update={
            "declared_subtotal": None,
            "declared_total": ExactCustomsNumber.from_legacy_float(
                41859.0,
                currency="USD",
                emit_warning=False,
            ),
        },
        deep=True,
    )

    result = evaluate_invoice_line_coverage(coverage_input)
    issue = _issue(result, "invoice_total_source_precision_unverified")

    assert result.coverage.line_state is InvoiceLineExtractionState.AMBIGUOUS_NEEDS_REVIEW
    assert result.coverage.line_total_check_passed is None
    assert issue.field_keys == ("invoice.total_amount",)


@pytest.mark.parametrize(
    ("target_kind", "expects_missing_target", "expects_precision_issue"),
    [
        ("none", True, False),
        ("unusable_total", True, True),
        ("total", False, False),
        ("subtotal", False, False),
    ],
)
def test_balanced_policy_requires_at_least_one_authoritative_total_target(
    target_kind: str,
    expects_missing_target: bool,
    expects_precision_issue: bool,
) -> None:
    """Balanced coverage distinguishes absent, unusable, and usable targets."""

    coverage_input = _set8_input().model_copy(
        update={
            "declared_total": None,
            "declared_subtotal": None,
            "require_balanced": True,
        },
        deep=True,
    )
    if target_kind == "unusable_total":
        coverage_input = coverage_input.model_copy(
            update={
                "declared_total": ExactCustomsNumber.from_legacy_float(
                    41859.0,
                    currency="USD",
                    emit_warning=False,
                )
            },
            deep=True,
        )
    elif target_kind == "total":
        coverage_input = coverage_input.model_copy(
            update={"declared_total": _exact("41859.00", currency="USD")},
            deep=True,
        )
    elif target_kind == "subtotal":
        coverage_input = coverage_input.model_copy(
            update={"declared_subtotal": _exact("41859.00", currency="USD")},
            deep=True,
        )

    result = evaluate_invoice_line_coverage(coverage_input)
    issue_codes = set(result.coverage.unresolved_gap_codes)

    assert ("invoice_total_missing_for_reconciliation" in issue_codes) is expects_missing_target
    assert ("invoice_total_source_precision_unverified" in issue_codes) is expects_precision_issue
    assert result.coverage_invariants_passed is (not expects_missing_target)
    if expects_missing_target:
        issue = _issue(result, "invoice_total_missing_for_reconciliation")
        assert issue.field_keys == (
            "invoice.goods_value",
            "invoice.total_amount",
        )
        assert result.coverage.line_state is InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY


def test_balanced_policy_is_explicit_in_the_evaluation_hash_and_decision() -> None:
    """The balancing requirement participates in deterministic replay identity."""

    unbalanced = _set8_input().model_copy(
        update={"declared_total": None, "declared_subtotal": None},
        deep=True,
    )
    balanced = unbalanced.model_copy(update={"require_balanced": True}, deep=True)

    unbalanced_result = evaluate_invoice_line_coverage(unbalanced)
    balanced_result = evaluate_invoice_line_coverage(balanced)

    assert unbalanced.content_sha256 != balanced.content_sha256
    assert unbalanced_result.coverage.input_sha256 == unbalanced.content_sha256
    assert balanced_result.coverage.input_sha256 == balanced.content_sha256
    assert unbalanced_result.coverage.line_state is InvoiceLineExtractionState.COMPLETE
    assert balanced_result.coverage.line_state is InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY


def test_quantity_price_check_is_not_applicable_without_complete_equations() -> None:
    """Absence of every q-times-price equation is not reported as success."""

    coverage_input = _set8_input()
    candidates = tuple(
        candidate.model_copy(
            update={
                "quantity": None,
                "exact_quantity": None,
                "unit_price": None,
                "exact_unit_price": None,
            },
            deep=True,
        )
        for candidate in coverage_input.candidates
    )
    coverage_input = coverage_input.model_copy(
        update={"candidates": candidates},
        deep=True,
    )

    result = evaluate_invoice_line_coverage(coverage_input)

    assert result.coverage.line_state is InvoiceLineExtractionState.COMPLETE
    assert result.coverage.quantity_price_checks_passed is None


def test_total_check_is_not_applicable_when_any_accepted_line_value_is_missing() -> None:
    """A partial line-value set cannot pass total reconciliation."""

    coverage_input = _set8_input()
    missing_value = coverage_input.candidates[0].model_copy(
        update={"value": None, "exact_value": None},
        deep=True,
    )
    coverage_input = coverage_input.model_copy(
        update={"candidates": (missing_value, coverage_input.candidates[1])},
        deep=True,
    )

    result = evaluate_invoice_line_coverage(coverage_input)

    assert result.coverage.line_state is InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY
    assert result.coverage.line_total_check_passed is None
    assert "invoice_line_material_field_missing" in result.coverage.unresolved_gap_codes


def test_material_field_order_is_canonical_for_semantically_equal_inputs() -> None:
    """Set-like policy field order cannot change the persisted decision."""

    first_input = _set8_input().model_copy(
        update={
            "required_line_fields": (
                "currency",
                "description",
                "line_value",
                "quantity",
            ),
            "material_line_fields": ("unit_price", "unit"),
        },
        deep=True,
    )
    reversed_input = first_input.model_copy(
        update={
            "required_line_fields": tuple(reversed(first_input.required_line_fields)),
            "material_line_fields": tuple(reversed(first_input.material_line_fields)),
        },
        deep=True,
    )

    first = evaluate_invoice_line_coverage(first_input)
    reversed_result = evaluate_invoice_line_coverage(reversed_input)

    assert first_input.content_sha256 == reversed_input.content_sha256
    assert first.model_dump(mode="json") == reversed_result.model_dump(mode="json")


def test_issue_identity_is_stable_and_bounded_for_maximum_length_code() -> None:
    """Valid long machine codes cannot overflow the persisted issue contract."""

    long_code = "x" * 96
    coverage_input = _set8_input().model_copy(
        update={"prior_gap_codes": (long_code,)},
        deep=True,
    )

    first = evaluate_invoice_line_coverage(coverage_input)
    second = evaluate_invoice_line_coverage(coverage_input)
    issue = _issue(first, long_code)

    assert issue.issue_id == _issue(second, long_code).issue_id
    assert len(issue.issue_id) <= 64


def test_empty_no_signal_evaluation_still_has_actionable_blocking_issue() -> None:
    """A blocked active evaluation always explains how to recover."""

    coverage_input = _set8_input().model_copy(
        update={
            "candidates": (),
            "row_inventory": (),
            "invoice_signal_count": 0,
            "source_table_count": 0,
            "declared_total": None,
            "declared_subtotal": None,
            "transaction_currency": None,
        },
        deep=True,
    )

    result = evaluate_invoice_line_coverage(coverage_input)
    issue = _issue(result, "invoice_rows_missing")

    assert result.coverage.line_state is InvoiceLineExtractionState.BLOCKED
    assert result.coverage.status.value == "blocked"
    assert issue.suggested_action.strip()


def test_unproven_excluded_source_row_forces_partial_recovery() -> None:
    """An arbitrary model non-goods label cannot hide a possible invoice row."""

    coverage_input = _set8_input()
    unproven = _non_goods_inventory(
        row_number=6,
        reason_code="model_declared_non_goods",
        proven=False,
    )
    coverage_input = coverage_input.model_copy(
        update={"row_inventory": (*coverage_input.row_inventory, unproven)},
        deep=True,
    )

    result = evaluate_invoice_line_coverage(coverage_input)
    issue = _issue(result, "source_row_exclusion_unproven")

    assert result.coverage.line_state is InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY
    assert issue.source_row_ids == (unproven.source_row_id,)
    assert issue.source_observation_ids == unproven.source_observation_ids


def test_missing_candidate_inventory_is_synthesized_as_unresolved() -> None:
    """A positioned orphan candidate returns a review issue instead of crashing."""

    coverage_input = _set8_input()
    orphan_id = coverage_input.candidates[0].candidate_id
    coverage_input = coverage_input.model_copy(
        update={
            "row_inventory": tuple(item for item in coverage_input.row_inventory if orphan_id not in item.candidate_ids)
        },
        deep=True,
    )

    result = evaluate_invoice_line_coverage(coverage_input)
    issue = _issue(result, "source_row_candidate_missing")

    assert result.coverage.line_state is InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY
    assert issue.affected_candidate_ids == (orphan_id,)
    assert any(orphan_id in item.candidate_ids and item.disposition == "unresolved" for item in result.row_inventory)


def test_shadow_keeps_immediate_prior_version_and_same_version_is_idempotent() -> None:
    """Rollout shadows advance only when the active evaluator version changes."""

    legacy_input = _set8_input().model_copy(
        update={"evaluator_version": "invoice_coverage.v0"},
        deep=True,
    )
    legacy = evaluate_invoice_line_coverage(legacy_input)
    current_input = _set8_input().model_copy(
        update={
            "legacy_coverage": legacy.coverage,
            "legacy_coverage_invariants_passed": True,
        },
        deep=True,
    )
    current = evaluate_invoice_line_coverage(current_input)
    assert current.coverage.legacy_shadow is not None
    assert current.coverage.legacy_shadow.evaluator_version == "invoice_coverage.v0"

    same_version = evaluate_invoice_line_coverage(
        _set8_input().model_copy(
            update={
                "legacy_coverage": current.coverage,
                "legacy_coverage_invariants_passed": True,
            },
            deep=True,
        )
    )
    assert same_version.coverage.legacy_shadow == current.coverage.legacy_shadow

    next_version = evaluate_invoice_line_coverage(
        _set8_input().model_copy(
            update={
                "evaluator_version": "invoice_coverage.v2",
                "legacy_coverage": current.coverage,
                "legacy_coverage_invariants_passed": True,
            },
            deep=True,
        )
    )
    assert next_version.coverage.legacy_shadow is not None
    assert next_version.coverage.legacy_shadow.evaluator_version == current.coverage.evaluator_version
    assert next_version.coverage.legacy_shadow.input_sha256 == current.coverage.input_sha256


@pytest.mark.parametrize(
    "currency",
    [
        "AED",
        "ARS",
        "BHD",
        "BRL",
        "CLP",
        "CRC",
        "GTQ",
        "INR",
        "KES",
        "KGS",
        "NGN",
        "RUB",
        "XAD",
        "XAU",
        "XCD",
        "ZAR",
    ],
)
def test_valid_three_letter_transaction_currencies_are_preserved(currency: str) -> None:
    """Coverage accepts currencies across the complete shared ISO 4217 list."""

    result = evaluate_invoice_line_coverage(_set8_input(currency=currency))

    assert result.coverage.line_state is InvoiceLineExtractionState.COMPLETE
    assert result.coverage.currency_check_passed is True


@pytest.mark.parametrize("unit_token", ["KGM", "PCS", "PKG", "TON"])
def test_unit_like_three_letter_tokens_are_not_accepted_as_currency(unit_token: str) -> None:
    """ISO validation must not turn quantity-unit abbreviations into currencies."""

    result = evaluate_invoice_line_coverage(_set8_input(currency=unit_token))

    assert result.coverage.line_state is not InvoiceLineExtractionState.COMPLETE
    assert "invoice_line_material_field_missing" in result.coverage.unresolved_gap_codes


@pytest.mark.parametrize(
    "non_currency",
    ["ABC", "VAT", "LTR", "CIF", "XXX", "XTS"],
)
def test_arbitrary_three_letter_tokens_are_not_accepted_as_currency(
    non_currency: str,
) -> None:
    """Three alphabetic characters are insufficient without ISO membership."""

    result = evaluate_invoice_line_coverage(_set8_input(currency=non_currency))

    assert result.coverage.line_state is not InvoiceLineExtractionState.COMPLETE
    assert "invoice_line_material_field_missing" in result.coverage.unresolved_gap_codes


def test_conflicting_explicit_currency_remains_present_but_fails_reconciliation() -> None:
    """Conflicting printed currency evidence is selected once and reviewed separately."""

    coverage_input = _set8_input()
    first = coverage_input.candidates[0]
    conflicting = first.model_copy(
        update={
            "exact_value": first.exact_value.model_copy(
                update={"currency": "EUR"},
                deep=True,
            )
        },
        deep=True,
    )
    coverage_input = coverage_input.model_copy(
        update={"candidates": (conflicting, coverage_input.candidates[1])},
        deep=True,
    )

    result = evaluate_invoice_line_coverage(coverage_input)

    assert result.coverage.line_state is InvoiceLineExtractionState.AMBIGUOUS_NEEDS_REVIEW
    assert "currency_reconciliation_failed" in result.coverage.unresolved_gap_codes
    assert not any(key.endswith(".currency") for key in result.unresolved_keys)


def test_internal_exact_currency_conflict_leaves_currency_unresolved() -> None:
    """Two exact currencies without an explicit choice require a field decision."""

    coverage_input = _set8_input()
    first = coverage_input.candidates[0]
    conflicting = first.model_copy(
        update={
            "currency": "",
            "exact_unit_price": first.exact_unit_price.model_copy(
                update={"currency": "EUR"},
                deep=True,
            ),
        },
        deep=True,
    )
    coverage_input = coverage_input.model_copy(
        update={"candidates": (conflicting, coverage_input.candidates[1])},
        deep=True,
    )

    result = evaluate_invoice_line_coverage(coverage_input)
    currency_key = f"line_items[{result.candidates[0].candidate_id}].currency"

    assert result.coverage.line_state is InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY
    assert "currency_reconciliation_failed" in result.coverage.unresolved_gap_codes
    assert currency_key in result.unresolved_keys


def test_mixed_table_and_text_anchors_have_deterministic_ordering() -> None:
    """Nullable table IDs cannot crash source-position ordering."""

    coverage_input = _set8_input()
    second = coverage_input.candidates[1]
    text_provenance = second.provenance[0].model_copy(
        update={"table_id": None},
        deep=True,
    )
    second = second.model_copy(
        update={"provenance": [text_provenance]},
        deep=True,
    )
    coverage_input = coverage_input.model_copy(
        update={"candidates": (coverage_input.candidates[0], second)},
        deep=True,
    )

    first = evaluate_invoice_line_coverage(coverage_input)
    replay = evaluate_invoice_line_coverage(coverage_input)

    assert first.model_dump(mode="json") == replay.model_dump(mode="json")


@pytest.mark.parametrize(
    ("source_type", "source_region"),
    [
        ("deterministic_row_sequence", ""),
        ("fusion_row_sequence", ""),
        ("synthetic_layout", "extracted-row-sequence"),
        ("synthetic_layout", "fusion-inferred-row-sequence"),
    ],
)
def test_inferred_sequence_anchor_markers_fail_source_anchor_gate(
    source_type: str,
    source_region: str,
) -> None:
    """Synthetic row-sequence coordinates cannot masquerade as source anchors."""

    coverage_input = _set8_input()
    first = coverage_input.candidates[0]
    inferred_provenance = first.provenance[0].model_copy(
        update={
            "source_type": source_type,
            "source_region": source_region,
        },
        deep=True,
    )
    first = first.model_copy(
        update={"provenance": [inferred_provenance]},
        deep=True,
    )
    coverage_input = coverage_input.model_copy(
        update={"candidates": (first, coverage_input.candidates[1])},
        deep=True,
    )

    result = evaluate_invoice_line_coverage(coverage_input)
    issue = _issue(result, "candidate_source_anchor_missing")

    assert result.coverage.line_state is InvoiceLineExtractionState.BLOCKED
    assert result.coverage.source_anchor_check_passed is False
    assert issue.affected_candidate_ids == (first.candidate_id,)


def test_exact_products_and_sums_ignore_ambient_decimal_precision() -> None:
    """A caller's low Decimal precision cannot change exact reconciliation."""

    with localcontext() as context:
        context.prec = 2
        result = evaluate_invoice_line_coverage(_set8_input())

    assert result.coverage.line_state is InvoiceLineExtractionState.COMPLETE
    assert result.coverage.quantity_price_checks_passed is True
    assert result.coverage.line_total_check_passed is True


def test_terminating_calculated_price_ignores_ambient_decimal_precision() -> None:
    """A terminating exact quotient is recovered under a hostile caller context."""

    with localcontext() as context:
        context.prec = 2
        result = evaluate_invoice_line_coverage(_set8_input(first_unit_price=None))

    assert result.candidates[0].exact_unit_price is not None
    assert result.candidates[0].exact_unit_price.value == Decimal("810.0")
    assert result.candidates[0].unit_price_origin is FieldValueOrigin.CALCULATED


def test_nonterminating_calculated_price_is_context_independent() -> None:
    """A repeating quotient is never accepted from a rounded Decimal result."""

    coverage_input = _set8_input(first_unit_price=None)
    first = coverage_input.candidates[0].model_copy(
        update={
            "quantity": 3.0,
            "exact_quantity": _exact("3"),
            "value": 1.0,
            "exact_value": _exact("1", currency="USD"),
        },
        deep=True,
    )
    coverage_input = coverage_input.model_copy(
        update={
            "candidates": (first, coverage_input.candidates[1]),
            "declared_total": _exact("31087.00", currency="USD"),
            "declared_subtotal": _exact("31087.00", currency="USD"),
        },
        deep=True,
    )

    with localcontext() as context:
        context.prec = 2
        low_precision = evaluate_invoice_line_coverage(coverage_input)
    with localcontext() as context:
        context.prec = 80
        high_precision = evaluate_invoice_line_coverage(coverage_input)

    assert low_precision.model_dump(mode="json") == high_precision.model_dump(mode="json")
    assert low_precision.candidates[0].unit_price is None
    assert low_precision.candidates[0].exact_unit_price is None


@pytest.mark.parametrize("evidence_flag", ["rounding_applied", "currency_mismatch"])
def test_rounded_or_currency_mismatched_exact_evidence_cannot_prove_arithmetic(
    evidence_flag: str,
) -> None:
    """Transformed exact numbers stay visible but are rejected from equations."""

    coverage_input = _set8_input()
    first = coverage_input.candidates[0]
    assert first.exact_value is not None
    first = first.model_copy(
        update={
            "exact_value": first.exact_value.model_copy(
                update={evidence_flag: True},
                deep=True,
            )
        },
        deep=True,
    )
    coverage_input = coverage_input.model_copy(
        update={"candidates": (first, coverage_input.candidates[1])},
        deep=True,
    )

    result = evaluate_invoice_line_coverage(coverage_input)
    precision_issue = _issue(result, "invoice_line_number_source_precision_unverified")

    assert result.coverage.line_state is not InvoiceLineExtractionState.COMPLETE
    assert result.coverage.quantity_price_checks_passed is None
    assert result.coverage.line_total_check_passed is None
    assert precision_issue.field_keys == (f"line_items[{first.candidate_id}].line_value",)


@pytest.mark.parametrize(
    "currency_source",
    ["transaction", "candidate", "exact_value", "declared_total"],
)
def test_invalid_raw_currency_sources_are_review_required(
    currency_source: str,
) -> None:
    """Unsupported three-letter tokens cannot disappear during normalization."""

    coverage_input = _set8_input()
    if currency_source == "transaction":
        coverage_input = coverage_input.model_copy(
            update={"transaction_currency": "ABC"},
            deep=True,
        )
    elif currency_source == "candidate":
        first = coverage_input.candidates[0].model_copy(
            update={"currency": "ABC"},
            deep=True,
        )
        coverage_input = coverage_input.model_copy(
            update={"candidates": (first, coverage_input.candidates[1])},
            deep=True,
        )
    elif currency_source == "exact_value":
        first = coverage_input.candidates[0]
        assert first.exact_value is not None
        first = first.model_copy(
            update={
                "exact_value": first.exact_value.model_copy(
                    update={"currency": "ABC"},
                    deep=True,
                )
            },
            deep=True,
        )
        coverage_input = coverage_input.model_copy(
            update={"candidates": (first, coverage_input.candidates[1])},
            deep=True,
        )
    else:
        assert coverage_input.declared_total is not None
        coverage_input = coverage_input.model_copy(
            update={
                "declared_total": coverage_input.declared_total.model_copy(
                    update={"currency": "ABC"},
                    deep=True,
                )
            },
            deep=True,
        )

    result = evaluate_invoice_line_coverage(coverage_input)

    assert result.coverage.line_state is not InvoiceLineExtractionState.COMPLETE
    assert result.coverage.currency_check_passed is False
    assert "currency_reconciliation_failed" in result.coverage.unresolved_gap_codes


def test_mixed_raw_currencies_are_not_summed_from_conversion_flag_alone() -> None:
    """A conversion boolean cannot convert EUR and USD row amounts."""

    coverage_input = _set8_input()
    second = coverage_input.candidates[1]
    assert second.exact_unit_price is not None
    assert second.exact_value is not None
    second = second.model_copy(
        update={
            "currency": "EUR",
            "exact_unit_price": second.exact_unit_price.model_copy(
                update={"currency": "EUR"},
                deep=True,
            ),
            "exact_value": second.exact_value.model_copy(
                update={"currency": "EUR"},
                deep=True,
            ),
        },
        deep=True,
    )
    coverage_input = coverage_input.model_copy(
        update={
            "candidates": (coverage_input.candidates[0], second),
            "explicit_currency_conversion": True,
        },
        deep=True,
    )

    result = evaluate_invoice_line_coverage(coverage_input)
    issue = _issue(result, "currency_reconciliation_failed")

    assert result.coverage.line_state is InvoiceLineExtractionState.AMBIGUOUS_NEEDS_REVIEW
    assert result.coverage.currency_check_passed is False
    assert result.coverage.line_total_check_passed is None
    assert "converted monetary amounts" in issue.suggested_action


def test_balanced_policy_requires_an_applicable_passed_line_sum() -> None:
    """A target alone cannot satisfy balancing when an accepted row lacks value."""

    coverage_input = _set8_input()
    first = coverage_input.candidates[0].model_copy(
        update={"value": None, "exact_value": None},
        deep=True,
    )
    coverage_input = coverage_input.model_copy(
        update={
            "candidates": (first, coverage_input.candidates[1]),
            "required_line_fields": ("currency", "description"),
            "material_line_fields": ("description",),
            "require_balanced": True,
        },
        deep=True,
    )

    result = evaluate_invoice_line_coverage(coverage_input)
    issue = _issue(result, "invoice_total_missing_for_reconciliation")

    assert result.coverage.line_state is InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY
    assert result.coverage.line_total_check_passed is None
    assert "applicable and passed" in issue.suggested_action


def test_authorized_credit_line_reconciles_magnitude_and_signed_total() -> None:
    """A reviewed credit keeps positive quantity/price and a signed row value."""

    coverage_input = _set8_input()
    first = coverage_input.candidates[0].model_copy(
        update={
            "value": -10773.0,
            "exact_value": _exact("-10773.00", currency="USD"),
        },
        deep=True,
    )
    coverage_input = coverage_input.model_copy(
        update={
            "candidates": (first, coverage_input.candidates[1]),
            "declared_total": _exact("20313.00", currency="USD"),
            "declared_subtotal": _exact("20313.00", currency="USD"),
            "allow_negative_rows": True,
        },
        deep=True,
    )

    with localcontext() as context:
        context.prec = 2
        result = evaluate_invoice_line_coverage(coverage_input)

    assert result.coverage.line_state is InvoiceLineExtractionState.COMPLETE
    assert result.coverage.quantity_price_checks_passed is True
    assert result.coverage.line_total_check_passed is True


def test_concrete_total_failure_stays_false_with_another_unusable_target() -> None:
    """An unusable total cannot mask a concrete subtotal mismatch as not-applicable."""

    coverage_input = _set8_input().model_copy(
        update={
            "declared_subtotal": _exact("41859.01", currency="USD"),
            "declared_total": ExactCustomsNumber.from_legacy_float(
                41859.0,
                currency="USD",
                emit_warning=False,
            ),
        },
        deep=True,
    )

    result = evaluate_invoice_line_coverage(coverage_input)

    assert result.coverage.line_state is InvoiceLineExtractionState.BLOCKED
    assert result.coverage.line_total_check_passed is False
    assert "invoice_total_unreconciled" in result.coverage.unresolved_gap_codes
    assert "invoice_total_source_precision_unverified" in result.coverage.unresolved_gap_codes


def test_orphan_inventory_recovery_is_independent_of_candidate_input_order() -> None:
    """Synthetic unresolved row sequences follow source order, not model order."""

    coverage_input = _set8_input()
    candidate_ids = {candidate.candidate_id for candidate in coverage_input.candidates}
    inventory = tuple(item for item in coverage_input.row_inventory if not (set(item.candidate_ids) & candidate_ids))
    forward_input = coverage_input.model_copy(
        update={"row_inventory": inventory},
        deep=True,
    )
    reversed_input = forward_input.model_copy(
        update={
            "candidates": tuple(reversed(forward_input.candidates)),
            "row_inventory": tuple(reversed(forward_input.row_inventory)),
        },
        deep=True,
    )

    forward = evaluate_invoice_line_coverage(forward_input)
    reversed_result = evaluate_invoice_line_coverage(reversed_input)

    assert forward.model_dump(mode="json") == reversed_result.model_dump(mode="json")
    assert [item.candidate_ids for item in forward.row_inventory if item.disposition == "unresolved"] == [
        (candidate.candidate_id,) for candidate in forward.candidates
    ]


@pytest.mark.parametrize("provenance_mode", ["missing", "invalid_position"])
def test_unpositioned_orphan_with_observation_gets_stable_unresolved_fallback(
    provenance_mode: str,
) -> None:
    """An evidenced orphan without coordinates is preserved without a false anchor."""

    coverage_input = _set8_input()
    provenance = (
        []
        if provenance_mode == "missing"
        else [
            coverage_input.candidates[0]
            .provenance[0]
            .model_copy(
                update={"row_number": -1, "line_number": -1, "cell_ids": []},
                deep=True,
            )
        ]
    )
    first = coverage_input.candidates[0].model_copy(
        update={"provenance": provenance},
        deep=True,
    )
    coverage_input = coverage_input.model_copy(
        update={
            "candidates": (first, coverage_input.candidates[1]),
            "row_inventory": tuple(
                item for item in coverage_input.row_inventory if first.candidate_id not in item.candidate_ids
            ),
        },
        deep=True,
    )

    first_result = evaluate_invoice_line_coverage(coverage_input)
    replay = evaluate_invoice_line_coverage(coverage_input)
    fallback = next(item for item in first_result.row_inventory if first.candidate_id in item.candidate_ids)

    assert first_result.model_dump(mode="json") == replay.model_dump(mode="json")
    assert fallback.source_row_id.startswith("unanchored:")
    assert fallback.disposition == "unresolved"
    assert fallback.source_observation_ids == tuple(first.observation_ids)


@pytest.mark.parametrize(
    ("override", "issue_code"),
    [
        (ExtractionRunStatus.NOT_CHECKED, "coverage_evaluation_not_checked"),
        (ExtractionRunStatus.FAILED, "coverage_evaluation_failed"),
    ],
)
def test_status_override_emits_stable_actionable_issue(
    override: ExtractionRunStatus,
    issue_code: str,
) -> None:
    """An explicit terminal override is never a citation-free blocked state."""

    coverage_input = _set8_input().model_copy(
        update={"status_override": override},
        deep=True,
    )

    first = evaluate_invoice_line_coverage(coverage_input)
    replay = evaluate_invoice_line_coverage(coverage_input)
    issue = _issue(first, issue_code)

    assert first.coverage.status is override
    assert first.coverage.line_state is InvoiceLineExtractionState.BLOCKED
    assert issue.issue_id == _issue(replay, issue_code).issue_id
    assert issue.suggested_action.strip()
    assert issue.source_observation_ids


@pytest.mark.parametrize("mismatch_source", ["candidate", "provenance", "owner"])
def test_source_anchor_requires_one_candidate_provenance_owner_observation(
    mismatch_source: str,
) -> None:
    """Position alone cannot anchor three evidence objects that cite different rows."""

    coverage_input = _set8_input()
    first = coverage_input.candidates[0]
    if mismatch_source == "candidate":
        first = first.model_copy(
            update={"observation_ids": ["obs-mismatched-candidate"]},
            deep=True,
        )
        coverage_input = coverage_input.model_copy(
            update={"candidates": (first, coverage_input.candidates[1])},
            deep=True,
        )
    elif mismatch_source == "provenance":
        provenance = first.provenance[0].model_copy(
            update={"observation_ids": ["obs-mismatched-provenance"]},
            deep=True,
        )
        first = first.model_copy(update={"provenance": [provenance]}, deep=True)
        coverage_input = coverage_input.model_copy(
            update={"candidates": (first, coverage_input.candidates[1])},
            deep=True,
        )
    else:
        inventory = tuple(
            item.model_copy(
                update={"source_observation_ids": ("obs-mismatched-owner",)},
                deep=True,
            )
            if first.candidate_id in item.candidate_ids
            else item
            for item in coverage_input.row_inventory
        )
        coverage_input = coverage_input.model_copy(
            update={"row_inventory": inventory},
            deep=True,
        )

    result = evaluate_invoice_line_coverage(coverage_input)
    issue = _issue(result, "candidate_source_anchor_missing")

    assert result.coverage.line_state is InvoiceLineExtractionState.BLOCKED
    assert result.coverage.source_anchor_check_passed is False
    assert issue.affected_candidate_ids == (first.candidate_id,)
    assert any("mismatched" in observation_id for observation_id in issue.source_observation_ids)


@pytest.mark.parametrize("identity_part", ["candidate_id", "source_row_id"])
def test_source_anchor_rejects_fabricated_canonical_identity(
    identity_part: str,
) -> None:
    """Matching observations cannot validate a fabricated candidate or source-row ID."""

    coverage_input = _set8_input()
    first = coverage_input.candidates[0]
    if identity_part == "candidate_id":
        old_candidate_id = first.candidate_id
        first = first.model_copy(update={"candidate_id": "candidate-fake"}, deep=True)
        inventory = tuple(
            item.model_copy(
                update={
                    "candidate_ids": tuple(
                        "candidate-fake" if candidate_id == old_candidate_id else candidate_id
                        for candidate_id in item.candidate_ids
                    )
                },
                deep=True,
            )
            for item in coverage_input.row_inventory
        )
        coverage_input = coverage_input.model_copy(
            update={
                "candidates": (first, coverage_input.candidates[1]),
                "row_inventory": inventory,
            },
            deep=True,
        )
    else:
        inventory = tuple(
            item.model_copy(update={"source_row_id": "source-row-fake"}, deep=True)
            if first.candidate_id in item.candidate_ids
            else item
            for item in coverage_input.row_inventory
        )
        coverage_input = coverage_input.model_copy(
            update={"row_inventory": inventory},
            deep=True,
        )

    result = evaluate_invoice_line_coverage(coverage_input)

    assert result.coverage.line_state is InvoiceLineExtractionState.BLOCKED
    assert "candidate_source_anchor_missing" in result.coverage.unresolved_gap_codes
