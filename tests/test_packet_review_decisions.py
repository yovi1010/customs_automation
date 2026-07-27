"""Regression coverage for the source-grounded packet decision flow."""

from __future__ import annotations

from datetime import UTC, datetime

from fasthtml.core import to_xml
from starlette.testclient import TestClient

from app.components.batch_review_surface import (
    PacketReviewSurface,
    render_packet_review_surface,
)
from app.i18n import set_lang, t
from app.pages.batch.fasthtml_routes import PacketReviewSummaryPanel
from app.routes.batch_review_surface import (
    build_packet_review_decision_history,
    build_packet_review_decisions,
    _packet_review_document_correction_href_for_document,
)
from customs_assistant.batch.document_intelligence import (
    DocumentBundle,
    DocumentRecord,
    DocumentValidationStatus,
    PacketReviewIssueSection,
    PacketReviewStatus,
    PacketReviewSummary,
)
from customs_assistant.batch.document_intelligence.approval_gate import (
    MaterialApprovalBlocker,
)
from customs_assistant.batch.document_intelligence.review_corrections import (
    HumanCorrectionEvent,
)
from customs_assistant.batch.document_intelligence.review_queue import (
    ReviewQueue,
    ReviewQueueItem,
    ReviewQueueSourceReference,
)
from customs_assistant.batch.document_intelligence.snapshots import (
    PacketSnapshotLedger,
    ReviewedPacketSnapshot,
)
from customs_assistant.batch.document_intelligence.validation import (
    DocumentValidationReport,
)
from customs_assistant.batch.models import BatchJob


def _conflict_item(
    issue_id: str,
    *,
    document: str,
    value: str,
    page: int,
    status: str = "open",
) -> ReviewQueueItem:
    """Return one source-backed invoice-value conflict for decision tests."""

    return ReviewQueueItem(
        issue_id=issue_id,
        source_type="validation",
        severity="review_required",
        section=PacketReviewIssueSection.TOTALS,
        title="Invoice value conflict",
        message=f"Conflicting values for invoice.goods_value: {document}: {value}.",
        affected_documents=[document],
        field_keys=["invoice.goods_value"],
        evidence_snippets=[value],
        source_references=[
            ReviewQueueSourceReference(
                document=document,
                page_range=[page],
                field_key="invoice.goods_value",
            )
        ],
        status=status,  # type: ignore[arg-type]
    )


def test_packet_decisions_group_same_field_and_keep_each_source() -> None:
    """One reviewer choice must consolidate duplicate source conflicts."""

    set_lang("en")
    job = BatchJob(
        job_id="decision-grouping",
        packet_review_queue=ReviewQueue(
            items=[
                _conflict_item(
                    "bundle_conflict:invoice-value-invoice",
                    document="commercial_invoice.pdf",
                    value="20,250.00 EUR",
                    page=1,
                ),
                _conflict_item(
                    "bundle_conflict:invoice-value-freight",
                    document="freight_invoice.pdf",
                    value="20,450.00 EUR",
                    page=1,
                ),
            ],
            review_required_count=2,
        ),
    )

    decisions = build_packet_review_decisions(job)

    assert len(decisions) == 1
    decision = decisions[0]
    assert decision.field_key == "invoice.goods_value"
    assert decision.field_label == "Goods value"
    assert decision.kind == "choose_value"
    assert decision.issue_ids == (
        "bundle_conflict:invoice-value-freight",
        "bundle_conflict:invoice-value-invoice",
    )
    assert [(item.document_label, item.value, item.source.page_number) for item in decision.evidence] == [
        ("commercial_invoice.pdf", "20,250.00 EUR", 1),
        ("freight_invoice.pdf", "20,450.00 EUR", 1),
    ]


def test_decision_choices_require_structured_source_bound_values() -> None:
    """Reviewer-facing prose must never become a selectable correction value."""

    set_lang("en")
    job = BatchJob(
        job_id="decision-prose-is-not-evidence",
        packet_review_queue=ReviewQueue(
            items=[
                ReviewQueueItem(
                    issue_id="missing_information:invoice_number",
                    source_type="validation",
                    severity="review_required",
                    section=PacketReviewIssueSection.INVOICE_FACTS,
                    title="Invoice number needs review",
                    message="Missing or ambiguous information: invoice number.",
                    affected_documents=["commercial_invoice.pdf"],
                    field_keys=["invoice.invoice_number"],
                    source_references=[
                        ReviewQueueSourceReference(
                            document="commercial_invoice.pdf",
                            page_range=[1],
                            field_key="invoice.invoice_number",
                        )
                    ],
                )
            ],
            review_required_count=1,
        ),
    )

    decision = build_packet_review_decisions(job)[0]

    assert decision.kind == "correct_value"
    assert decision.evidence == ()


def test_decision_choice_separates_backend_path_from_value_and_source() -> None:
    """Structured package evidence must render as a value plus source metadata."""

    set_lang("bg")
    try:
        job = BatchJob(
            job_id="decision-sanitized-package-value",
            packet_review_queue=ReviewQueue(
                items=[
                    ReviewQueueItem(
                        issue_id="field_verification:cmr.pdf:package_count:1",
                        source_type="field_verification",
                        severity="review_required",
                        section=PacketReviewIssueSection.PACKING,
                        title="Package count review",
                        message="Confirm the package count.",
                        affected_documents=["cmr.pdf"],
                        field_keys=["package.rows[656f2bd3598c1706].package_count"],
                        evidence_snippets=[
                            (
                                "package.row.656f2bd3598c1706.package_count "
                                "from cmr.pdf#pages=1: 18"
                            )
                        ],
                        source_references=[
                            ReviewQueueSourceReference(
                                document="cmr.pdf",
                                page_range=[1],
                                field_key="package.rows[656f2bd3598c1706].package_count",
                            )
                        ],
                    )
                ],
                review_required_count=1,
            ),
        )

        decision = build_packet_review_decisions(job)[0]

        assert [(item.document_label, item.value, item.source.page_number) for item in decision.evidence] == [
            ("cmr.pdf", "18", 1)
        ]
        assert "package.row" not in decision.evidence[0].source.excerpt
    finally:
        set_lang("en")


def test_confirmed_document_ocr_review_is_not_an_active_decision() -> None:
    """Approving a document must satisfy its OCR-routing review exactly once."""

    job = BatchJob(
        job_id="confirmed-ocr-review",
        document_bundle=DocumentBundle(
            documents=[
                DocumentRecord(
                    document_id="atr-document",
                    filename="a_tr.pdf#pages=1",
                    reviewer_confirmed=True,
                )
            ]
        ),
        packet_review_queue=ReviewQueue(
            items=[
                ReviewQueueItem(
                    issue_id="ocr_routing_review:a_tr.pdf#pages=1",
                    source_type="ocr_quality",
                    severity="review_required",
                    section=PacketReviewIssueSection.CERTIFICATES,
                    title="OCR quality review",
                    message="Review the scanned document.",
                    affected_documents=["a_tr.pdf#pages=1"],
                    field_keys=["ocr.routing"],
                )
            ],
            review_required_count=1,
        ),
    )

    assert build_packet_review_decisions(job) == ()


def test_document_correction_link_opens_only_the_affected_document() -> None:
    """A packet issue must not force a second pass over already approved files."""

    job = BatchJob(
        job_id="scoped-document-review",
        document_bundle=DocumentBundle(
            documents=[
                DocumentRecord(
                    document_id="cmr-document",
                    filename="cmr.pdf",
                    source_file_id=42,
                )
            ]
        ),
    )

    href = _packet_review_document_correction_href_for_document("cmr.pdf", job=job)

    assert href == "/batch/ocr/review/42?sources=true&scope=document"


def test_workspace_renders_inline_decision_choices_and_source_navigation() -> None:
    """The work surface must expose evidence-backed choices, not generic cards."""

    set_lang("en")
    job = BatchJob(
        job_id="decision-render",
        packet_review_queue=ReviewQueue(
            items=[
                _conflict_item(
                    "bundle_conflict:invoice-value",
                    document="commercial_invoice.pdf",
                    value="20,250.00 EUR",
                    page=1,
                )
            ],
            review_required_count=1,
        ),
    )
    decision = next(
        item
        for item in build_packet_review_decisions(job)
        if item.field_key == "invoice.goods_value"
    )
    surface = PacketReviewSurface(
        packet_id=job.job_id,
        revision=3,
        snapshot_id="snapshot-3",
        snapshot_sha256="a" * 64,
        readiness="needs_review",
        decisions=(decision,),
    )

    html = to_xml(render_packet_review_surface(surface))

    assert "Goods value" in html
    assert "20,250.00 EUR" in html
    assert t("batch.packet_decision_use_value") in html
    assert t("batch.packet_decision_enter_correction") in html
    assert 'hx-post="/batch/packet-review/decision-render/decision-action"' in html
    assert 'data-source-navigation="true"' in html
    assert "Affected field or row" not in html

    set_lang("bg")
    bg_decision = build_packet_review_decisions(job)[0]
    bg_html = to_xml(
        render_packet_review_surface(surface.model_copy(update={"decisions": (bg_decision,)}))
    )
    assert t("batch.packet_decision_use_value") in bg_html
    assert t("batch.packet_decision_enter_correction") in bg_html


def test_resolved_decisions_move_to_collapsed_history() -> None:
    """Resolved decisions must not remain in the active task list."""

    set_lang("en")
    job = BatchJob(
        job_id="decision-history",
        packet_review_queue=ReviewQueue(
            items=[
                _conflict_item(
                    "bundle_conflict:resolved",
                    document="commercial_invoice.pdf",
                    value="20,250.00 EUR",
                    page=1,
                    status="corrected",
                )
            ]
        ),
    )

    assert build_packet_review_decisions(job) == ()
    history = build_packet_review_decision_history(job)
    surface = PacketReviewSurface(
        packet_id=job.job_id,
        revision=4,
        snapshot_id="snapshot-4",
        snapshot_sha256="b" * 64,
        readiness="ready",
        is_approved=True,
        decision_history=history,
    )

    html = to_xml(render_packet_review_surface(surface))

    assert t("batch.packet_workspace_complete") in html
    assert t("batch.packet_decision_history").format(count=1) in html
    assert 'data-packet-decision-history="true"' in html
    assert "20,250.00 EUR" not in html


def test_decision_history_survives_revalidation_that_removes_queue_items() -> None:
    """Append-only correction events remain visible after the issue is fixed."""

    set_lang("en")
    resolved_at = datetime(2026, 7, 27, 10, 30, tzinfo=UTC)
    job = BatchJob(
        job_id="decision-history-after-revalidation",
        packet_review_queue=ReviewQueue(),
        document_validation_report=DocumentValidationReport(
            status=DocumentValidationStatus.PASS,
        ),
        human_correction_events=[
            HumanCorrectionEvent(
                correction_id=(
                    "packet-decision:decision-3a94c4f76bc91e20:select:"
                    "option-123:0:1"
                ),
                packet_id="decision-history-after-revalidation",
                document_id="document-invoice",
                filename="commercial_invoice.pdf",
                source_page_number=1,
                field_key="invoice.goods_value",
                new_value="20,250.00 EUR",
                correction_type="edit",
                issue_id="bundle_conflict:invoice-value-a",
                created_at=resolved_at,
            ),
            HumanCorrectionEvent(
                correction_id=(
                    "packet-decision:decision-3a94c4f76bc91e20:select:"
                    "option-123:0:2"
                ),
                packet_id="decision-history-after-revalidation",
                document_id="document-invoice",
                filename="commercial_invoice.pdf",
                source_page_number=1,
                field_key="invoice.goods_value",
                new_value="20,250.00 EUR",
                correction_type="edit",
                issue_id="bundle_conflict:invoice-value-b",
                created_at=resolved_at,
            ),
        ],
    )

    history = build_packet_review_decision_history(job)

    assert len(history) == 1
    assert history[0].field_label == "Goods value"
    assert history[0].source_label == (
        f"commercial_invoice.pdf · {t('batch.review_issue_pages_label')} 1"
    )
    assert history[0].resolved_at == "2026-07-27T10:30:00+00:00"


def test_document_role_decision_routes_to_a_real_correction_control() -> None:
    """A missing document role cannot be dismissed through an acknowledgement."""

    set_lang("en")
    job = BatchJob(
        job_id="document-role-decision",
        packet_review_queue=ReviewQueue(
            items=[
                ReviewQueueItem(
                    issue_id="missing_primary_goods_invoice",
                    source_type="document_checklist",
                    severity="blocking",
                    section=PacketReviewIssueSection.PRIMARY_INVOICE,
                    title="Primary invoice required",
                    message="A primary commercial invoice is required.",
                    field_keys=["document.primary_goods_document"],
                )
            ],
            blocking_count=1,
        ),
    )
    decision = build_packet_review_decisions(job)[0]
    surface = PacketReviewSurface(
        packet_id=job.job_id,
        revision=0,
        snapshot_id="document-role-snapshot",
        snapshot_sha256="c" * 64,
        readiness="blocked",
        decisions=(decision,),
    )

    html = to_xml(render_packet_review_surface(surface))

    assert decision.kind == "choose_document"
    assert decision.supports_manual_correction is False
    assert decision.correction_href == "/batch"
    assert f'href="{decision.correction_href}"' in html
    assert 'name="action" value="manual"' not in html


def test_review_summary_routes_to_the_canonical_surface_without_duplicate_cards() -> None:
    """A snapshot-backed summary must route, not render a second decision queue."""

    set_lang("en")
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="decision-summary:revision:0",
        packet_id="decision-summary",
        owner_id="owner-1",
        revision=0,
        base_artifact_hashes={"ocr": "a" * 64},
        command_log_position=0,
        reviewed_values={},
        actor_id="system",
        created_at=datetime.now(UTC),
    )
    queue_item = _conflict_item(
        "bundle_conflict:invoice-value",
        document="commercial_invoice.pdf",
        value="20,250.00 EUR",
        page=1,
    )
    job = BatchJob(
        job_id="decision-summary",
        owner_id="owner-1",
        packet_snapshot_ledger=PacketSnapshotLedger.empty(
            packet_id="decision-summary",
            owner_id="owner-1",
        ).add_snapshot(snapshot),
        packet_review_queue=ReviewQueue(items=[queue_item], review_required_count=1),
        packet_review_summary=PacketReviewSummary(
            status=PacketReviewStatus.NEEDS_REVIEW,
            validation_status=DocumentValidationStatus.REVIEW_REQUIRED,
            can_process=True,
            issue_count=1,
            review_issue_count=1,
        ),
    )

    html = to_xml(PacketReviewSummaryPanel(job))

    assert t("batch.packet_review_open_surface") in html
    assert "vibe-packet-review-counts" not in html
    assert 'data-packet-queue-card="true"' not in html


def test_nonblocking_stale_handoff_does_not_become_a_reviewer_decision(monkeypatch) -> None:
    """Downstream refresh hints remain informational, not another blocking card."""

    import app.routes.batch_review_surface as review_surface

    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="decision-stale:revision:0",
        packet_id="decision-stale",
        owner_id="owner-1",
        revision=0,
        base_artifact_hashes={"ocr": "a" * 64},
        command_log_position=0,
        reviewed_values={},
        actor_id="system",
        created_at=datetime.now(UTC),
    )
    job = BatchJob(
        job_id="decision-stale",
        owner_id="owner-1",
        packet_snapshot_ledger=PacketSnapshotLedger.empty(
            packet_id="decision-stale",
            owner_id="owner-1",
        ).add_snapshot(snapshot),
    )
    monkeypatch.setattr(
        review_surface,
        "build_material_approval_gate",
        lambda _job: type(
            "Gate",
            (),
            {
                "blockers": (
                    MaterialApprovalBlocker(
                        issue_id="derived_artifact_stale:classification",
                        severity="review",
                        blocks_stage="none",
                        field_key="derived.classification",
                        message="Classification will rerun after approval.",
                    ),
                )
            },
        )(),
    )

    assert build_packet_review_decisions(job) == ()


def test_decision_action_uses_server_derived_option_and_is_idempotent(monkeypatch) -> None:
    """A choice resolves every grouped issue without trusting posted values."""

    import app.main as main

    set_lang("en")
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="decision-action:revision:0",
        packet_id="decision-action",
        owner_id="owner-1",
        revision=0,
        base_artifact_hashes={"ocr": "a" * 64},
        command_log_position=0,
        reviewed_values={},
        actor_id="system",
        created_at=datetime.now(UTC),
    )
    job = BatchJob(
        job_id="decision-action",
        owner_id="owner-1",
        packet_snapshot_ledger=PacketSnapshotLedger.empty(
            packet_id="decision-action",
            owner_id="owner-1",
        ).add_snapshot(snapshot),
        packet_review_queue=ReviewQueue(
            items=[
                _conflict_item(
                    "bundle_conflict:invoice-value-a",
                    document="commercial_invoice.pdf",
                    value="20,250.00 EUR",
                    page=1,
                ),
                _conflict_item(
                    "bundle_conflict:invoice-value-b",
                    document="freight_invoice.pdf",
                    value="20,450.00 EUR",
                    page=1,
                ),
            ],
            review_required_count=2,
        ),
    )
    decision = next(
        item
        for item in build_packet_review_decisions(job)
        if item.field_key == "invoice.goods_value"
    )
    chosen = decision.evidence[0]
    saved_revisions: list[int] = []
    monkeypatch.setattr(main, "_authorized_batch_job", lambda _job_id, _session: job)
    monkeypatch.setattr(
        main.batch_processor,
        "save_reviewed_job",
        lambda _job, *, expected_revision: saved_revisions.append(expected_revision),
        raising=False,
    )

    payload = {
        "expected_revision": "0",
        "decision_id": decision.decision_id,
        "action": "select",
        "option_id": chosen.option_id,
        # The endpoint must discard arbitrary client-provided correction data.
        "corrected_value": "malicious client value",
    }
    with TestClient(main.app) as client:
        stale = client.post(
            "/batch/packet-review/decision-action/decision-action",
            data={**payload, "expected_revision": "9"},
            headers={"HX-Request": "true"},
        )
        response = client.post(
            "/batch/packet-review/decision-action/decision-action",
            data=payload,
            headers={"HX-Request": "true"},
        )
        retry = client.post(
            "/batch/packet-review/decision-action/decision-action",
            data=payload,
            headers={"HX-Request": "true"},
        )

    assert stale.status_code == 409
    assert 'data-revision-conflict="true"' in stale.text
    assert response.status_code == 200
    assert retry.status_code == 200
    assert [item.status for item in job.packet_review_queue.items] == ["corrected", "corrected"]
    assert len(job.human_correction_events) == 2
    assert {str(item.new_value) for item in job.human_correction_events} == {chosen.value}
    assert "malicious client value" not in response.text
    assert 'data-packet-decision-history="true"' in response.text
    assert "approve_domain" in response.text
    assert "/batch/packet-review/decision-action/commands" in response.text
    assert saved_revisions == [0]
    assert job.packet_snapshot_ledger.active_approval is None
    assert all(
        command.command_type.value != "approve_domain"
        for command in job.packet_review_command_log.commands
    )
