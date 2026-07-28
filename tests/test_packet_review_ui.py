"""Route tests for the batch packet review summary partial."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fasthtml.core import to_xml
from starlette.testclient import TestClient

from tests.batch_session_scope import bind_job_to_client

os.environ.setdefault("CUSTOMS_USE_MOCK_LLM", "true")
os.environ.setdefault("OPENAI_API_KEY", "test-key")

from app.i18n import set_lang, t
from app.components.batch_review_surface import (
    PacketReviewSurface,
    render_packet_review_surface,
)
from app.pages.batch.fasthtml_routes import (
    ItemDetailPanel,
    PacketReviewSummaryPanel,
    result_review_packet_summary,
)
from customs_assistant.batch.document_intelligence import (
    DocumentBundle,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    DocumentValidationSeverity,
    DocumentValidationStatus,
    ExtractionRunStatus,
    ExtractionRunTrace,
    ExtractionStage,
    PacketReviewIssueCard,
    PacketReviewIssueSection,
    PacketReviewIssueSectionSummary,
    PacketReviewStatus,
    PacketReviewSummary,
)
from customs_assistant.batch.document_intelligence.review_queue import (
    ReviewQueue,
    ReviewQueueItem,
    ReviewQueueSourceReference,
)
from customs_assistant.batch.document_intelligence.review_state import (
    initialize_packet_review_state,
)
from customs_assistant.batch.models import (
    BatchJob,
    ItemStatus,
    JobStatus,
    PacketFinalizationProgress,
    PacketFinalizationStatus,
    ProcessedLineItem,
)
from customs_assistant.batch.orchestration import (
    BatchJobRepository,
    DurableStageOrchestrator,
)
from app.routes.batch_review_surface import build_packet_review_decisions


@pytest.fixture()
def packet_review_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[TestClient, object]]:
    """Return the FastHTML app client with an isolated durable job store."""

    from app.main import app, batch_processor

    test_repository = BatchJobRepository(tmp_path / "batch_jobs.sqlite")
    monkeypatch.setattr(batch_processor, "jobs", test_repository)
    monkeypatch.setattr(batch_processor, "job_repository", test_repository)
    monkeypatch.setattr(batch_processor, "retention_service", None)
    monkeypatch.setattr(
        batch_processor,
        "stage_orchestrator",
        DurableStageOrchestrator(test_repository),
    )
    set_lang("en")
    batch_processor.clear_jobs()
    with TestClient(app) as client:
        yield client, batch_processor
    batch_processor.clear_jobs()


def _issue(
    issue_id: str,
    section: PacketReviewIssueSection,
    *,
    severity: DocumentValidationSeverity,
    field_key: str,
    document: str = "synthetic_invoice.pdf",
    page_range: list[int] | None = None,
    message: str = "Synthetic packet review issue.",
    suggested_action: str = "Review the synthetic packet issue.",
) -> PacketReviewIssueCard:
    """Return a synthetic packet issue card for UI tests."""

    return PacketReviewIssueCard(
        issue_id=issue_id,
        severity=severity,
        field_key=field_key,
        document=document,
        page_range=page_range or [],
        message=message,
        suggested_action=suggested_action,
        section=section,
    )


def _summary(
    status: PacketReviewStatus,
    issues: list[PacketReviewIssueCard],
) -> PacketReviewSummary:
    """Return a packet summary with grouped sections derived from issues."""

    sections: list[PacketReviewIssueSectionSummary] = []
    for section in PacketReviewIssueSection:
        section_issues = [issue for issue in issues if issue.section == section]
        if section_issues:
            sections.append(
                PacketReviewIssueSectionSummary(
                    section=section,
                    issue_count=len(section_issues),
                    issues=section_issues,
                )
            )
    return PacketReviewSummary(
        status=status,
        validation_status=(
            DocumentValidationStatus.BLOCKED
            if status == PacketReviewStatus.BLOCKED
            else DocumentValidationStatus.REVIEW_REQUIRED
            if status == PacketReviewStatus.NEEDS_REVIEW
            else DocumentValidationStatus.PASS
        ),
        can_process=status != PacketReviewStatus.BLOCKED,
        issue_count=len(issues),
        blocking_issue_count=sum(
            issue.severity == DocumentValidationSeverity.BLOCKING
            for issue in issues
        ),
        review_issue_count=sum(
            issue.severity == DocumentValidationSeverity.REVIEW_REQUIRED
            for issue in issues
        ),
        issues=issues,
        issue_sections=sections,
    )


def _store_job(client: TestClient, batch_processor: object, job: BatchJob) -> None:
    """Store a synthetic job in the app batch processor."""

    batch_processor.jobs[job.job_id] = bind_job_to_client(client, job)


def test_packet_review_partial_renders_ready_summary_present(
    packet_review_client: tuple[TestClient, object],
) -> None:
    """A ready packet summary should render compact status and counts."""

    client, batch_processor = packet_review_client
    job = BatchJob(
        job_id="packet-ready",
        status=JobStatus.COMPLETE,
        packet_review_summary=_summary(PacketReviewStatus.READY, []),
    )
    _store_job(client, batch_processor, job)

    response = client.get("/batch/packet-review/packet-ready")

    assert response.status_code == 200
    assert 'id="packet-review-summary"' in response.text
    assert "Преглед на пакета" in response.text
    assert "Готово" in response.text
    assert "Проблеми" in response.text
    assert "Блокиращи" in response.text
    assert "За преглед" in response.text
    assert "Няма проблеми по пакета." in response.text
    assert 'data-packet-status="ready"' in response.text


def test_packet_review_partial_handles_summary_absent(
    packet_review_client: tuple[TestClient, object],
) -> None:
    """A job without packet review state should render a not-checked empty state."""

    client, batch_processor = packet_review_client
    _store_job(
        client,
        batch_processor,
        BatchJob(job_id="packet-absent", status=JobStatus.COMPLETE),
    )

    response = client.get("/batch/packet-review/packet-absent")

    assert response.status_code == 200
    assert "Преглед на пакета" in response.text
    assert "Не е проверено" in response.text
    assert "още не е стартиран" in response.text
    assert 'data-packet-status="not_checked"' in response.text


def test_packet_review_partial_hides_extraction_trace_debug_data(
    packet_review_client: tuple[TestClient, object],
) -> None:
    """Production packet review must not expose extraction implementation details."""

    client, batch_processor = packet_review_client
    sensitive_filename = "SECRET-SUPPLIER-INV-998877-50000-EUR.pdf"
    trace = ExtractionRunTrace(
        run_id="run-ui-safe-123",
        document_id="doc-ui-safe-123",
        schema_document_type=DocumentType.COMMERCIAL_INVOICE,
        schema_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        prompt_version="prompt-v1",
        extractor_version="extractor-v1",
        input_character_count=100,
        input_page_count=1,
        terminal_status=ExtractionRunStatus.NEEDS_REVIEW,
        first_failing_stage=ExtractionStage.VALIDATION,
    )
    supporting_trace = ExtractionRunTrace(
        run_id="run-supporting-not-checked",
        document_id="doc-supporting-safe",
        schema_document_type=DocumentType.PACKING_LIST,
        schema_role=DocumentRole.SUPPORTING_PACKING,
        prompt_version="prompt-v1",
        extractor_version="extractor-v1",
        terminal_status=ExtractionRunStatus.NOT_CHECKED,
        first_failing_stage=ExtractionStage.ELIGIBILITY,
    )
    later_primary_not_checked = ExtractionRunTrace(
        run_id="run-primary-not-checked-later",
        document_id="doc-ui-safe-123",
        schema_document_type=DocumentType.COMMERCIAL_INVOICE,
        schema_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        prompt_version="prompt-v2",
        extractor_version="extractor-v2",
        terminal_status=ExtractionRunStatus.NOT_CHECKED,
        first_failing_stage=ExtractionStage.ELIGIBILITY,
    )
    job = BatchJob(
        job_id="packet-trace-summary",
        status=JobStatus.COMPLETE,
        document_bundle=DocumentBundle(
            documents=[
                DocumentRecord(
                    document_id="doc-ui-safe-123",
                    filename=sensitive_filename,
                    document_type=DocumentType.COMMERCIAL_INVOICE,
                    role=DocumentRole.PRIMARY_GOODS_INVOICE,
                )
            ],
            primary_goods_document=sensitive_filename,
            primary_goods_document_id="doc-ui-safe-123",
            extraction_run_traces=[trace, supporting_trace, later_primary_not_checked],
            missing_information=["999 Confidential Avenue"],
        ),
        packet_review_summary=_summary(PacketReviewStatus.NEEDS_REVIEW, []),
    )
    _store_job(client, batch_processor, job)

    response = client.get("/batch/packet-review/packet-trace-summary")

    assert response.status_code == 200
    assert 'data-extraction-run-id=' not in response.text
    assert 'data-extraction-status=' not in response.text
    assert trace.run_id not in response.text
    assert "prompt-v1" not in response.text
    assert "extractor-v1" not in response.text
    assert "Structured extraction" not in response.text
    assert "Структурирано извличане" not in response.text
    assert sensitive_filename not in response.text
    assert "999 Confidential Avenue" not in response.text


def test_packet_review_summary_offers_explicit_approval_handoff() -> None:
    """A ready revision exposes one compact approval-and-continue action."""

    bundle = DocumentBundle(bundle_id="ready-ui-bundle")
    ledger, command_log = initialize_packet_review_state(
        packet_id="ready-ui-job",
        owner_id="owner-1",
        bundle=bundle,
    )
    job = BatchJob(
        job_id="ready-ui-job",
        owner_id="owner-1",
        document_bundle=bundle,
        packet_snapshot_ledger=ledger,
        packet_review_command_log=command_log,
        packet_review_summary=_summary(PacketReviewStatus.READY, []),
    )

    with patch(
        "app.pages.batch.fasthtml_routes.build_material_approval_gate",
        return_value=SimpleNamespace(can_approve=True),
    ):
        html = to_xml(PacketReviewSummaryPanel(job))

    assert 'data-packet-approval-action="true"' in html
    assert 'data-packet-approval-ready="true"' not in html
    assert 'name="command_type" value="approve_domain"' in html
    assert 'name="target_id" value="packet"' in html
    assert "/batch/packet-review/ready-ui-job/commands" in html
    assert t("batch.packet_approval_ready_title") not in html
    assert t("batch.packet_approval_continue_action") in html

    job.packet_review_queue = ReviewQueue(
        items=[
            ReviewQueueItem(
                issue_id="package_row_incomplete:package-row-1",
                source_type="validation",
                severity="blocking",
                section=PacketReviewIssueSection.PACKING,
                title="Incomplete package row",
                message="Net weight is missing.",
                field_keys=["package.rows[package-row-1].net_weight"],
            )
        ]
    )
    with patch(
        "app.pages.batch.fasthtml_routes.build_material_approval_gate",
        return_value=SimpleNamespace(can_approve=True),
    ):
        blocked_html = to_xml(PacketReviewSummaryPanel(job))
    assert 'data-packet-approval-action="true"' not in blocked_html


def test_packet_review_partial_renders_blocked_packet_issues(
    packet_review_client: tuple[TestClient, object],
) -> None:
    """Blocking packet issues should show status, counts, and routed sections only."""

    client, batch_processor = packet_review_client
    blocking_issue = _issue(
        "missing_primary_goods_invoice",
        PacketReviewIssueSection.PRIMARY_INVOICE,
        severity=DocumentValidationSeverity.BLOCKING,
        field_key="document.primary_goods_document",
        document="synthetic_invoice.pdf",
        page_range=[1, 2],
        message="Primary commercial invoice is missing.",
        suggested_action="Upload or confirm the primary commercial invoice.",
    )
    job = BatchJob(
        job_id="packet-blocked",
        status=JobStatus.COMPLETE,
        packet_review_summary=_summary(PacketReviewStatus.BLOCKED, [blocking_issue]),
    )
    _store_job(client, batch_processor, job)

    response = client.get("/batch/packet-review/packet-blocked")

    assert response.status_code == 200
    assert "Блокирано" in response.text
    assert "Блокиращи" in response.text
    assert "За преглед" in response.text
    assert "Основна фактура" in response.text
    assert "data-packet-filter-section=\"primary_invoice\"" in response.text
    assert "vibe-packet-review-pill" in response.text
    assert "Преглед в полетата" not in response.text
    assert "Primary commercial invoice is missing." not in response.text
    assert "synthetic_invoice.pdf" not in response.text
    assert "Upload or confirm the primary commercial invoice" not in response.text
    assert 'data-packet-status="blocked"' in response.text


def test_packet_review_partial_renders_review_required_grouped_issues(
    packet_review_client: tuple[TestClient, object],
) -> None:
    """Review-required packet issues should render compact grouped routing."""

    client, batch_processor = packet_review_client
    issues = [
        _issue(
            "missing_fact:invoice.invoice_number",
            PacketReviewIssueSection.INVOICE_FACTS,
            severity=DocumentValidationSeverity.REVIEW_REQUIRED,
            field_key="invoice.invoice_number",
            document="synthetic_invoice.pdf",
            page_range=[3],
            message="Invoice number needs reviewer confirmation.",
            suggested_action="Confirm the invoice number from the source document.",
        ),
        _issue(
            "missing_fact:transport.container_number",
            PacketReviewIssueSection.TRANSPORT,
            severity=DocumentValidationSeverity.REVIEW_REQUIRED,
            field_key="transport.container_number",
            document="synthetic_transport.pdf",
            page_range=[4, 5],
            message="Transport reference is missing.",
            suggested_action="Add the transport reference if available.",
        ),
    ]
    job = BatchJob(
        job_id="packet-review-required",
        status=JobStatus.COMPLETE,
        packet_review_summary=_summary(PacketReviewStatus.NEEDS_REVIEW, issues),
    )
    _store_job(client, batch_processor, job)

    response = client.get("/batch/packet-review/packet-review-required")

    assert response.status_code == 200
    assert "Изисква преглед" in response.text
    assert "Проблемите по пакета са насочени" in response.text
    assert "Данни по фактура" in response.text
    assert "Транспорт" in response.text
    assert "data-packet-filter-section=\"invoice_facts\"" in response.text
    assert "toggleBatchPacketIssueFilter" in response.text
    assert "Преглед в полетата" not in response.text
    assert "Invoice number needs reviewer confirmation." not in response.text
    assert "Transport reference is missing." not in response.text
    assert "synthetic_invoice.pdf" not in response.text
    assert "synthetic_transport.pdf" not in response.text
    assert 'data-packet-status="needs_review"' in response.text


def test_packet_review_partial_prunes_approved_ocr_noise_from_step3(
    packet_review_client: tuple[TestClient, object],
) -> None:
    """Step 3 should drop OCR routing/quality noise and recalculate totals."""

    client, batch_processor = packet_review_client
    issues = [
        _issue(
            "ocr_quality:commercial_invoice.pdf#pages=1:1",
            PacketReviewIssueSection.OCR_QUALITY,
            severity=DocumentValidationSeverity.REVIEW_REQUIRED,
            field_key="ocr.quality",
            message="Page 1: low contrast",
            suggested_action="Confirm the OCR text.",
        ),
        _issue(
            "ocr_routing_review:commercial_invoice.pdf#pages=1",
            PacketReviewIssueSection.OCR_QUALITY,
            severity=DocumentValidationSeverity.REVIEW_REQUIRED,
            field_key="ocr.routing",
            message="OCR routing needs review.",
            suggested_action="Review scanned routing.",
        ).model_copy(update={"evidence_snippets": ["mistral_ocr", "low text density"]}),
        _issue(
            "missing_fact:party.seller",
            PacketReviewIssueSection.PARTIES,
            severity=DocumentValidationSeverity.REVIEW_REQUIRED,
            field_key="party.seller",
            message="Seller needs reviewer confirmation.",
            suggested_action="Confirm seller.",
        ),
    ]
    job = BatchJob(
        job_id="packet-ocr-pruned",
        status=JobStatus.COMPLETE,
        packet_review_summary=_summary(PacketReviewStatus.NEEDS_REVIEW, issues),
    )
    _store_job(client, batch_processor, job)

    response = client.get("/batch/packet-review/packet-ocr-pruned")

    assert response.status_code == 200
    assert "Страни / Лица" in response.text
    assert ">1</strong>" in response.text
    assert "data-packet-filter-section=\"parties\"" in response.text
    assert "Ocr quality" not in response.text
    assert "ocr.quality" not in response.text
    assert "ocr.routing" not in response.text
    assert "low contrast" not in response.text
    assert "low text density" not in response.text
    assert "mistral_ocr" not in response.text


def test_packet_review_queue_renders_conflicts_as_guided_triage_cards(
    packet_review_client: tuple[TestClient, object],
) -> None:
    """Open queue conflicts should render as localized source choices."""

    client, batch_processor = packet_review_client
    issue = _issue(
        "value_disagreement:invoice.goods_value",
        PacketReviewIssueSection.TOTALS,
        severity=DocumentValidationSeverity.REVIEW_REQUIRED,
        field_key="invoice.goods_value",
        message=(
            "value_disagreement: conflicting declaration values were extracted for "
            "invoice.goods_value: e_faktura.pdf#pages=1: 20.700,00 EUR; "
            "freight_forward.pdf#pages=1: 1250.00 EUR. Selected commercial_invoice "
            "evidence for invoice.goods_value."
        ),
        suggested_action="Review conflicting source documents and confirm the correct value.",
    )
    queue = ReviewQueue(
        items=[
            ReviewQueueItem(
                issue_id=issue.issue_id,
                source_type="validation",
                severity="review_required",
                section=PacketReviewIssueSection.TOTALS,
                title="Bundle Conflict 10",
                message=issue.message,
                affected_documents=["e_faktura.pdf", "freight_forward.pdf"],
                field_keys=["invoice.goods_value"],
                evidence_snippets=["20.700,00 EUR", "1250.00 EUR"],
                source_references=[
                    ReviewQueueSourceReference(
                        document="e_faktura.pdf",
                        page_range=[1],
                        field_key="invoice.goods_value",
                    ),
                    ReviewQueueSourceReference(
                        document="freight_forward.pdf",
                        page_range=[1],
                        field_key="invoice.goods_value",
                    ),
                ],
                suggested_action=issue.suggested_action,
            ),
            ReviewQueueItem(
                issue_id="ocr_quality:e_faktura.pdf:1",
                source_type="ocr_quality",
                severity="review_required",
                section=PacketReviewIssueSection.OCR_QUALITY,
                title="OCR quality review",
                message="Page 1: low contrast",
                field_keys=["ocr.quality"],
                evidence_snippets=["mistral_ocr", "low text density"],
            ),
        ],
        review_required_count=2,
    )
    job = BatchJob(
        job_id="packet-triage-cards",
        status=JobStatus.COMPLETE,
        total_items=1,
        processed_items=1,
        items=[
            ProcessedLineItem(
                line_number=1,
                description="PVC INOVYN 267RD",
                taric_code="3904100015",
                invoice_value=20700.0,
                duty_amount=0.0,
                currency="EUR",
                origin_country="BE",
                status=ItemStatus.SUCCESS,
                classification_confidence="high",
            )
        ],
        packet_review_summary=_summary(PacketReviewStatus.NEEDS_REVIEW, [issue]),
        packet_review_queue=queue,
    )
    _store_job(client, batch_processor, job)

    response = client.get("/batch/packet-review/packet-triage-cards")

    assert response.status_code == 200
    assert "Разминаване: Стойност на стоките" in response.text
    assert "Открити са различни стойности" in response.text
    assert "20.700,00 EUR" in response.text
    assert "1250.00 EUR" in response.text
    assert "Фактура (e_faktura.pdf, стр. 1)" in response.text
    assert "Транспортен документ (freight_forward.pdf, стр. 1)" in response.text
    assert "Кликнете за преглед в детайли" in response.text
    assert "openBatchPacketQueueItem" in response.text
    assert "scrollIntoView" in response.text
    assert "activeRowId" in response.text
    assert 'data-packet-queue-row-idx="0"' in response.text
    assert 'data-packet-queue-field="invoice.goods_value"' in response.text
    assert 'data-packet-queue-section="totals"' in response.text
    assert 'data-packet-queue-status-badge="true"' in response.text
    assert "ЗА РЕШАВАНЕ" in response.text
    assert "syncPacketQueueItems" in response.text
    assert 'hx-post="/batch/packet-review/packet-triage-cards/queue-action"' in response.text
    assert 'data-packet-queue-action-form="true"' in response.text
    assert 'data-packet-queue-choice-button="true"' in response.text
    assert "vibe-packet-triage-radio" in response.text
    assert "button.classList.add('is-selected')" in response.text
    assert "button.setAttribute('aria-pressed', 'true')" in response.text
    assert "border-slate-200" in response.text
    assert "hover:border-blue-300" in response.text
    assert "✏️ Въведи ръчно" in response.text
    assert "Коригирана стойност" in response.text
    assert ">Запиши<" in response.text
    assert "✓ Стойността е обновена" in response.text
    assert "1 действие" in response.text
    assert "conflicting declaration values" not in response.text
    assert "Page 1: low contrast" not in response.text
    assert "ocr.quality" not in response.text
    assert "mistral_ocr" not in response.text
    assert ">Accept<" not in response.text
    assert ">Reject<" not in response.text
    assert ">Resolve<" not in response.text
    assert ">Correct<" not in response.text
    assert "Reason required" not in response.text
    assert ">Ignore<" not in response.text


def test_resolved_packet_conflict_is_not_reintroduced_in_results() -> None:
    """A resolved queue item must disappear from summary and item controls."""

    set_lang("bg")
    issue = _issue(
        "bundle_conflict:origin-country",
        PacketReviewIssueSection.ORIGIN,
        severity=DocumentValidationSeverity.REVIEW_REQUIRED,
        field_key="country.origin_country",
        message=(
            "value_disagreement: conflicting declaration values were extracted for "
            "country.origin_country: certificate_of_origin.pdf#pages=1: Belgium; "
            "e_faktura.pdf#pages=1: BELÇİKA/ÖDEME/PEŞİN/BANKA/VAKİFBANK/POLİVİNİL."
        ),
    )
    job = BatchJob(
        job_id="resolved-origin-conflict",
        status=JobStatus.COMPLETE,
        items=[
            ProcessedLineItem(
                line_number=1,
                description="Synthetic PVC resin",
                taric_code="3904100080",
                origin_country="BE",
                status=ItemStatus.SUCCESS,
                classification_candidate_confirmed=True,
            )
        ],
        packet_review_summary=_summary(PacketReviewStatus.NEEDS_REVIEW, [issue]),
        packet_review_queue=ReviewQueue(
            items=[
                ReviewQueueItem(
                    issue_id=issue.issue_id,
                    source_type="validation",
                    severity="review_required",
                    section=PacketReviewIssueSection.ORIGIN,
                    title="Origin mismatch",
                    message=issue.message,
                    field_keys=[issue.field_key],
                    status="corrected",
                )
            ]
        ),
    )

    summary = result_review_packet_summary(job)

    assert summary is not None
    assert summary.status == PacketReviewStatus.READY
    assert summary.issue_count == 0
    summary_html = to_xml(PacketReviewSummaryPanel(job))
    detail_html = to_xml(
        ItemDetailPanel(
            job.job_id,
            0,
            job.items[0],
            active_tab="origin",
            packet_review_summary=summary,
        )
    )
    assert 'data-packet-status="ready"' in summary_html
    assert "Разминаване в документите" not in detail_html
    assert "BELÇİKA/ÖDEME/PEŞİN/BANKA/VAKİFBANK/POLİVİNİL" not in detail_html


def test_packet_review_queue_manual_override_prefills_primary_invoice_value(
    packet_review_client: tuple[TestClient, object],
) -> None:
    """Manual override should start from the primary commercial invoice value."""

    client, batch_processor = packet_review_client
    queue = ReviewQueue(
        items=[
            ReviewQueueItem(
                issue_id="value_disagreement:invoice.invoice_number",
                source_type="validation",
                severity="review_required",
                section=PacketReviewIssueSection.INVOICE_FACTS,
                title="Bundle Conflict 12",
                message=(
                    "value_disagreement: conflicting declaration values were extracted for "
                    "invoice.invoice_number: commercial_invoice.pdf#pages=1: CI-TR-24-064-2; "
                    "e_faktura.pdf#pages=1: MUH2024000000408."
                ),
                affected_documents=["commercial_invoice.pdf", "e_faktura.pdf"],
                field_keys=["invoice.invoice_number"],
                evidence_snippets=["CI-TR-24-064-2", "MUH2024000000408"],
            )
        ],
        review_required_count=1,
    )
    job = BatchJob(
        job_id="packet-manual-primary",
        status=JobStatus.COMPLETE,
        total_items=1,
        processed_items=1,
        items=[
            ProcessedLineItem(
                line_number=1,
                description="PVC INOVYN 267RD",
                taric_code="3904100015",
                invoice_value=20700.0,
                currency="EUR",
                origin_country="BE",
                status=ItemStatus.SUCCESS,
            )
        ],
        packet_review_queue=queue,
    )
    _store_job(client, batch_processor, job)

    response = client.get("/batch/packet-review/packet-manual-primary")

    assert response.status_code == 200
    assert "Разминаване: Номер на фактура" in response.text
    assert "Фактура (commercial_invoice.pdf, стр. 1)" in response.text
    assert 'value="CI-TR-24-064-2"' in response.text
    assert "✏️ Въведи ръчно" in response.text


def test_packet_review_cards_render_only_sanitized_source_value_pairs(
    packet_review_client: tuple[TestClient, object],
) -> None:
    """Malformed evidence references must never reach the reviewer-facing DOM."""

    client, batch_processor = packet_review_client
    set_lang("bg")
    queue = ReviewQueue(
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
                    "cmr.pdf",
                    (
                        "package.row.656f2bd3598c1706.package_count "
                        "from cmr.pdf#pages=1: 18"
                    ),
                    (
                        "package.row.656f2bd3598c1706.package_type "
                        "from cmr.pdf#pages=1: BIGBAGS"
                    ),
                ],
                source_references=[
                    ReviewQueueSourceReference(
                        document="cmr.pdf",
                        page_range=[1],
                        field_key="package.rows[656f2bd3598c1706].package_count",
                    )
                ],
            ),
            ReviewQueueItem(
                issue_id="field_verification:e_faktura.pdf:origin_country:1",
                source_type="field_verification",
                severity="review_required",
                section=PacketReviewIssueSection.ORIGIN,
                title="Origin country review",
                message="Confirm the origin country.",
                affected_documents=["e_faktura.pdf"],
                field_keys=["country.origin_country"],
                evidence_snippets=[
                    "e_faktura.pdf",
                    (
                        "country.origin_country from e_faktura.pdf "
                        "BELÇİKA/ÖDEME/PEŞİN/BANKA/VAKİFBANK/POLİVİNİL"
                    ),
                ],
                source_references=[
                    ReviewQueueSourceReference(
                        document="e_faktura.pdf",
                        page_range=[1],
                        field_key="country.origin_country",
                    )
                ],
            ),
        ],
        review_required_count=2,
    )
    job = BatchJob(
        job_id="packet-sanitized-values",
        status=JobStatus.COMPLETE,
        packet_review_queue=queue,
    )
    _store_job(client, batch_processor, job)

    response = client.get("/batch/packet-review/packet-sanitized-values")

    assert response.status_code == 200
    assert "Транспортен документ (cmr.pdf, стр. 1)" in response.text
    assert "Фактура (e_faktura.pdf, стр. 1)" in response.text
    assert ">18<" in response.text
    assert ">BELGIUM<" in response.text
    assert "package.row.656f2bd3598c1706" not in response.text
    assert "#pages=" not in response.text
    assert "country.origin_country from" not in response.text
    assert ">cmr.pdf<" not in response.text
    assert ">e_faktura.pdf<" not in response.text
    assert "BIGBAGS" not in response.text
    assert "ÖDEME" not in response.text


def test_packet_review_surface_renders_value_before_localized_source_metadata(
    packet_review_client: tuple[TestClient, object],
) -> None:
    """Decision choices must not expose backend paths in the visual label."""

    _client, _batch_processor = packet_review_client
    set_lang("bg")
    queue = ReviewQueue(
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
    )
    job = BatchJob(
        job_id="packet-surface-sanitized-hierarchy",
        status=JobStatus.COMPLETE,
        packet_review_queue=queue,
    )
    html = to_xml(
        render_packet_review_surface(
            PacketReviewSurface(
                packet_id=job.job_id,
                revision=0,
                snapshot_id="snapshot-sanitized-hierarchy",
                snapshot_sha256="a" * 64,
                readiness="needs_review",
                decisions=build_packet_review_decisions(job),
            )
        )
    )

    assert '<span class="vibe-packet-decision-value">18</span>' in html
    assert "Източник: cmr.pdf (Стр. 1)" in html
    assert "package.row.656f2bd3598c1706" not in html


def test_stale_downstream_domains_are_not_rendered_as_user_work() -> None:
    """Expected post-review reruns must not appear as a developer-log banner."""

    html = to_xml(
        render_packet_review_surface(
            PacketReviewSurface(
                packet_id="packet-stale-audit-only",
                revision=4,
                snapshot_id="snapshot-stale-audit-only",
                snapshot_sha256="a" * 64,
                readiness="ready",
                stale_domains=("classification", "valuation"),
            )
        )
    )

    assert "Downstream results are stale." not in html
    assert "Rerun required:" not in html


def test_incomplete_package_row_renders_exact_manual_field_editor(
    packet_review_client: tuple[TestClient, object],
) -> None:
    """Missing package mass is typed directly and never inferred from count evidence."""

    client, batch_processor = packet_review_client
    queue = ReviewQueue(
        items=[
            ReviewQueueItem(
                issue_id="package_row_incomplete:package-row-1",
                source_type="validation",
                severity="blocking",
                section=PacketReviewIssueSection.PACKING,
                title="Incomplete package row",
                message="Net weight is missing.",
                field_keys=["package.rows[package-row-1].net_weight"],
                evidence_snippets=["20 PALLETS"],
            )
        ],
        blocking_count=1,
    )
    job = BatchJob(
        job_id="packet-package-row-manual",
        status=JobStatus.COMPLETE,
        packet_review_queue=queue,
    )
    _store_job(client, batch_processor, job)

    response = client.get("/batch/packet-review/packet-package-row-manual")

    assert response.status_code == 200
    assert 'name="corrected_value" value=""' in response.text
    assert 'name="field_key" value="package.rows[package-row-1].net_weight"' in response.text
    assert 'name="action" value="edit"' in response.text
    assert 'name="action" value="resolve_issue"' not in response.text
    assert 'hx-target="#packet-review-summary"' in response.text


def test_packet_review_queue_no_choice_item_reads_as_detail_review(
    packet_review_client: tuple[TestClient, object],
) -> None:
    """No-choice validation items should not look like missing multiple-choice questions."""

    client, batch_processor = packet_review_client
    set_lang("bg")
    queue = ReviewQueue(
        items=[
            ReviewQueueItem(
                issue_id="validation:goods.description:line-1",
                source_type="validation",
                severity="review_required",
                section=PacketReviewIssueSection.OTHER,
                title="Goods description review",
                message="Review goods.description against the classified line.",
                field_keys=["goods.description"],
                evidence_snippets=[],
                source_references=[
                    ReviewQueueSourceReference(
                        document="A_TR.pdf",
                        page_range=[2],
                        field_key="goods.description",
                        line_id="line-1",
                    )
                ],
            )
        ],
        review_required_count=1,
    )
    job = BatchJob(
        job_id="packet-no-choice-detail",
        status=JobStatus.COMPLETE,
        total_items=1,
        processed_items=1,
        items=[
            ProcessedLineItem(
                line_number=1,
                description="PVC INOVYN 267",
                taric_code="3904100015",
                invoice_value=20700.0,
                currency="EUR",
                origin_country="BE",
                status=ItemStatus.SUCCESS,
            )
        ],
        packet_review_queue=queue,
    )
    _store_job(client, batch_processor, job)

    response = client.get("/batch/packet-review/packet-no-choice-detail")

    assert response.status_code == 200
    assert "Провери данните: Описание на стоката" in response.text
    assert "Сравнете данните с документа" in response.text
    assert "Проверка: Описание на стоката" not in response.text
    assert 'data-packet-queue-choice-button="true"' not in response.text
    assert "Кликнете за преглед в детайли" in response.text
    assert 'name="action" value="resolve_issue"' in response.text
    assert "Маркирай като прегледано" in response.text


def test_packet_review_queue_card_targets_single_batch_row(
    packet_review_client: tuple[TestClient, object],
) -> None:
    """Queue cards should keep detail navigation while offering inline resolution."""

    client, batch_processor = packet_review_client
    queue = ReviewQueue(
        items=[
            ReviewQueueItem(
                issue_id="value_disagreement:invoice.tax_amount",
                source_type="validation",
                severity="review_required",
                section=PacketReviewIssueSection.TOTALS,
                title="Bundle Conflict 11",
                message=(
                    "value_disagreement: conflicting declaration values were extracted for "
                    "invoice.tax_amount: e_faktura.pdf#pages=1: 0,00 EUR; "
                    "freight_forward.pdf#pages=1: 114 EUR."
                ),
                affected_documents=["e_faktura.pdf", "freight_forward.pdf"],
                field_keys=["invoice.tax_amount"],
                evidence_snippets=["0,00 EUR", "114 EUR"],
            )
        ],
        review_required_count=1,
    )
    job = BatchJob(
        job_id="packet-card-target",
        status=JobStatus.COMPLETE,
        total_items=1,
        processed_items=1,
        items=[
            ProcessedLineItem(
                line_number=1,
                description="PVC INOVYN 267RD",
                taric_code="3904100015",
                invoice_value=20700.0,
                duty_amount=0.0,
                currency="EUR",
                origin_country="BE",
                status=ItemStatus.SUCCESS,
                classification_confidence="high",
            )
        ],
        document_bundle=DocumentBundle(
            documents=[
                DocumentRecord(
                    filename="freight_forward.pdf",
                    source_file_id=72,
                    document_type=DocumentType.FREIGHT_INVOICE,
                    role=DocumentRole.SUPPORTING_TRANSPORT,
                )
            ]
        ),
        packet_review_queue=queue,
    )
    _store_job(client, batch_processor, job)

    response = client.get("/batch/packet-review/packet-card-target")

    assert response.status_code == 200
    assert "114 EUR" in response.text
    assert (
        'window.openBatchPacketQueueItem("packet-card-target", 0, '
        '"valuation", "invoice.tax_amount", 72, 1, false)'
        in response.text
    )
    assert (
        "'/batch/packet-review/document/' + encodeURIComponent(fileId)"
        in response.text
    )
    assert "'/batch/packet-review/' + encodeURIComponent(jobId) + '/surface'" in response.text
    assert 'data-packet-queue-row-idx="0"' in response.text
    assert 'data-packet-queue-field="invoice.tax_amount"' in response.text
    assert 'hx-post="/batch/packet-review/packet-card-target/queue-action"' in response.text
    assert "valuation_addition" not in response.text
    assert "Запиши" in response.text


def test_packet_review_fallback_prefers_linked_primary_ocr_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pre-snapshot recovery should target the linked primary document."""

    import app.main as app_main

    job = BatchJob(
        job_id="packet-linked-primary",
        owner_id="owner-linked-primary",
        status=JobStatus.AWAITING_REVIEW,
    )
    monkeypatch.setattr(
        app_main.batch_files,
        "file_ids_for_job",
        lambda job_id, *, owner_id, tenant_id: (18, 22),
    )
    monkeypatch.setattr(
        app_main,
        "get_session_batch_files",
        lambda _owner_id: [
            {"id": 18, "filename": "packing_list.pdf", "is_primary": False},
            {"id": 22, "filename": "commercial_invoice.pdf", "is_primary": True},
        ],
    )

    assert app_main._packet_review_fallback_document_file_id(job) == 22


def test_packet_review_surface_action_uses_full_page_navigation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Opening the review workspace must not swap a full page into its summary."""

    from app.pages.batch import fasthtml_routes as review_routes

    job = BatchJob(job_id="packet-surface-navigation", status=JobStatus.AWAITING_REVIEW)
    monkeypatch.setattr(
        review_routes,
        "_packet_review_surface_available",
        lambda _job: True,
    )

    html = to_xml(
        review_routes._packet_review_source_action(
            job,
            fallback_document_file_id=None,
        )
    )

    assert 'href="/batch/packet-review/packet-surface-navigation/surface"' in html
    assert "hx-get=" not in html
    assert "hx-target=" not in html
    assert "hx-swap=" not in html


def test_orphan_packet_action_opens_linked_document_in_place(
    packet_review_client: tuple[TestClient, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pre-snapshot queue card should open its linked source without navigation."""

    import app.main as app_main

    client, batch_processor = packet_review_client
    set_lang("bg")
    monkeypatch.setattr(
        app_main,
        "_packet_review_fallback_document_file_id",
        lambda _job: 72,
        raising=False,
    )
    queue = ReviewQueue(
        items=[
            ReviewQueueItem(
                issue_id="packet-finalization-failure-invoice_build",
                source_type="validation",
                severity="blocking",
                section=PacketReviewIssueSection.OTHER,
                title="Affected field or row",
                message="Review the affected field or row.",
                field_keys=["packet.finalization.invoice_build"],
            )
        ],
        blocking_count=1,
    )
    job = BatchJob(
        job_id="packet-orphan-action",
        status=JobStatus.AWAITING_REVIEW,
        packet_finalization=PacketFinalizationProgress(
            status=PacketFinalizationStatus.FAILED,
            safe_message="Packet review requires attention.",
        ),
        packet_review_summary=_summary(PacketReviewStatus.BLOCKED, []),
        packet_review_queue=queue,
    )
    _store_job(client, batch_processor, job)

    response = client.get("/batch/status/packet-orphan-action")

    assert response.status_code == 200
    assert t("batch.review_issue_line_extraction_consequence") in response.text
    assert t("batch.packet_queue_open_document") in response.text
    assert 'href="/batch/ocr/review/72' not in response.text
    assert 'hx-get="/batch/packet-review/document/72?page=1"' in response.text
    assert 'hx-target="#detail-panel-container"' in response.text
    assert 'hx-swap="outerHTML"' in response.text
    assert 'hx-get="/batch/packet-review/packet-orphan-action/surface"' not in response.text
    assert "documentFileId !== null" in response.text
    assert "Отвори работната повърхност за преглед" in response.text


def test_pre_job_queue_uses_specific_shipper_and_certificate_labels() -> None:
    """The immediate post-OCR gate must not fall back to an unnamed field."""

    set_lang("en")
    job = BatchJob(
        job_id="specific-pre-job-labels",
        status=JobStatus.AWAITING_REVIEW,
        packet_review_summary=_summary(PacketReviewStatus.NEEDS_REVIEW, []),
        packet_review_queue=ReviewQueue(
            items=[
                ReviewQueueItem(
                    issue_id="bundle_conflict:shipper",
                    source_type="validation",
                    severity="review_required",
                    section=PacketReviewIssueSection.PARTIES,
                    title="Conflict",
                    message="Conflicting sources.",
                    field_keys=["party.shipper"],
                ),
                ReviewQueueItem(
                    issue_id="certificate_goods_row_coverage:certificate.pdf",
                    source_type="validation",
                    severity="review_required",
                    section=PacketReviewIssueSection.CERTIFICATES,
                    title="Coverage review",
                    message="Review certificate coverage.",
                    field_keys=["certificate.goods_rows"],
                ),
            ],
            review_required_count=2,
        ),
    )

    html = to_xml(PacketReviewSummaryPanel(job))

    assert "Shipper" in html
    assert "Goods covered by certificate" in html
    assert "Affected field or row" not in html


def test_packet_document_action_returns_session_owned_pdf_side_panel(
    packet_review_client: tuple[TestClient, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The explicit document action should open the cited PDF in the detail side sheet."""

    import app.main as app_main

    client, _batch_processor = packet_review_client
    monkeypatch.setattr(
        app_main,
        "_get_session_batch_file",
        lambda _session_id, file_id: (
            {"id": 72, "filename": "cmr.pdf"} if file_id == 72 else None
        ),
    )

    response = client.get("/batch/packet-review/document/72?page=3")

    assert response.status_code == 200
    assert 'id="detail-panel-container"' in response.text
    assert 'data-packet-document-file-id="72"' in response.text
    assert 'src="/batch/file/72/stream#page=3"' in response.text
    assert 'title="cmr.pdf"' in response.text
    assert 'href="/batch/ocr/review/72"' not in response.text

    missing_response = client.get("/batch/packet-review/document/73")
    assert missing_response.status_code == 404


def test_failed_packet_finalization_keeps_review_actions_without_dead_retry(
    packet_review_client: tuple[TestClient, object],
) -> None:
    """Failed finalization should keep actionable review UI and omit OCR retry."""

    client, batch_processor = packet_review_client
    job = BatchJob(
        job_id="packet-finalization-failed",
        status=JobStatus.AWAITING_REVIEW,
        packet_finalization=PacketFinalizationProgress(
            status=PacketFinalizationStatus.FAILED,
            safe_message="Packet review requires attention.",
        ),
        packet_review_summary=_summary(PacketReviewStatus.NEEDS_REVIEW, []),
    )
    _store_job(client, batch_processor, job)

    response = client.get("/batch/status/packet-finalization-failed")

    assert response.status_code == 200
    assert 'id="packet-review-summary"' in response.text
    assert 'hx-get="/batch/ocr/run"' not in response.text
    assert (
        'hx-get="/batch/packet-review/packet-finalization-failed/surface"'
        not in response.text
    )
    assert "Опитай отново" not in response.text


def test_item_override_persists_resolved_packet_conflict_field(
    packet_review_client: tuple[TestClient, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Saving the detail form should remember packet conflicts resolved inline."""

    client, batch_processor = packet_review_client
    monkeypatch.setattr(batch_processor, "classifier", object(), raising=False)
    monkeypatch.setattr(batch_processor, "valuator", object(), raising=False)
    issue = _issue(
        "value_disagreement:invoice.total_amount",
        PacketReviewIssueSection.TOTALS,
        severity=DocumentValidationSeverity.REVIEW_REQUIRED,
        field_key="invoice.total_amount",
        document="commercial_invoice.pdf",
        page_range=[1],
        message=(
            "value_disagreement: conflicting declaration values were extracted for "
            "invoice.total_amount: commercial_invoice.pdf#pages=1: 20.700,00 EUR; "
            "packing_list.pdf#pages=1: 18 KGS. Selected commercial_invoice evidence "
            "for invoice.total_amount."
        ),
        suggested_action="Confirm the correct invoice total.",
    )
    item = ProcessedLineItem(
        line_number=1,
        description="PVC INOVYN 267RD",
        taric_code="3904100090",
        invoice_value=20700.0,
        duty_amount=0.0,
        currency="EUR",
        origin_country="BE",
        status=ItemStatus.SUCCESS,
        classification_confidence="high",
    )
    job = BatchJob(
        job_id="packet-inline-save",
        status=JobStatus.COMPLETE,
        total_items=1,
        processed_items=1,
        items=[item],
        packet_review_summary=_summary(PacketReviewStatus.NEEDS_REVIEW, [issue]),
    )
    _store_job(client, batch_processor, job)

    response = client.post(
        "/batch/item/packet-inline-save/0/override",
        data={
            "active_tab": "valuation",
            "taric_code": "3904100090",
            "invoice_value": "20700.00",
            "duty_amount": "0",
            "currency": "EUR",
            "origin_country": "BE",
            "resolved_packet_conflict_fields": "invoice.total_amount",
        },
    )

    assert response.status_code == 200
    persisted_job = batch_processor.get_job(
        job.job_id,
        owner_id=job.owner_id,
        tenant_id=job.tenant_id,
    )
    assert persisted_job is not None
    assert persisted_job.items[0].packet_conflict_resolved_fields == ["invoice.total_amount"]
    assert "Разминаване в документите" not in response.text
