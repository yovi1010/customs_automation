"""Red tests for persisted invoice-coverage trust boundaries."""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError

from customs_assistant.batch.document_intelligence.extraction_coverage import (
    evaluate_invoice_line_coverage,
)
from customs_assistant.batch.document_intelligence.models import (
    DETERMINISTIC_ROW_DISPOSITION_PROOF_VERSION,
    ExtractionRowInventoryItem,
    ExtractionRunStatus,
    GoodsLineCandidate,
    InvoiceCoverageEvaluationInput,
    InvoiceCoverageEvaluationResult,
    InvoiceCoverageReplayInputs,
    InvoiceLineExtractionResult,
    OcrTable,
    OcrTableRow,
    _canonical_extraction_value,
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
    from collections.abc import Sequence


_DOCUMENT_ID = "document-persistence-trust"
_SEGMENT_ID = "segment-primary-invoice"
_TABLE_ID = "table-goods"


def _source_identity(row_number: int) -> ExtractionSourceRowIdentity:
    return ExtractionSourceRowIdentity(
        document_id=_DOCUMENT_ID,
        segment_id=_SEGMENT_ID,
        page_id="page-1",
        page_number=1,
        table_id=_TABLE_ID,
        row_number=row_number,
    )


def _accepted_candidate() -> GoodsLineCandidate:
    identity = _source_identity(2)
    observation_id = build_extraction_observation_id(identity)
    exact_value = ExactCustomsNumber.parse(
        "100.00",
        locale="en-US",
        currency="EUR",
    )
    return GoodsLineCandidate(
        candidate_id=build_extraction_candidate_id(
            identity,
            candidate_kind="source_row",
        ),
        description="Synthetic goods",
        value=100.0,
        exact_value=exact_value,
        currency="EUR",
        observation_ids=[observation_id],
        provenance=[
            EvidenceProvenance(
                source_document_id=_DOCUMENT_ID,
                source_segment_id=_SEGMENT_ID,
                page_number=1,
                table_id=_TABLE_ID,
                row_number=2,
                observation_ids=[observation_id],
            )
        ],
    )


def _accepted_inventory(candidate: GoodsLineCandidate) -> ExtractionRowInventoryItem:
    identity = _source_identity(2)
    return ExtractionRowInventoryItem(
        source_row_id=build_extraction_source_row_id(identity),
        source_sequence=1,
        candidate_ids=[candidate.candidate_id],
        source_observation_ids=[build_extraction_observation_id(identity)],
        disposition="accepted",
        reason_codes=["source_row_candidate"],
    )


def _evaluate(
    candidate: GoodsLineCandidate,
    row_inventory: Sequence[ExtractionRowInventoryItem],
) -> InvoiceCoverageEvaluationResult:
    return evaluate_invoice_line_coverage(
        InvoiceCoverageEvaluationInput(
            document_id=_DOCUMENT_ID,
            segment_id=_SEGMENT_ID,
            candidates=(candidate,),
            row_inventory=tuple(row_inventory),
            invoice_signal_count=1,
            source_table_count=1,
            transaction_currency="EUR",
            required_line_fields=("description", "line_value", "currency"),
        )
    )


def _persisted_complete_result(
    evaluation: InvoiceCoverageEvaluationResult,
    *,
    tables: Sequence[OcrTable] = (),
) -> InvoiceLineExtractionResult:
    assert evaluation.coverage.status is ExtractionRunStatus.COMPLETE
    evaluation_input = InvoiceCoverageEvaluationInput(
        document_id=_DOCUMENT_ID,
        segment_id=_SEGMENT_ID,
        candidates=evaluation.candidates,
        row_inventory=evaluation.row_inventory,
        invoice_signal_count=1,
        source_table_count=1,
        transaction_currency="EUR",
        required_line_fields=("description", "line_value", "currency"),
    )
    assert evaluation_input.content_sha256 == evaluation.coverage.input_sha256
    return InvoiceLineExtractionResult(
        schema_version="invoice_line_extraction_result.v2",
        document_id=_DOCUMENT_ID,
        segment_id=_SEGMENT_ID,
        input_observation_ids=list(evaluation.coverage.input_observation_ids),
        status=evaluation.coverage.status,
        coverage=evaluation.coverage,
        coverage_inputs=InvoiceCoverageReplayInputs(),
        coverage_evaluation_input=evaluation_input,
        requested_keys=list(evaluation.requested_keys),
        not_found_keys=list(evaluation.not_found_keys),
        unresolved_keys=list(evaluation.unresolved_keys),
        row_inventory=list(evaluation.row_inventory),
        candidates=list(evaluation.candidates),
        tables=list(tables),
        state=evaluation.coverage.line_state,
        coverage_invariants_passed=evaluation.coverage_invariants_passed,
        unresolved_gaps=list(evaluation.coverage.unresolved_gap_codes),
    )


def _complete_result() -> InvoiceLineExtractionResult:
    candidate = _accepted_candidate()
    return _persisted_complete_result(_evaluate(candidate, (_accepted_inventory(candidate),)))


def test_empty_explicit_not_found_preserves_historical_v1_hashes() -> None:
    """An additive empty replay field cannot invalidate persisted v1 identities."""

    result = _complete_result()
    evaluation_input = result.coverage_evaluation_input
    assert evaluation_input is not None
    legacy_input = evaluation_input.model_dump(
        mode="json",
        exclude={
            "legacy_coverage",
            "legacy_coverage_invariants_passed",
            "explicit_not_found_keys",
        },
    )
    legacy_input["candidates"] = sorted(
        legacy_input["candidates"],
        key=lambda item: (
            str(item.get("candidate_id", "")),
            json.dumps(item, sort_keys=True, separators=(",", ":")),
        ),
    )
    legacy_input["row_inventory"] = sorted(
        legacy_input["row_inventory"],
        key=lambda item: (int(item["source_sequence"]), str(item["source_row_id"])),
    )
    legacy_input["candidate_alternatives"] = sorted(
        legacy_input["candidate_alternatives"],
        key=lambda item: str(item["alternative_id"]),
    )
    legacy_input["amount_sources"] = sorted(
        legacy_input["amount_sources"],
        key=lambda item: str(item["amount_field"]),
    )
    for key in (
        "required_line_fields",
        "material_line_fields",
        "prior_gap_codes",
        "cross_document_warning_codes",
    ):
        legacy_input[key] = sorted(legacy_input[key])
    expected_input_hash = hashlib.sha256(
        json.dumps(
            legacy_input,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        ).encode("utf-8")
    ).hexdigest()

    assert evaluation_input.content_sha256 == expected_input_hash
    assert result.coverage.input_sha256 == expected_input_hash

    legacy_result = result.model_dump(
        mode="json",
        exclude={
            "content_sha256",
            "decided_at",
            "run_id",
            "model_provider",
            "model_id",
            "repair_attempts",
        },
    )
    nested_input = legacy_result["coverage_evaluation_input"]
    assert isinstance(nested_input, dict)
    nested_input.pop("explicit_not_found_keys", None)
    expected_result_hash = hashlib.sha256(
        json.dumps(
            _canonical_extraction_value(legacy_result),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        ).encode("utf-8")
    ).hexdigest()

    assert result.content_sha256 == expected_result_hash
    legacy_payload = result.model_dump(mode="json", exclude={"content_sha256"})
    replay_payload = legacy_payload["coverage_evaluation_input"]
    assert isinstance(replay_payload, dict)
    replay_payload.pop("explicit_not_found_keys", None)
    assert InvoiceLineExtractionResult.model_validate(legacy_payload) == result


def test_complete_payload_rejects_candidate_value_changed_after_evaluation() -> None:
    """A stale evaluator digest cannot authorize mutated persisted line values."""

    payload = _complete_result().model_dump(
        mode="json",
        exclude={"content_sha256"},
    )
    candidates = payload["candidates"]
    assert isinstance(candidates, list)
    candidate = candidates[0]
    assert isinstance(candidate, dict)
    changed_value = ExactCustomsNumber.parse(
        "9999.00",
        locale="en-US",
        currency="EUR",
    )
    candidate["value"] = 9999.0
    candidate["exact_value"] = changed_value.model_dump(mode="json")

    with pytest.raises(
        ValidationError,
        match=r"coverage evaluator input (?:hash|digest) mismatch",
    ):
        InvoiceLineExtractionResult.model_validate(payload)


def test_complete_payload_rejects_self_asserted_packaging_exclusion_with_values() -> None:
    """A proof stamp cannot hide a packaging-labelled row with commercial values."""

    candidate = _accepted_candidate()
    excluded_identity = _source_identity(3)
    excluded_observation_id = build_extraction_observation_id(excluded_identity)
    self_asserted_exclusion = ExtractionRowInventoryItem(
        source_row_id=build_extraction_source_row_id(excluded_identity),
        source_sequence=2,
        source_observation_ids=[excluded_observation_id],
        disposition="excluded",
        reason_codes=["non_goods_packaging_note"],
        disposition_proof_origin="deterministic_source_semantics",
        disposition_proof_version=DETERMINISTIC_ROW_DISPOSITION_PROOF_VERSION,
    )
    evaluation = _evaluate(
        candidate,
        (_accepted_inventory(candidate), self_asserted_exclusion),
    )
    table = OcrTable(
        table_id=_TABLE_ID,
        source_format="plain",
        rows=[
            OcrTableRow(
                cells=["Description", "Quantity", "Amount", "Currency"],
                page_number=1,
                row_number=1,
            ),
            OcrTableRow(
                cells=["Synthetic goods", "1", "100.00", "EUR"],
                page_number=1,
                row_number=2,
            ),
            OcrTableRow(
                cells=[
                    "Packaging information: sample kit",
                    "",
                    "",
                    "",
                ],
                excerpt="Packaging information: sample kit",
                page_number=1,
                row_number=3,
            ),
        ],
    )
    payload = _persisted_complete_result(
        evaluation,
        tables=(table,),
    ).model_dump(
        mode="json",
        exclude={"content_sha256"},
    )
    tables = payload["tables"]
    assert isinstance(tables, list)
    rows = tables[0]["rows"]
    assert isinstance(rows, list)
    rows[2]["cells"] = [
        "Packaging information: sample kit",
        "2",
        "50.00",
        "EUR",
    ]
    rows[2]["excerpt"] = "Packaging information: sample kit | 2 | 50.00 | EUR"

    with pytest.raises(ValidationError):
        InvoiceLineExtractionResult.model_validate(payload)
