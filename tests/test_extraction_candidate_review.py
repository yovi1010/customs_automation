"""EXTRACT-009 candidate review, command, and audit acceptance tests."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fasthtml.core import to_xml
from starlette.testclient import TestClient

from app.components.batch_review_surface import render_packet_review_surface
from app.routes.batch_review_surface import (
    append_packet_review_command,
    build_packet_review_surface,
)
from customs_assistant.batch.document_intelligence.extraction_coverage import (
    canonicalize_invoice_coverage_evaluation_input,
    evaluate_invoice_line_coverage,
)
from customs_assistant.batch.document_intelligence.models import (
    DocumentBundle,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    ExtractionRowInventoryItem,
    FieldValueOrigin,
    GoodsLineCandidate,
    InvoiceCoverageEvaluationInput,
    InvoiceCoverageReplayInputs,
    InvoiceLineExtractionResult,
    ReviewTotalsMode,
    ReviewTotalsPolicy,
    stamp_goods_candidate_source_identity,
)
from customs_assistant.batch.document_intelligence.review_commands import (
    ReviewCommandType,
    ReviewedGoodsRow,
)
from customs_assistant.batch.document_intelligence.snapshots import (
    DerivedArtifact,
    DerivedArtifactKind,
    PacketSnapshotLedger,
    ReviewedPacketSnapshot,
)
from customs_assistant.batch.models import BatchJob
from customs_assistant.core.models import EvidenceProvenance
from customs_assistant.core.observations import ExactCustomsNumber


def _candidate(index: int) -> GoodsLineCandidate:
    candidate_id = f"candidate-{index:03d}"
    return GoodsLineCandidate(
        candidate_id=candidate_id,
        description=f"Synthetic goods {index}",
        quantity=10.0,
        exact_quantity=ExactCustomsNumber.parse("10", locale="en"),
        unit="kg",
        unit_price=2.5,
        exact_unit_price=ExactCustomsNumber.parse("2.50", locale="en", currency="EUR"),
        value=25.0,
        exact_value=ExactCustomsNumber.parse("25.00", locale="en", currency="EUR"),
        currency="EUR",
        confidence=0.83,
        strategy_name="layout_table_strategy",
        strategy_reason="Exact source row retained for reviewer comparison.",
        observation_ids=[f"observation-{index:03d}"],
        provenance=[
            EvidenceProvenance(
                source_document="synthetic-invoice.pdf",
                source_document_id="document-1",
                source_segment_id="segment-1",
                source_type="layout_table",
                field_path=f"line_items[{candidate_id}]",
                excerpt=f"{index} Synthetic goods {index} 10 kg 2.50 25.00 EUR",
                page_number=1,
                table_id="table-1",
                row_number=index,
                line_number=index + 10,
                observation_ids=[f"observation-{index:03d}"],
            )
        ],
    )


def _job(*, candidate_count: int = 1) -> BatchJob:
    candidates = [_candidate(index) for index in range(1, candidate_count + 1)]
    bundle = DocumentBundle(
        bundle_id="bundle-1",
        documents=[
            DocumentRecord(
                document_id="document-1",
                segment_id="segment-1",
                filename="synthetic-invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                page_range=[1],
            )
        ],
        primary_goods_document="synthetic-invoice.pdf",
        primary_goods_document_id="document-1",
        goods_candidates=list(candidates),
        invoice_line_extraction=InvoiceLineExtractionResult(candidates=list(candidates)),
    )
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="snapshot-0",
        packet_id="packet-1",
        owner_id="owner-1",
        revision=0,
        base_artifact_hashes={"ocr": "a" * 64},
        command_log_position=0,
        reviewed_values={},
        actor_id="system",
        created_at=datetime(2026, 7, 17, tzinfo=UTC),
    )
    return BatchJob(
        job_id="packet-1",
        owner_id="owner-1",
        document_bundle=bundle,
        packet_snapshot_ledger=(
            PacketSnapshotLedger.empty(packet_id="packet-1", owner_id="owner-1").add_snapshot(snapshot)
        ),
        derived_snapshot_artifacts=[
            DerivedArtifact(
                artifact_id="classification-1",
                kind=DerivedArtifactKind.CLASSIFICATION,
                input_snapshot_id=snapshot.snapshot_id,
                input_snapshot_sha256=snapshot.content_sha256,
                dependency_sha256="b" * 64,
                algorithm_version="test.v1",
            )
        ],
    )


def _replayable_job() -> tuple[BatchJob, str]:
    job = _job(candidate_count=0)
    candidate = GoodsLineCandidate(
        description="Synthetic replay row",
        quantity=10.0,
        exact_quantity=ExactCustomsNumber.parse("10", locale="en"),
        unit="kg",
        unit_price=2.5,
        exact_unit_price=ExactCustomsNumber.parse("2.50", locale="en", currency="EUR"),
        value=25.0,
        exact_value=ExactCustomsNumber.parse("25.00", locale="en", currency="EUR"),
        currency="EUR",
        confidence=0.9,
        provenance=[
            EvidenceProvenance(
                source_document="synthetic-invoice.pdf",
                source_document_id="document-1",
                source_segment_id="segment-1",
                source_type="layout_table",
                field_path="line_items[replay]",
                excerpt="Synthetic replay row 10 kg 2.50 25.00 EUR",
                page_number=1,
                table_id="table-1",
                row_number=1,
                line_number=11,
            )
        ],
    )
    inventory = stamp_goods_candidate_source_identity(
        candidate,
        document_id="document-1",
        segment_id="segment-1",
        source_sequence=1,
        force_recompute=True,
    )
    assert isinstance(inventory, ExtractionRowInventoryItem)
    evaluation_input = InvoiceCoverageEvaluationInput(
        document_id="document-1",
        segment_id="segment-1",
        candidates=(candidate,),
        row_inventory=(inventory,),
        invoice_signal_count=1,
        source_table_count=1,
        declared_total=ExactCustomsNumber.parse("25.00", locale="en", currency="EUR"),
        declared_subtotal=ExactCustomsNumber.parse("25.00", locale="en", currency="EUR"),
        transaction_currency="EUR",
        require_balanced=True,
        required_line_fields=("description", "quantity", "unit_price", "line_value", "currency"),
    )
    evaluated = evaluate_invoice_line_coverage(evaluation_input)
    persisted_input = canonicalize_invoice_coverage_evaluation_input(evaluation_input, evaluated)
    exact_total = ExactCustomsNumber.parse("25.00", locale="en", currency="EUR")
    job.document_bundle.invoice_line_extraction = InvoiceLineExtractionResult(
        schema_version="invoice_line_extraction_result.v2",
        document_id="document-1",
        segment_id="segment-1",
        input_observation_ids=list(evaluated.coverage.input_observation_ids),
        status=evaluated.coverage.status,
        coverage=evaluated.coverage,
        coverage_inputs=InvoiceCoverageReplayInputs(
            declared_total=exact_total,
            declared_total_origin=FieldValueOrigin.PRINTED,
            declared_subtotal=exact_total,
            declared_subtotal_origin=FieldValueOrigin.PRINTED,
            transaction_currency="EUR",
            transaction_currency_origin=FieldValueOrigin.PRINTED,
            totals_policy=ReviewTotalsPolicy(
                mode=ReviewTotalsMode.COMMERCIAL_INVOICE,
                compare_field_keys=("invoice.goods_value", "invoice.total_amount"),
                require_balanced=True,
            ),
        ),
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
    return job, candidate.candidate_id


def test_candidate_grid_is_distinct_source_grounded_and_reviewable() -> None:
    surface = build_packet_review_surface(_job())

    assert surface.rows == ()
    assert len(surface.candidate_rows) == 1
    candidate = surface.candidate_rows[0]
    assert candidate.candidate_id == "candidate-001"
    assert candidate.source_row_id.endswith("row:1")
    assert candidate.strategy_name == "layout_table_strategy"
    assert candidate.confidence == pytest.approx(0.83)
    assert candidate.review_state == "candidate"
    assert candidate.values[0].sources[0].document_id == "document-1"
    assert candidate.values[0].sources[0].row_number == 1

    html = to_xml(render_packet_review_surface(surface))
    assert "Candidate invoice rows" not in html
    assert 'data-candidate-id="candidate-001"' not in html
    assert "Promote reviewed row" not in html
    assert "Reject candidate" not in html


def test_promote_candidate_records_exact_source_and_invalidates_downstream() -> None:
    job = _job()
    evaluation_input = InvoiceCoverageEvaluationInput(document_id="document-1")
    job.document_bundle.invoice_line_extraction = job.document_bundle.invoice_line_extraction.model_copy(
        update={"coverage_evaluation_input": evaluation_input},
        deep=True,
    )

    assert append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=0,
        command_type=ReviewCommandType.PROMOTE_CANDIDATE,
        target_id="candidate-001",
        reason="Matched the printed source row.",
    )

    current = job.packet_snapshot_ledger.current_snapshot
    assert current.reviewed_rows[0].line_id == "candidate-001"
    assert current.reviewed_rows[0].line_value.canonical == "25.00"
    command = job.packet_review_command_log.commands[0]
    assert command.affected_ids == ("candidate-001",)
    assert command.source_references[0].document_id == "document-1"
    assert command.source_references[0].row_number == 1
    assert command.manual_entry is False
    assert job.document_validation_report is not None
    assert job.document_bundle.invoice_line_extraction.coverage.evaluator_version == "invoice_coverage.v1"
    assert job.document_bundle.invoice_line_extraction.coverage.input_sha256 == (evaluation_input.content_sha256)
    assert job.derived_snapshot_artifacts[0].stale is True
    assert job.line_set_change_events[0].change_type == "recovery"
    assert job.line_set_change_events[0].result_line_ids == ("candidate-001",)
    assert build_packet_review_surface(job).candidate_rows[0].review_state == "promoted"


def test_candidate_correction_replays_coverage_with_the_reviewed_value() -> None:
    job, candidate_id = _replayable_job()
    before_hash = job.document_bundle.invoice_line_extraction.coverage.input_sha256

    assert append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=0,
        command_type=ReviewCommandType.EDIT_CANDIDATE_FIELD,
        target_id=candidate_id,
        field_key="line_value",
        after_value="30.00",
        reason="The printed line value is 30.00 EUR.",
    )

    extraction = job.document_bundle.invoice_line_extraction
    assert extraction.candidates[0].exact_value.canonical == "30.00"
    assert extraction.coverage.input_sha256 != before_hash
    assert "invoice_total_unreconciled" in {issue.code for issue in extraction.coverage.issues}


def test_mark_not_found_replays_an_explicit_field_disposition() -> None:
    job, candidate_id = _replayable_job()

    assert append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=0,
        command_type=ReviewCommandType.MARK_NOT_FOUND,
        target_id=candidate_id,
        field_key="origin_country",
        reason="Origin is not printed on the source row.",
    )

    scoped_key = f"line_items[{candidate_id}].origin_country"
    extraction = job.document_bundle.invoice_line_extraction
    assert scoped_key in extraction.not_found_keys
    assert scoped_key in extraction.coverage_evaluation_input.explicit_not_found_keys


def test_rejected_candidate_stays_visible_but_not_reviewed_authority() -> None:
    job = _job()

    assert append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=0,
        command_type=ReviewCommandType.REJECT_CANDIDATE,
        target_id="candidate-001",
        reason="The source row is a subtotal, not goods.",
    )

    surface = build_packet_review_surface(job)
    assert surface.candidate_rows[0].review_state == "rejected"
    assert job.packet_snapshot_ledger.current_snapshot.reviewed_rows == ()


def test_no_layout_candidate_is_visible_but_cannot_claim_a_source() -> None:
    job = _job()
    candidate = job.document_bundle.goods_candidates[0].model_copy(
        update={"provenance": [], "observation_ids": []},
        deep=True,
    )
    job.document_bundle.goods_candidates = [candidate]
    job.document_bundle.invoice_line_extraction = InvoiceLineExtractionResult(candidates=[candidate])

    surface = build_packet_review_surface(job)
    assert surface.candidate_rows[0].values[0].state == "missing"
    html = to_xml(render_packet_review_surface(surface))
    assert "No source anchor" not in html
    with pytest.raises(ValueError, match="source references or manual-entry"):
        append_packet_review_command(
            job,
            actor_id="reviewer-1",
            expected_revision=0,
            command_type=ReviewCommandType.PROMOTE_CANDIDATE,
            target_id="candidate-001",
            reason="This candidate has no exact source anchor.",
        )


def test_page_only_candidate_stays_ambiguous_and_cannot_be_promoted() -> None:
    job = _job()
    candidate = job.document_bundle.goods_candidates[0].model_copy(deep=True)
    candidate.provenance[0] = candidate.provenance[0].model_copy(
        update={"row_number": None, "line_number": None, "table_id": None}
    )
    job.document_bundle.goods_candidates = [candidate]
    job.document_bundle.invoice_line_extraction = InvoiceLineExtractionResult(candidates=[candidate])

    surface = build_packet_review_surface(job)
    assert surface.candidate_rows[0].values[0].state == "ambiguous"
    assert surface.candidate_rows[0].values[0].sources[0].page_number == 1
    with pytest.raises(ValueError, match="source references or manual-entry"):
        append_packet_review_command(
            job,
            actor_id="reviewer-1",
            expected_revision=0,
            command_type=ReviewCommandType.PROMOTE_CANDIDATE,
            target_id="candidate-001",
            reason="A page-only location is not an exact row citation.",
        )


def test_candidate_review_commands_respect_schema_extraction_feature_flag(
    monkeypatch,
) -> None:
    job = _job()
    monkeypatch.setattr(
        "app.routes.batch_review_surface.get_config",
        lambda: type("Config", (), {"schema_extraction_enabled": False})(),
    )

    assert build_packet_review_surface(job).candidate_rows == ()
    with pytest.raises(ValueError, match="disabled"):
        append_packet_review_command(
            job,
            actor_id="reviewer-1",
            expected_revision=0,
            command_type=ReviewCommandType.PROMOTE_CANDIDATE,
            target_id="candidate-001",
            reason="Feature-disabled command must fail closed.",
        )


def test_edit_mark_not_found_and_manual_row_are_append_only_review_actions() -> None:
    job = _job()

    assert append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=0,
        command_type=ReviewCommandType.EDIT_CANDIDATE_FIELD,
        target_id="candidate-001",
        field_key="description",
        after_value="Reviewer-corrected synthetic goods",
        reason="The OCR omitted the final word.",
    )
    assert append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=1,
        command_type=ReviewCommandType.MARK_NOT_FOUND,
        target_id="candidate-001",
        field_key="origin_country",
        reason="Origin is not printed on the invoice row.",
    )
    assert append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=2,
        command_type=ReviewCommandType.ADD_GOODS_ROW,
        target_id="manual-line-1",
        description="Manually entered missing row",
        reason="The source row is visible but layout coordinates are unavailable.",
        manual_entry=True,
    )

    current = job.packet_snapshot_ledger.current_snapshot
    assert current.reviewed_values["line_items[candidate-001].description"] == ("Reviewer-corrected synthetic goods")
    assert "line_items[candidate-001].origin_country" in current.reviewed_missing_information
    assert current.reviewed_rows[0].line_id == "manual-line-1"
    assert len(job.packet_review_command_log.commands) == 3
    assert job.packet_review_command_log.commands[-1].manual_entry is True
    assert job.packet_review_command_log.commands[-1].source_references == ()


def test_split_and_join_commands_preserve_structural_audit() -> None:
    job = _job()
    first = ReviewedGoodsRow(line_id="split-a", description="Synthetic goods A")
    second = ReviewedGoodsRow(line_id="split-b", description="Synthetic goods B")

    assert append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=0,
        command_type=ReviewCommandType.SPLIT_CANDIDATE,
        target_id="candidate-001",
        goods_rows=(first, second),
        reason="Two physical rows were joined by OCR.",
        idempotency_key="split-once",
    )
    assert {row.line_id for row in job.packet_snapshot_ledger.current_snapshot.reviewed_rows} == {
        "split-a",
        "split-b",
    }
    assert job.line_set_change_events[-1].change_type.value == "split"
    assert not append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=0,
        command_type=ReviewCommandType.SPLIT_CANDIDATE,
        target_id="candidate-001",
        goods_rows=(first, second),
        reason="Two physical rows were joined by OCR.",
        idempotency_key="split-once",
    )

    joined = ReviewedGoodsRow(line_id="joined-1", description="Joined synthetic goods")
    assert append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=1,
        command_type=ReviewCommandType.JOIN_ROW_FRAGMENTS,
        target_id="split-a",
        related_target_ids=("split-b",),
        goods_rows=(joined,),
        reason="Both fragments belong to one printed goods row.",
        manual_entry=True,
    )
    assert [row.line_id for row in job.packet_snapshot_ledger.current_snapshot.reviewed_rows] == ["joined-1"]
    assert job.line_set_change_events[-1].change_type.value == "merge"
    assert job.packet_review_command_log.commands[-1].affected_ids == (
        "split-a",
        "split-b",
        "joined-1",
    )


def test_candidate_grid_is_bounded_and_empty_state_is_explicit() -> None:
    empty_html = to_xml(render_packet_review_surface(build_packet_review_surface(_job(candidate_count=0))))
    assert "No invoice rows were promoted" in empty_html

    surface = build_packet_review_surface(_job(candidate_count=51))
    second_page = to_xml(render_packet_review_surface(surface, candidate_page=2))
    assert 'data-candidate-id="candidate-051"' not in second_page
    assert 'data-candidate-id="candidate-001"' not in second_page


def test_htmx_route_accepts_candidate_promotion(monkeypatch) -> None:
    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    import app.main as main

    job = _job()
    saves: list[int] = []
    monkeypatch.setattr(main, "_authorized_batch_job", lambda _job_id, _session: job)
    monkeypatch.setattr(
        main.batch_processor,
        "save_reviewed_job",
        lambda _job, *, expected_revision: saves.append(expected_revision),
        raising=False,
    )

    with TestClient(main.app) as client:
        response = client.post(
            "/batch/packet-review/packet-1/commands",
            data={
                "expected_revision": "0",
                "command_type": "promote_candidate",
                "target_id": "candidate-001",
                "reason": "Matched exact source row",
            },
            headers={"HX-Request": "true"},
        )

    assert response.status_code == 200
    assert saves == [0]
    assert job.packet_snapshot_ledger.current_snapshot.reviewed_rows[0].line_id == "candidate-001"


def test_rejecting_persisted_candidate_remains_possible_with_generation_disabled(monkeypatch) -> None:
    job = _job()
    monkeypatch.setattr("app.routes.batch_review_surface.get_config",
                        lambda: type("Config", (), {"schema_extraction_enabled": False})())
    assert append_packet_review_command(job, actor_id="reviewer-1", expected_revision=0,
        command_type=ReviewCommandType.REJECT_CANDIDATE, target_id="candidate-001",
        reason="The cited region is a packaging summary.")
    assert job.packet_review_command_log.commands[-1].command_type == ReviewCommandType.REJECT_CANDIDATE
    assert job.packet_snapshot_ledger.active_approval is None
