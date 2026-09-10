"""Acceptance tests for AUDIT-BATCH-020 line-set stage integrity."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from app.routes.batch_review_surface import append_packet_review_command
from customs_assistant.batch.decision_pipeline import BatchDecisionPipeline
from customs_assistant.batch.declaration_lines import normalize_declaration_lines
from customs_assistant.batch.document_intelligence import DocumentReconciler
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DocumentBundle,
    DocumentType,
    ExtractionCoverageReport,
    ExtractionRunStatus,
    GoodsLineCandidate,
    InvoiceDeclarationFacts,
    InvoiceLineExtractionResult,
    InvoiceLineExtractionState,
)
from customs_assistant.batch.document_intelligence.review_commands import (
    ReviewCommandType,
    ReviewedGoodsRow,
)
from customs_assistant.batch.document_intelligence.review_state import initialize_packet_review_state
from customs_assistant.batch.line_set_integrity import (
    LineSetChangeEvent,
    LineSetChangeType,
    LineSetIntegrityBlockedError,
    LineSetStage,
    apply_reviewed_rows_to_normalized_lines,
    build_line_set_integrity_report,
    line_set_snapshot_from_goods_candidates,
    line_set_snapshot_from_goods_lines,
    line_set_snapshot_from_normalized_lines,
    line_set_snapshot_from_processed_items,
    line_set_snapshot_from_reviewed_rows,
    pipeline_line_set_integrity_report,
)
from customs_assistant.batch.models import BatchJob, ProcessedLineItem
from customs_assistant.core.models import EvidenceProvenance
from customs_assistant.core.observations import ExactCustomsNumber
from customs_assistant.batch.document_intelligence.models import DeclarationSourceAnchor

from .batch_set1_helpers import FakeClassifier, hostalen_classification_result


def test_extraction_snapshot_prefers_source_candidate_identity_over_values() -> None:
    """A corrected row retains its source-derived identity across value edits."""

    original = GoodsLineCandidate(
        candidate_id="candidate-source-row-1",
        description="Original goods",
        quantity=1,
        value=10,
        currency="EUR",
    )
    corrected = original.model_copy(
        update={"description": "Corrected goods", "quantity": 2, "value": 25}
    )

    original_snapshot = line_set_snapshot_from_goods_candidates([original])
    corrected_snapshot = line_set_snapshot_from_goods_candidates([corrected])

    assert original_snapshot.entries[0].source_line_id == "candidate-source-row-1"
    assert corrected_snapshot.entries[0].source_line_id == "candidate-source-row-1"


@pytest.mark.parametrize("difference", [None, "page", "document", "amount", "repeated", "excerpt", "same_table"])
def test_parser_views_of_one_printed_row_do_not_duplicate_integrity(difference: str | None) -> None:
    """Different parser coordinates need identical scoped evidence to coalesce."""
    first = _candidate(description="Synthetic polymer", quantity=Decimal("12.5"),
                       value=Decimal("1250"), row_number=6)
    first.candidate_id = "schema-row"
    first.strategy_name = "schema_agent"
    first.provenance[0].source_document_id = "doc-synthetic"
    first.provenance[0].source_segment_id = "segment-synthetic"
    first.provenance[0].page_number = 1
    first.provenance[0].excerpt = "Synthetic polymer | 12.5 MT | 1250 USD"
    second = first.model_copy(deep=True)
    second.candidate_id = "parser-row"
    second.strategy_name = "label_value_split_form"
    second.provenance[0].source_document += "#pages=1"
    second.provenance[0].table_id = "split-form-invoice-lines"
    second.provenance[0].row_number = None
    second.provenance[0].line_number = 47
    if difference == "page":
        second.provenance[0].page_number = 2
    elif difference == "document":
        second.provenance[0].source_document_id = "different-document"
    elif difference == "amount":
        second.value = 999
        second.exact_value = ExactCustomsNumber.parse("999", locale="en", currency="USD")
    elif difference == "excerpt":
        second.provenance[0].excerpt = "Another printed row"
    elif difference == "same_table":
        second.provenance[0].table_id = first.provenance[0].table_id
        second.provenance[0].row_number = 7
    candidates = [first, second]
    if difference == "repeated":
        repeated = first.model_copy(deep=True)
        repeated.candidate_id = "second-schema-row"
        repeated.provenance[0].row_number = 7
        candidates.append(repeated)
    snapshot = line_set_snapshot_from_goods_candidates(candidates)
    assert snapshot.line_count == (1 if difference is None else len(candidates))
    assert candidates[0].candidate_id == "schema-row"


def test_corrected_description_keeps_identity_when_candidate_ids_were_regenerated() -> None:
    """Absolute source line identity survives regenerated IDs and table row offsets."""
    candidate = GoodsLineCandidate(
        candidate_id="regenerated", description="/24 IBC DRUMS", quantity=2, value=20,
        currency="EUR", provenance=[EvidenceProvenance(
            source_document="synthetic.pdf", source_document_id="doc-1",
            page_number=1, table_id="plain-table-1", row_number=3, line_number=40,
        )],
    )
    line = DeclarationGoodsLine(line_id="goods-2", source_candidate_ids=["original"], description=DeclarationFact(
        key="goods.description", category=DeclarationFactCategory.GOODS, value="CHEMICAL 85%",
        anchors=[DeclarationSourceAnchor(
            source_document="synthetic.pdf", source_document_id="doc-1", page_number=1,
            table_id="plain-table-1", row_number=40, line_number=40,
        )],
    ))
    snapshot = line_set_snapshot_from_goods_candidates([candidate], declaration_lines=[line])
    assert snapshot.entries[0].source_line_id == "goods-2"


@pytest.mark.parametrize("edited", [False, True])
def test_single_physical_html_line_matches_unique_commercial_rows(edited: bool) -> None:
    """Legacy table anchors can share a text line without implying duplicate goods."""
    candidates = []
    lines = []
    for index, quantity in enumerate((2, 3), 1):
        candidate = _candidate(description="CHEMICAL 85%", quantity=Decimal(quantity),
                               value=Decimal(quantity * 10), row_number=index + 1)
        candidate.provenance[0].source_document_id = "doc-1"
        candidate.provenance[0].line_number = 38
        candidates.append(candidate)
        line = DeclarationGoodsLine(
            line_id=f"goods-{index}", description=_fact("goods.description", "CHEMICAL 85%"),
            quantity=_fact("goods.quantity", str(quantity)), unit=_fact("goods.unit", "MT"),
            value=_fact("goods.value", str(quantity * 10)), currency=_fact("goods.currency", "USD"),
        )
        line.description.anchors = [DeclarationSourceAnchor(
            source_document="commercial_invoice.pdf", source_document_id="doc-1",
            table_id="invoice-lines", line_number=38, row_number=index + 1 if edited else 38,
        )]
        if edited:
            line.description.value = "Reviewed chemical identity"
        lines.append(line)
    snapshot = line_set_snapshot_from_goods_candidates(candidates, declaration_lines=lines)
    assert [entry.source_line_id for entry in snapshot.entries] == ["goods-1", "goods-2"]


def test_schema_handoff_preserves_table_row_separately_from_text_line() -> None:
    from customs_assistant.batch.document_intelligence.models import SchemaLineItem
    from customs_assistant.batch.document_intelligence.structured_extraction import DocumentObjectExtractionAgent
    agent = object.__new__(DocumentObjectExtractionAgent)
    item = SchemaLineItem(description="Synthetic chemical", source_provenance=[EvidenceProvenance(
        source_document="invoice.pdf", source_document_id="doc-1", table_id="html-table-1",
        row_number=3, line_number=38,
    )])
    anchors = agent._item_anchors(item, filename="invoice.pdf", source_type="ocr", field_path="goods.description")
    assert anchors[0].row_number == 3
    assert anchors[0].line_number == 38


def test_ambiguous_identical_rows_are_not_assigned_by_list_order() -> None:
    candidates = [_candidate(description="CHEMICAL", quantity=Decimal(2), value=Decimal(20), row_number=i) for i in (2, 3)]
    lines = [DeclarationGoodsLine(line_id=f"goods-{i}", description=_fact("goods.description", "CHEMICAL"),
             quantity=_fact("goods.quantity", "2"), unit=_fact("goods.unit", "MT"),
             value=_fact("goods.value", "20"), currency=_fact("goods.currency", "USD")) for i in (1, 2)]
    snapshot = line_set_snapshot_from_goods_candidates(candidates, declaration_lines=lines)
    assert all(not entry.source_line_id.startswith("goods-") for entry in snapshot.entries)


def test_single_invoice_candidate_uses_single_declaration_line_identity() -> None:
    """A one-row packet should not block on regenerated candidate IDs."""

    candidate = _candidate(
        description="PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
        quantity=Decimal("23375"),
        value=Decimal("25712.50"),
        row_number=1,
    )
    candidate.candidate_id = "candidate-regenerated"
    line = DeclarationGoodsLine(
        line_id="goods-001",
        description=_fact("goods.description", "PE - HDPE PIPE - HOSTALEN CRP100 BLACK"),
        quantity=_fact("goods.quantity", "23375"),
        unit=_fact("goods.unit", "KGM"),
        value=_fact("goods.value", "25712.50"),
        currency=_fact("goods.currency", "EUR"),
    )

    snapshot = line_set_snapshot_from_goods_candidates([candidate], declaration_lines=[line])

    assert snapshot.entries[0].source_line_id == "goods-001"


def test_set7_five_reviewed_grades_keep_identity_totals_and_hash_through_output() -> None:
    """Five invoice grades survive extraction, review, normalization and output."""

    bundle = _set7_bundle()
    normalization = normalize_declaration_lines(bundle.declaration_facts)
    ledger, _ = initialize_packet_review_state(
        packet_id=bundle.bundle_id,
        owner_id="reviewer",
        bundle=bundle,
        created_at=datetime(2026, 7, 14, tzinfo=UTC),
    )
    processed = [
        ProcessedLineItem(
            line_number=index,
            line_id=line.line_id,
            source_line_id=line.source_line_id,
            description=line.description,
            quantity=line.quantity,
            unit=line.unit,
            invoice_value=float(Decimal(line.value or "0")),
            currency=line.currency,
        )
        for index, line in enumerate(normalization.lines, start=1)
    ]
    snapshots = [
        line_set_snapshot_from_goods_lines(
            bundle.declaration_facts.goods.lines,
            stage=LineSetStage.EXTRACTION,
        ),
        line_set_snapshot_from_reviewed_rows(
            ledger.current_snapshot.reviewed_rows,
            stage=LineSetStage.REVIEW,
        ),
        line_set_snapshot_from_normalized_lines(normalization.lines),
        line_set_snapshot_from_processed_items(processed),
    ]
    report = build_line_set_integrity_report(
        snapshots,
        invoice_total=Decimal("125000.00"),
        invoice_currency="USD",
    )

    assert ledger.current_snapshot.line_set_snapshot == snapshots[1]
    assert report.status == "ready"
    assert not report.issues
    assert [snapshot.line_count for snapshot in report.snapshots] == [5, 5, 5, 5]
    assert all(snapshot.total_quantity == Decimal("100000") for snapshot in report.snapshots)
    assert all(snapshot.total_amount == Decimal("125000.00") for snapshot in report.snapshots)
    assert len({snapshot.line_set_sha256 for snapshot in report.snapshots}) == 1
    assert [entry.source_line_id for entry in report.snapshots[-1].entries] == [
        f"set7-grade-{index:03d}" for index in range(1, 6)
    ]


def test_unmatched_source_and_unexplained_final_rows_are_blocking() -> None:
    """Silent loss and reappearance cannot pass the final-output gate."""

    bundle = _set7_bundle()
    normalization = normalize_declaration_lines(bundle.declaration_facts)
    final_items = [
        ProcessedLineItem(
            line_number=1,
            line_id=normalization.lines[0].line_id,
            source_line_id=normalization.lines[0].source_line_id,
            description=normalization.lines[0].description,
            quantity=normalization.lines[0].quantity,
            unit=normalization.lines[0].unit,
            invoice_value=25000,
            currency="USD",
        ),
        ProcessedLineItem(
            line_number=2,
            line_id="decl-line-unexplained",
            source_line_id="unexplained-final-row",
            description="Unexplained recovered row",
            quantity=1,
            unit="KGM",
            invoice_value=100000,
            currency="USD",
        ),
    ]
    report = build_line_set_integrity_report(
        [
            line_set_snapshot_from_goods_lines(
                bundle.declaration_facts.goods.lines,
                stage=LineSetStage.EXTRACTION,
            ),
            line_set_snapshot_from_normalized_lines(normalization.lines),
            line_set_snapshot_from_processed_items(final_items),
        ],
        invoice_total=Decimal("125000.00"),
        invoice_currency="USD",
    )

    assert report.status == "blocked"
    issue_codes = {issue.code for issue in report.issues}
    assert "unmatched_source_rows" in issue_codes
    assert "unexplained_result_rows" in issue_codes


def test_primary_invoice_candidate_lost_before_normalization_is_blocking() -> None:
    """The extraction ledger detects a SET_8-style row lost from declaration facts."""

    bundle = DocumentBundle(
        bundle_id="audit-batch-020-set8-row-loss",
        primary_goods_document="commercial_invoice.pdf",
        invoice_line_extraction=InvoiceLineExtractionResult(
            candidates=[
                _candidate(
                    description="Phosphoric acid 85.19%",
                    quantity=Decimal("13.3"),
                    value=Decimal("10773"),
                    row_number=1,
                ),
                _candidate(
                    description="Phosphoric acid 85.19%",
                    quantity=Decimal("39.6"),
                    value=Decimal("31086"),
                    row_number=2,
                ),
            ],
            state=InvoiceLineExtractionState.COMPLETE,
            coverage_invariants_passed=True,
        ),
        declaration_facts=DeclarationFactBundle(
            invoice=InvoiceDeclarationFacts(
                goods_value=_fact("invoice.goods_value", "41859 USD"),
                total_amount=_fact("invoice.total_amount", "41859 USD"),
            ),
            goods={
                "lines": [
                    DeclarationGoodsLine(
                        line_id="goods-001",
                        description=_fact("goods.goods-001.description", "Phosphoric acid 85.19%"),
                        quantity=_fact("goods.goods-001.quantity", "13.3"),
                        unit=_fact("goods.goods-001.unit", "MT"),
                        value=_fact("goods.goods-001.value", "10773"),
                        currency=_fact("goods.goods-001.currency", "USD"),
                    )
                ]
            },
        ),
    )
    normalization = normalize_declaration_lines(bundle.declaration_facts)

    report = pipeline_line_set_integrity_report(
        bundle=bundle,
        normalization=normalization,
    )

    assert report.status == "blocked"
    assert report.snapshots[0].line_count == 2
    assert report.snapshots[0].total_quantity == Decimal("52.9")
    assert report.snapshots[0].total_amount == Decimal("41859")
    assert "unmatched_source_rows" in {issue.code for issue in report.issues}


def test_incomplete_invoice_line_extraction_blocks_even_when_rows_reconcile() -> None:
    """A partial extraction state cannot be relabelled ready by equal row totals."""

    bundle = _set7_bundle()
    bundle.primary_goods_document = "commercial_invoice.pdf"
    bundle.invoice_line_extraction = InvoiceLineExtractionResult(
        candidates=[
            _candidate(
                description=f"Expandable polystyrene grade {grade}",
                quantity=Decimal("20000"),
                value=Decimal("25000"),
                row_number=index,
            )
            for index, grade in enumerate(("BF395M", "BF295", "BF215", "BF105", "BF85"), start=1)
        ],
        state=InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY,
        coverage_invariants_passed=False,
        unresolved_gaps=["invoice_total_unreconciled"],
    )
    normalization = normalize_declaration_lines(bundle.declaration_facts)

    report = pipeline_line_set_integrity_report(bundle=bundle, normalization=normalization)

    assert report.status == "blocked"
    assert "invoice_line_extraction_incomplete" in {issue.code for issue in report.issues}


def test_source_bound_review_recovery_supersedes_partial_extraction() -> None:
    """An exact reviewed recovery can replace a partial machine line set."""

    candidate = GoodsLineCandidate(
        candidate_id="candidate-reviewed",
        description="Synthetic polymer",
        quantity=22.5,
        unit="MT",
        value=20250,
        currency="EUR",
        source_document_type="commercial_invoice",
        observation_ids=["obs-reviewed-row"],
        provenance=[
            EvidenceProvenance(
                source_document="commercial_invoice.pdf",
                source_type="table",
                field_path="invoice.lines[1]",
                table_id="invoice-lines",
                row_number=1,
                observation_ids=["obs-reviewed-row"],
            )
        ],
    )
    bundle = DocumentBundle(
        bundle_id="reviewed-partial-recovery",
        primary_goods_document="commercial_invoice.pdf",
        invoice_line_extraction=InvoiceLineExtractionResult(
            candidates=[candidate],
            state=InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY,
            coverage_invariants_passed=False,
            unresolved_gaps=["source_row_unresolved"],
        ),
        declaration_facts=DeclarationFactBundle(
            invoice=InvoiceDeclarationFacts(
                goods_value=_fact("invoice.goods_value", "20250 EUR"),
                total_amount=_fact("invoice.total_amount", "20250 EUR"),
            ),
            goods={
                "lines": [
                    DeclarationGoodsLine(
                        line_id="goods-001",
                        description=_fact("goods.goods-001.description", "Synthetic polymer"),
                        quantity=_fact("goods.goods-001.quantity", "22.5"),
                        unit=_fact("goods.goods-001.unit", "MT"),
                        value=_fact("goods.goods-001.value", "20250"),
                        currency=_fact("goods.goods-001.currency", "EUR"),
                    )
                ]
            },
        ),
    )
    reviewed_row = ReviewedGoodsRow(
        line_id="candidate-reviewed",
        description="Synthetic polymer",
        quantity=ExactCustomsNumber.parse("22.5", locale="en"),
        unit="MT",
        line_value=ExactCustomsNumber.parse("20250", locale="en", currency="EUR"),
        currency="EUR",
        observation_ids=("obs-reviewed-row",),
    )
    changes = [
        LineSetChangeEvent(
            event_id="drop-machine-row",
            change_type=LineSetChangeType.DROP,
            from_stage=LineSetStage.EXTRACTION,
            to_stage=LineSetStage.REVIEW,
            source_line_ids=("goods-001",),
            actor_id="reviewer-1",
            reason="Replaced partial OCR row.",
            occurred_at=datetime(2026, 7, 23, tzinfo=UTC),
        ),
        LineSetChangeEvent(
            event_id="recover-reviewed-row",
            change_type=LineSetChangeType.RECOVERY,
            from_stage=LineSetStage.EXTRACTION,
            to_stage=LineSetStage.REVIEW,
            result_line_ids=("candidate-reviewed",),
            actor_id="reviewer-1",
            reason="Promoted exact source-bound row.",
            occurred_at=datetime(2026, 7, 23, tzinfo=UTC),
        ),
    ]
    normalization = normalize_declaration_lines(bundle.declaration_facts)
    reviewed_lines = apply_reviewed_rows_to_normalized_lines(
        normalization.lines,
        [reviewed_row],
        change_events=changes,
    )
    normalization = normalization.model_copy(update={"lines": reviewed_lines}, deep=True)

    report = pipeline_line_set_integrity_report(
        bundle=bundle,
        normalization=normalization,
        reviewed_rows=[reviewed_row],
        change_events=changes,
    )

    assert report.status == "ready"
    assert not any(
        issue.code == "invoice_line_extraction_incomplete"
        for issue in report.issues
    )


@pytest.mark.parametrize("signal_bearing", [False, True])
def test_empty_claimed_complete_extraction_is_blocking_despite_model_copy(
    signal_bearing: bool,
) -> None:
    """Malformed nested state cannot turn an empty invoice into line-set success."""

    unsafe_coverage = ExtractionCoverageReport().model_copy(
        update={
            "status": ExtractionRunStatus.COMPLETE,
            "line_state": InvoiceLineExtractionState.COMPLETE,
            "invoice_signal_count": int(signal_bearing),
            "source_anchor_check_passed": True,
        }
    )
    unsafe_extraction = InvoiceLineExtractionResult().model_copy(
        update={
            "schema_version": "invoice_line_extraction_result.v2",
            "status": ExtractionRunStatus.COMPLETE,
            "coverage": unsafe_coverage,
            "state": InvoiceLineExtractionState.COMPLETE,
            "coverage_invariants_passed": True,
        }
    )
    bundle = DocumentBundle().model_copy(
        update={"invoice_line_extraction": unsafe_extraction},
        deep=True,
    )
    normalization = normalize_declaration_lines(bundle.declaration_facts)

    report = pipeline_line_set_integrity_report(
        bundle=bundle,
        normalization=normalization,
    )

    assert report.status == "blocked"
    issue = next(
        item
        for item in report.issues
        if item.code == "invoice_line_extraction_incomplete"
    )
    assert "no accepted primary-invoice rows" in issue.reason


def test_exact_coverage_failure_references_survive_line_set_gate() -> None:
    """Downstream blocking retains the affected source IDs and repair action."""

    bundle = DocumentReconciler().reconcile_text(
        """
        COMMERCIAL INVOICE
        | Description | Quantity | Unit | Unit Price EUR | Amount EUR |
        | --- | ---: | --- | ---: | ---: |
        | Synthetic polymer | 10 | KG | 2.00 | 20.00 |
        Invoice total EUR 20.01
        """,
        filename="one-cent-mismatch.pdf",
        source_type="synthetic",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    normalization = normalize_declaration_lines(bundle.declaration_facts)

    report = pipeline_line_set_integrity_report(
        bundle=bundle,
        normalization=normalization,
    )
    issue = next(
        item
        for item in report.issues
        if item.code == "invoice_line_extraction_incomplete"
    )

    assert report.status == "blocked"
    assert issue.affected_source_line_ids
    assert "invoice_total_unreconciled" in issue.reason
    assert "correct" in issue.reviewer_action.casefold()


def test_split_requires_attributable_event_and_then_reconciles() -> None:
    """A source identity change passes only with split actor, reason and mapping."""

    extraction = line_set_snapshot_from_processed_items(
        [
            ProcessedLineItem(
                line_number=1,
                line_id="source-a",
                source_line_id="source-a",
                description="Combined grade",
                quantity=Decimal("100"),
                unit="KGM",
                invoice_value=1000,
                currency="EUR",
            )
        ],
        stage=LineSetStage.EXTRACTION,
    )
    review = line_set_snapshot_from_processed_items(
        [
            ProcessedLineItem(
                line_number=1,
                line_id="source-a-1",
                source_line_id="source-a-1",
                description="Grade A",
                quantity=Decimal("40"),
                unit="KGM",
                invoice_value=400,
                currency="EUR",
            ),
            ProcessedLineItem(
                line_number=2,
                line_id="source-a-2",
                source_line_id="source-a-2",
                description="Grade B",
                quantity=Decimal("60"),
                unit="KGM",
                invoice_value=600,
                currency="EUR",
            ),
        ],
        stage=LineSetStage.REVIEW,
    )

    blocked = build_line_set_integrity_report([extraction, review])
    assert blocked.status == "blocked"

    event = LineSetChangeEvent(
        event_id="split-source-a",
        change_type=LineSetChangeType.SPLIT,
        from_stage=LineSetStage.EXTRACTION,
        to_stage=LineSetStage.REVIEW,
        source_line_ids=("source-a",),
        result_line_ids=("source-a-1", "source-a-2"),
        actor_id="reviewer-42",
        reason="One OCR row contains two separately invoiced grades.",
        occurred_at=datetime(2026, 7, 14, tzinfo=UTC),
    )
    ready = build_line_set_integrity_report([extraction, review], change_events=[event])
    assert ready.status == "ready"


def test_merge_event_is_blocked_even_when_mapping_is_attributable() -> None:
    """Classification grouping cannot authorize a destructive declaration-row merge."""

    extraction = line_set_snapshot_from_processed_items(
        [
            ProcessedLineItem(
                line_number=index,
                line_id=f"source-{index}",
                source_line_id=f"source-{index}",
                description="Same product",
                quantity=quantity,
                unit="MT",
                invoice_value=value,
                currency="USD",
            )
            for index, (quantity, value) in enumerate(((13.3, 10773), (39.6, 31086)), start=1)
        ],
        stage=LineSetStage.EXTRACTION,
    )
    grouped = line_set_snapshot_from_processed_items(
        [
            ProcessedLineItem(
                line_number=1,
                line_id="merged-source",
                source_line_id="merged-source",
                description="Same product",
                quantity=52.9,
                unit="MT",
                invoice_value=41859,
                currency="USD",
            )
        ],
        stage=LineSetStage.NORMALIZATION,
    )
    event = LineSetChangeEvent(
        event_id="forbidden-merge",
        change_type=LineSetChangeType.MERGE,
        from_stage=LineSetStage.EXTRACTION,
        to_stage=LineSetStage.NORMALIZATION,
        source_line_ids=("source-1", "source-2"),
        result_line_ids=("merged-source",),
        actor_id="grouping-engine",
        reason="Same product classification group.",
        occurred_at=datetime(2026, 7, 14, tzinfo=UTC),
    )

    report = build_line_set_integrity_report([extraction, grouped], change_events=[event])

    assert report.status == "blocked"
    assert "declaration_line_merge_not_permitted" in {issue.code for issue in report.issues}


@pytest.mark.asyncio
async def test_impossible_invoice_total_blocks_before_classification_or_duty() -> None:
    """Line-value reconciliation is a pre-classification gate."""

    bundle = _set7_bundle(invoice_total="999999.00")
    classifier = FakeClassifier(hostalen_classification_result())
    pipeline = BatchDecisionPipeline()
    pipeline._determine_origin_preferences = AsyncMock(return_value=[])
    pipeline._value_declaration_lines = AsyncMock(return_value=None)
    pipeline._enrich_taric_lines = AsyncMock(return_value=[])

    with pytest.raises(LineSetIntegrityBlockedError) as caught:
        await pipeline.run(
            job=BatchJob(job_id=bundle.bundle_id),
            document_bundle=bundle,
            classifier=classifier,
        )

    assert classifier.items == []
    assert pipeline._value_declaration_lines.await_count == 0
    assert "invoice_total_mismatch" in {issue.code for issue in caught.value.report.issues}


@pytest.mark.asyncio
async def test_pipeline_preserves_five_rows_and_publishes_four_stage_audit() -> None:
    """The real decision path carries five stable SET7-style rows to UI output."""

    bundle = _set7_bundle()
    ledger, log = initialize_packet_review_state(
        packet_id=bundle.bundle_id,
        owner_id="reviewer",
        bundle=bundle,
        created_at=datetime(2026, 7, 14, tzinfo=UTC),
    )
    current = ledger.current_snapshot
    ledger = ledger.approve(
        snapshot_id=current.snapshot_id,
        expected_sha256=current.content_sha256,
        actor_id="reviewer",
        owner_id="reviewer",
        reason="Reviewed SET7 rows are complete.",
        approved_at=datetime(2026, 7, 14, tzinfo=UTC),
    )
    job = BatchJob(
        job_id=bundle.bundle_id,
        owner_id="reviewer",
        packet_snapshot_ledger=ledger,
        packet_review_command_log=log,
    )
    classifier = FakeClassifier(hostalen_classification_result())
    pipeline = BatchDecisionPipeline()
    pipeline._determine_origin_preferences = AsyncMock(return_value=[])
    pipeline._value_declaration_lines = AsyncMock(return_value=None)
    pipeline._enrich_taric_lines = AsyncMock(return_value=[])

    result = await pipeline.run(job=job, document_bundle=bundle, classifier=classifier)

    assert len(result.normalized_lines) == 5
    assert len(result.processed_items) == 5
    assert result.line_set_integrity.status == "ready"
    assert [snapshot.stage for snapshot in result.line_set_integrity.snapshots] == list(LineSetStage)
    assert [item.source_line_id for item in result.processed_items] == [
        f"set7-grade-{index:03d}" for index in range(1, 6)
    ]


def test_pipeline_integrity_ignores_duplicate_parser_invoice_candidates() -> None:
    """Accepted coverage rows, not parser duplicates, define the source line set."""

    accepted = GoodsLineCandidate(
        candidate_id="candidate-accepted-row",
        description="PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
        quantity=23.375,
        exact_quantity=ExactCustomsNumber.parse("23.375", locale="en"),
        unit="MT",
        value=25712.50,
        exact_value=ExactCustomsNumber.parse("25712.50", locale="en", currency="EUR"),
        currency="EUR",
    )
    duplicate = accepted.model_copy(
        update={
            "candidate_id": "candidate-schema-duplicate",
            "quantity": 23375,
            "exact_quantity": ExactCustomsNumber.parse("23375", locale="en"),
        },
        deep=True,
    )
    invoice_total = _fact("invoice.goods_value", "25712.50 EUR")
    goods_line = DeclarationGoodsLine(
        line_id="goods-001",
        source_candidate_ids=["candidate-accepted-row"],
        description=_fact("goods.description", accepted.description),
        quantity=_fact("goods.quantity", "23.375"),
        unit=_fact("goods.unit", "MT"),
        value=_fact("goods.value", "25712.50"),
        currency=_fact("goods.currency", "EUR"),
    )
    bundle = DocumentBundle(
        bundle_id="duplicate-parser-row",
        declaration_facts=DeclarationFactBundle(
            invoice=InvoiceDeclarationFacts(
                goods_value=invoice_total,
                total_amount=invoice_total.model_copy(deep=True),
            ),
            goods={"lines": [goods_line]},
        ),
    )
    bundle.invoice_line_extraction = InvoiceLineExtractionResult().model_copy(
        update={
            "schema_version": "invoice_line_extraction_result.v2",
            "status": ExtractionRunStatus.COMPLETE,
            "state": InvoiceLineExtractionState.COMPLETE,
            "coverage_invariants_passed": True,
            "coverage": ExtractionCoverageReport(
                status=ExtractionRunStatus.COMPLETE,
                line_state=InvoiceLineExtractionState.COMPLETE,
                invoice_signal_count=1,
                source_table_count=1,
                source_row_signal_count=1,
                candidate_row_count=2,
                accepted_row_count=1,
                duplicate_candidate_count=1,
                source_anchor_check_passed=True,
                candidate_row_ids=(
                    "candidate-accepted-row",
                    "candidate-schema-duplicate",
                ),
                accepted_candidate_ids=("candidate-accepted-row",),
                duplicate_candidate_ids=("candidate-schema-duplicate",),
            ),
            "candidates": [accepted, duplicate],
        },
        deep=True,
    )
    normalization = normalize_declaration_lines(bundle.declaration_facts)

    report = pipeline_line_set_integrity_report(
        bundle=bundle,
        normalization=normalization,
    )

    assert report.status == "ready"
    assert {issue.code for issue in report.issues} == set()


def test_repeated_normalization_keeps_order_ids_and_hash() -> None:
    """Identical packet input yields identical line order and content identity."""

    bundle = _set7_bundle()
    first = normalize_declaration_lines(bundle.declaration_facts)
    second = normalize_declaration_lines(bundle.model_copy(deep=True).declaration_facts)
    first_snapshot = line_set_snapshot_from_normalized_lines(first.lines)
    second_snapshot = line_set_snapshot_from_normalized_lines(second.lines)

    assert [line.line_id for line in first.lines] == [line.line_id for line in second.lines]
    assert [line.source_line_id for line in first.lines] == [line.source_line_id for line in second.lines]
    assert first_snapshot == second_snapshot


def test_packet_approval_preserves_typed_review_line_set(monkeypatch: pytest.MonkeyPatch) -> None:
    """Approval-only revisions retain the immutable reviewed line-set audit."""

    from types import SimpleNamespace

    import app.routes.batch_review_surface as review_route

    monkeypatch.setattr(
        review_route,
        "build_material_approval_gate",
        lambda _job: SimpleNamespace(can_approve=True, blockers=()),
    )

    bundle = _set7_bundle()
    ledger, log = initialize_packet_review_state(
        packet_id=bundle.bundle_id,
        owner_id="reviewer",
        bundle=bundle,
        created_at=datetime(2026, 7, 14, tzinfo=UTC),
    )
    job = BatchJob(
        job_id=bundle.bundle_id,
        owner_id="reviewer",
        document_bundle=bundle,
        packet_snapshot_ledger=ledger,
        packet_review_command_log=log,
    )

    appended = append_packet_review_command(
        job,
        actor_id="reviewer",
        expected_revision=0,
        command_type=ReviewCommandType.APPROVE_DOMAIN,
        target_id="packet",
        reason="Reviewed all five line identities and totals.",
    )

    assert appended is True
    assert job.packet_snapshot_ledger is not None
    assert job.packet_snapshot_ledger.active_approval is not None
    assert job.packet_snapshot_ledger.current_snapshot.line_set_snapshot is not None
    assert job.packet_snapshot_ledger.current_snapshot.line_set_snapshot.line_count == 5


def _set7_bundle(*, invoice_total: str = "125000.00") -> DocumentBundle:
    lines = [
        DeclarationGoodsLine(
            line_id=f"set7-grade-{index:03d}",
            description=_fact(
                f"goods.set7-grade-{index:03d}.description",
                f"Expandable polystyrene grade {grade}",
            ),
            quantity=_fact(f"goods.set7-grade-{index:03d}.quantity", "20000"),
            unit=_fact(f"goods.set7-grade-{index:03d}.unit", "KGM"),
            value=_fact(f"goods.set7-grade-{index:03d}.value", "25000.00"),
            currency=_fact(f"goods.set7-grade-{index:03d}.currency", "USD"),
            confidence=0.98,
        )
        for index, grade in enumerate(("BF395M", "BF295", "BF215", "BF105", "BF85"), start=1)
    ]
    invoice_total_fact = _fact("invoice.goods_value", f"{invoice_total} USD")
    return DocumentBundle(
        bundle_id="audit-batch-020-set7",
        declaration_facts=DeclarationFactBundle(
            invoice=InvoiceDeclarationFacts(
                goods_value=invoice_total_fact,
                total_amount=invoice_total_fact.model_copy(deep=True),
            ),
            goods={"lines": lines},
        ),
    )


def _fact(key: str, value: str) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=(
            DeclarationFactCategory.INVOICE
            if key.startswith("invoice.")
            else DeclarationFactCategory.GOODS
        ),
        value=value,
        confidence=0.98,
    )


def _candidate(
    *,
    description: str,
    quantity: Decimal,
    value: Decimal,
    row_number: int,
) -> GoodsLineCandidate:
    return GoodsLineCandidate(
        description=description,
        quantity=float(quantity),
        value=float(value),
        unit="MT",
        currency="USD",
        source_document_type="commercial_invoice",
        provenance=[
            EvidenceProvenance(
                source_document="commercial_invoice.pdf",
                source_type="table",
                field_path=f"invoice.lines[{row_number}]",
                table_id="invoice-lines",
                row_number=row_number,
            )
        ],
    )
