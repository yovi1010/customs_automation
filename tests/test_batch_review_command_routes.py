"""Typed command and optimistic-concurrency behavior for packet review."""

from datetime import UTC, datetime
from decimal import Decimal
from html import escape

import pytest
from fasthtml.core import to_xml
from starlette.testclient import TestClient

from app.components.batch_review_surface import (
    PacketReviewSurface,
    ReviewFact,
    ReviewRow,
    render_packet_review_surface,
)
from app.i18n import get_lang, set_lang, t
from app.pages.batch.fasthtml_routes import PacketReviewSummaryPanel
from app.routes.batch_review_surface import (
    append_packet_review_command,
    build_packet_review_surface,
)
from customs_assistant.batch.decision_pipeline import _source_identity_sha256
from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
from customs_assistant.batch.document_intelligence import DocumentReconciler
from customs_assistant.batch.document_intelligence.entity_graph import (
    AllocationDecision,
    ChargeAllocation,
    ChargeAllocationResult,
    EntityGraphLink,
    GraphEntity,
    LinkDecision,
)
from customs_assistant.batch.document_intelligence.review_commands import (
    ReviewCommandType,
    ReviewRevisionConflict,
)
from customs_assistant.batch.document_intelligence.review_queue import (
    build_review_queue,
)
from customs_assistant.batch.document_intelligence.review_state import (
    initialize_packet_review_state,
    project_reviewed_packet,
)
from customs_assistant.batch.document_intelligence.review_summary import (
    build_packet_review_summary,
)
from customs_assistant.batch.document_intelligence.snapshots import (
    PacketSnapshotLedger,
    ReviewedPacketSnapshot,
    SnapshotIssue,
)
from customs_assistant.batch.document_intelligence.validation import (
    DocumentValidationIssue,
    DocumentValidationReport,
    DocumentValidationSeverity,
    DocumentValidationStatus,
)
from customs_assistant.batch.models import BatchJob, JobStatus, ProcessedLineItem
from customs_assistant.batch.orchestration import BatchJobRepository
from customs_assistant.batch.processor import BatchProcessor
from customs_assistant.core.models import EvidenceConflict
from customs_assistant.core.observations import ExactCustomsNumber
from tests.batch_set1_helpers import hostalen_document_bundle


def _job(*, blocked: bool = False) -> BatchJob:
    issue = (SnapshotIssue(issue_id="blocker-1", severity="blocking"),) if blocked else ()
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="snapshot-0",
        packet_id="packet-1",
        owner_id="owner-1",
        revision=0,
        base_artifact_hashes={"ocr": "a" * 64},
        command_log_position=0,
        reviewed_values={},
        issues=issue,
        actor_id="system",
        created_at=datetime.now(UTC),
    )
    return BatchJob(
        job_id="packet-1",
        owner_id="owner-1",
        packet_snapshot_ledger=PacketSnapshotLedger.empty(
            packet_id="packet-1", owner_id="owner-1"
        ).add_snapshot(snapshot),
    )


def _completed_pre_snapshot_review_job() -> BatchJob:
    """Return a resolved review queue without a packet snapshot."""

    report = DocumentValidationReport(
        status=DocumentValidationStatus.REVIEW_REQUIRED,
        can_process=True,
        review_issue_count=1,
        issues=[
            DocumentValidationIssue(
                issue_id="legacy-review-required",
                severity=DocumentValidationSeverity.REVIEW_REQUIRED,
                field_key="goods.description",
                message="Description requires reviewer confirmation.",
            )
        ],
    )
    queue = build_review_queue(report)
    resolved_queue = queue.model_copy(
        update={"items": [queue.items[0].model_copy(update={"status": "resolved"})]}
    )
    return BatchJob(
        job_id="legacy-packet-1",
        owner_id="owner-1",
        document_bundle=DocumentReconciler().reconcile_text(
            "Commercial Invoice\n"
            "Product Laptop computer HS code 847130 quantity 10 pcs goods value 18000 EUR\n",
            filename="commercial_invoice.pdf",
            source_type="ocr_verified",
        ),
        document_validation_report=report,
        packet_review_summary=build_packet_review_summary(report),
        packet_review_queue=resolved_queue,
    )


def test_reviewed_goods_row_exposes_audited_delete_action() -> None:
    """A duplicate reviewed row must be removable from the work surface."""

    surface = PacketReviewSurface(
        packet_id="packet-delete-row",
        revision=3,
        snapshot_id="snapshot-delete-row",
        snapshot_sha256="a" * 64,
        readiness="needs_review",
        rows=(
            ReviewRow(
                line_id="goods-duplicate",
                values=(
                    ReviewFact(
                        field_key="goods.description",
                        label="Description",
                        value="Duplicate goods row",
                    ),
                ),
            ),
        ),
    )

    html = to_xml(render_packet_review_surface(surface))

    assert 'value="delete_goods_row" name="command_type"' in html
    assert 'value="goods-duplicate" name="target_id"' in html
    assert "Delete row" in html


def test_empty_triage_replaces_issue_panel_with_safe_next_step_handoff() -> None:
    """A completed triage panel directs the reviewer to customs decisions."""

    previous_lang = get_lang()
    set_lang("bg")
    try:
        surface = PacketReviewSurface(
            packet_id="packet-complete",
            revision=3,
            snapshot_id="snapshot-complete",
            snapshot_sha256="a" * 64,
            readiness="ready",
        )

        html = to_xml(render_packet_review_surface(surface))

        assert "Извлечени данни (0)" in html
        assert t("batch.packet_workspace_complete") in html
        assert "Потвърди и продължи към декларация" in html
        assert 'hx-post="/batch/packet-review/packet-complete/commands"' in html
        assert 'href="/batch/review/packet-complete"' not in html
        assert 'data-approval-blocker-count="0"' in html
    finally:
        set_lang(previous_lang)


def test_ambiguous_fact_exposes_audited_confirm_action() -> None:
    """A reviewer can confirm one value or all visible values without editing."""

    previous_lang = get_lang()
    set_lang("bg")
    try:
        surface = PacketReviewSurface(
            packet_id="packet-confirm-fact",
            revision=2,
            snapshot_id="snapshot-confirm-fact",
            snapshot_sha256="a" * 64,
            readiness="needs_review",
            header_facts=(
                ReviewFact(
                    field_key="country.destination_country",
                    label="Destination country",
                    value="Bulgaria",
                    state="ambiguous",
                ),
                ReviewFact(
                    field_key="invoice.currency",
                    label="Currency",
                    value="EUR",
                    state="ambiguous",
                ),
            ),
        )

        html = to_xml(render_packet_review_surface(surface))

        assert f'title="{t("batch.packet_workspace_confirm_value")}"' in html
        assert 'aria-hidden="true">✓</span>' in html
        assert 'value="correct_fact" name="command_type"' in html
        assert 'value="country.destination_country" name="target_id"' in html
        assert 'value="Bulgaria" name="after_value"' in html
        assert 'value="Reviewer confirmed the extracted value." name="reason"' in html
        assert t("batch.packet_workspace_confirm_all") in html
        assert 'hx-post="/batch/packet-review/packet-confirm-fact/confirm-facts"' in html
        assert 'value="2" name="fact_count"' in html
    finally:
        set_lang(previous_lang)


def test_bulk_fact_confirmation_is_one_atomic_persistence_step(monkeypatch) -> None:
    """The server rederives eligible facts and persists their audit commands once."""

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    import app.main as main

    job = _job()
    surface = PacketReviewSurface(
        packet_id=job.job_id,
        revision=0,
        snapshot_id="snapshot-0",
        snapshot_sha256="a" * 64,
        readiness="needs_review",
        header_facts=(
            ReviewFact(
                field_key="country.destination_country",
                label="Destination country",
                value="Bulgaria",
                state="ambiguous",
            ),
            ReviewFact(
                field_key="invoice.currency",
                label="Currency",
                value="EUR",
                state="ambiguous",
            ),
            ReviewFact(
                field_key="invoice.number",
                label="Invoice number",
                value="INV-42",
                state="confirmed",
            ),
        ),
    )
    saved: list[tuple[BatchJob, int]] = []
    monkeypatch.setattr(main, "_authorized_batch_job", lambda _job_id, _session: job)
    monkeypatch.setattr(main, "build_packet_review_surface", lambda *_args, **_kwargs: surface)
    monkeypatch.setattr(
        main.batch_processor,
        "save_reviewed_job",
        lambda value, *, expected_revision: saved.append(
            (value.model_copy(deep=True), expected_revision)
        ),
        raising=False,
    )

    with TestClient(main.app) as client:
        response = client.post(
            "/batch/packet-review/packet-1/confirm-facts",
            data={"expected_revision": "0"},
            headers={"HX-Request": "true"},
        )

    assert response.status_code == 200
    assert len(saved) == 1
    persisted, expected_revision = saved[0]
    assert expected_revision == 0
    assert persisted.packet_review_command_log is not None
    commands = persisted.packet_review_command_log.commands
    assert [command.target_id for command in commands] == [
        "country.destination_country",
        "invoice.currency",
    ]
    assert all(command.command_type is ReviewCommandType.CORRECT_FACT for command in commands)


def test_approved_triage_handoff_links_to_customs_decisions() -> None:
    """Only an approved packet can use the direct Step 3 navigation handoff."""

    surface = PacketReviewSurface(
        packet_id="packet-approved",
        revision=3,
        snapshot_id="snapshot-approved",
        snapshot_sha256="a" * 64,
        readiness="ready",
        is_approved=True,
    )

    html = to_xml(render_packet_review_surface(surface))

    assert 'href="/batch/review/packet-approved"' in html


def test_deleted_base_goods_row_is_removed_from_surface_projection() -> None:
    """Deleting an extracted base row must not re-add it from the source bundle."""

    bundle = hostalen_document_bundle()
    ledger, command_log = initialize_packet_review_state(
        packet_id="packet-delete-base-row",
        owner_id="owner-1",
        bundle=bundle,
    )
    job = BatchJob(
        job_id="packet-delete-base-row",
        owner_id="owner-1",
        document_bundle=bundle,
        packet_snapshot_ledger=ledger,
        packet_review_command_log=command_log,
    )
    target_id = bundle.declaration_facts.goods.lines[0].line_id

    append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=0,
        command_type=ReviewCommandType.DELETE_GOODS_ROW,
        target_id=target_id,
        reason="Duplicate row superseded by reviewed source evidence.",
    )

    surface = build_packet_review_surface(job)

    assert target_id not in {row.line_id for row in surface.rows}


def test_reviewed_goods_row_full_crud_fields_are_typed_and_audited() -> None:
    """One edit command must persist every user-editable declaration-row field."""

    bundle = hostalen_document_bundle()
    ledger, command_log = initialize_packet_review_state(
        packet_id="packet-edit-full-row",
        owner_id="owner-1",
        bundle=bundle,
    )
    job = BatchJob(
        job_id="packet-edit-full-row",
        owner_id="owner-1",
        document_bundle=bundle,
        packet_snapshot_ledger=ledger,
        packet_review_command_log=command_log,
    )
    target_id = ledger.current_snapshot.reviewed_rows[0].line_id

    append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=0,
        command_type=ReviewCommandType.EDIT_GOODS_ROW,
        target_id=target_id,
        reason="Checked all invoice columns against the source row",
        description="Reviewed polymer resin",
        quantity="25.500",
        unit="MT",
        unit_price="1100.00",
        line_value="28050.00",
        currency="eur",
        origin_country="tr",
    )

    row = job.packet_snapshot_ledger.current_snapshot.reviewed_rows[0]
    assert row.description == "Reviewed polymer resin"
    assert row.quantity is not None and row.quantity.canonical == "25.500"
    assert row.unit == "MT"
    assert row.unit_price is not None and row.unit_price.canonical == "1100.00"
    assert row.line_value is not None and row.line_value.canonical == "28050.00"
    assert row.currency == "EUR"
    assert row.origin_country == "TR"
    assert job.packet_review_command_log.commands[0].goods_row == row


def test_corrected_fact_resolves_only_its_conflict_in_reviewed_projection() -> None:
    """Choosing an authoritative value clears its conflict without mutating OCR facts."""

    bundle = hostalen_document_bundle()
    bundle.conflicts = [
        EvidenceConflict(
            field_key="invoice.goods_value",
            values=["25712.50", "25000.00"],
            explanation="Two printed packet values need a reviewer choice.",
        )
    ]
    report = DocumentValidationReport(
        status=DocumentValidationStatus.REVIEW_REQUIRED,
        can_process=True,
        review_issue_count=1,
        issues=[
            DocumentValidationIssue(
                issue_id="bundle_conflict:1",
                severity=DocumentValidationSeverity.REVIEW_REQUIRED,
                field_key="invoice.goods_value",
                message="Choose the authoritative invoice goods value.",
            )
        ],
    )
    ledger, command_log = initialize_packet_review_state(
        packet_id="packet-correct-conflict",
        owner_id="owner-1",
        bundle=bundle,
        validation_report=report,
    )
    job = BatchJob(
        job_id="packet-correct-conflict",
        owner_id="owner-1",
        document_bundle=bundle,
        document_validation_report=report,
        packet_snapshot_ledger=ledger,
        packet_review_command_log=command_log,
    )

    append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=0,
        command_type=ReviewCommandType.CORRECT_FACT,
        target_id="invoice.goods_value",
        after_value="25712.50",
        reason="Selected the primary commercial-invoice amount.",
    )

    snapshot = job.packet_snapshot_ledger.current_snapshot
    projected = project_reviewed_packet(bundle, snapshot)
    assert snapshot.issues[0].resolved is True
    assert "invoice.goods_value" not in snapshot.reviewed_conflict_field_keys
    assert projected.conflicts == []
    assert bundle.conflicts[0].field_key == "invoice.goods_value"


def _allocation_job(
    *,
    approved_link: bool = True,
    source_value: str = "100.00",
    candidate_currency: str = "EUR",
) -> BatchJob:
    source_amount = ExactCustomsNumber.parse(source_value, locale="en-US", currency="EUR")
    candidate_amount = ExactCustomsNumber.parse(
        "100.00",
        locale="en-US",
        currency=candidate_currency,
    )
    entities = (
        GraphEntity(entity_id="charge-1", entity_type="charge"),
        GraphEntity(entity_id="invoice-1", entity_type="invoice"),
    )
    allocation = ChargeAllocation(
        allocation_id="legacy:charge-1:invoice-1",
        charge_entity_id="charge-1",
        target_entity_id="invoice-1",
        amount=candidate_amount,
    )
    link = EntityGraphLink(
        link_id="link:charge-1:invoice-1",
        source_entity_id="charge-1",
        target_entity_id="invoice-1",
        link_type="applies_to_invoice",
        observation_ids=("obs-link",),
        confidence=Decimal("1"),
        decision=LinkDecision.APPROVED if approved_link else LinkDecision.CANDIDATE,
        usable_for=("valuation",),
    )
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="snapshot-0",
        packet_id="packet-1",
        owner_id="owner-1",
        revision=0,
        base_artifact_hashes={"ocr": "a" * 64},
        command_log_position=0,
        reviewed_values={},
        reviewed_entities=entities,
        reviewed_links=(link,),
        reviewed_charge_allocations=(
            ChargeAllocationResult(
                charge_entity_id="charge-1",
                decision=AllocationDecision.NEEDS_REVIEW,
                field_key="valuation.freight",
                source_amount=source_amount,
                observation_ids=("obs-charge",),
                candidate_allocations=(allocation,),
                review_reason="legacy_allocation_requires_revalidation",
            ),
        ),
        issues=(
            SnapshotIssue(
                issue_id="migration:legacy-charge-allocation:test",
                severity="blocking",
            ),
        ),
        actor_id="system",
        created_at=datetime.now(UTC),
    )
    return BatchJob(
        job_id="packet-1",
        owner_id="owner-1",
        packet_snapshot_ledger=PacketSnapshotLedger.empty(packet_id="packet-1", owner_id="owner-1").add_snapshot(
            snapshot
        ),
    )


def test_command_uses_expected_revision_and_renders_updated_projection() -> None:
    job = _job()
    append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=0,
        command_type=ReviewCommandType.CORRECT_FACT,
        target_id="invoice.number",
        reason="Matched source page",
        after_value="INV-42",
    )
    surface = build_packet_review_surface(job)
    html = to_xml(render_packet_review_surface(surface))
    assert surface.revision == 1
    assert job.packet_review_command_log is not None
    assert job.packet_review_command_log.commands[0].command_type is ReviewCommandType.CORRECT_FACT
    assert job.packet_snapshot_ledger.current_snapshot.reviewed_values["invoice.number"] == "INV-42"
    assert 'name="expected_revision"' in html
    assert 'value="1"' in html


def test_confirmed_extracted_fact_projects_as_confirmed_after_command() -> None:
    """A same-value confirmation must turn the review badge green."""

    bundle = hostalen_document_bundle()
    goods_fact_ids = {
        id(fact)
        for line in bundle.declaration_facts.goods.lines
        for fact in line.facts()
    }
    ambiguous_source_fact = next(
        fact
        for fact in bundle.declaration_facts.all_facts()
        if id(fact) not in goods_fact_ids and fact.value
    )
    ambiguous_source_fact.requires_confirmation = True
    ledger, command_log = initialize_packet_review_state(
        packet_id="packet-confirm-projection",
        owner_id="owner-1",
        bundle=bundle,
    )
    job = BatchJob(
        job_id="packet-confirm-projection",
        owner_id="owner-1",
        document_bundle=bundle,
        packet_snapshot_ledger=ledger,
        packet_review_command_log=command_log,
    )
    initial_fact = next(
        fact
        for fact in build_packet_review_surface(job).header_facts
        if fact.state != "confirmed" and fact.value
    )

    append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=0,
        command_type=ReviewCommandType.CORRECT_FACT,
        target_id=initial_fact.field_key,
        reason="Reviewer confirmed the extracted value.",
        after_value=initial_fact.value,
    )

    reviewed_fact = next(
        fact
        for fact in build_packet_review_surface(job).header_facts
        if fact.field_key == initial_fact.field_key
    )
    assert reviewed_fact.state == "confirmed"


def test_stale_command_fails_without_mutating_snapshot_or_source() -> None:
    job = _job()
    append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=0,
        command_type=ReviewCommandType.CORRECT_FACT,
        target_id="invoice.number",
        reason="First edit",
        after_value="INV-42",
    )
    snapshot_count = len(job.packet_snapshot_ledger.snapshots)
    with pytest.raises(ReviewRevisionConflict):
        append_packet_review_command(
            job,
            actor_id="reviewer-2",
            expected_revision=0,
            command_type=ReviewCommandType.CORRECT_FACT,
            target_id="invoice.number",
            reason="Stale edit",
            after_value="INV-99",
        )
    assert len(job.packet_snapshot_ledger.snapshots) == snapshot_count
    assert job.packet_snapshot_ledger.current_snapshot.reviewed_values["invoice.number"] == "INV-42"


def test_repository_rejects_stale_review_save_without_losing_first_command(tmp_path) -> None:
    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    repository.save(_job())
    processor = BatchProcessor(job_repository=repository)
    first = repository.get_scoped("packet-1", owner_id="owner-1", tenant_id="default")
    second = repository.get_scoped("packet-1", owner_id="owner-1", tenant_id="default")
    assert first is not None and second is not None

    append_packet_review_command(
        first,
        actor_id="reviewer-1",
        expected_revision=0,
        command_type=ReviewCommandType.CORRECT_FACT,
        target_id="invoice.number",
        reason="First edit",
        after_value="INV-42",
    )
    append_packet_review_command(
        second,
        actor_id="reviewer-2",
        expected_revision=0,
        command_type=ReviewCommandType.CORRECT_FACT,
        target_id="invoice.number",
        reason="Concurrent edit",
        after_value="INV-99",
    )

    processor.save_reviewed_job(first, expected_revision=0)
    with pytest.raises(ReviewRevisionConflict):
        processor.save_reviewed_job(second, expected_revision=0)

    persisted = repository.get_scoped("packet-1", owner_id="owner-1", tenant_id="default")
    assert persisted is not None
    assert persisted.packet_review_command_log is not None
    assert [command.after_value for command in persisted.packet_review_command_log.commands] == ["INV-42"]
    assert persisted.packet_snapshot_ledger is not None
    assert persisted.packet_snapshot_ledger.current_snapshot.reviewed_values["invoice.number"] == "INV-42"


def test_identical_idempotency_retry_has_no_snapshot_or_audit_effect() -> None:
    job = _job()
    arguments = {
        "actor_id": "reviewer-1",
        "expected_revision": 0,
        "command_type": ReviewCommandType.CORRECT_FACT,
        "target_id": "invoice.number",
        "reason": "Source checked",
        "after_value": "INV-42",
        "idempotency_key": "edit-invoice-42",
    }
    assert append_packet_review_command(job, **arguments) is True
    snapshot_count = len(job.packet_snapshot_ledger.snapshots)
    audit_count = len(job.packet_snapshot_ledger.audit_events)
    command_count = len(job.packet_review_command_log.commands)
    assert append_packet_review_command(job, **arguments) is False
    assert len(job.packet_snapshot_ledger.snapshots) == snapshot_count
    assert len(job.packet_snapshot_ledger.audit_events) == audit_count
    assert len(job.packet_review_command_log.commands) == command_count


def test_repository_backed_identical_retry_skips_stale_compare_and_swap(tmp_path) -> None:
    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    repository.save(_job())
    processor = BatchProcessor(job_repository=repository)
    arguments = {
        "actor_id": "reviewer-1",
        "expected_revision": 0,
        "command_type": ReviewCommandType.CORRECT_FACT,
        "target_id": "invoice.number",
        "reason": "Source checked",
        "after_value": "INV-42",
        "idempotency_key": "edit-invoice-42",
    }
    first = repository.get_scoped("packet-1", owner_id="owner-1", tenant_id="default")
    assert first is not None
    assert append_packet_review_command(first, **arguments) is True
    processor.save_reviewed_job(first, expected_revision=0)

    retry = repository.get_scoped("packet-1", owner_id="owner-1", tenant_id="default")
    assert retry is not None
    assert append_packet_review_command(retry, **arguments) is False

    persisted = repository.get_scoped("packet-1", owner_id="owner-1", tenant_id="default")
    assert persisted is not None and persisted.packet_review_command_log is not None
    assert len(persisted.packet_review_command_log.commands) == 1
    assert persisted.packet_review_command_log.revision == 1


def test_exact_revision_approval_is_blocked_by_snapshot_issue() -> None:
    job = _job(blocked=True)
    surface = build_packet_review_surface(job)
    assert surface.can_approve is False
    assert "Approve exact revision 0" in to_xml(render_packet_review_surface(surface))
    with pytest.raises(ValueError, match="packet approval is blocked"):
        append_packet_review_command(
            job,
            actor_id="reviewer-1",
            expected_revision=0,
            command_type=ReviewCommandType.APPROVE_DOMAIN,
            target_id="packet",
            reason="Attempted blocked approval",
        )
    assert job.packet_review_command_log is None


def test_approved_exact_revision_survives_repository_reload(tmp_path, monkeypatch) -> None:
    """Persisted approval retains its exact successor revision and hash."""

    from types import SimpleNamespace

    import app.routes.batch_review_surface as review_route

    job = _job()
    monkeypatch.setattr(
        review_route,
        "build_material_approval_gate",
        lambda _job: SimpleNamespace(can_approve=True, blockers=()),
    )
    assert append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=0,
        command_type=ReviewCommandType.APPROVE_DOMAIN,
        target_id="packet",
        reason="Canonical material checks passed",
    )
    repository = BatchJobRepository(tmp_path / "approved-jobs.sqlite")
    repository.save(job)

    reloaded = repository.get_scoped("packet-1", owner_id="owner-1", tenant_id="default")

    assert reloaded is not None
    assert reloaded.packet_review_command_log is not None
    assert reloaded.packet_review_command_log.revision == 1
    assert reloaded.packet_snapshot_ledger is not None
    approval = reloaded.packet_snapshot_ledger.active_approval
    assert approval is not None
    assert approval.snapshot_id == reloaded.packet_snapshot_ledger.current_snapshot.snapshot_id
    assert approval.snapshot_sha256 == reloaded.packet_snapshot_ledger.current_snapshot.content_sha256


def test_reviewer_can_promote_a_visible_candidate_allocation() -> None:
    job = _allocation_job()
    previous = job.packet_snapshot_ledger.current_snapshot
    before = build_packet_review_surface(job)
    assert any("invoice-1=100.00 EUR" in label for label in before.conflict_labels)
    assert before.blocker_ids == ("packet_material_validation_not_checked",)
    assert "migration:legacy-charge-allocation:test" in before.review_issue_ids
    assert before.charge_allocations[0].candidates[0].target_entity_id == "invoice-1"
    before_html = to_xml(render_packet_review_surface(before))
    assert 'value="approve_allocation"' in before_html
    assert "Approve exact allocation" in before_html

    assert append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=0,
        command_type=ReviewCommandType.APPROVE_ALLOCATION,
        target_id="charge-1",
        reason="Freight applies to the commercial invoice",
    )

    current = job.packet_snapshot_ledger.current_snapshot
    result = current.reviewed_charge_allocations[0]
    command = job.packet_review_command_log.commands[0]
    assert result.decision is AllocationDecision.APPROVED
    assert result.allocations[0].target_entity_id == "invoice-1"
    assert result.candidate_allocations == ()
    assert result.reviewer_command_id == command.command_id
    assert current.content_sha256 != previous.content_sha256
    assert current.unresolved_blocking_issue_ids == ()
    assert current.issues[0].resolved is True
    after = build_packet_review_surface(job)
    assert after.charge_allocations == ()
    assert not any("invoice-1=100.00 EUR" in label for label in after.conflict_labels)


def test_allocation_approval_requires_approved_valuation_coverage() -> None:
    job = _allocation_job(approved_link=False)

    with pytest.raises(ValueError, match="approved valuation or transport coverage"):
        append_packet_review_command(
            job,
            actor_id="reviewer-1",
            expected_revision=0,
            command_type=ReviewCommandType.APPROVE_ALLOCATION,
            target_id="charge-1",
            reason="Unsupported allocation",
        )

    assert len(job.packet_snapshot_ledger.snapshots) == 1
    assert job.packet_review_command_log is None


@pytest.mark.parametrize(
    ("source_value", "candidate_currency", "message"),
    [
        ("90.00", "EUR", "allocation total does not match source amount"),
        ("100.00", "USD", "allocation currency does not match source amount"),
    ],
)
def test_allocation_approval_rejects_nonconserving_or_mixed_currency_candidates(
    source_value: str,
    candidate_currency: str,
    message: str,
) -> None:
    job = _allocation_job(
        source_value=source_value,
        candidate_currency=candidate_currency,
    )

    with pytest.raises(ValueError, match=message):
        append_packet_review_command(
            job,
            actor_id="reviewer-1",
            expected_revision=0,
            command_type=ReviewCommandType.APPROVE_ALLOCATION,
            target_id="charge-1",
            reason="Candidate values checked",
        )

    assert len(job.packet_snapshot_ledger.snapshots) == 1
    assert job.packet_review_command_log is None


def test_htmx_route_accepts_allocation_approval(monkeypatch) -> None:
    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    import app.main as main

    job = _allocation_job()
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
                "command_type": "approve_allocation",
                "target_id": "charge-1",
                "reason": "Freight applies to this invoice",
            },
            headers={"HX-Request": "true"},
        )

    assert response.status_code == 200
    assert saves == [0]
    assert job.packet_snapshot_ledger.current_snapshot.reviewed_charge_allocations[0].decision is (
        AllocationDecision.APPROVED
    )


def test_htmx_packet_approval_schedules_the_durable_decision_resume(monkeypatch) -> None:
    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    from types import SimpleNamespace

    import app.main as main
    import app.routes.batch_review_surface as review_route

    job = _job()
    job.status = "awaiting_review"
    surface = build_packet_review_surface(job).model_copy(
        update={
            "readiness": "ready",
            "approval_blockers": (),
            "decisions": (),
            "blocker_ids": (),
            "stale_domains": (),
        }
    )
    scheduled: list[tuple[str, str, str]] = []
    monkeypatch.setattr(main, "_authorized_batch_job", lambda _job_id, _session: job)
    monkeypatch.setattr(main, "build_packet_review_surface", lambda *_args, **_kwargs: surface)
    monkeypatch.setattr(
        review_route,
        "build_material_approval_gate",
        lambda _job: SimpleNamespace(can_approve=True, blockers=()),
    )
    monkeypatch.setattr(
        main.batch_processor,
        "save_reviewed_job",
        lambda _job, *, expected_revision: None,
        raising=False,
    )
    monkeypatch.setattr(
        main.batch_processor,
        "schedule_approved_job_resume",
        lambda job_id, *, owner_id, tenant_id="default": scheduled.append((job_id, owner_id, tenant_id)),
        raising=False,
    )

    with TestClient(main.app) as client:
        response = client.post(
            "/batch/packet-review/packet-1/commands",
            data={
                "expected_revision": "0",
                "command_type": "approve_domain",
                "target_id": "packet",
                "reason": "All material evidence reviewed",
                "idempotency_key": "approve-packet-revision-0",
            },
            headers={"HX-Request": "true"},
        )

    assert response.status_code == 200
    assert scheduled == [("packet-1", "owner-1", "default")]
    assert response.headers["HX-Redirect"] == "/batch/review/packet-1"


def test_pre_snapshot_review_approval_initializes_snapshot_and_schedules_resume(monkeypatch) -> None:
    """Resolved pre-snapshot queues create a review snapshot before classification resumes."""

    import app.main as main

    job = _completed_pre_snapshot_review_job()
    scheduled: list[tuple[str, str, str]] = []
    surface = PacketReviewSurface(
        packet_id=job.job_id,
        revision=0,
        snapshot_id=f"{job.job_id}:revision:0",
        snapshot_sha256="a" * 64,
        readiness="ready",
    )
    monkeypatch.setattr(main, "_authorized_batch_job", lambda _job_id, _session: job)
    monkeypatch.setattr(main, "build_packet_review_surface", lambda *_args, **_kwargs: surface)
    monkeypatch.setattr(
        main.batch_processor,
        "save_reviewed_job",
        lambda _job, *, expected_revision: None,
        raising=False,
    )
    monkeypatch.setattr(
        main.batch_processor,
        "schedule_approved_job_resume",
        lambda job_id, *, owner_id, tenant_id="default": scheduled.append(
            (job_id, owner_id, tenant_id)
        ),
        raising=False,
    )

    html = to_xml(PacketReviewSummaryPanel(job))
    assert 'name="command_type" value="approve_domain"' in html

    with TestClient(main.app) as client:
        response = client.post(
            f"/batch/packet-review/{job.job_id}/commands",
            data={
                "expected_revision": "0",
                "command_type": "approve_domain",
                "target_id": "packet",
                "reason": "Reviewer approved the completed legacy review.",
            },
            headers={"HX-Request": "true"},
        )

    assert response.status_code == 200
    assert response.headers["HX-Redirect"] == f"/batch/review/{job.job_id}"
    assert job.packet_snapshot_ledger is not None
    assert job.packet_snapshot_ledger.active_approval is not None
    assert scheduled == [(job.job_id, job.owner_id, job.tenant_id)]


def test_final_queue_resolution_still_requires_explicit_packet_approval(monkeypatch) -> None:
    """Resolving the final field issue must not approve or resume the packet."""

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    import app.main as main

    job = _job()
    job.status = JobStatus.AWAITING_REVIEW
    report = DocumentValidationReport(
        status=DocumentValidationStatus.REVIEW_REQUIRED,
        can_process=True,
        review_issue_count=1,
        issues=[
            DocumentValidationIssue(
                issue_id="review-last-field",
                severity=DocumentValidationSeverity.REVIEW_REQUIRED,
                field_key="goods.description",
                message="Confirm the extracted description.",
            )
        ],
    )
    job.document_validation_report = report
    job.packet_review_summary = build_packet_review_summary(report)
    job.packet_review_queue = build_review_queue(report)
    saved: list[int] = []
    scheduled: list[str] = []
    monkeypatch.setattr(main, "_authorized_batch_job", lambda _job_id, _session: job)
    monkeypatch.setattr(
        main.batch_processor,
        "save_reviewed_job",
        lambda _job, *, expected_revision: saved.append(expected_revision),
        raising=False,
    )
    monkeypatch.setattr(
        main.batch_processor,
        "schedule_approved_job_resume",
        lambda job_id, **_kwargs: scheduled.append(job_id),
        raising=False,
    )
    monkeypatch.setattr(
        main,
        "build_material_approval_gate",
        lambda _job: type("Gate", (), {"can_approve": True})(),
    )

    with TestClient(main.app) as client:
        response = client.post(
            f"/batch/packet-review/{job.job_id}/queue-action",
            data={
                "issue_id": "review-last-field",
                "action": "resolve_issue",
                "reason": "Description checked against the invoice.",
            },
            headers={"HX-Request": "true"},
        )

    assert response.status_code == 200
    assert saved == [0]
    assert scheduled == []
    assert job.packet_snapshot_ledger is not None
    assert job.packet_snapshot_ledger.active_approval is None
    assert job.packet_review_command_log is not None
    assert all(
        command.command_type is not ReviewCommandType.APPROVE_DOMAIN
        for command in job.packet_review_command_log.commands
    )


@pytest.mark.parametrize(
    ("status", "expected_scheduled"),
    [
        (JobStatus.COMPLETE, []),
        (JobStatus.AWAITING_REVIEW, ["packet-1"]),
    ],
)
def test_approved_packet_surface_hides_duplicate_approval_and_retry_is_idempotent(
    monkeypatch,
    status: JobStatus,
    expected_scheduled: list[str],
) -> None:
    """An exact active approval must render as state, not as a repeatable command."""

    set_lang("en")
    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    import app.main as main

    job = _job()
    job.status = status
    assert job.packet_snapshot_ledger is not None
    snapshot = job.packet_snapshot_ledger.current_snapshot
    job.packet_snapshot_ledger = job.packet_snapshot_ledger.approve(
        snapshot_id=snapshot.snapshot_id,
        expected_sha256=snapshot.content_sha256,
        actor_id="reviewer-1",
        owner_id=job.owner_id,
        reason="All material evidence reviewed",
        approved_at=datetime.now(UTC),
    )
    job.packet_review_summary = build_packet_review_summary(
        DocumentValidationReport(status=DocumentValidationStatus.PASS)
    )
    surface = build_packet_review_surface(job).model_copy(
        update={
            "readiness": "ready",
            "approval_blockers": (),
            "blocker_ids": (),
            "stale_domains": (),
        }
    )
    html = to_xml(render_packet_review_surface(surface))
    summary_html = to_xml(PacketReviewSummaryPanel(job))
    saves: list[int] = []
    scheduled: list[str] = []
    monkeypatch.setattr(main, "_authorized_batch_job", lambda _job_id, _session: job)
    monkeypatch.setattr(main, "build_packet_review_surface", lambda *_args, **_kwargs: surface)
    monkeypatch.setattr(
        main.batch_processor,
        "save_reviewed_job",
        lambda _job, *, expected_revision: saves.append(expected_revision),
        raising=False,
    )
    monkeypatch.setattr(
        main.batch_processor,
        "schedule_approved_job_resume",
        lambda job_id, **_kwargs: scheduled.append(job_id),
        raising=False,
    )

    with TestClient(main.app) as client:
        response = client.post(
            "/batch/packet-review/packet-1/commands",
            data={
                "expected_revision": "0",
                "command_type": "approve_domain",
                "target_id": "packet",
                "reason": "All material evidence reviewed",
            },
            headers={"HX-Request": "true"},
        )

    assert surface.is_approved is True
    assert "Revision 0 approved" in html
    assert "Approve exact revision 0" not in html
    assert escape(t("batch.packet_workspace_continue_to_decisions")) in html
    assert 'href="/batch/review/packet-1"' in html
    assert escape(t("batch.packet_workspace_continue_to_decisions")) in summary_html
    assert 'href="/batch/review/packet-1"' in summary_html
    assert response.status_code == 200
    assert response.headers["HX-Redirect"] == "/batch/review/packet-1"
    assert saves == []
    assert scheduled == expected_scheduled
    assert job.packet_review_command_log is None
    assert len(job.packet_snapshot_ledger.approvals) == 1


def test_htmx_route_returns_conflict_surface_and_owner_scope(monkeypatch) -> None:
    """The HTTP adapter uses the scoped lookup and returns a visible stale banner."""

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    import app.main as main

    job = _job()
    monkeypatch.setattr(main, "_authorized_batch_job", lambda job_id, session: job if job_id == job.job_id else None)
    monkeypatch.setattr(
        main.batch_processor,
        "save_reviewed_job",
        lambda value, *, expected_revision: None,
        raising=False,
    )
    with TestClient(main.app) as client:
        summary = client.get("/batch/packet-review/packet-1")
        assert summary.status_code == 200
        assert "/batch/packet-review/packet-1/surface" in summary.text
        shown = client.get("/batch/packet-review/packet-1/surface")
        assert shown.status_code == 200
        assert "Approve exact revision 0" in shown.text
        first = client.post(
            "/batch/packet-review/packet-1/commands",
            data={
                "expected_revision": "0",
                "command_type": "correct_fact",
                "target_id": "invoice.number",
                "reason": "Source checked",
                "after_value": "INV-42",
            },
            headers={"HX-Request": "true"},
        )
        assert first.status_code == 200
        stale = client.post(
            "/batch/packet-review/packet-1/commands",
            data={
                "expected_revision": "0",
                "command_type": "correct_fact",
                "target_id": "invoice.number",
                "reason": "Stale source check",
                "after_value": "INV-99",
            },
            headers={"HX-Request": "true"},
        )
        assert stale.status_code == 409
        assert 'data-revision-conflict="true"' in stale.text
        unsupported = client.post(
            "/batch/packet-review/packet-1/commands",
            data={
                "expected_revision": "1",
                "command_type": "approve_link",
                "target_id": "link-1",
                "reason": "Not implemented",
            },
        )
        assert unsupported.status_code == 400
        assert "Unsupported review command" in unsupported.text
        missing = client.get("/batch/packet-review/not-owned/surface")
        assert missing.status_code == 404


def test_htmx_identical_retry_does_not_repeat_repository_compare_and_swap(monkeypatch) -> None:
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
    payload = {
        "expected_revision": "0",
        "command_type": "correct_fact",
        "target_id": "invoice.number",
        "reason": "Source checked",
        "after_value": "INV-42",
        "idempotency_key": "invoice-number-42",
    }

    with TestClient(main.app) as client:
        first = client.post("/batch/packet-review/packet-1/commands", data=payload)
        retry = client.post("/batch/packet-review/packet-1/commands", data=payload)

    assert first.status_code == 200
    assert retry.status_code == 200
    assert saves == [0]
    assert job.packet_review_command_log is not None
    assert len(job.packet_review_command_log.commands) == 1


def test_submit_details_accepts_session_and_enforces_scoped_lookup(monkeypatch) -> None:
    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    import app.main as main

    job = BatchJob(
        job_id="packet-1",
        owner_id="owner-1",
        items=[ProcessedLineItem(line_number=1, description="Synthetic item")],
    )
    authorized = False
    saved: list[BatchJob] = []

    def scoped_lookup(job_id: str, session: object | None) -> BatchJob | None:
        assert job_id == "packet-1"
        assert session is not None
        return job if authorized else None

    monkeypatch.setattr(main, "_authorized_batch_job", scoped_lookup)
    monkeypatch.setattr(
        main,
        "_save_authorized_batch_item",
        lambda value, *, item_index: saved.append(value.model_copy(deep=True)),
    )
    with TestClient(main.app) as client:
        denied = client.post(
            "/batch/item/packet-1/0/submit-details",
            data={"additional_details": "reviewed"},
        )
        assert denied.status_code == 200
        assert denied.text == ""

        authorized = True
        accepted = client.post(
            "/batch/item/packet-1/0/submit-details",
            data={"additional_details": "reviewed"},
        )
        assert accepted.status_code == 200
        assert job.items[0].additional_details == "reviewed"
        assert saved[0].items[0].additional_details == "reviewed"
        assert saved[0].items[0].resolution_status == "resolved"


def test_submit_details_survives_repository_reload(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    import app.main as main

    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    repository.save(
        BatchJob(
            job_id="packet-1",
            owner_id="owner-1",
            items=[ProcessedLineItem(line_number=1, description="Synthetic item")],
        )
    )
    processor = BatchProcessor(job_repository=repository)
    monkeypatch.setattr(
        main,
        "_authorized_batch_job",
        lambda _job_id, _session: repository.get_scoped("packet-1", owner_id="owner-1", tenant_id="default"),
    )
    monkeypatch.setattr(main, "_save_authorized_batch_item", processor.save_authorized_item)

    with TestClient(main.app) as client:
        response = client.post(
            "/batch/item/packet-1/0/submit-details",
            data={
                "additional_details": "Reviewed composition",
                "reviewer_candidate_code": "3901209000",
                "reviewer_candidate_description": "Polyethylene",
                "reviewer_candidate_reasoning": "Source specification checked",
            },
        )

    assert response.status_code == 200
    reloaded = BatchJobRepository(tmp_path / "jobs.sqlite").get_scoped(
        "packet-1", owner_id="owner-1", tenant_id="default"
    )
    assert reloaded is not None
    item = reloaded.items[0]
    assert item.additional_details == "Reviewed composition"
    assert item.reviewer_candidate_code == "3901209000"
    assert item.resolution_status == "resolved"
    assert item.reviewed_at is not None


def test_item_only_save_preserves_concurrent_packet_review_audit(tmp_path) -> None:
    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    initial = _job().model_copy(
        update={"items": [ProcessedLineItem(line_number=1, description="Synthetic item")]},
        deep=True,
    )
    repository.save(initial)
    stale_details = repository.get_scoped("packet-1", owner_id="owner-1", tenant_id="default")
    concurrent_review = repository.get_scoped("packet-1", owner_id="owner-1", tenant_id="default")
    assert stale_details is not None and concurrent_review is not None

    append_packet_review_command(
        concurrent_review,
        actor_id="reviewer-2",
        expected_revision=0,
        command_type=ReviewCommandType.CORRECT_FACT,
        target_id="invoice.number",
        reason="Matched source page",
        after_value="INV-42",
    )
    BatchProcessor(job_repository=repository).save_reviewed_job(concurrent_review, expected_revision=0)

    stale_details.items[0].additional_details = "Reviewed composition"
    BatchProcessor(job_repository=repository).save_authorized_item(stale_details, item_index=0)

    persisted = repository.get_scoped("packet-1", owner_id="owner-1", tenant_id="default")
    assert persisted is not None
    assert persisted.items[0].additional_details == "Reviewed composition"
    assert persisted.packet_review_command_log is not None
    assert persisted.packet_review_command_log.revision == 1
    assert persisted.packet_snapshot_ledger.current_snapshot.reviewed_values["invoice.number"] == "INV-42"


def test_item_only_save_enforces_persisted_owner_scope(tmp_path) -> None:
    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    repository.save(
        BatchJob(
            job_id="packet-1",
            owner_id="owner-1",
            items=[ProcessedLineItem(line_number=1, description="Synthetic item")],
        )
    )
    unauthorized = BatchJob(
        job_id="packet-1",
        owner_id="mallory",
        items=[ProcessedLineItem(line_number=1, description="Changed")],
    )

    with pytest.raises(PermissionError, match="not accessible"):
        BatchProcessor(job_repository=repository).save_authorized_item(unauthorized, item_index=0)

    assert repository["packet-1"].items[0].description == "Synthetic item"


def test_item_only_save_rejects_same_position_with_different_stable_line_id(tmp_path) -> None:
    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    repository.save(
        BatchJob(
            job_id="packet-1",
            items=[ProcessedLineItem(line_number=1, line_id="current-line", description="Current")],
        )
    )
    stale = BatchJob(
        job_id="packet-1",
        items=[ProcessedLineItem(line_number=1, line_id="stale-line", description="Stale overwrite")],
    )

    with pytest.raises(ValueError, match="identity changed"):
        BatchProcessor(job_repository=repository).save_authorized_item(stale, item_index=0)

    assert repository["packet-1"].items[0].line_id == "current-line"
    assert repository["packet-1"].items[0].description == "Current"


def test_item_only_save_rejects_reused_ordinal_for_different_source_line(tmp_path) -> None:
    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    repository.save(
        BatchJob(
            job_id="packet-1",
            items=[
                ProcessedLineItem(
                    line_number=1,
                    line_id="decl-line-001",
                    source_line_id="source-current",
                    description="Current",
                )
            ],
        )
    )
    stale = BatchJob(
        job_id="packet-1",
        items=[
            ProcessedLineItem(
                line_number=1,
                line_id="decl-line-001",
                source_line_id="source-stale",
                description="Stale overwrite",
            )
        ],
    )

    with pytest.raises(ValueError, match="identity changed"):
        BatchProcessor(job_repository=repository).save_authorized_item(stale, item_index=0)

    assert repository["packet-1"].items[0].source_line_id == "source-current"
    assert repository["packet-1"].items[0].description == "Current"


def test_item_only_save_rejects_reused_ordinal_for_changed_source_content(tmp_path) -> None:
    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    repository.save(
        BatchJob(
            job_id="packet-1",
            items=[
                ProcessedLineItem(
                    line_number=1,
                    line_id="decl-line-001",
                    source_line_id="goods-001",
                    description="Current physical row",
                )
            ],
        )
    )
    stale = BatchJob(
        job_id="packet-1",
        items=[
            ProcessedLineItem(
                line_number=1,
                line_id="decl-line-001",
                source_line_id="goods-001",
                description="Previously extracted physical row",
            )
        ],
    )

    with pytest.raises(ValueError, match="identity changed"):
        BatchProcessor(job_repository=repository).save_authorized_item(stale, item_index=0)

    persisted = repository["packet-1"].items[0]
    assert persisted.description == "Current physical row"


def test_item_only_save_accepts_review_edit_bound_to_same_source_fingerprint(tmp_path) -> None:
    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    identity = "a" * 64
    repository.save(
        BatchJob(
            job_id="packet-1",
            items=[
                ProcessedLineItem(
                    line_number=1,
                    line_id="decl-line-001",
                    source_line_id="goods-001",
                    source_identity_sha256=identity,
                    description="Extracted description",
                )
            ],
        )
    )
    reviewed = repository["packet-1"]
    reviewed.items[0].description = "Reviewer-corrected description"

    BatchProcessor(job_repository=repository).save_authorized_item(reviewed, item_index=0)

    persisted = repository["packet-1"].items[0]
    assert persisted.description == "Reviewer-corrected description"
    assert persisted.source_identity_sha256 == identity


def test_item_only_save_rejects_stale_value_for_same_ordinal_source_row(tmp_path) -> None:
    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    stale_line = NormalizedDeclarationLine(
        line_id="decl-line-001",
        source_line_id="goods-001",
        description="Synthetic pump",
        value="10.00",
        currency="EUR",
    )
    corrected_line = stale_line.model_copy(update={"value": "25.00"})
    repository.save(
        BatchJob(
            job_id="packet-1",
            items=[
                ProcessedLineItem(
                    line_number=1,
                    line_id=corrected_line.line_id,
                    source_line_id=corrected_line.source_line_id,
                    source_identity_sha256=_source_identity_sha256(corrected_line),
                    description=corrected_line.description,
                    invoice_value=25.0,
                    currency="EUR",
                )
            ],
        )
    )
    stale = BatchJob(
        job_id="packet-1",
        items=[
            ProcessedLineItem(
                line_number=1,
                line_id=stale_line.line_id,
                source_line_id=stale_line.source_line_id,
                source_identity_sha256=_source_identity_sha256(stale_line),
                description=stale_line.description,
                invoice_value=10.0,
                currency="EUR",
                additional_details="stale reviewer update",
            )
        ],
    )

    with pytest.raises(ValueError, match="identity changed"):
        BatchProcessor(job_repository=repository).save_authorized_item(stale, item_index=0)

    persisted = repository["packet-1"].items[0]
    assert persisted.invoice_value == 25.0
    assert persisted.additional_details is None
