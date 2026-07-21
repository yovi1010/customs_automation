"""Approved vertical regression for the sanitized SET8 invoice."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.routes.batch_review_surface import append_packet_review_command
from customs_assistant.batch.approved_snapshot_handoff import (
    build_approved_extraction_snapshot_handoff,
)
from customs_assistant.batch.declaration_lines import normalize_declaration_lines
from customs_assistant.batch.document_intelligence import (
    DocumentReconciler,
    DocumentValidationEngine,
)
from customs_assistant.batch.document_intelligence.approval_gate import (
    MaterialApprovalStatus,
    build_material_approval_gate,
)
from customs_assistant.batch.document_intelligence.review_commands import (
    ReviewCommandType,
    ReviewedGoodsRow,
)
from customs_assistant.batch.document_intelligence.review_draft_projection import (
    build_reviewed_ocr_draft_projection,
)
from customs_assistant.batch.document_intelligence.review_state import (
    initialize_packet_review_state,
)
from customs_assistant.batch.document_intelligence.validation import (
    DocumentValidationIssue,
    DocumentValidationReport,
    DocumentValidationSeverity,
    DocumentValidationStatus,
)
from customs_assistant.batch.domain_dossiers import build_snapshot_bound_domain_dossiers
from customs_assistant.batch.models import BatchJob, JobStatus
from customs_assistant.batch.ocr_artifacts import (
    OcrReviewDraft,
    canonicalize_layout_artifact,
)
from customs_assistant.core.observations import ExactCustomsNumber

from .test_set8_lossless_batch_vertical import _provider_result


def _number(raw: str, *, currency: str | None = None) -> ExactCustomsNumber:
    return ExactCustomsNumber.parse(raw, locale="en-US", currency=currency)


@pytest.mark.asyncio
async def test_set8_reviewed_rows_become_the_only_approved_decision_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Carry both source-anchored reviewer rows through the real approval gate."""

    provider = await _provider_result(monkeypatch)
    assert provider.layout_artifact is not None
    artifact = canonicalize_layout_artifact(
        provider.layout_artifact.model_copy(update={"document_id": "set8-document"}),
        source_content=b"sanitized-set8-invoice",
        run_id="set8-approved-vertical",
        provider_config_version="mistral-test-v1",
        created_at=datetime(2026, 7, 20, tzinfo=UTC),
    )
    bundle = DocumentReconciler().reconcile_layout_artifact(
        artifact,
        filename="COMMERCIAL INVOICE.pdf",
    )
    assert len(bundle.goods_candidates) == 2

    draft = OcrReviewDraft(
        draft_id="set8-review-draft",
        document_id=artifact.document_id,
        base_artifact_id=artifact.artifact_id,
        base_artifact_sha256=artifact.artifact_id,
        revision=3,
        scalar_corrections={
            "field_seller": "REVIEWED EXPORTER",
            "field_goods_candidate_99": "EXCLUDED UI VALUE MUST NOT LEAK",
        },
        reviewed_rows=(
            ReviewedGoodsRow(
                line_id="field_goods_candidate_1",
                description="PHOSPHORIC ACID 85% FOOD GRADE - REVIEWED",
                quantity=_number("13.3"),
                unit="MT",
                unit_price=_number("810", currency="USD"),
                line_value=_number("10773.00", currency="USD"),
                currency="USD",
            ),
            ReviewedGoodsRow(
                line_id="field_goods_candidate_2",
                description="PHOSPHORIC ACID 85% FOOD GRADE",
                quantity=_number("39.6"),
                unit="MT",
                unit_price=_number("785", currency="USD"),
                line_value=_number("31086.00", currency="USD"),
                currency="USD",
            ),
        ),
        confirmed_field_keys=(
            "field_document_review_confirmed",
            "field_goods_candidates_reviewed",
        ),
    )
    projection, reviewed_rows = build_reviewed_ocr_draft_projection(
        draft=draft,
        artifact=artifact,
        candidates=bundle.goods_candidates,
        declaration_lines=bundle.declaration_facts.goods.lines,
    )
    report = DocumentValidationReport(
        status=DocumentValidationStatus.PASS,
        can_process=True,
    )
    ledger, command_log = initialize_packet_review_state(
        packet_id="set8-approved",
        owner_id="owner-1",
        bundle=bundle,
        validation_report=report,
        reviewed_ocr_draft=projection,
        reviewed_ocr_rows=reviewed_rows,
        created_at=datetime(2026, 7, 20, tzinfo=UTC),
    )
    job = BatchJob(
        job_id="set8-approved",
        owner_id="owner-1",
        status=JobStatus.AWAITING_REVIEW,
        document_bundle=bundle,
        document_validation_report=report,
        packet_snapshot_ledger=ledger,
        packet_review_command_log=command_log,
        reviewed_ocr_draft=projection,
        reviewed_ocr_rows=reviewed_rows,
    )

    coverage_only_report = DocumentValidationReport(
        status=DocumentValidationStatus.BLOCKED,
        can_process=False,
        blocking_issue_count=1,
        issues=[
            DocumentValidationIssue(
                issue_id="invoice_line_coverage_incomplete",
                severity=DocumentValidationSeverity.BLOCKING,
                field_key="goods.line_items",
                message="Deterministic extraction still requires review.",
            )
        ],
    )
    monkeypatch.setattr(
        DocumentValidationEngine,
        "validate_for_approval",
        lambda _self, _bundle, **_kwargs: coverage_only_report,
    )

    gate = build_material_approval_gate(job)
    assert gate.status is MaterialApprovalStatus.READY, [
        blocker.issue_id for blocker in gate.blockers
    ]
    assert append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=0,
        command_type=ReviewCommandType.APPROVE_DOMAIN,
        target_id="packet",
        reason="Both displayed invoice rows were checked against the source.",
    )
    assert job.packet_snapshot_ledger is not None
    assert job.packet_snapshot_ledger.active_approval is not None

    normalization = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={
            document.filename: document.document_type for document in bundle.documents
        },
        primary_goods_document=bundle.primary_goods_document,
        primary_goods_document_id=bundle.primary_goods_document_id,
        entity_graph=bundle.entity_graph,
        document_records=bundle.documents,
    )
    handoff = build_approved_extraction_snapshot_handoff(
        ledger=job.packet_snapshot_ledger,
        normalization=normalization,
        bundle=bundle,
        command_log=job.packet_review_command_log,
    )

    assert handoff.status == "ready"
    assert [line.description for line in handoff.normalized_lines] == [
        "PHOSPHORIC ACID 85% FOOD GRADE - REVIEWED",
        "PHOSPHORIC ACID 85% FOOD GRADE",
    ]
    assert all(line.approved_snapshot_sha256 == handoff.snapshot_sha256 for line in handoff.normalized_lines)
    assert all(row.observation_ids for row in job.packet_snapshot_ledger.current_snapshot.reviewed_rows)
    assert job.packet_snapshot_ledger.current_snapshot.reviewed_values[
        "classification.packet.ocr_review.seller"
    ] == (
        "REVIEWED EXPORTER"
    )
    assert all(
        "field_goods_candidate_99" not in key
        for key in job.packet_snapshot_ledger.current_snapshot.reviewed_values
    )
    dossiers = build_snapshot_bound_domain_dossiers(
        snapshot=job.packet_snapshot_ledger.current_snapshot,
        bundle=bundle,
        line_ids=tuple(line.line_id for line in handoff.normalized_lines),
        line_id_mapping={
            line.source_line_id: (line.line_id,) for line in handoff.normalized_lines
        },
        source_line_ids_in_scope=tuple(
            line.source_line_id for line in handoff.normalized_lines
        ),
    )
    assert any(
        fact.value == "REVIEWED EXPORTER" for fact in dossiers.classification.facts
    )
    assert any(fact.value == "REVIEWED EXPORTER" for fact in dossiers.origin.evidence)
    assert any(fact.value == "REVIEWED EXPORTER" for fact in dossiers.valuation.facts)
