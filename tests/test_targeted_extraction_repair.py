"""Pure contract and application tests for targeted extraction repair."""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal

import pytest
from pydantic import ValidationError

from customs_assistant.batch.document_intelligence.extraction_coverage import (
    canonicalize_invoice_coverage_evaluation_input,
    evaluate_invoice_line_coverage,
)
from customs_assistant.batch.document_intelligence.extraction_evidence import (
    EvidenceRegionKind,
    ExtractionEvidenceRegion,
)
from customs_assistant.batch.document_intelligence.models import (
    ExtractionRepairCandidatePayload,
    ExtractionRepairOperation,
    ExtractionRepairResponse,
    ExtractionRowInventoryItem,
    ExtractionRunStatus,
    FieldValueOrigin,
    GoodsLineCandidate,
    InvoiceCoverageEvaluationInput,
    InvoiceCoverageReplayInputs,
    InvoiceLineExtractionResult,
    InvoiceLineExtractionState,
    ReviewTotalsMode,
    ReviewTotalsPolicy,
    stamp_goods_candidate_source_identity,
)
from customs_assistant.batch.document_intelligence.targeted_extraction_repair import (
    apply_targeted_extraction_repair,
    extraction_repair_signature,
    parse_extraction_repair_response,
    select_eligible_repair_issues,
)
from customs_assistant.core.models import EvidenceProvenance
from customs_assistant.core.observations import (
    ExactCustomsNumber,
    ExtractionSourceRowIdentity,
    build_extraction_candidate_id,
    build_extraction_observation_id,
    build_extraction_source_row_id,
)

_DOCUMENT_ID = "document-targeted-repair"
_SEGMENT_ID = "segment-targeted-repair"
_TABLE_ID = "table-targeted-repair"


def _identity(row_number: int) -> ExtractionSourceRowIdentity:
    return ExtractionSourceRowIdentity(
        document_id=_DOCUMENT_ID,
        segment_id=_SEGMENT_ID,
        page_id="page-1",
        page_number=1,
        table_id=_TABLE_ID,
        row_number=row_number,
    )


def _observation_id(row_number: int) -> str:
    return build_extraction_observation_id(_identity(row_number))


def _candidate_payload(
    row_number: int,
    *,
    description: str = "Synthetic bolts",
    quantity: str = "3",
    unit_price: str = "5.00",
    line_value: str = "15.00",
) -> ExtractionRepairCandidatePayload:
    return ExtractionRepairCandidatePayload(
        description=description,
        quantity=quantity,
        unit="EA",
        unit_price=unit_price,
        line_value=line_value,
        currency="EUR",
        source_observation_ids=(_observation_id(row_number),),
        confidence=0.91,
    )


def _operation_payload(operation: str) -> dict[str, object]:
    first_observation = _observation_id(1)
    second_observation = _observation_id(2)
    common: dict[str, object] = {
        "operation_id": f"repair-{operation}",
        "operation": operation,
        "target_candidate_id": None,
        "related_candidate_ids": (),
        "field_key": None,
        "proposed_value": None,
        "proposed_candidates": (),
        "source_observation_ids": (first_observation,),
        "reason_code": "failed_invariant_targeted",
        "confidence": 0.91,
    }
    if operation == "add_candidate":
        common["proposed_candidates"] = (_candidate_payload(1),)
    elif operation == "replace_candidate_value":
        common.update(
            target_candidate_id="candidate-existing",
            field_key="line_value",
            proposed_value="15.00",
        )
    elif operation == "split_candidate":
        common.update(
            target_candidate_id="candidate-existing",
            proposed_candidates=(
                _candidate_payload(1, description="Synthetic bolts A"),
                _candidate_payload(
                    2,
                    description="Synthetic bolts B",
                    quantity="2",
                    line_value="10.00",
                ),
            ),
            source_observation_ids=(first_observation, second_observation),
        )
    elif operation == "join_row_fragments":
        common.update(
            target_candidate_id="candidate-existing",
            related_candidate_ids=("candidate-fragment",),
            proposed_candidates=(
                ExtractionRepairCandidatePayload(
                    description="Synthetic bolts",
                    quantity="3",
                    unit="EA",
                    unit_price="5.00",
                    line_value="15.00",
                    currency="EUR",
                    source_observation_ids=(
                        first_observation,
                        second_observation,
                    ),
                    confidence=0.91,
                ),
            ),
            source_observation_ids=(first_observation, second_observation),
        )
    elif operation == "mark_not_found":
        common.update(
            target_candidate_id="candidate-existing",
            field_key="origin_country",
        )
    return common


@pytest.mark.parametrize(
    "operation",
    [
        "add_candidate",
        "replace_candidate_value",
        "split_candidate",
        "join_row_fragments",
        "mark_not_found",
    ],
)
def test_each_targeted_operation_has_a_strict_round_trip(operation: str) -> None:
    parsed = ExtractionRepairOperation.model_validate(_operation_payload(operation))

    assert parsed.operation == operation
    assert ExtractionRepairOperation.model_validate_json(parsed.model_dump_json()) == parsed


def test_repair_contracts_forbid_extra_fields_and_invalid_operation() -> None:
    payload = _operation_payload("add_candidate")

    with pytest.raises(ValidationError):
        ExtractionRepairOperation.model_validate({**payload, "approval": True})
    with pytest.raises(ValidationError):
        ExtractionRepairOperation.model_validate({**payload, "operation": "delete_candidate"})


def test_repair_response_rejects_duplicate_operation_ids() -> None:
    operation = ExtractionRepairOperation.model_validate(_operation_payload("add_candidate"))

    with pytest.raises(ValidationError, match="operation"):
        ExtractionRepairResponse(operations=(operation, operation))


def test_repair_response_version_and_shape_are_closed() -> None:
    operation = _operation_payload("add_candidate")

    invalid_payloads = [
        {
            "schema_version": "extraction_repair_response.v2",
            "operations": [operation],
        },
        {
            "schema_version": "extraction_repair_response.v1",
            "operations": [operation],
            "approved": True,
        },
    ]
    for payload in invalid_payloads:
        with pytest.raises(ValidationError):
            ExtractionRepairResponse.model_validate(payload)


def test_operation_identity_references_are_unique_and_well_formed() -> None:
    join_payload = _operation_payload("join_row_fragments")

    invalid_payloads = [
        {**join_payload, "operation_id": "contains whitespace"},
        {
            **join_payload,
            "related_candidate_ids": (
                "candidate-fragment",
                "candidate-fragment",
            ),
        },
        {
            **join_payload,
            "related_candidate_ids": ("candidate-existing",),
        },
    ]
    for payload in invalid_payloads:
        with pytest.raises(ValidationError):
            ExtractionRepairOperation.model_validate(payload)


@pytest.mark.parametrize(
    "mutation",
    [
        {"source_observation_ids": ()},
        {"source_observation_ids": ("obs-1", "obs-1")},
        {"target_candidate_id": "candidate-existing"},
        {"proposed_candidates": ()},
    ],
)
def test_add_candidate_contract_rejects_invalid_identity_shapes(
    mutation: dict[str, object],
) -> None:
    payload = {**_operation_payload("add_candidate"), **mutation}

    with pytest.raises(ValidationError):
        ExtractionRepairOperation.model_validate(payload)


def test_candidate_citations_must_be_unique_and_inside_operation_scope() -> None:
    with pytest.raises(ValidationError):
        ExtractionRepairCandidatePayload(
            description="Synthetic bolts",
            source_observation_ids=("obs-1", "obs-1"),
        )

    payload = _operation_payload("add_candidate")
    payload["proposed_candidates"] = (_candidate_payload(2),)
    with pytest.raises(ValidationError, match=r"citation|observation"):
        ExtractionRepairOperation.model_validate(payload)


def test_operation_specific_fields_fail_closed() -> None:
    replace_payload = _operation_payload("replace_candidate_value")
    mark_payload = _operation_payload("mark_not_found")
    split_payload = _operation_payload("split_candidate")
    join_payload = _operation_payload("join_row_fragments")

    invalid_payloads = [
        {**replace_payload, "target_candidate_id": None},
        {**replace_payload, "proposed_value": None},
        {**mark_payload, "proposed_value": "BOX"},
        {**split_payload, "proposed_candidates": (_candidate_payload(1),)},
        {**join_payload, "proposed_candidates": ()},
    ]
    for payload in invalid_payloads:
        with pytest.raises(ValidationError):
            ExtractionRepairOperation.model_validate(payload)


def _exact(value: str, *, currency: str | None = None) -> ExactCustomsNumber:
    return ExactCustomsNumber.parse(value, locale="en", currency=currency)


def _candidate(
    row_number: int,
    *,
    description: str,
    quantity: str,
    unit_price: str,
    value: str,
) -> tuple[GoodsLineCandidate, ExtractionRowInventoryItem]:
    excerpt = f"{description} | {quantity} EA | {unit_price} EUR | {value} EUR"
    candidate = GoodsLineCandidate(
        description=description,
        quantity=float(Decimal(quantity)),
        exact_quantity=_exact(quantity),
        unit="EA",
        unit_price=float(Decimal(unit_price)),
        exact_unit_price=_exact(unit_price, currency="EUR"),
        value=float(Decimal(value)),
        exact_value=_exact(value, currency="EUR"),
        currency="EUR",
        provenance=[
            EvidenceProvenance(
                source_document="synthetic-invoice.pdf",
                source_document_id=_DOCUMENT_ID,
                source_segment_id=_SEGMENT_ID,
                source_type="synthetic_layout",
                page_id="page-1",
                page_number=1,
                table_id=_TABLE_ID,
                row_number=row_number,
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
    return candidate, inventory


def _region(
    row_number: int,
    text: str,
    *,
    fragment_index: int = 1,
    fragment_count: int = 1,
) -> ExtractionEvidenceRegion:
    identity = _identity(row_number)
    digest = hashlib.sha256(f"{row_number}:{text}".encode()).hexdigest()[:24]
    return ExtractionEvidenceRegion(
        region_id=f"region-{digest}",
        sequence=row_number,
        page_number=1,
        kind=EvidenceRegionKind.TABLE_ROW,
        text=text,
        material=True,
        observation_ids=(build_extraction_observation_id(identity),),
        source_ids=("page-1", _TABLE_ID, f"cell-r{row_number}"),
        source_row_id=build_extraction_source_row_id(identity),
        table_id=_TABLE_ID,
        row_index=row_number - 1,
        fragment_index=fragment_index,
        fragment_count=fragment_count,
    )


def _baseline(
    *,
    first_value: str = "20.00",
    include_second_candidate: bool = False,
    material_fields: tuple[str, ...] = (),
) -> tuple[InvoiceLineExtractionResult, tuple[ExtractionEvidenceRegion, ...]]:
    first, first_inventory = _candidate(
        1,
        description="Synthetic washers",
        quantity="2",
        unit_price="10.00",
        value=first_value,
    )
    second_region = _region(
        2,
        "Synthetic bolts | 3 EA | 5.00 EUR | 15.00 EUR",
    )
    candidates = [first]
    inventory = [first_inventory]
    if include_second_candidate:
        second, second_inventory = _candidate(
            2,
            description="Synthetic bolts",
            quantity="3",
            unit_price="5.00",
            value="15.00",
        )
        candidates.append(second)
        inventory.append(second_inventory)
    else:
        inventory.append(
            ExtractionRowInventoryItem(
                source_row_id=second_region.source_row_id or "",
                source_sequence=2,
                source_observation_ids=second_region.observation_ids,
                disposition="unresolved",
                reason_codes=("source_row_unresolved",),
            )
        )
    evaluation_input = InvoiceCoverageEvaluationInput(
        document_id=_DOCUMENT_ID,
        segment_id=_SEGMENT_ID,
        candidates=tuple(candidates),
        row_inventory=tuple(inventory),
        invoice_signal_count=3,
        source_table_count=1,
        declared_total=_exact("35.00", currency="EUR"),
        declared_subtotal=_exact("35.00", currency="EUR"),
        transaction_currency="EUR",
        require_balanced=True,
        required_line_fields=("description", "line_value", "currency"),
        material_line_fields=material_fields,
    )
    evaluated = evaluate_invoice_line_coverage(evaluation_input)
    replay = InvoiceCoverageReplayInputs(
        declared_total=_exact("35.00", currency="EUR"),
        declared_total_origin=FieldValueOrigin.PRINTED,
        declared_subtotal=_exact("35.00", currency="EUR"),
        declared_subtotal_origin=FieldValueOrigin.PRINTED,
        transaction_currency="EUR",
        transaction_currency_origin=FieldValueOrigin.PRINTED,
        totals_policy=ReviewTotalsPolicy(
            mode=ReviewTotalsMode.COMMERCIAL_INVOICE,
            require_balanced=True,
        ),
    )
    baseline = InvoiceLineExtractionResult(
        schema_version="invoice_line_extraction_result.v2",
        document_id=_DOCUMENT_ID,
        segment_id=_SEGMENT_ID,
        input_observation_ids=list(evaluated.coverage.input_observation_ids),
        extractor_profile_version="targeted-repair-test.v1",
        status=evaluated.coverage.status,
        coverage=evaluated.coverage,
        coverage_inputs=replay,
        coverage_evaluation_input=evaluation_input,
        requested_keys=list(evaluated.requested_keys),
        not_found_keys=list(evaluated.not_found_keys),
        unresolved_keys=list(evaluated.unresolved_keys),
        row_inventory=list(evaluated.row_inventory),
        candidates=list(evaluated.candidates),
        state=evaluated.coverage.line_state,
        coverage_invariants_passed=evaluated.coverage_invariants_passed,
        unresolved_gaps=list(evaluated.coverage.unresolved_gap_codes),
    )
    return baseline, (
        _region(1, "Synthetic washers | 2 EA | 10.00 EUR | 20.00 EUR"),
        second_region,
    )


def _response(*operations: ExtractionRepairOperation) -> ExtractionRepairResponse:
    return ExtractionRepairResponse(operations=operations)


def _diagnostic_operation_id(operation_id: str) -> str:
    digest = hashlib.sha256(operation_id.encode("utf-8")).hexdigest()[:24]
    return f"repair-op-{digest}"


def _result_from_evaluation_input(
    evaluation_input: InvoiceCoverageEvaluationInput,
    *,
    declared_total: str,
) -> InvoiceLineExtractionResult:
    """Persist one replayable synthetic evaluator result for repair tests."""

    evaluated = evaluate_invoice_line_coverage(evaluation_input)
    persisted_input = canonicalize_invoice_coverage_evaluation_input(
        evaluation_input,
        evaluated,
    )
    replay = InvoiceCoverageReplayInputs(
        declared_total=_exact(declared_total, currency="EUR"),
        declared_total_origin=FieldValueOrigin.PRINTED,
        declared_subtotal=_exact(declared_total, currency="EUR"),
        declared_subtotal_origin=FieldValueOrigin.PRINTED,
        transaction_currency="EUR",
        transaction_currency_origin=FieldValueOrigin.PRINTED,
        totals_policy=ReviewTotalsPolicy(
            mode=ReviewTotalsMode.COMMERCIAL_INVOICE,
            require_balanced=True,
        ),
    )
    return InvoiceLineExtractionResult(
        schema_version="invoice_line_extraction_result.v2",
        document_id=_DOCUMENT_ID,
        segment_id=_SEGMENT_ID,
        input_observation_ids=list(evaluated.coverage.input_observation_ids),
        extractor_profile_version="targeted-repair-test.v1",
        status=evaluated.coverage.status,
        coverage=evaluated.coverage,
        coverage_inputs=replay,
        coverage_evaluation_input=persisted_input,
        requested_keys=list(evaluated.requested_keys),
        not_found_keys=list(evaluated.not_found_keys),
        unresolved_keys=list(evaluated.unresolved_keys),
        row_inventory=list(evaluated.row_inventory),
        candidates=list(evaluated.candidates),
        state=evaluated.coverage.line_state,
        coverage_invariants_passed=evaluated.coverage_invariants_passed,
        unresolved_gaps=list(evaluated.coverage.unresolved_gap_codes),
    )


def test_add_candidate_recovers_only_the_cited_unresolved_row() -> None:
    baseline, regions = _baseline()
    operation = ExtractionRepairOperation.model_validate(
        {
            **_operation_payload("add_candidate"),
            "proposed_candidates": (_candidate_payload(2),),
            "source_observation_ids": (_observation_id(2),),
        }
    )
    before = baseline.model_dump(mode="json")

    result = apply_targeted_extraction_repair(
        baseline,
        _response(operation),
        evidence_regions=regions,
    )

    assert baseline.model_dump(mode="json") == before
    assert result.accepted_operation_ids == (_diagnostic_operation_id(operation.operation_id),)
    assert len(result.projection.candidates) == 2
    assert [item.description for item in result.projection.candidates] == [
        "Synthetic washers",
        "Synthetic bolts",
    ]
    assert result.diagnostic.improved is True
    assert result.projection.coverage_invariants_passed is False


def test_split_candidate_resolves_distinct_source_row_ownership() -> None:
    """A cited split may recover two positioned rows without mutating baseline."""

    first, first_inventory = _candidate(
        1,
        description="Synthetic washers",
        quantity="2",
        unit_price="10.00",
        value="20.00",
    )
    second_region = _region(
        2,
        "Synthetic bolts | 3 EA | 5.00 EUR | 15.00 EUR",
    )
    reused_owner = ExtractionRowInventoryItem(
        source_row_id=second_region.source_row_id or "",
        source_sequence=2,
        candidate_ids=(first.candidate_id,),
        source_observation_ids=second_region.observation_ids,
        disposition="duplicate",
        reason_codes=("exact_source_duplicate",),
    )
    evaluation_input = InvoiceCoverageEvaluationInput(
        document_id=_DOCUMENT_ID,
        segment_id=_SEGMENT_ID,
        candidates=(first,),
        row_inventory=(first_inventory, reused_owner),
        invoice_signal_count=3,
        source_table_count=1,
        declared_total=_exact("35.00", currency="EUR"),
        declared_subtotal=_exact("35.00", currency="EUR"),
        transaction_currency="EUR",
        require_balanced=True,
        required_line_fields=("description", "line_value", "currency"),
    )
    baseline = _result_from_evaluation_input(
        evaluation_input,
        declared_total="35.00",
    )
    operation = ExtractionRepairOperation(
        operation_id="repair-split-positioned-rows",
        operation="split_candidate",
        target_candidate_id=first.candidate_id,
        proposed_candidates=(
            _candidate_payload(
                1,
                description="Synthetic washers",
                quantity="2",
                unit_price="10.00",
                line_value="20.00",
            ),
            _candidate_payload(2),
        ),
        source_observation_ids=(_observation_id(1), _observation_id(2)),
        reason_code="candidate_inventory_ownership_conflict",
        confidence=0.91,
    )
    before = baseline.model_dump(mode="json")

    result = apply_targeted_extraction_repair(
        baseline,
        _response(operation),
        evidence_regions=(
            _region(
                1,
                "Synthetic washers | 2 EA | 10.00 EUR | 20.00 EUR",
            ),
            second_region,
        ),
    )

    assert baseline.model_dump(mode="json") == before
    assert result.accepted_operation_ids == (_diagnostic_operation_id(operation.operation_id),)
    assert [item.description for item in result.projection.candidates] == [
        "Synthetic washers",
        "Synthetic bolts",
    ]
    assert len({item.candidate_id for item in result.projection.candidates}) == 2
    assert {item.source_row_id for item in result.projection.row_inventory} == {
        build_extraction_source_row_id(_identity(1)),
        build_extraction_source_row_id(_identity(2)),
    }
    assert "candidate_inventory_ownership_conflict" not in (result.diagnostic.after_issue_codes)
    assert "invoice_total_unreconciled" not in result.diagnostic.after_issue_codes
    assert result.projection.status is ExtractionRunStatus.NEEDS_REVIEW
    assert result.projection.state is InvoiceLineExtractionState.AMBIGUOUS_NEEDS_REVIEW

    swapped = operation.model_copy(
        deep=True,
        update={
            "operation_id": "repair-split-cross-row-values",
            "proposed_candidates": (
                _candidate_payload(1, description="Synthetic bolts"),
                _candidate_payload(2, description="Synthetic washers"),
            ),
        },
    )
    swapped_result = apply_targeted_extraction_repair(
        baseline,
        _response(swapped),
        evidence_regions=(
            _region(
                1,
                "Synthetic washers | 2 EA | 10.00 EUR | 20.00 EUR",
            ),
            second_region,
        ),
    )
    assert "repair_value_uncited" in {rejection.reason_code for rejection in swapped_result.rejected_operations}


def test_join_row_fragments_replaces_two_cited_views_with_one_candidate() -> None:
    """A complete same-row fragment join is re-fused and fully revalidated."""

    first, inventory = _candidate(
        1,
        description="Synthetic bolts",
        quantity="3",
        unit_price="5.00",
        value="15.00",
    )
    first.unit = None
    second = first.model_copy(deep=True)
    second.candidate_id = build_extraction_candidate_id(
        _identity(1),
        candidate_kind="schema_line",
    )
    shared_inventory = inventory.model_copy(
        deep=True,
        update={"candidate_ids": (first.candidate_id, second.candidate_id)},
    )
    evaluation_input = InvoiceCoverageEvaluationInput(
        document_id=_DOCUMENT_ID,
        segment_id=_SEGMENT_ID,
        candidates=(first, second),
        row_inventory=(shared_inventory,),
        invoice_signal_count=3,
        source_table_count=1,
        declared_total=_exact("15.00", currency="EUR"),
        declared_subtotal=_exact("15.00", currency="EUR"),
        transaction_currency="EUR",
        require_balanced=True,
        required_line_fields=("description", "line_value", "currency"),
        material_line_fields=("unit",),
    )
    baseline = _result_from_evaluation_input(
        evaluation_input,
        declared_total="15.00",
    )
    first_fragment = _region(
        1,
        "Synthetic bolts | 3 EA",
        fragment_index=1,
        fragment_count=2,
    )
    second_fragment = _region(
        1,
        "5.00 EUR | 15.00 EUR",
        fragment_index=2,
        fragment_count=2,
    )
    operation = ExtractionRepairOperation(
        operation_id="repair-join-positioned-fragments",
        operation="join_row_fragments",
        target_candidate_id=first.candidate_id,
        related_candidate_ids=(second.candidate_id,),
        proposed_candidates=(_candidate_payload(1),),
        source_observation_ids=(_observation_id(1),),
        reason_code="invoice_line_material_field_missing",
        confidence=0.91,
    )
    before = baseline.model_dump(mode="json")

    result = apply_targeted_extraction_repair(
        baseline,
        _response(operation),
        evidence_regions=(first_fragment, second_fragment),
    )

    assert baseline.model_dump(mode="json") == before
    assert result.accepted_operation_ids == (_diagnostic_operation_id(operation.operation_id),)
    assert len(result.projection.candidates) == 1
    assert result.projection.candidates[0].description == "Synthetic bolts"
    assert result.projection.row_inventory[0].candidate_ids == (result.projection.candidates[0].candidate_id,)
    assert "invoice_total_unreconciled" not in result.diagnostic.after_issue_codes
    assert result.projection.status is ExtractionRunStatus.NEEDS_REVIEW
    assert result.projection.coverage_invariants_passed is False


def test_replace_changes_only_the_failed_cited_field() -> None:
    baseline, regions = _baseline(first_value="25.00", include_second_candidate=True)
    target = baseline.candidates[0]
    untouched = baseline.candidates[1].model_dump(mode="json")
    operation = ExtractionRepairOperation.model_validate(
        {
            **_operation_payload("replace_candidate_value"),
            "target_candidate_id": target.candidate_id,
            "field_key": "line_value",
            "proposed_value": "20.00",
            "source_observation_ids": tuple(target.observation_ids),
        }
    )

    result = apply_targeted_extraction_repair(
        baseline,
        _response(operation),
        evidence_regions=regions,
    )

    assert result.accepted_operation_ids == (_diagnostic_operation_id(operation.operation_id),)
    assert result.projection.candidates[0].exact_value is not None
    assert result.projection.candidates[0].exact_value.value == Decimal("20.00")
    assert result.projection.candidates[1].model_dump(mode="json") == untouched


def test_mark_not_found_without_failed_check_improvement_is_discarded() -> None:
    baseline, regions = _baseline(
        include_second_candidate=True,
        material_fields=("origin_country",),
    )
    target = baseline.candidates[0]
    operation = ExtractionRepairOperation.model_validate(
        {
            **_operation_payload("mark_not_found"),
            "target_candidate_id": target.candidate_id,
            "field_key": "origin_country",
            "source_observation_ids": tuple(target.observation_ids),
        }
    )

    result = apply_targeted_extraction_repair(
        baseline,
        _response(operation),
        evidence_regions=regions,
    )

    scoped_key = f"line_items[{target.candidate_id}].origin_country"
    assert result.accepted_operation_ids == ()
    assert result.diagnostic.status == "no_improvement"
    assert result.projection == baseline
    assert scoped_key not in result.projection.not_found_keys
    assert scoped_key in result.projection.unresolved_keys


@pytest.mark.parametrize(
    ("target_candidate_id", "source_observation_ids", "expected_code"),
    [
        ("candidate-unknown", None, "unknown_candidate_id"),
        (None, ("obs-unknown",), "unknown_source_observation_id"),
    ],
)
def test_unknown_candidate_or_observation_is_rejected_without_mutation(
    target_candidate_id: str | None,
    source_observation_ids: tuple[str, ...] | None,
    expected_code: str,
) -> None:
    baseline, regions = _baseline(first_value="25.00", include_second_candidate=True)
    target = baseline.candidates[0]
    operation = ExtractionRepairOperation.model_validate(
        {
            **_operation_payload("replace_candidate_value"),
            "target_candidate_id": target_candidate_id or target.candidate_id,
            "field_key": "line_value",
            "proposed_value": "20.00",
            "source_observation_ids": source_observation_ids or tuple(target.observation_ids),
        }
    )
    before = baseline.model_dump(mode="json")

    result = apply_targeted_extraction_repair(
        baseline,
        _response(operation),
        evidence_regions=regions,
    )

    assert result.accepted_operation_ids == ()
    assert result.projection.model_dump(mode="json") == before
    assert expected_code in {rejection.reason_code for rejection in result.rejected_operations}


@pytest.mark.parametrize(
    ("field_key", "proposed_value", "expected_code"),
    [
        ("currency", "USD", "repair_out_of_scope"),
        ("line_value", "999.00", "repair_value_uncited"),
    ],
)
def test_uncited_out_of_scope_and_forbidden_mutations_fail_closed(
    field_key: str,
    proposed_value: str,
    expected_code: str,
) -> None:
    baseline, regions = _baseline(first_value="25.00", include_second_candidate=True)
    target = baseline.candidates[0]
    operation = ExtractionRepairOperation.model_validate(
        {
            **_operation_payload("replace_candidate_value"),
            "target_candidate_id": target.candidate_id,
            "field_key": field_key,
            "proposed_value": proposed_value,
            "source_observation_ids": tuple(target.observation_ids),
        }
    )
    before = baseline.model_dump(mode="json")

    result = apply_targeted_extraction_repair(
        baseline,
        _response(operation),
        evidence_regions=regions,
    )

    assert result.projection.model_dump(mode="json") == before
    assert expected_code in {rejection.reason_code for rejection in result.rejected_operations}


def test_forbidden_domain_mutation_is_rejected_at_the_parse_boundary() -> None:
    payload = _operation_payload("replace_candidate_value")
    payload["field_key"] = "final_taric_code"
    raw = json.dumps(
        {
            "schema_version": "extraction_repair_response.v1",
            "operations": [payload],
        },
        default=lambda value: value.model_dump(mode="json"),
    )

    parsed = parse_extraction_repair_response(raw)

    assert parsed.response is None
    assert parsed.issue_code


def test_repeated_signature_is_rejected_idempotently() -> None:
    baseline, regions = _baseline()
    operation = ExtractionRepairOperation.model_validate(
        {
            **_operation_payload("add_candidate"),
            "proposed_candidates": (_candidate_payload(2),),
            "source_observation_ids": (_observation_id(2),),
        }
    )
    response = _response(operation)
    signature = extraction_repair_signature(response)

    result = apply_targeted_extraction_repair(
        baseline,
        response,
        evidence_regions=regions,
        prior_repair_signatures=(signature,),
    )

    assert result.accepted_operation_ids == ()
    assert result.projection.model_dump(mode="json") == baseline.model_dump(mode="json")
    assert "repair_repeated_signature" in {rejection.reason_code for rejection in result.rejected_operations}


@pytest.mark.parametrize("raw", ["", "not json", "[]", "{}"])
def test_malformed_repair_response_is_rejected(raw: str) -> None:
    parsed = parse_extraction_repair_response(raw)

    assert parsed.response is None
    assert parsed.issue_code


def test_signature_is_order_independent_and_contains_no_document_values() -> None:
    first = ExtractionRepairOperation.model_validate(_operation_payload("add_candidate"))
    second = ExtractionRepairOperation.model_validate(_operation_payload("mark_not_found"))
    forward = extraction_repair_signature(_response(first, second))
    reverse = extraction_repair_signature(_response(second, first))

    assert forward == reverse
    assert len(forward) == 64
    assert "Synthetic" not in forward


def test_eligibility_selects_failed_source_scope_only() -> None:
    baseline, _regions = _baseline()

    eligible = select_eligible_repair_issues(baseline.coverage)

    assert eligible
    assert all(issue.source_observation_ids for issue in eligible)
    assert {issue.code for issue in eligible} <= {
        "source_row_unresolved",
        "invoice_total_unreconciled",
        "invoice_line_material_field_missing",
        "quantity_price_reconciliation_failed",
    }


def test_split_and_join_unsafe_identity_shapes_fail_closed() -> None:
    baseline, regions = _baseline(first_value="25.00", include_second_candidate=True)
    first, second = baseline.candidates
    split = ExtractionRepairOperation.model_validate(
        {
            **_operation_payload("split_candidate"),
            "target_candidate_id": first.candidate_id,
            "proposed_candidates": (
                _candidate_payload(1, description="Synthetic washers A"),
                _candidate_payload(1, description="Synthetic washers B"),
            ),
            "source_observation_ids": tuple(first.observation_ids),
        }
    )
    join = ExtractionRepairOperation.model_validate(
        {
            **_operation_payload("join_row_fragments"),
            "target_candidate_id": first.candidate_id,
            "related_candidate_ids": (second.candidate_id,),
            "proposed_candidates": (
                ExtractionRepairCandidatePayload(
                    description="Invented joined row",
                    source_observation_ids=tuple([*first.observation_ids, *second.observation_ids]),
                ),
            ),
            "source_observation_ids": tuple([*first.observation_ids, *second.observation_ids]),
        }
    )

    for operation in (split, join):
        result = apply_targeted_extraction_repair(
            baseline,
            _response(operation),
            evidence_regions=regions,
        )
        assert result.accepted_operation_ids == ()
        assert result.projection.model_dump(mode="json") == baseline.model_dump(mode="json")
        assert result.rejected_operations


def test_two_missing_rows_can_be_added_in_the_single_allowed_pass() -> None:
    """Independent source rows use distinct mutation identities in one response."""

    first, first_inventory = _candidate(
        1,
        description="Synthetic washers",
        quantity="2",
        unit_price="10.00",
        value="20.00",
    )
    second_region = _region(
        2,
        "Synthetic bolts | 3 EA | 5.00 EUR | 15.00 EUR",
    )
    third_region = _region(
        3,
        "Synthetic nuts | 3 EA | 5.00 EUR | 15.00 EUR",
    )
    unresolved_rows = tuple(
        ExtractionRowInventoryItem(
            source_row_id=region.source_row_id or "",
            source_sequence=sequence,
            source_observation_ids=region.observation_ids,
            disposition="unresolved",
            reason_codes=("source_row_unresolved",),
        )
        for sequence, region in ((2, second_region), (3, third_region))
    )
    evaluation_input = InvoiceCoverageEvaluationInput(
        document_id=_DOCUMENT_ID,
        segment_id=_SEGMENT_ID,
        candidates=(first,),
        row_inventory=(first_inventory, *unresolved_rows),
        invoice_signal_count=4,
        source_table_count=1,
        declared_total=_exact("50.00", currency="EUR"),
        declared_subtotal=_exact("50.00", currency="EUR"),
        transaction_currency="EUR",
        require_balanced=True,
        required_line_fields=("description", "line_value", "currency"),
    )
    baseline = _result_from_evaluation_input(
        evaluation_input,
        declared_total="50.00",
    )
    add_second = ExtractionRepairOperation(
        operation_id="repair-add-second-row",
        operation="add_candidate",
        proposed_candidates=(_candidate_payload(2),),
        source_observation_ids=(_observation_id(2),),
        reason_code="source_row_unresolved",
    )
    add_third = ExtractionRepairOperation(
        operation_id="repair-add-third-row",
        operation="add_candidate",
        proposed_candidates=(_candidate_payload(3, description="Synthetic nuts"),),
        source_observation_ids=(_observation_id(3),),
        reason_code="source_row_unresolved",
    )

    result = apply_targeted_extraction_repair(
        baseline,
        _response(add_second, add_third),
        evidence_regions=(
            _region(
                1,
                "Synthetic washers | 2 EA | 10.00 EUR | 20.00 EUR",
            ),
            second_region,
            third_region,
        ),
    )

    assert result.accepted_operation_ids == (
        _diagnostic_operation_id(add_second.operation_id),
        _diagnostic_operation_id(add_third.operation_id),
    )
    assert [candidate.description for candidate in result.projection.candidates] == [
        "Synthetic washers",
        "Synthetic bolts",
        "Synthetic nuts",
    ]
    assert "source_row_unresolved" not in result.diagnostic.after_issue_codes
    assert "invoice_total_unreconciled" not in result.diagnostic.after_issue_codes


def test_payload_values_cannot_cross_rows_or_match_numeric_substrings() -> None:
    """Each payload is tied to its own row and complete evidence tokens."""

    baseline, regions = _baseline(
        first_value="25.00",
        include_second_candidate=True,
    )
    first = baseline.candidates[0]
    prefix_replace = ExtractionRepairOperation(
        operation_id="repair-numeric-prefix",
        operation="replace_candidate_value",
        target_candidate_id=first.candidate_id,
        field_key="line_value",
        proposed_value="1",
        source_observation_ids=tuple(first.observation_ids),
        reason_code="invoice_total_unreconciled",
    )
    swapped_split = ExtractionRepairOperation(
        operation_id="repair-cross-row-split",
        operation="split_candidate",
        target_candidate_id=first.candidate_id,
        proposed_candidates=(
            _candidate_payload(1, description="Synthetic bolts"),
            _candidate_payload(2, description="Synthetic washers"),
        ),
        source_observation_ids=(_observation_id(1), _observation_id(2)),
        reason_code="candidate_inventory_ownership_conflict",
    )

    prefix_result = apply_targeted_extraction_repair(
        baseline,
        _response(prefix_replace),
        evidence_regions=regions,
    )
    split_result = apply_targeted_extraction_repair(
        baseline,
        _response(swapped_split),
        evidence_regions=regions,
    )

    assert "repair_value_uncited" in {rejection.reason_code for rejection in prefix_result.rejected_operations}
    # The arithmetic-only baseline does not authorize a structural split; even
    # if it did, the row-swapped payloads cannot pass value citation checks.
    assert split_result.accepted_operation_ids == ()
    assert {rejection.reason_code for rejection in split_result.rejected_operations} & {
        "repair_out_of_scope",
        "repair_value_uncited",
    }


def test_structural_repair_cannot_delete_a_candidate_from_another_row() -> None:
    """Every join target must share the cited fragment row and failed scope."""

    baseline, _regions = _baseline(
        include_second_candidate=True,
        material_fields=("origin_country",),
    )
    first, second = baseline.candidates
    fragments = (
        _region(
            1,
            "Synthetic washers | 2 EA",
            fragment_index=1,
            fragment_count=2,
        ),
        _region(
            1,
            "10.00 EUR | 20.00 EUR",
            fragment_index=2,
            fragment_count=2,
        ),
    )
    join = ExtractionRepairOperation(
        operation_id="repair-cross-row-join",
        operation="join_row_fragments",
        target_candidate_id=first.candidate_id,
        related_candidate_ids=(second.candidate_id,),
        proposed_candidates=(
            _candidate_payload(
                1,
                description="Synthetic washers",
                quantity="2",
                unit_price="10.00",
                line_value="20.00",
            ),
        ),
        source_observation_ids=(_observation_id(1),),
        reason_code="invoice_line_material_field_missing",
    )

    result = apply_targeted_extraction_repair(
        baseline,
        _response(join),
        evidence_regions=fragments,
    )

    assert result.accepted_operation_ids == ()
    assert result.projection == baseline
    assert {rejection.reason_code for rejection in result.rejected_operations} & {
        "repair_target_out_of_scope",
        "repair_join_target_identity_mismatch",
    }


def test_mark_not_found_is_replayable_only_with_real_failed_check_improvement() -> None:
    """Explicit absence is evaluator input and cannot hide a newly broken field."""

    baseline, regions = _baseline(material_fields=("origin_country",))
    target = baseline.candidates[0]
    cited_second = _region(
        2,
        "Synthetic bolts | 3 EA | 5.00 EUR | 15.00 EUR | DE",
    )
    add = ExtractionRepairOperation.model_validate(
        {
            **_operation_payload("add_candidate"),
            "operation_id": "repair-add-missing-row",
            "proposed_candidates": (
                _candidate_payload(2).model_copy(
                    update={"origin_country": "DE"},
                ),
            ),
            "source_observation_ids": (_observation_id(2),),
        }
    )
    mark = ExtractionRepairOperation.model_validate(
        {
            **_operation_payload("mark_not_found"),
            "operation_id": "repair-mark-origin-absent",
            "target_candidate_id": target.candidate_id,
            "field_key": "origin_country",
            "source_observation_ids": tuple(target.observation_ids),
        }
    )

    result = apply_targeted_extraction_repair(
        baseline,
        _response(add, mark),
        evidence_regions=(regions[0], cited_second),
    )

    scoped_key = f"line_items[{target.candidate_id}].origin_country"
    assert result.diagnostic.status == "projected"
    assert scoped_key in result.projection.not_found_keys
    assert scoped_key not in result.projection.unresolved_keys
    assert result.projection.coverage_evaluation_input is not None
    assert scoped_key in (result.projection.coverage_evaluation_input.explicit_not_found_keys)
    replayed = evaluate_invoice_line_coverage(result.projection.coverage_evaluation_input)
    assert list(replayed.not_found_keys) == result.projection.not_found_keys
    assert list(replayed.unresolved_keys) == result.projection.unresolved_keys

    destructive_mark = mark.model_copy(
        update={"field_key": "line_value"},
    )
    rejected = apply_targeted_extraction_repair(
        _baseline()[0],
        _response(add, destructive_mark),
        evidence_regions=(regions[0], cited_second),
    )
    assert rejected.diagnostic.status == "no_improvement"
    assert rejected.projection == _baseline()[0]


def test_provider_identifiers_are_opaque_in_rejection_diagnostics() -> None:
    """Hostile technical-looking IDs never become a diagnostic content channel."""

    baseline, regions = _baseline(
        first_value="25.00",
        include_second_candidate=True,
    )
    operation = ExtractionRepairOperation(
        operation_id="CUSTOMER_ACME_123",
        operation="replace_candidate_value",
        target_candidate_id="candidate-CUSTOMER_ACME_123",
        field_key="line_value",
        proposed_value="20.00",
        source_observation_ids=("obs-CUSTOMER_ACME_123",),
        reason_code="invoice_total_unreconciled",
    )

    result = apply_targeted_extraction_repair(
        baseline,
        _response(operation),
        evidence_regions=regions,
    )
    serialized = result.diagnostic.model_dump_json()

    assert "CUSTOMER_ACME_123" not in serialized
    assert result.rejected_operations[0].operation_id.startswith("repair-op-")
    assert result.rejected_operations[0].target_candidate_ids[0].startswith("repair-candidate-")
    assert result.rejected_operations[0].source_observation_ids[0].startswith("repair-observation-")


def test_repair_execution_metrics_do_not_change_extraction_content_identity() -> None:
    """Latency, token, and cost audit values are not semantic extraction data."""

    baseline, regions = _baseline()
    operation = ExtractionRepairOperation.model_validate(
        {
            **_operation_payload("add_candidate"),
            "proposed_candidates": (_candidate_payload(2),),
            "source_observation_ids": (_observation_id(2),),
        }
    )
    result = apply_targeted_extraction_repair(
        baseline,
        _response(operation),
        evidence_regions=regions,
    )
    diagnostic = result.projection.repair_attempts[0]
    with_different_metrics = result.projection.model_copy(
        deep=True,
        update={
            "repair_attempts": [
                diagnostic.model_copy(
                    update={
                        "duration_ms": 987,
                        "input_token_estimate": 321,
                        "output_token_estimate": 123,
                        "estimated_cost_usd": Decimal("0.42"),
                    }
                )
            ]
        },
    )

    assert with_different_metrics.content_sha256 == (result.projection.content_sha256)


def test_raw_response_application_and_diagnostics_are_value_safe() -> None:
    baseline, regions = _baseline()
    operation = ExtractionRepairOperation.model_validate(
        {
            **_operation_payload("add_candidate"),
            "proposed_candidates": (_candidate_payload(2),),
            "source_observation_ids": (_observation_id(2),),
        }
    )
    raw = json.dumps(_response(operation).model_dump(mode="json"))

    result = apply_targeted_extraction_repair(
        baseline,
        raw,
        evidence_regions=regions,
    )
    diagnostic_json = result.diagnostic.model_dump_json()

    assert result.diagnostic.provider_call_count == 1
    assert "Synthetic bolts" not in diagnostic_json
    assert "15.00" not in diagnostic_json
