"""Regression tests for persisted authoritative invoice coverage inputs."""

from __future__ import annotations

from decimal import Decimal, localcontext

import pytest
from pydantic import ValidationError

from customs_assistant.batch.document_intelligence.models import (
    DocumentType,
    ExtractionCoverageReport,
    ExtractionRunStatus,
    FieldValueOrigin,
    InvoiceCoverageAmountSource,
    InvoiceCoverageEvaluationInput,
    InvoiceCoverageReplayInputs,
    InvoiceLineExtractionResult,
    InvoiceLineExtractionState,
    ReviewTotalsMode,
    ReviewTotalsPolicy,
    SchemaExtractionResult,
    SchemaFieldValue,
)
from customs_assistant.batch.document_intelligence.reconciler.coordinator import (
    DocumentReconciler,
)
from customs_assistant.batch.document_intelligence.review_schemas import (
    get_review_schema,
)
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)
from customs_assistant.core.models import EvidenceProvenance
from customs_assistant.core.observations import (
    ExactCustomsNumber,
    ExtractionSourceRowIdentity,
    build_extraction_observation_id,
)
from tests.fixtures.ocr_table_invoice_case import (
    commercial_invoice_token_layout_artifact,
)


def _exact(value: str, *, currency: str = "USD") -> ExactCustomsNumber:
    return ExactCustomsNumber.parse(value, locale="en", currency=currency)


def _invoice_policy() -> ReviewTotalsPolicy:
    return ReviewTotalsPolicy(
        mode=ReviewTotalsMode.COMMERCIAL_INVOICE,
        compare_field_keys=["invoice.goods_value", "invoice.total_amount"],
        allow_freight_total=True,
        allow_tax_total=True,
        require_balanced=True,
    )


def test_printed_total_and_adjustments_produce_exact_line_target() -> None:
    """The raw total is adjusted before the line-sum invariant is evaluated."""

    inputs = InvoiceCoverageReplayInputs(
        declared_total=_exact("130.00"),
        declared_total_origin=FieldValueOrigin.PRINTED,
        discount_amount=_exact("5.00"),
        discount_amount_origin=FieldValueOrigin.PRINTED,
        credit_amount=_exact("2.00"),
        credit_amount_origin=FieldValueOrigin.PRINTED,
        tax_amount=_exact("10.00"),
        tax_amount_origin=FieldValueOrigin.PRINTED,
        freight_amount=_exact("20.00"),
        freight_amount_origin=FieldValueOrigin.PRINTED,
        insurance_amount=_exact("3.00"),
        insurance_amount_origin=FieldValueOrigin.PRINTED,
        transaction_currency="usd",
        transaction_currency_origin=FieldValueOrigin.PRINTED,
        totals_policy=_invoice_policy(),
    )

    target = inputs.evaluation_declared_subtotal

    assert target is not None
    assert target.value == Decimal("104.00")
    assert target.currency == "USD"
    assert inputs.evaluation_declared_total is None
    assert inputs.total_reconciliation_gap_code is None


def test_printed_subtotal_and_adjusted_total_remain_independent_targets() -> None:
    """A valid subtotal does not hide the independently adjusted total."""

    inputs = InvoiceCoverageReplayInputs(
        declared_subtotal=_exact("100.00"),
        declared_subtotal_origin=FieldValueOrigin.PRINTED,
        declared_total=_exact("110.00"),
        declared_total_origin=FieldValueOrigin.PRINTED,
        tax_amount=_exact("10.00"),
        tax_amount_origin=FieldValueOrigin.PRINTED,
        transaction_currency="USD",
        transaction_currency_origin=FieldValueOrigin.PRINTED,
        totals_policy=_invoice_policy(),
    )

    assert inputs.total_reconciliation_gap_code is None
    assert inputs.evaluation_declared_subtotal is not None
    assert inputs.evaluation_declared_subtotal.value == Decimal("100.00")
    assert inputs.evaluation_declared_total is not None
    assert inputs.evaluation_declared_total.value == Decimal("100.00")


def test_wrong_printed_total_is_visible_beside_valid_subtotal() -> None:
    """A mismatching total produces a distinct target instead of being masked."""

    inputs = InvoiceCoverageReplayInputs(
        declared_subtotal=_exact("100.00"),
        declared_subtotal_origin=FieldValueOrigin.PRINTED,
        declared_total=_exact("111.00"),
        declared_total_origin=FieldValueOrigin.PRINTED,
        tax_amount=_exact("10.00"),
        tax_amount_origin=FieldValueOrigin.PRINTED,
        transaction_currency="USD",
        transaction_currency_origin=FieldValueOrigin.PRINTED,
        totals_policy=_invoice_policy(),
    )

    assert inputs.total_reconciliation_gap_code is None
    assert inputs.evaluation_declared_subtotal is not None
    assert inputs.evaluation_declared_subtotal.value == Decimal("100.00")
    assert inputs.evaluation_declared_total is not None
    assert inputs.evaluation_declared_total.value == Decimal("101.00")


def test_nonauthoritative_total_is_not_masked_by_valid_subtotal() -> None:
    """Every present declared total is validated even when subtotal is valid."""

    inputs = InvoiceCoverageReplayInputs(
        declared_subtotal=_exact("100.00"),
        declared_subtotal_origin=FieldValueOrigin.PRINTED,
        declared_total=_exact("110.00"),
        declared_total_origin=FieldValueOrigin.CALCULATED,
        tax_amount=_exact("10.00"),
        tax_amount_origin=FieldValueOrigin.PRINTED,
        totals_policy=_invoice_policy(),
    )

    assert inputs.total_reconciliation_gap_code == "invoice_declared_total_not_authoritative"
    assert inputs.evaluation_declared_subtotal is None
    assert inputs.evaluation_declared_total is None


def test_total_and_subtotal_currency_conflict_is_explicit() -> None:
    """Currency validation covers both declared invoice amounts."""

    inputs = InvoiceCoverageReplayInputs(
        declared_subtotal=_exact("100.00", currency="USD"),
        declared_subtotal_origin=FieldValueOrigin.PRINTED,
        declared_total=_exact("100.00", currency="EUR"),
        declared_total_origin=FieldValueOrigin.PRINTED,
        totals_policy=_invoice_policy(),
    )

    assert inputs.total_reconciliation_gap_code == "invoice_declared_total_currency_conflict"


@pytest.mark.parametrize(
    ("amount_field", "origin_field", "expected_gap"),
    [
        (
            "declared_total",
            "declared_total_origin",
            "invoice_declared_total_currency_unsupported",
        ),
        (
            "declared_subtotal",
            "declared_subtotal_origin",
            "invoice_declared_subtotal_currency_unsupported",
        ),
        (
            "discount_amount",
            "discount_amount_origin",
            "invoice_total_adjustment_currency_unsupported",
        ),
        (
            "credit_amount",
            "credit_amount_origin",
            "invoice_total_adjustment_currency_unsupported",
        ),
        (
            "tax_amount",
            "tax_amount_origin",
            "invoice_total_adjustment_currency_unsupported",
        ),
        (
            "freight_amount",
            "freight_amount_origin",
            "invoice_total_adjustment_currency_unsupported",
        ),
        (
            "insurance_amount",
            "insurance_amount_origin",
            "invoice_total_adjustment_currency_unsupported",
        ),
    ],
)
def test_unsupported_amount_currency_blocks_replay_without_discarding_source(
    amount_field: str,
    origin_field: str,
    expected_gap: str,
) -> None:
    """Unsupported raw currency evidence cannot produce a line-sum target."""

    values: dict[str, object] = {
        "declared_total": _exact("110.00"),
        "declared_total_origin": FieldValueOrigin.PRINTED,
        amount_field: _exact("10.00", currency="ZZZ"),
        origin_field: FieldValueOrigin.PRINTED,
    }
    inputs = InvoiceCoverageReplayInputs(
        totals_policy=_invoice_policy(),
        **values,
    )

    source_amount = getattr(inputs, amount_field)
    assert source_amount is not None
    assert source_amount.currency == "ZZZ"
    assert inputs.total_reconciliation_gap_code == expected_gap
    assert inputs.evaluation_declared_subtotal is None
    assert inputs.evaluation_declared_total is None


@pytest.mark.parametrize(
    ("amount_field", "origin_field", "expected_gap"),
    [
        (
            "declared_total",
            "declared_total_origin",
            "invoice_declared_total_currency_conflict",
        ),
        (
            "declared_subtotal",
            "declared_subtotal_origin",
            "invoice_declared_subtotal_currency_conflict",
        ),
        (
            "discount_amount",
            "discount_amount_origin",
            "invoice_total_adjustment_currency_conflict",
        ),
        (
            "credit_amount",
            "credit_amount_origin",
            "invoice_total_adjustment_currency_conflict",
        ),
        (
            "tax_amount",
            "tax_amount_origin",
            "invoice_total_adjustment_currency_conflict",
        ),
        (
            "freight_amount",
            "freight_amount_origin",
            "invoice_total_adjustment_currency_conflict",
        ),
        (
            "insurance_amount",
            "insurance_amount_origin",
            "invoice_total_adjustment_currency_conflict",
        ),
    ],
)
def test_currency_mismatch_flag_blocks_every_participating_amount(
    amount_field: str,
    origin_field: str,
    expected_gap: str,
) -> None:
    """Provider currency-mismatch evidence remains an explicit replay gap."""

    mismatched = _exact("10.00").model_copy(
        update={"currency_mismatch": True},
        deep=True,
    )
    values: dict[str, object] = {
        "declared_total": _exact("110.00"),
        "declared_total_origin": FieldValueOrigin.PRINTED,
        amount_field: mismatched,
        origin_field: FieldValueOrigin.PRINTED,
    }
    inputs = InvoiceCoverageReplayInputs(
        totals_policy=_invoice_policy(),
        **values,
    )

    source_amount = getattr(inputs, amount_field)
    assert source_amount is not None
    assert source_amount.currency == "USD"
    assert source_amount.currency_mismatch is True
    assert inputs.total_reconciliation_gap_code == expected_gap
    assert inputs.evaluation_declared_subtotal is None
    assert inputs.evaluation_declared_total is None


@pytest.mark.parametrize(
    ("amount_field", "origin_field"),
    [
        ("discount_amount", "discount_amount_origin"),
        ("credit_amount", "credit_amount_origin"),
        ("tax_amount", "tax_amount_origin"),
        ("freight_amount", "freight_amount_origin"),
        ("insurance_amount", "insurance_amount_origin"),
    ],
)
def test_negative_total_adjustment_requires_sign_review(
    amount_field: str,
    origin_field: str,
) -> None:
    """Adjustment signs are never silently normalized by total arithmetic."""

    inputs = InvoiceCoverageReplayInputs(
        declared_total=_exact("110.00"),
        declared_total_origin=FieldValueOrigin.PRINTED,
        totals_policy=_invoice_policy(),
        **{
            amount_field: _exact("-5.00"),
            origin_field: FieldValueOrigin.PRINTED,
        },
    )

    assert inputs.total_reconciliation_gap_code == "invoice_total_adjustment_sign_ambiguous"
    assert inputs.evaluation_declared_subtotal is None


def test_adjustment_authority_is_not_masked_by_valid_subtotal() -> None:
    """A valid subtotal cannot bypass review of a present derived adjustment."""

    inputs = InvoiceCoverageReplayInputs(
        declared_subtotal=_exact("100.00"),
        declared_subtotal_origin=FieldValueOrigin.PRINTED,
        declared_total=_exact("110.00"),
        declared_total_origin=FieldValueOrigin.PRINTED,
        tax_amount=_exact("10.00"),
        tax_amount_origin=FieldValueOrigin.CALCULATED,
        totals_policy=_invoice_policy(),
    )

    assert inputs.total_reconciliation_gap_code == "invoice_total_adjustment_not_authoritative"


@pytest.mark.parametrize(
    ("amount_field", "origin_field"),
    [
        ("discount_amount", "discount_amount_origin"),
        ("credit_amount", "credit_amount_origin"),
        ("tax_amount", "tax_amount_origin"),
        ("freight_amount", "freight_amount_origin"),
        ("insurance_amount", "insurance_amount_origin"),
    ],
)
def test_adjustment_currency_is_not_masked_by_valid_subtotal(
    amount_field: str,
    origin_field: str,
) -> None:
    """Every authoritative adjustment must use the reconciled invoice currency."""

    inputs = InvoiceCoverageReplayInputs(
        declared_subtotal=_exact("100.00", currency="USD"),
        declared_subtotal_origin=FieldValueOrigin.PRINTED,
        declared_total=_exact("110.00", currency="USD"),
        declared_total_origin=FieldValueOrigin.PRINTED,
        totals_policy=_invoice_policy(),
        **{
            amount_field: _exact("10.00", currency="EUR"),
            origin_field: FieldValueOrigin.PRINTED,
        },
    )

    assert inputs.total_reconciliation_gap_code == "invoice_total_adjustment_currency_conflict"
    assert inputs.evaluation_declared_subtotal is None
    assert inputs.evaluation_declared_total is None


def test_unsupported_authoritative_transaction_currency_blocks_replay() -> None:
    """A typed but unsupported transaction code cannot authorize arithmetic."""

    inputs = InvoiceCoverageReplayInputs(
        declared_total=_exact("110.00", currency="ZZZ"),
        declared_total_origin=FieldValueOrigin.PRINTED,
        transaction_currency="ZZZ",
        transaction_currency_origin=FieldValueOrigin.PRINTED,
        totals_policy=_invoice_policy(),
    )

    assert inputs.total_reconciliation_gap_code == "invoice_transaction_currency_unsupported"
    assert inputs.transaction_currency == "ZZZ"
    assert inputs.evaluation_declared_subtotal is None


def test_balanced_policy_is_a_versioned_evaluation_input() -> None:
    """The future balancing switch participates in deterministic input identity."""

    default = InvoiceCoverageEvaluationInput(document_id="doc-total-policy")
    balanced = default.model_copy(update={"require_balanced": True})

    assert default.require_balanced is False
    assert balanced.require_balanced is True
    assert default.content_sha256 != balanced.content_sha256
    assert balanced.model_dump(mode="json")["require_balanced"] is True


def test_review_total_field_keys_are_deeply_immutable_and_json_compatible() -> None:
    """Frozen replay hashes cannot be changed through a nested mutable list."""

    policy = _invoice_policy()

    assert policy.compare_field_keys == (
        "invoice.goods_value",
        "invoice.total_amount",
    )
    assert policy.model_dump(mode="json")["compare_field_keys"] == [
        "invoice.goods_value",
        "invoice.total_amount",
    ]
    with pytest.raises(ValidationError, match="frozen"):
        policy.require_balanced = False


def test_adjusted_total_is_exact_under_low_global_decimal_precision() -> None:
    """Coverage arithmetic does not inherit process-wide Decimal rounding."""

    inputs = InvoiceCoverageReplayInputs(
        declared_total=_exact("9999999999999999999999999999.99"),
        declared_total_origin=FieldValueOrigin.PRINTED,
        discount_amount=_exact("0.02"),
        discount_amount_origin=FieldValueOrigin.PRINTED,
        tax_amount=_exact("0.01"),
        tax_amount_origin=FieldValueOrigin.PRINTED,
        totals_policy=_invoice_policy(),
    )

    with localcontext() as context:
        context.prec = 6
        target = inputs.evaluation_declared_subtotal

    assert target is not None
    assert target.value == Decimal("10000000000000000000000000000.00")
    assert target.canonical == "10000000000000000000000000000.00"


def test_replay_amount_source_lineage_is_typed_and_content_hashed() -> None:
    """Persisted totals retain validated source coordinates and observations."""

    identities = (
        ExtractionSourceRowIdentity(document_id="invoice-source", line_number=4),
        ExtractionSourceRowIdentity(document_id="invoice-source", line_number=5),
    )
    observation_ids = tuple(build_extraction_observation_id(identity) for identity in identities)

    def _result_for(identity_index: int) -> InvoiceLineExtractionResult:
        source = InvoiceCoverageAmountSource(
            amount_field="declared_total",
            source_identities=(identities[identity_index],),
            observation_ids=(observation_ids[identity_index],),
        )
        replay = InvoiceCoverageReplayInputs(
            declared_total=_exact("10.00"),
            declared_total_origin=FieldValueOrigin.PRINTED,
            totals_policy=_invoice_policy(),
            amount_sources=(source,),
        )
        return InvoiceLineExtractionResult(
            schema_version="invoice_line_extraction_result.v2",
            document_id="invoice-source",
            input_observation_ids=list(observation_ids),
            status=ExtractionRunStatus.BLOCKED,
            coverage=ExtractionCoverageReport(
                status=ExtractionRunStatus.BLOCKED,
                line_state=InvoiceLineExtractionState.BLOCKED,
                input_observation_ids=observation_ids,
            ),
            coverage_inputs=replay,
            state=InvoiceLineExtractionState.BLOCKED,
        )

    first = _result_for(0)
    second = _result_for(1)
    restored = InvoiceLineExtractionResult.model_validate_json(first.model_dump_json(exclude={"content_sha256"}))

    assert restored.coverage_inputs.amount_sources == (first.coverage_inputs.amount_sources[0],)
    assert first.content_sha256 != second.content_sha256


def test_replay_amount_source_rejects_forged_or_orphaned_lineage() -> None:
    """Amount evidence cannot cite a forged observation or absent amount."""

    identity = ExtractionSourceRowIdentity(
        document_id="invoice-source",
        line_number=4,
    )
    with pytest.raises(ValidationError, match="must match source identities"):
        InvoiceCoverageAmountSource(
            amount_field="declared_total",
            source_identities=(identity,),
            observation_ids=("obs-forged",),
        )

    source = InvoiceCoverageAmountSource(
        amount_field="tax_amount",
        source_identities=(identity,),
        observation_ids=(build_extraction_observation_id(identity),),
    )
    with pytest.raises(ValidationError, match="requires its persisted amount"):
        InvoiceCoverageReplayInputs(amount_sources=(source,))


def test_calculated_subtotal_cannot_self_prove_coverage() -> None:
    """A line-sum-derived goods value remains visible but cannot be its own proof."""

    inputs = InvoiceCoverageReplayInputs(
        declared_subtotal=_exact("104.00"),
        declared_subtotal_origin=FieldValueOrigin.CALCULATED,
        transaction_currency="USD",
        transaction_currency_origin=FieldValueOrigin.INFERRED,
        totals_policy=_invoice_policy(),
    )

    assert inputs.declared_subtotal is not None
    assert inputs.evaluation_declared_subtotal is None
    assert inputs.total_reconciliation_gap_code == "invoice_declared_subtotal_not_authoritative"
    assert inputs.evaluation_transaction_currency is None


def test_disallowed_total_adjustment_blocks_reconciliation() -> None:
    """A schema policy must authorize every component removed from the total."""

    inputs = InvoiceCoverageReplayInputs(
        declared_total=_exact("110.00"),
        declared_total_origin=FieldValueOrigin.PRINTED,
        declared_subtotal=_exact("100.00"),
        declared_subtotal_origin=FieldValueOrigin.PRINTED,
        tax_amount=_exact("10.00"),
        tax_amount_origin=FieldValueOrigin.PRINTED,
        transaction_currency="USD",
        transaction_currency_origin=FieldValueOrigin.PRINTED,
        totals_policy=ReviewTotalsPolicy(
            mode=ReviewTotalsMode.COMMERCIAL_INVOICE,
            compare_field_keys=["invoice.goods_value", "invoice.total_amount"],
            allow_tax_total=False,
            require_balanced=True,
        ),
    )

    assert inputs.evaluation_declared_subtotal is None
    assert inputs.total_reconciliation_gap_code == "invoice_total_tax_adjustment_not_permitted"


def test_layout_line_sum_is_calculated_while_printed_total_remains_replayable() -> None:
    """Layout fallback labels synthetic goods value without losing the printed total."""

    artifact = commercial_invoice_token_layout_artifact()
    agent = DocumentObjectExtractionAgent(enabled=False)
    schema = get_review_schema(DocumentType.COMMERCIAL_INVOICE)
    line_items = agent._layout_line_items(
        artifact,
        filename="commercial_invoice.pdf",
        source_type="synthetic_layout",
    )
    fields, totals = agent._layout_header_fields(
        artifact,
        filename="commercial_invoice.pdf",
        source_type="synthetic_layout",
        line_items=line_items,
    )
    extraction = SchemaExtractionResult(
        document_type=schema.document_type,
        role=schema.role,
        fields=fields,
        totals=totals,
        line_items=line_items,
    )

    goods_value = next(item for item in fields if item.key == "invoice.goods_value")
    invoice_total = next(item for item in totals if item.key == "invoice.total_amount")
    replay = agent._schema_invoice_coverage_inputs(extraction, schema=schema)

    assert goods_value.value_origin is FieldValueOrigin.CALCULATED
    assert invoice_total.value_origin is FieldValueOrigin.PRINTED
    assert replay.declared_subtotal_origin is FieldValueOrigin.CALCULATED
    assert replay.declared_total_origin is FieldValueOrigin.PRINTED
    assert replay.evaluation_declared_subtotal is not None
    assert replay.evaluation_declared_subtotal.value == Decimal("25712.50")


def test_schema_replay_builds_and_preserves_positioned_total_lineage() -> None:
    """A selected schema total keeps canonical source coordinates across replay."""

    extraction = SchemaExtractionResult(
        document_id="invoice-source",
        segment_id="invoice-segment",
        totals=[
            SchemaFieldValue(
                key="invoice.total_amount",
                value="USD 110.00",
                source_excerpt="Invoice total USD 110.00",
                source_provenance=[
                    EvidenceProvenance(
                        source_document_id="invoice-source",
                        source_segment_id="invoice-segment",
                        page_number=1,
                        line_number=12,
                    )
                ],
            )
        ],
    )
    agent = DocumentObjectExtractionAgent(enabled=False)
    schema = get_review_schema(DocumentType.COMMERCIAL_INVOICE)

    replay = agent._schema_invoice_coverage_inputs(extraction, schema=schema)
    restored = agent._schema_invoice_coverage_inputs(
        SchemaExtractionResult(),
        schema=schema,
        prior=replay,
    )

    assert len(replay.amount_sources) == 1
    source = replay.amount_sources[0]
    assert source.amount_field == "declared_total"
    assert source.source_identities[0].line_number == 12
    assert source.observation_ids == (build_extraction_observation_id(source.source_identities[0]),)
    assert restored.amount_sources == replay.amount_sources


def test_packet_merge_preserves_authoritative_replay_inputs() -> None:
    """Primary-invoice fragments retain one exact total policy across packet rebuild."""

    total_identity = ExtractionSourceRowIdentity(
        document_id="invoice-source",
        line_number=12,
    )
    printed = InvoiceCoverageReplayInputs(
        declared_total=_exact("110.00"),
        declared_total_origin=FieldValueOrigin.PRINTED,
        tax_amount=_exact("10.00"),
        tax_amount_origin=FieldValueOrigin.PRINTED,
        transaction_currency="USD",
        transaction_currency_origin=FieldValueOrigin.PRINTED,
        totals_policy=_invoice_policy(),
        amount_sources=(
            InvoiceCoverageAmountSource(
                amount_field="declared_total",
                source_identities=(total_identity,),
                observation_ids=(build_extraction_observation_id(total_identity),),
            ),
        ),
    )
    derived = InvoiceCoverageReplayInputs(
        declared_subtotal=_exact("100.00"),
        declared_subtotal_origin=FieldValueOrigin.CALCULATED,
        transaction_currency="USD",
        transaction_currency_origin=FieldValueOrigin.INFERRED,
        totals_policy=_invoice_policy(),
    )

    merged, gaps = DocumentReconciler._merge_invoice_coverage_inputs([printed, derived])

    assert gaps == []
    assert merged.declared_total is not None
    assert merged.declared_total.value == Decimal("110.00")
    assert merged.declared_subtotal_origin is FieldValueOrigin.CALCULATED
    assert merged.transaction_currency_origin is FieldValueOrigin.PRINTED
    assert merged.amount_sources == printed.amount_sources
    assert merged.evaluation_declared_subtotal is not None
    assert merged.evaluation_declared_subtotal.value == Decimal("100.00")


def test_deterministic_invoice_parser_persists_printed_total_for_replay() -> None:
    """A printed total survives beyond the parser's first coverage evaluation."""

    bundle = DocumentReconciler(parallel_enabled=False).reconcile_text(
        """COMMERCIAL INVOICE
Currency: USD
Description | Quantity | Unit Price | Amount
Widget | 2 PCS | 5.00 | 10.00
Invoice Total USD 10.00""",
        filename="invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    extraction = bundle.invoice_line_extraction
    replay = extraction.coverage_inputs
    assert extraction.coverage.line_total_check_passed is True
    assert replay.declared_total is not None
    assert replay.declared_total.value == Decimal("10.00")
    assert replay.declared_total_origin is FieldValueOrigin.PRINTED
    assert replay.transaction_currency == "USD"
    assert replay.transaction_currency_origin is FieldValueOrigin.INFERRED
    assert replay.evaluation_declared_subtotal is not None
    assert replay.evaluation_declared_subtotal.value == Decimal("10.00")


def test_invoice_result_round_trip_retains_replay_policy() -> None:
    """Persisted coverage inputs survive value-plus-coverage serialization."""

    replay = InvoiceCoverageReplayInputs(
        declared_total=_exact("110.00"),
        declared_total_origin=FieldValueOrigin.REVIEWER,
        tax_amount=_exact("10.00"),
        tax_amount_origin=FieldValueOrigin.REVIEWER,
        transaction_currency="USD",
        transaction_currency_origin=FieldValueOrigin.REVIEWER,
        totals_policy=_invoice_policy(),
        explicit_currency_conversion=True,
    )
    result = InvoiceLineExtractionResult(
        schema_version="invoice_line_extraction_result.v2",
        status=ExtractionRunStatus.BLOCKED,
        coverage=ExtractionCoverageReport(
            status=ExtractionRunStatus.BLOCKED,
            line_state=InvoiceLineExtractionState.BLOCKED,
        ),
        coverage_inputs=replay,
        state=InvoiceLineExtractionState.BLOCKED,
    )

    restored = InvoiceLineExtractionResult.model_validate(result.model_dump(mode="python", exclude={"content_sha256"}))

    assert restored.coverage_inputs == replay
    assert restored.coverage_inputs.evaluation_declared_subtotal is not None
    assert restored.coverage_inputs.evaluation_declared_subtotal.value == Decimal("100.00")


@pytest.mark.parametrize(
    ("include_evaluator_metadata", "include_replay_policy"),
    [
        (False, True),
        (True, False),
        (False, False),
    ],
)
def test_historical_v2_complete_claim_without_replay_proof_is_downgraded(
    include_evaluator_metadata: bool,
    include_replay_policy: bool,
) -> None:
    """Old v2 defaults cannot silently validate a persisted COMPLETE claim."""

    coverage = ExtractionCoverageReport(
        evaluator_version=("invoice_coverage.v1" if include_evaluator_metadata else ""),
        input_sha256=("a" * 64 if include_evaluator_metadata else ""),
        status=ExtractionRunStatus.COMPLETE,
        line_state=InvoiceLineExtractionState.COMPLETE,
        source_anchor_check_passed=True,
    )
    payload: dict[str, object] = {
        "schema_version": "invoice_line_extraction_result.v2",
        "status": "complete",
        "coverage": coverage.model_dump(mode="json"),
        "state": "complete",
        "coverage_invariants_passed": True,
    }
    if include_replay_policy:
        payload["coverage_inputs"] = InvoiceCoverageReplayInputs(totals_policy=_invoice_policy()).model_dump(
            mode="json"
        )

    restored = InvoiceLineExtractionResult.model_validate(payload)

    assert restored.schema_version == "invoice_line_extraction_result.v1"
    assert restored.status is ExtractionRunStatus.NOT_CHECKED
    assert restored.coverage.status is ExtractionRunStatus.NOT_CHECKED
    assert restored.state is InvoiceLineExtractionState.BLOCKED
    assert restored.coverage_invariants_passed is False
    assert restored.coverage_inputs == InvoiceCoverageReplayInputs()
    assert "legacy_invoice_coverage_not_recomputed" in restored.migration_issue_codes


def test_v2_complete_claim_with_replay_proof_but_zero_rows_is_rejected() -> None:
    """Evaluator metadata and replay policy cannot justify empty completion."""

    replay = InvoiceCoverageReplayInputs(totals_policy=_invoice_policy())
    unsafe_coverage = ExtractionCoverageReport().model_copy(
        update={
            "evaluator_version": "invoice_coverage.v1",
            "input_sha256": "b" * 64,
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
            coverage_inputs=replay,
            state=InvoiceLineExtractionState.COMPLETE,
            coverage_invariants_passed=True,
        )
