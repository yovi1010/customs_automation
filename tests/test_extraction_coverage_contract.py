"""Contract tests for versioned extraction values and coverage decisions."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError

from customs_assistant.batch.document_intelligence.models import (
    DocumentRole,
    DocumentType,
    ExtractionCoverageReport,
    ExtractionRowInventoryItem,
    ExtractionRunStatus,
    GoodsLineCandidate,
    InvoiceCoverageEvaluationInput,
    InvoiceCoverageEvaluationResult,
    InvoiceCoverageReplayInputs,
    InvoiceLineExtractionResult,
    InvoiceLineExtractionState,
    SchemaExtractionResult,
    SchemaFieldValue,
    SchemaLineItem,
)
from customs_assistant.core.models import EvidenceProvenance
from customs_assistant.core.observations import (
    ExactCustomsNumber,
    ExtractionSourceRowIdentity,
    build_extraction_candidate_id,
    build_extraction_observation_id,
    build_extraction_source_row_id,
)

if TYPE_CHECKING:
    from collections.abc import Callable

_SOURCE_IDENTITIES = [
    ExtractionSourceRowIdentity(
        document_id="document-1",
        segment_id="segment-1",
        line_number=line_number,
    )
    for line_number in (1, 2)
]
_CANDIDATE_ID = build_extraction_candidate_id(
    _SOURCE_IDENTITIES[0],
    candidate_kind="source_row",
)
_OBSERVATION_IDS = [
    build_extraction_observation_id(identity) for identity in _SOURCE_IDENTITIES
]
_SELECTED_KEYS = ["invoice.number", "invoice.date"]
_ALTERNATIVE_KEYS = ["invoice.currency"]
_NOT_FOUND_KEYS = ["invoice.incoterm", "invoice.payment_terms"]
_UNRESOLVED_KEYS = ["invoice.delivery_reference", "invoice.purchase_order"]
_LINE_DESCRIPTION_KEY = f"line_items[{_CANDIDATE_ID}].description"


def _coverage(
    *,
    status: ExtractionRunStatus = ExtractionRunStatus.NEEDS_REVIEW,
    line_state: InvoiceLineExtractionState = (InvoiceLineExtractionState.AMBIGUOUS_NEEDS_REVIEW),
) -> ExtractionCoverageReport:
    """Return a valid one-row coverage report for the requested state."""

    complete = status == ExtractionRunStatus.COMPLETE
    return ExtractionCoverageReport(
        status=status,
        line_state=line_state,
        invoice_signal_count=4,
        source_table_count=1,
        source_row_signal_count=1,
        candidate_row_count=1,
        accepted_row_count=1,
        duplicate_candidate_count=0,
        header_required_missing=[] if complete else list(_NOT_FOUND_KEYS),
        material_field_missing=[] if complete else ["line.origin_country", "line.hs_code"],
        unresolved_gap_codes=[] if complete else ["header_ambiguous", "origin_not_printed"],
        quantity_price_checks_passed=True,
        line_total_check_passed=True,
        currency_check_passed=True,
        source_anchor_check_passed=True,
        candidate_row_ids=[_CANDIDATE_ID],
        accepted_candidate_ids=[_CANDIDATE_ID],
        duplicate_candidate_ids=[],
        input_observation_ids=list(_OBSERVATION_IDS),
    )


def _inventory() -> ExtractionRowInventoryItem:
    """Return the source-row inventory item used by valid result fixtures."""

    return ExtractionRowInventoryItem(
        source_row_id=build_extraction_source_row_id(_SOURCE_IDENTITIES[0]),
        source_sequence=1,
        candidate_ids=[_CANDIDATE_ID],
        source_observation_ids=list(_OBSERVATION_IDS),
        disposition="accepted",
        reason_codes=["source_row_candidate"],
    )


def _source_provenance() -> list[EvidenceProvenance]:
    """Return source positions whose canonical IDs back the test row."""

    return [
        EvidenceProvenance(
            source_document_id=identity.document_id,
            source_segment_id=identity.segment_id or "",
            line_number=identity.line_number,
            observation_ids=[build_extraction_observation_id(identity)],
        )
        for identity in _SOURCE_IDENTITIES
    ]


def _exact_numbers() -> tuple[ExactCustomsNumber, ExactCustomsNumber, ExactCustomsNumber]:
    """Return exact EU-formatted quantity, price, and total contracts."""

    return (
        ExactCustomsNumber.parse("1.234,500", locale="bg-BG"),
        ExactCustomsNumber.parse("2,7500", locale="bg-BG", currency="EUR"),
        ExactCustomsNumber.parse("3.394,1250", locale="bg-BG", currency="EUR"),
    )


def _schema_result(
    *,
    decided_at: datetime | None = None,
) -> SchemaExtractionResult:
    """Return a current schema result with every requested key accounted for."""

    exact_quantity, exact_unit_price, exact_line_value = _exact_numbers()
    requested_keys = [
        *_SELECTED_KEYS,
        *_ALTERNATIVE_KEYS,
        *_NOT_FOUND_KEYS,
        *_UNRESOLVED_KEYS,
        _LINE_DESCRIPTION_KEY,
    ]
    return SchemaExtractionResult(
        schema_version="schema_extraction_result.v2",
        run_id="run-schema-1",
        document_id="document-1",
        segment_id="segment-1",
        input_artifact_ids=["artifact-1", "artifact-2"],
        input_observation_ids=list(_OBSERVATION_IDS),
        extractor_profile_version="schema-profile.v2",
        status=ExtractionRunStatus.NEEDS_REVIEW,
        coverage=_coverage(),
        requested_keys=requested_keys,
        not_found_keys=list(_NOT_FOUND_KEYS),
        unresolved_keys=list(_UNRESOLVED_KEYS),
        row_inventory=[_inventory()],
        document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE,
        fields=[
            SchemaFieldValue(key="invoice.number", value="INV-001"),
            SchemaFieldValue(key="invoice.date", value="2026-07-16"),
        ],
        alternatives=[SchemaFieldValue(key="invoice.currency", value="EUR")],
        line_items=[
            SchemaLineItem(
                candidate_id=_CANDIDATE_ID,
                observation_ids=list(_OBSERVATION_IDS),
                description="Synthetic test goods",
                quantity=float(exact_quantity.value or Decimal(0)),
                exact_quantity=exact_quantity,
                unit="kg",
                unit_price=float(exact_unit_price.value or Decimal(0)),
                exact_unit_price=exact_unit_price,
                line_value=float(exact_line_value.value or Decimal(0)),
                exact_line_value=exact_line_value,
                currency="EUR",
                source_provenance=_source_provenance(),
            )
        ],
        decided_at=decided_at or datetime(2026, 7, 16, 8, 30, tzinfo=UTC),
    )


def _invoice_result() -> InvoiceLineExtractionResult:
    """Return a current invoice-row result with exact values and source IDs."""

    exact_quantity, exact_unit_price, exact_line_value = _exact_numbers()
    row_prefix = f"line_items[{_CANDIDATE_ID}]"
    return InvoiceLineExtractionResult(
        schema_version="invoice_line_extraction_result.v2",
        run_id="run-invoice-1",
        document_id="document-1",
        segment_id="segment-1",
        input_artifact_ids=["artifact-1", "artifact-2"],
        input_observation_ids=list(_OBSERVATION_IDS),
        extractor_profile_version="invoice-profile.v2",
        status=ExtractionRunStatus.NEEDS_REVIEW,
        coverage=_coverage(),
        requested_keys=[
            f"{row_prefix}.description",
            f"{row_prefix}.quantity",
            f"{row_prefix}.unit_price",
            f"{row_prefix}.origin_country",
        ],
        not_found_keys=[f"{row_prefix}.origin_country"],
        unresolved_keys=[],
        row_inventory=[_inventory()],
        candidates=[
            GoodsLineCandidate(
                candidate_id=_CANDIDATE_ID,
                description="Synthetic test goods",
                quantity=float(exact_quantity.value or Decimal(0)),
                exact_quantity=exact_quantity,
                unit="kg",
                unit_price=float(exact_unit_price.value or Decimal(0)),
                exact_unit_price=exact_unit_price,
                value=float(exact_line_value.value or Decimal(0)),
                exact_value=exact_line_value,
                currency="EUR",
                observation_ids=list(_OBSERVATION_IDS),
                provenance=_source_provenance(),
            )
        ],
        state=InvoiceLineExtractionState.AMBIGUOUS_NEEDS_REVIEW,
        coverage_invariants_passed=False,
        unresolved_gaps=["origin_not_printed"],
    )


def _payload(model: SchemaExtractionResult | InvoiceLineExtractionResult) -> dict[str, object]:
    """Dump a model without its computed content digest for mutation tests."""

    return model.model_dump(mode="json", exclude={"content_sha256"})


def _complete_invoice_payload() -> dict[str, object]:
    """Return a current v2 payload that makes a trusted COMPLETE claim."""

    payload = _payload(_invoice_result())
    payload.update(
        {
            "status": ExtractionRunStatus.COMPLETE.value,
            "state": InvoiceLineExtractionState.COMPLETE.value,
            "coverage_invariants_passed": True,
            "unresolved_gaps": [],
        }
    )
    coverage = payload["coverage"]
    assert isinstance(coverage, dict)
    coverage.update(
        {
            "evaluator_version": "invoice_coverage.v1",
            "input_sha256": "a" * 64,
            "status": ExtractionRunStatus.COMPLETE.value,
            "line_state": InvoiceLineExtractionState.COMPLETE.value,
            "header_required_missing": [],
            "material_field_missing": [],
            "unresolved_gap_codes": [],
            "source_anchor_check_passed": True,
        }
    )
    return payload


def test_schema_result_accounts_for_every_requested_key_exactly_once() -> None:
    """Selected, alternative, not-found, and unresolved keys are exhaustive."""

    result = _schema_result()
    selected = {
        *(field.key for field in result.fields),
        _LINE_DESCRIPTION_KEY,
    }
    alternatives = {field.key for field in result.alternatives}
    not_found = set(result.not_found_keys)
    unresolved = set(result.unresolved_keys)

    assert set(result.requested_keys) == selected | alternatives | not_found | unresolved
    assert not selected & alternatives
    assert not selected & not_found
    assert not selected & unresolved
    assert not alternatives & not_found
    assert not alternatives & unresolved
    assert not not_found & unresolved

    restored = SchemaExtractionResult.model_validate_json(result.model_dump_json())
    assert restored.requested_keys == result.requested_keys
    assert restored.not_found_keys == result.not_found_keys
    assert restored.unresolved_keys == result.unresolved_keys


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        ("unaccounted", "requested extraction key is unaccounted"),
        ("not_found_selected", "not-found keys cannot overlap"),
        ("unresolved_alternative", "unresolved keys cannot overlap"),
        ("disposition_not_requested", "must be requested"),
    ],
)
def test_schema_result_rejects_overlap_and_unaccounted_requested_keys(
    mutation: str,
    message: str,
) -> None:
    """A requested key cannot disappear or occupy conflicting dispositions."""

    payload = _payload(_schema_result())
    requested = payload["requested_keys"]
    not_found = payload["not_found_keys"]
    unresolved = payload["unresolved_keys"]
    assert isinstance(requested, list)
    assert isinstance(not_found, list)
    assert isinstance(unresolved, list)

    if mutation == "unaccounted":
        requested.append("invoice.unaccounted")
    elif mutation == "not_found_selected":
        not_found.append("invoice.number")
    elif mutation == "unresolved_alternative":
        unresolved.append("invoice.currency")
    else:
        not_found.append("invoice.not_requested")

    with pytest.raises(ValidationError, match=message):
        SchemaExtractionResult.model_validate(payload)


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        ("unaccounted", "requested invoice extraction key is unaccounted"),
        ("not_found_selected", "invoice not-found keys cannot overlap"),
        ("unresolved_selected", "invoice unresolved keys cannot overlap"),
        ("not_found_unresolved", "invoice not-found keys cannot overlap"),
        ("disposition_not_requested", "must be requested"),
    ],
)
def test_invoice_result_rejects_overlap_and_unaccounted_requested_keys(
    mutation: str,
    message: str,
) -> None:
    """Invoice row fields are exhaustively assigned to one disposition."""

    payload = _payload(_invoice_result())
    requested = payload["requested_keys"]
    not_found = payload["not_found_keys"]
    unresolved = payload["unresolved_keys"]
    assert isinstance(requested, list)
    assert isinstance(not_found, list)
    assert isinstance(unresolved, list)

    description_key = f"line_items[{_CANDIDATE_ID}].description"
    quantity_key = f"line_items[{_CANDIDATE_ID}].quantity"
    origin_key = f"line_items[{_CANDIDATE_ID}].origin_country"
    if mutation == "unaccounted":
        requested.append(f"line_items[{_CANDIDATE_ID}].unaccounted")
    elif mutation == "not_found_selected":
        not_found.append(description_key)
    elif mutation == "unresolved_selected":
        unresolved.append(quantity_key)
    elif mutation == "not_found_unresolved":
        unresolved.append(origin_key)
    else:
        not_found.append(f"line_items[{_CANDIDATE_ID}].not_requested")

    with pytest.raises(ValidationError, match=message):
        InvoiceLineExtractionResult.model_validate(payload)


def test_schema_result_rejects_selected_key_repeated_as_alternative() -> None:
    """An alternative cannot duplicate a selected field key."""

    payload = _payload(_schema_result())
    alternatives = payload["alternatives"]
    assert isinstance(alternatives, list)
    alternatives.append(
        {
            "key": "invoice.number",
            "value": "INV-ALTERNATIVE",
            "source_excerpt": "Invoice INV-ALTERNATIVE",
        }
    )

    with pytest.raises(ValidationError, match="selected and alternative schema keys must be disjoint"):
        SchemaExtractionResult.model_validate(payload)


def test_coverage_rejects_unknown_candidate_reference() -> None:
    """Accepted and duplicate IDs must belong to the candidate inventory."""

    with pytest.raises(ValidationError, match="unknown candidate_id"):
        ExtractionCoverageReport(
            candidate_row_count=1,
            accepted_row_count=1,
            candidate_row_ids=[_CANDIDATE_ID],
            accepted_candidate_ids=["candidate-invented"],
        )


@pytest.mark.parametrize(
    ("result_factory", "marker", "message"),
    [
        (
            _schema_result,
            "legacy_schema_coverage_not_recomputed",
            "legacy schema migration marker is reserved",
        ),
        (
            _invoice_result,
            "legacy_invoice_coverage_not_recomputed",
            "legacy invoice migration marker is reserved",
        ),
    ],
)
def test_current_results_reject_reserved_legacy_migration_markers(
    result_factory: Callable[[], SchemaExtractionResult | InvoiceLineExtractionResult],
    marker: str,
    message: str,
) -> None:
    """A caller cannot bypass current-contract validation with a legacy marker."""

    payload = _payload(result_factory())
    payload["migration_issue_codes"] = [marker]

    model = SchemaExtractionResult if marker.startswith("legacy_schema") else InvoiceLineExtractionResult
    with pytest.raises(ValidationError, match=message):
        model.model_validate(payload)


@pytest.mark.parametrize(
    ("result", "future_version", "model", "message"),
    [
        (
            _schema_result(),
            "schema_extraction_result.v3",
            SchemaExtractionResult,
            "unsupported schema extraction schema_version",
        ),
        (
            _invoice_result(),
            "invoice_line_extraction_result.v3",
            InvoiceLineExtractionResult,
            "unsupported invoice extraction schema_version",
        ),
    ],
)
def test_results_reject_unknown_future_schema_versions(
    result: SchemaExtractionResult | InvoiceLineExtractionResult,
    future_version: str,
    model: type[SchemaExtractionResult] | type[InvoiceLineExtractionResult],
    message: str,
) -> None:
    """Unknown future payloads fail closed instead of being treated as legacy."""

    payload = _payload(result)
    payload["schema_version"] = future_version

    with pytest.raises(ValidationError, match=message):
        model.model_validate(payload)


def test_frozen_coverage_and_inventory_do_not_expose_mutable_lists() -> None:
    """Validated audit contracts cannot be invalidated by in-place mutation."""

    coverage = _coverage()
    inventory = _inventory()

    assert isinstance(coverage.header_required_missing, tuple)
    assert isinstance(coverage.material_field_missing, tuple)
    assert isinstance(coverage.unresolved_gap_codes, tuple)
    assert isinstance(coverage.candidate_row_ids, tuple)
    assert isinstance(coverage.accepted_candidate_ids, tuple)
    assert isinstance(coverage.duplicate_candidate_ids, tuple)
    assert isinstance(coverage.input_observation_ids, tuple)
    assert isinstance(inventory.candidate_ids, tuple)
    assert isinstance(inventory.source_observation_ids, tuple)
    assert isinstance(inventory.reason_codes, tuple)


def test_coverage_rejects_candidate_accepted_and_duplicated_at_once() -> None:
    """One candidate cannot occupy two mutually exclusive dispositions."""

    with pytest.raises(ValidationError, match="accepted and duplicate candidate IDs must be disjoint"):
        ExtractionCoverageReport(
            candidate_row_count=1,
            accepted_row_count=1,
            duplicate_candidate_count=1,
            candidate_row_ids=[_CANDIDATE_ID],
            accepted_candidate_ids=[_CANDIDATE_ID],
            duplicate_candidate_ids=[_CANDIDATE_ID],
        )


def test_complete_coverage_requires_every_candidate_disposition() -> None:
    """Complete coverage cannot silently omit a candidate's disposition."""

    with pytest.raises(
        ValidationError,
        match="complete coverage must account for every candidate disposition",
    ):
        ExtractionCoverageReport(
            status=ExtractionRunStatus.COMPLETE,
            line_state=InvoiceLineExtractionState.COMPLETE,
            candidate_row_count=2,
            accepted_row_count=1,
            candidate_row_ids=[_CANDIDATE_ID, "candidate-row-2"],
            accepted_candidate_ids=[_CANDIDATE_ID],
            source_anchor_check_passed=True,
        )


def test_signal_bearing_complete_coverage_requires_an_accepted_candidate() -> None:
    """Invoice signals cannot produce a vacuous zero-row COMPLETE decision."""

    with pytest.raises(
        ValidationError,
        match="signal-bearing complete coverage requires an accepted candidate",
    ):
        ExtractionCoverageReport(
            status=ExtractionRunStatus.COMPLETE,
            line_state=InvoiceLineExtractionState.COMPLETE,
            invoice_signal_count=1,
            source_anchor_check_passed=True,
        )


def test_invoice_evaluation_rejects_bypassed_empty_complete_coverage() -> None:
    """Nested model-copy state cannot make an empty evaluation successful."""

    unsafe_coverage = ExtractionCoverageReport().model_copy(
        update={
            "status": ExtractionRunStatus.COMPLETE,
            "line_state": InvoiceLineExtractionState.COMPLETE,
            "source_anchor_check_passed": True,
        }
    )

    with pytest.raises(
        ValidationError,
        match="complete invoice coverage evaluation requires an accepted candidate",
    ):
        InvoiceCoverageEvaluationResult(
            coverage=unsafe_coverage,
            coverage_invariants_passed=True,
        )

    with pytest.raises(
        ValidationError,
        match="legacy passed invoice coverage requires an accepted candidate",
    ):
        InvoiceCoverageEvaluationInput(
            document_id="document-empty-evaluation",
            legacy_coverage=unsafe_coverage,
            legacy_coverage_invariants_passed=True,
        )


def test_invoice_result_rejects_bypassed_empty_complete_coverage() -> None:
    """A current persisted result requires at least one accepted invoice row."""

    unsafe_coverage = ExtractionCoverageReport().model_copy(
        update={
            "evaluator_version": "invoice_coverage.v1",
            "input_sha256": "a" * 64,
            "status": ExtractionRunStatus.COMPLETE,
            "line_state": InvoiceLineExtractionState.COMPLETE,
            "source_anchor_check_passed": True,
        }
    )

    with pytest.raises(
        ValidationError,
        match="complete invoice extraction requires an accepted candidate",
    ):
        InvoiceLineExtractionResult(
            schema_version="invoice_line_extraction_result.v2",
            status=ExtractionRunStatus.COMPLETE,
            coverage=unsafe_coverage,
            coverage_inputs=InvoiceCoverageReplayInputs(),
            state=InvoiceLineExtractionState.COMPLETE,
            coverage_invariants_passed=True,
        )


def test_complete_invoice_payload_rejects_reason_only_excluded_row() -> None:
    """Historical reason labels cannot suppress a row during COMPLETE load."""

    payload = _complete_invoice_payload()
    row_inventory = payload["row_inventory"]
    coverage = payload["coverage"]
    assert isinstance(row_inventory, list)
    assert isinstance(coverage, dict)
    row_inventory.append(
        ExtractionRowInventoryItem(
            source_row_id=build_extraction_source_row_id(_SOURCE_IDENTITIES[1]),
            source_sequence=2,
            source_observation_ids=[_OBSERVATION_IDS[1]],
            disposition="excluded",
            reason_codes=["table_header"],
        ).model_dump(mode="json")
    )
    coverage["source_row_signal_count"] = 2

    with pytest.raises(
        ValidationError,
        match="complete invoice extraction requires proven excluded rows",
    ):
        InvoiceLineExtractionResult.model_validate(payload)


def test_complete_invoice_payload_rejects_reason_only_duplicate_row() -> None:
    """Historical duplicate labels require evaluator-stamped parser proof."""

    payload = _complete_invoice_payload()
    candidates = payload["candidates"]
    row_inventory = payload["row_inventory"]
    coverage = payload["coverage"]
    assert isinstance(candidates, list)
    assert isinstance(row_inventory, list)
    assert isinstance(coverage, dict)

    duplicate_candidate_id = build_extraction_candidate_id(
        _SOURCE_IDENTITIES[1],
        candidate_kind="source_row",
    )
    exact_quantity, exact_unit_price, exact_line_value = _exact_numbers()
    duplicate_candidate = GoodsLineCandidate(
        candidate_id=duplicate_candidate_id,
        description="Synthetic test goods",
        quantity=float(exact_quantity.value or Decimal(0)),
        exact_quantity=exact_quantity,
        unit="kg",
        unit_price=float(exact_unit_price.value or Decimal(0)),
        exact_unit_price=exact_unit_price,
        value=float(exact_line_value.value or Decimal(0)),
        exact_value=exact_line_value,
        currency="EUR",
        observation_ids=[_OBSERVATION_IDS[1]],
        provenance=[_source_provenance()[1]],
    )
    candidates.append(duplicate_candidate.model_dump(mode="json"))
    row_inventory.append(
        ExtractionRowInventoryItem(
            source_row_id=build_extraction_source_row_id(_SOURCE_IDENTITIES[1]),
            source_sequence=2,
            candidate_ids=[duplicate_candidate_id],
            source_observation_ids=[_OBSERVATION_IDS[1]],
            disposition="duplicate",
            reason_codes=["exact_source_duplicate"],
        ).model_dump(mode="json")
    )
    coverage.update(
        {
            "source_row_signal_count": 2,
            "candidate_row_count": 2,
            "duplicate_candidate_count": 1,
            "candidate_row_ids": [_CANDIDATE_ID, duplicate_candidate_id],
            "duplicate_candidate_ids": [duplicate_candidate_id],
        }
    )

    with pytest.raises(
        ValidationError,
        match="complete invoice extraction requires proven duplicate rows",
    ):
        InvoiceLineExtractionResult.model_validate(payload)


@pytest.mark.parametrize(
    ("target", "field", "unknown_id", "message"),
    [
        ("schema_row", "candidate_ids", "candidate-invented", "unknown candidate_id"),
        ("schema_row", "source_observation_ids", "obs-invented", "unknown observation_id"),
        ("schema_value", "observation_ids", "obs-invented", "unknown observation_id"),
        ("invoice_row", "candidate_ids", "candidate-invented", "unknown candidate_id"),
        ("invoice_row", "source_observation_ids", "obs-invented", "unknown observation_id"),
        ("invoice_value", "observation_ids", "obs-invented", "unknown observation_id"),
    ],
)
def test_results_reject_unknown_candidate_and_observation_ids(
    target: str,
    field: str,
    unknown_id: str,
    message: str,
) -> None:
    """Value and row inventories may cite only declared source identities."""

    is_schema = target.startswith("schema")
    payload = _payload(_schema_result() if is_schema else _invoice_result())
    if target.endswith("row"):
        row_inventory = payload["row_inventory"]
        assert isinstance(row_inventory, list)
        row_inventory[0][field] = [unknown_id]
    else:
        value_rows = payload["line_items" if is_schema else "candidates"]
        assert isinstance(value_rows, list)
        value_rows[0][field] = [unknown_id]

    model = SchemaExtractionResult if is_schema else InvoiceLineExtractionResult
    with pytest.raises(ValidationError, match=message):
        model.model_validate(payload)


@pytest.mark.parametrize("is_schema", [True, False])
@pytest.mark.parametrize(
    ("forgery", "message"),
    [
        ("candidate", "candidate_id is not derived"),
        ("observation", "observation_ids are not derived"),
        ("source_row", "source_row_id is not derived"),
    ],
)
def test_current_results_reject_self_consistent_forged_source_ids(
    is_schema: bool,
    forgery: str,
    message: str,
) -> None:
    """Internal set consistency cannot make invented source IDs valid."""

    payload = _payload(_schema_result() if is_schema else _invoice_result())
    value_key = "line_items" if is_schema else "candidates"
    provenance_key = "source_provenance" if is_schema else "provenance"
    value_row = payload[value_key][0]
    inventory_row = payload["row_inventory"][0]
    coverage = payload["coverage"]

    if forgery == "candidate":
        forged = "candidate-000000000000000000000000"
        value_row["candidate_id"] = forged
        inventory_row["candidate_ids"] = [forged]
        coverage["candidate_row_ids"] = [forged]
        coverage["accepted_candidate_ids"] = [forged]
        for key in ("requested_keys", "not_found_keys", "unresolved_keys"):
            payload[key] = [
                item.replace(_CANDIDATE_ID, forged) for item in payload[key]
            ]
    elif forgery == "observation":
        forged = "obs-000000000000000000000000"
        value_row["observation_ids"] = [forged]
        payload["input_observation_ids"] = [forged]
        coverage["input_observation_ids"] = [forged]
        inventory_row["source_observation_ids"] = [forged]
        for provenance in value_row[provenance_key]:
            provenance["observation_ids"] = [forged]
    else:
        inventory_row["source_row_id"] = (
            "source-row-000000000000000000000000"
        )

    model = SchemaExtractionResult if is_schema else InvoiceLineExtractionResult
    with pytest.raises(ValidationError, match=message):
        model.model_validate(payload)


def test_invoice_result_rejects_one_candidate_owned_by_two_source_rows() -> None:
    """Every candidate belongs to exactly one source row in the audit inventory."""

    payload = _payload(_invoice_result())
    row_inventory = payload["row_inventory"]
    assert isinstance(row_inventory, list)
    row_inventory.append(
        {
            "source_row_id": "source-row-2",
            "source_sequence": 2,
            "candidate_ids": [_CANDIDATE_ID],
            "source_observation_ids": [_OBSERVATION_IDS[0]],
            "disposition": "accepted",
            "reason_codes": ["source_row_candidate"],
        }
    )

    with pytest.raises(
        ValidationError,
        match="candidate_id must belong to exactly one source inventory row",
    ):
        InvoiceLineExtractionResult.model_validate(payload)


def test_invoice_inventory_persists_conflict_lineage_without_second_ownership() -> None:
    """A normalized ownership conflict cites a candidate without owning it."""

    payload = _payload(_invoice_result())
    row_inventory = payload["row_inventory"]
    assert isinstance(row_inventory, list)
    row_inventory.append(
        {
            "source_row_id": build_extraction_source_row_id(
                _SOURCE_IDENTITIES[1]
            ),
            "source_sequence": 2,
            "candidate_ids": [],
            "conflicting_candidate_ids": [_CANDIDATE_ID],
            "source_observation_ids": [_OBSERVATION_IDS[1]],
            "disposition": "unresolved",
            "reason_codes": ["candidate_inventory_ownership_conflict"],
        }
    )

    restored = InvoiceLineExtractionResult.model_validate(payload)

    assert restored.row_inventory[1].candidate_ids == ()
    assert restored.row_inventory[1].conflicting_candidate_ids == (
        _CANDIDATE_ID,
    )


def test_invoice_inventory_conflict_ids_are_validated_but_not_owned() -> None:
    """Conflict lineage must reference a candidate and remain unresolved."""

    payload = _payload(_invoice_result())
    row_inventory = payload["row_inventory"]
    assert isinstance(row_inventory, list)
    row_inventory.append(
        {
            "source_row_id": build_extraction_source_row_id(
                _SOURCE_IDENTITIES[1]
            ),
            "source_sequence": 2,
            "candidate_ids": [],
            "conflicting_candidate_ids": ["candidate-invented"],
            "source_observation_ids": [_OBSERVATION_IDS[1]],
            "disposition": "unresolved",
            "reason_codes": ["candidate_inventory_ownership_conflict"],
        }
    )

    with pytest.raises(ValidationError, match="conflict references an unknown"):
        InvoiceLineExtractionResult.model_validate(payload)

    with pytest.raises(
        ValidationError,
        match="ownership conflicts require an unresolved disposition",
    ):
        ExtractionRowInventoryItem(
            source_row_id="source-row-conflict",
            source_sequence=1,
            conflicting_candidate_ids=[_CANDIDATE_ID],
            source_observation_ids=[_OBSERVATION_IDS[0]],
            disposition="accepted",
        )


@pytest.mark.parametrize(
    ("status", "line_state", "message"),
    [
        (
            ExtractionRunStatus.COMPLETE,
            InvoiceLineExtractionState.AMBIGUOUS_NEEDS_REVIEW,
            "complete coverage requires complete line state",
        ),
        (
            ExtractionRunStatus.NEEDS_REVIEW,
            InvoiceLineExtractionState.COMPLETE,
            "needs-review coverage requires a review line state",
        ),
        (
            ExtractionRunStatus.BLOCKED,
            InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY,
            "blocked or failed coverage requires blocked line state",
        ),
        (
            ExtractionRunStatus.FAILED,
            InvoiceLineExtractionState.AMBIGUOUS_NEEDS_REVIEW,
            "blocked or failed coverage requires blocked line state",
        ),
    ],
)
def test_coverage_rejects_status_and_line_state_disagreement(
    status: ExtractionRunStatus,
    line_state: InvoiceLineExtractionState,
    message: str,
) -> None:
    """Terminal status and line-recovery state cannot contradict each other."""

    with pytest.raises(ValidationError, match=message):
        ExtractionCoverageReport(
            status=status,
            line_state=line_state,
            source_anchor_check_passed=True,
        )


def test_schema_and_invoice_results_reject_status_disagreement() -> None:
    """Value result, coverage report, and invoice state share one status."""

    schema_payload = _payload(_schema_result())
    schema_payload["status"] = ExtractionRunStatus.COMPLETE.value
    with pytest.raises(ValidationError, match="status must match coverage status"):
        SchemaExtractionResult.model_validate(schema_payload)

    invoice_payload = _payload(_invoice_result())
    invoice_payload["status"] = ExtractionRunStatus.COMPLETE.value
    invoice_payload["coverage"] = _coverage(
        status=ExtractionRunStatus.COMPLETE,
        line_state=InvoiceLineExtractionState.COMPLETE,
    ).model_dump(mode="json")
    with pytest.raises(ValidationError, match="state and extraction status disagree"):
        InvoiceLineExtractionResult.model_validate(invoice_payload)


@pytest.mark.parametrize(
    "status",
    [ExtractionRunStatus.NOT_CHECKED, ExtractionRunStatus.FAILED],
)
def test_current_invoice_result_represents_terminal_blocked_states(
    status: ExtractionRunStatus,
) -> None:
    """Current payloads can represent not-checked and failed runs truthfully."""

    coverage = ExtractionCoverageReport(
        status=status,
        line_state=InvoiceLineExtractionState.BLOCKED,
    )
    result = InvoiceLineExtractionResult(
        schema_version="invoice_line_extraction_result.v2",
        document_id="document-terminal-state",
        status=status,
        coverage=coverage,
        state=InvoiceLineExtractionState.BLOCKED,
    )

    assert result.status == status
    assert result.coverage.status == status
    assert result.state == InvoiceLineExtractionState.BLOCKED


def test_exact_customs_numbers_survive_schema_and_invoice_json_round_trip() -> None:
    """Exact tokens, decimals, scale, locale, and currency survive persistence."""

    schema = _schema_result()
    schema_restored = SchemaExtractionResult.model_validate_json(schema.model_dump_json())
    invoice = _invoice_result()
    invoice_restored = InvoiceLineExtractionResult.model_validate_json(invoice.model_dump_json())

    schema_line = schema_restored.line_items[0]
    invoice_line = invoice_restored.candidates[0]
    assert schema_line.exact_quantity == schema.line_items[0].exact_quantity
    assert schema_line.exact_unit_price == schema.line_items[0].exact_unit_price
    assert schema_line.exact_line_value == schema.line_items[0].exact_line_value
    assert invoice_line.exact_quantity == invoice.candidates[0].exact_quantity
    assert invoice_line.exact_unit_price == invoice.candidates[0].exact_unit_price
    assert invoice_line.exact_value == invoice.candidates[0].exact_value
    assert schema_line.exact_quantity is not None
    assert schema_line.exact_quantity.raw_token == "1.234,500"
    assert schema_line.exact_quantity.canonical == "1234.500"
    assert schema_line.exact_quantity.value == Decimal("1234.500")
    assert schema_line.exact_unit_price is not None
    assert schema_line.exact_unit_price.currency == "EUR"
    assert schema_restored.content_sha256 == schema.content_sha256
    assert invoice_restored.content_sha256 == invoice.content_sha256


def test_invoice_numeric_strings_keep_exact_hash_across_json_round_trip() -> None:
    """String numerics gain exact companions before float coercion and hash stably."""

    payload = _payload(_invoice_result())
    candidates = payload["candidates"]
    assert isinstance(candidates, list)
    candidate = candidates[0]
    assert isinstance(candidate, dict)
    candidate.update(
        {
            "quantity": "1234.500",
            "exact_quantity": None,
            "unit_price": "2.7500",
            "exact_unit_price": None,
            "value": "3394.1250",
            "exact_value": None,
        }
    )

    result = InvoiceLineExtractionResult.model_validate(payload)
    restored = InvoiceLineExtractionResult.model_validate_json(result.model_dump_json())

    assert result.candidates[0].exact_quantity is not None
    assert result.candidates[0].exact_quantity.raw_token == "1234.500"
    assert result.candidates[0].exact_quantity.value == Decimal("1234.500")
    assert result.candidates[0].exact_unit_price is not None
    assert result.candidates[0].exact_unit_price.value == Decimal("2.7500")
    assert result.candidates[0].exact_value is not None
    assert result.candidates[0].exact_value.value == Decimal("3394.1250")
    assert restored.content_sha256 == result.content_sha256


def test_schema_content_hash_ignores_time_and_semantic_list_order() -> None:
    """Execution time and set-like list order do not change content identity."""

    original = _schema_result()
    payload = _payload(original)
    payload["decided_at"] = datetime(2030, 1, 1, tzinfo=UTC).isoformat()
    for key in (
        "input_artifact_ids",
        "input_observation_ids",
        "requested_keys",
        "not_found_keys",
        "unresolved_keys",
    ):
        payload[key] = list(reversed(payload[key]))
    coverage = payload["coverage"]
    assert isinstance(coverage, dict)
    for key in (
        "header_required_missing",
        "material_field_missing",
        "unresolved_gap_codes",
        "input_observation_ids",
    ):
        coverage[key] = list(reversed(coverage[key]))
    payload["fields"] = list(reversed(payload["fields"]))
    row_inventory = payload["row_inventory"]
    line_items = payload["line_items"]
    assert isinstance(row_inventory, list)
    assert isinstance(line_items, list)
    row_inventory[0]["source_observation_ids"] = list(reversed(row_inventory[0]["source_observation_ids"]))
    line_items[0]["observation_ids"] = list(reversed(line_items[0]["observation_ids"]))
    reordered = SchemaExtractionResult.model_validate(payload)

    value_payload = _payload(original)
    value_payload["fields"][0]["value"] = "INV-CHANGED"
    value_changed = SchemaExtractionResult.model_validate(value_payload)

    coverage_payload = _payload(original)
    coverage_payload["coverage"]["invoice_signal_count"] += 1
    coverage_changed = SchemaExtractionResult.model_validate(coverage_payload)

    assert reordered.content_sha256 == original.content_sha256
    assert value_changed.content_sha256 != original.content_sha256
    assert coverage_changed.content_sha256 != original.content_sha256


def test_invoice_content_hash_includes_values_and_coverage_not_semantic_order() -> None:
    """Invoice-row digests remain stable yet change for business content."""

    original = _invoice_result()
    payload = _payload(original)
    for key in (
        "input_artifact_ids",
        "input_observation_ids",
        "requested_keys",
    ):
        payload[key] = list(reversed(payload[key]))
    payload["coverage"]["input_observation_ids"] = list(reversed(payload["coverage"]["input_observation_ids"]))
    payload["row_inventory"][0]["source_observation_ids"] = list(
        reversed(payload["row_inventory"][0]["source_observation_ids"])
    )
    payload["candidates"][0]["observation_ids"] = list(reversed(payload["candidates"][0]["observation_ids"]))
    reordered = InvoiceLineExtractionResult.model_validate(payload)

    value_payload = _payload(original)
    value_payload["candidates"][0]["description"] = "Changed goods"
    value_changed = InvoiceLineExtractionResult.model_validate(value_payload)

    coverage_payload = _payload(original)
    coverage_payload["coverage"]["invoice_signal_count"] += 1
    coverage_changed = InvoiceLineExtractionResult.model_validate(coverage_payload)

    assert reordered.content_sha256 == original.content_sha256
    assert value_changed.content_sha256 != original.content_sha256
    assert coverage_changed.content_sha256 != original.content_sha256


def test_legacy_schema_payload_is_readable_but_forced_not_checked() -> None:
    """A legacy schema payload cannot retain an unverified complete claim."""

    legacy = SchemaExtractionResult.model_validate(
        {
            "schema_version": "schema_extraction_result.v1",
            "status": "complete",
            "coverage": _coverage(
                status=ExtractionRunStatus.COMPLETE,
                line_state=InvoiceLineExtractionState.COMPLETE,
            ).model_dump(mode="json"),
            "document_type": "commercial_invoice",
            "role": "primary_goods_invoice",
            "not_found_keys": ["invoice.total_amount"],
            "fields": [{"key": "invoice.number", "value": "LEGACY-001"}],
            "line_items": [
                {
                    "description": "Legacy goods",
                    "quantity": 1.0,
                    "not_found_keys": ["line_value"],
                }
            ],
        }
    )

    assert legacy.fields[0].value == "LEGACY-001"
    assert legacy.line_items[0].description == "Legacy goods"
    assert legacy.schema_version == "schema_extraction_result.v1"
    assert legacy.status == ExtractionRunStatus.NOT_CHECKED
    assert legacy.coverage.status == ExtractionRunStatus.NOT_CHECKED
    assert legacy.not_found_keys == []
    assert legacy.line_items[0].not_found_keys == []
    assert "legacy_schema_coverage_not_recomputed" in legacy.migration_issue_codes


def test_legacy_invoice_payload_is_readable_but_forced_not_checked() -> None:
    """A legacy row payload cannot become complete without recomputing coverage."""

    legacy = InvoiceLineExtractionResult.model_validate(
        {
            "schema_version": "invoice_line_extraction_result.v1",
            "status": "complete",
            "coverage": _coverage(
                status=ExtractionRunStatus.COMPLETE,
                line_state=InvoiceLineExtractionState.COMPLETE,
            ).model_dump(mode="json"),
            "state": "complete",
            "coverage_invariants_passed": True,
            "candidates": [
                {
                    "description": "Legacy goods",
                    "quantity": 1.0,
                    "currency": "EUR",
                }
            ],
        }
    )

    assert legacy.candidates[0].description == "Legacy goods"
    assert legacy.schema_version == "invoice_line_extraction_result.v1"
    assert legacy.status == ExtractionRunStatus.NOT_CHECKED
    assert legacy.coverage.status == ExtractionRunStatus.NOT_CHECKED
    assert legacy.state == InvoiceLineExtractionState.BLOCKED
    assert legacy.coverage_invariants_passed is False
    assert "legacy_invoice_coverage_not_recomputed" in legacy.migration_issue_codes
