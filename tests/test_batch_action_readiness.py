"""Regression coverage for the read-only batch action-readiness projection."""

from __future__ import annotations

from types import SimpleNamespace

from customs_assistant.batch.action_readiness import (
    BatchWorkflowAction,
    Bg415ADownloadAuthorization,
    build_action_readiness,
)
from customs_assistant.batch.document_intelligence.validation import (
    DocumentValidationIssue,
    DocumentValidationReport,
    DocumentValidationSeverity,
)
from customs_assistant.batch.domain_readiness import (
    DomainReadinessState,
    ReadinessDimension,
    ReadinessIssue,
    ReadinessSeverity,
    ReadinessStatus,
    adapt_bg415a,
    build_batch_job_readiness,
    build_readiness_aggregate,
    replace_readiness_states,
)
from customs_assistant.batch.line_set_integrity import (
    LineSetIntegrityReport,
    LineSetIntegrityStatus,
)
from customs_assistant.batch.models import (
    BatchJob,
    DomainReadiness,
    FilingReadiness,
    FilingReadinessStatus,
    ProcessedLineItem,
)

_SHA = "a" * 64


def _job(*, line_count: int = 1) -> BatchJob:
    """Build a minimal current, approved job without provider dependencies."""

    items = [
        ProcessedLineItem(
            line_number=index,
            line_id=f"line-{index}",
            description=f"Synthetic goods {index}",
            taric_code="3901209000",
        )
        for index in range(1, line_count + 1)
    ]
    job = BatchJob(job_id="job-1", owner_id="owner-1", tenant_id="tenant-1", items=items)
    snapshot = SimpleNamespace(
        snapshot_id="snapshot-1",
        content_sha256=_SHA,
        owner_id=job.owner_id,
        packet_id=job.job_id,
    )
    job.packet_snapshot_ledger = SimpleNamespace(
        packet_id=job.job_id,
        owner_id=job.owner_id,
        current_snapshot=snapshot,
        active_approval=SimpleNamespace(snapshot_id=snapshot.snapshot_id, snapshot_sha256=_SHA),
    )
    job.approved_extraction_handoff = SimpleNamespace(
        status="ready",
        snapshot_id=snapshot.snapshot_id,
        snapshot_sha256=_SHA,
        normalized_lines=tuple(SimpleNamespace(line_id=item.line_id) for item in items),
        issues=(),
    )
    job.document_bundle = SimpleNamespace(
        primary_goods_document="invoice.pdf",
        primary_goods_document_id="invoice.pdf",
    )
    job.document_validation_report = DocumentValidationReport()
    job.line_set_integrity = LineSetIntegrityReport(status=LineSetIntegrityStatus.READY)
    return job


def _filing(
    *,
    classification_finality: str = "final",
    classification_required_evidence: tuple[str, ...] = (),
    origin_finality: str = "final",
    valuation_finality: str = "final",
) -> FilingReadiness:
    """Build strict filing readiness while keeping per-domain states inspectable."""

    domains = [
        DomainReadiness(
            domain="classification",
            finality=classification_finality,  # type: ignore[arg-type]
            field_key="classification.confirmation",
            blocking_reasons=["Classification evidence needs review."]
            if classification_finality != "final"
            else [],
            required_evidence=list(classification_required_evidence),
        ),
        DomainReadiness(
            domain="origin",
            finality=origin_finality,  # type: ignore[arg-type]
            field_key="origin.finality",
            blocking_reasons=["Origin evidence needs review."] if origin_finality != "final" else [],
        ),
        DomainReadiness(
            domain="valuation",
            finality=valuation_finality,  # type: ignore[arg-type]
            field_key="valuation.finality",
            blocking_reasons=["Freight details are required."] if valuation_finality != "final" else [],
        ),
        DomainReadiness(domain="regulatory", finality="final", field_key="regulatory.review"),
    ]
    blockers = [domain for domain in domains if domain.blocks_filing]
    return FilingReadiness(
        status=(FilingReadinessStatus.FILING_READY if not blockers else FilingReadinessStatus.NOT_READY_FOR_FILING),
        declaration_ready=not blockers,
        domains=domains,
        blockers=blockers,
        blocking_reasons=[reason for domain in blockers for reason in domain.blocking_reasons],
    )


def _codes(readiness) -> set[str]:
    return {blocker.reason_code for blocker in readiness.blockers}


def _bg415a_readiness(
    *,
    mapping_status: ReadinessStatus = ReadinessStatus.READY,
    xsd_status: ReadinessStatus = ReadinessStatus.READY,
    mapping_issues: tuple[ReadinessIssue, ...] = (),
) -> object:
    """Build a current canonical BG415A readiness aggregate for one test job."""

    return build_readiness_aggregate(
        packet_id="job-1",
        snapshot_id="snapshot-1",
        snapshot_sha256=_SHA,
        states=(
            DomainReadinessState(
                dimension=ReadinessDimension.BG415A_MAPPING,
                status=mapping_status,
                check_version="bg415a_readiness.v1",
                input_snapshot_id="snapshot-1",
                input_snapshot_sha256=_SHA,
                issues=mapping_issues,
            ),
            DomainReadinessState(
                dimension=ReadinessDimension.XSD,
                status=xsd_status,
                check_version="bg415a_xsd.v1",
                input_snapshot_id="snapshot-1",
                input_snapshot_sha256=_SHA,
            ),
        ),
    )


def test_clean_packet_allows_customs_decisions() -> None:
    job = _job()

    readiness = build_action_readiness(job, BatchWorkflowAction.RUN_CUSTOMS_DECISIONS)

    assert readiness.allowed is True
    assert readiness.blockers == []


def test_missing_primary_invoice_blocks_customs_decisions() -> None:
    job = _job()
    job.document_bundle = SimpleNamespace(primary_goods_document=None, primary_goods_document_id=None)

    readiness = build_action_readiness(job, BatchWorkflowAction.RUN_CUSTOMS_DECISIONS)

    assert readiness.allowed is False
    assert "missing_primary_goods_invoice" in _codes(readiness)


def test_unusable_primary_invoice_and_zero_lines_each_block_decisions() -> None:
    job = _job()
    job.document_validation_report = DocumentValidationReport(
        issues=[
            DocumentValidationIssue(
                issue_id="invoice_line_extraction_failed",
                severity=DocumentValidationSeverity.BLOCKING,
                field_key="goods.line_items",
                document="invoice.pdf",
                message="Primary invoice extraction failed.",
            )
        ],
        blocking_issue_count=1,
        can_process=False,
    )

    unreadable = build_action_readiness(job, BatchWorkflowAction.RUN_CUSTOMS_DECISIONS)

    assert unreadable.allowed is False
    assert "invoice_line_extraction_failed" in _codes(unreadable)

    job = _job()
    job.approved_extraction_handoff.normalized_lines = ()
    no_lines = build_action_readiness(job, BatchWorkflowAction.RUN_CUSTOMS_DECISIONS)

    assert no_lines.allowed is False
    assert "pre_decision_no_normalized_goods_lines" in _codes(no_lines)


def test_global_line_set_failure_blocks_customs_decisions() -> None:
    job = _job()
    job.line_set_integrity = LineSetIntegrityReport(status=LineSetIntegrityStatus.BLOCKED)

    readiness = build_action_readiness(job, BatchWorkflowAction.RUN_CUSTOMS_DECISIONS)

    assert readiness.allowed is False
    assert "line_set.blocked" in _codes(readiness)


def test_origin_and_valuation_review_do_not_block_classification() -> None:
    job = _job()
    job.items[0].filing_readiness = _filing(
        origin_finality="requires_review",
        valuation_finality="requires_input",
    )

    decisions = build_action_readiness(job, BatchWorkflowAction.RUN_CUSTOMS_DECISIONS)
    classification = build_action_readiness(
        job,
        BatchWorkflowAction.CONFIRM_CLASSIFICATION,
        line_id="line-1",
    )
    origin = build_action_readiness(job, BatchWorkflowAction.CONFIRM_ORIGIN, line_id="line-1")

    assert decisions.allowed is True
    assert decisions.warnings
    assert classification.allowed is True
    assert origin.allowed is False


def test_unknown_blocking_validation_issue_fails_closed() -> None:
    job = _job()
    job.document_validation_report = DocumentValidationReport(
        issues=[
            DocumentValidationIssue(
                issue_id="unmapped_blocking_contract",
                severity=DocumentValidationSeverity.BLOCKING,
                field_key="packet.unknown",
                message="Synthetic unknown blocker.",
            )
        ],
        blocking_issue_count=1,
        can_process=False,
    )

    readiness = build_action_readiness(job, BatchWorkflowAction.RUN_CUSTOMS_DECISIONS)

    assert readiness.allowed is False
    assert "unmapped_blocking_contract" in _codes(readiness)


def test_unknown_blocking_issue_with_domain_words_still_fails_closed() -> None:
    job = _job()
    job.document_validation_report = DocumentValidationReport(
        issues=[
            DocumentValidationIssue(
                issue_id="origin_goods_identity_unverified",
                severity=DocumentValidationSeverity.BLOCKING,
                field_key="origin.identity",
                message="Synthetic unmapped blocker.",
            )
        ],
        blocking_issue_count=1,
        can_process=False,
    )

    readiness = build_action_readiness(job, BatchWorkflowAction.RUN_CUSTOMS_DECISIONS)

    assert readiness.allowed is False
    assert "origin_goods_identity_unverified" in _codes(readiness)


def test_failed_non_primary_atr_ocr_is_a_warning_when_invoice_goods_are_safe() -> None:
    job = _job()
    job.document_validation_report = DocumentValidationReport(
        issues=[
            DocumentValidationIssue(
                issue_id="ocr_quality:atr.pdf:1",
                severity=DocumentValidationSeverity.BLOCKING,
                field_key="ocr.quality",
                document="atr.pdf",
                message="Supporting A.TR OCR is unusable.",
            )
        ],
        blocking_issue_count=1,
        can_process=False,
    )

    readiness = build_action_readiness(job, BatchWorkflowAction.RUN_CUSTOMS_DECISIONS)

    assert readiness.allowed is True
    assert {warning.reason_code for warning in readiness.warnings} == {"ocr_quality:atr.pdf:1"}


def test_known_valuation_review_issues_do_not_block_customs_decisions() -> None:
    job = _job()
    job.items[0].filing_readiness = _filing(valuation_finality="requires_input")
    job.document_validation_report = DocumentValidationReport(
        issues=[
            DocumentValidationIssue(
                issue_id="valuation_missing_freight",
                severity=DocumentValidationSeverity.BLOCKING,
                field_key="valuation.freight",
                message="Freight needs valuation review.",
            ),
            DocumentValidationIssue(
                issue_id="valuation_missing_insurance",
                severity=DocumentValidationSeverity.BLOCKING,
                field_key="valuation.insurance",
                message="Insurance needs valuation review.",
            ),
            DocumentValidationIssue(
                issue_id="valuation_missing_incoterm",
                severity=DocumentValidationSeverity.BLOCKING,
                field_key="valuation.incoterm",
                message="Incoterm needs valuation review.",
            ),
        ],
        blocking_issue_count=3,
        can_process=False,
    )

    decisions = build_action_readiness(job, BatchWorkflowAction.RUN_CUSTOMS_DECISIONS)
    classification = build_action_readiness(
        job,
        BatchWorkflowAction.CONFIRM_CLASSIFICATION,
        line_id="line-1",
    )
    valuation = build_action_readiness(
        job,
        BatchWorkflowAction.CONFIRM_VALUATION,
        line_id="line-1",
    )

    assert decisions.allowed is True
    assert {
        "valuation_missing_freight",
        "valuation_missing_incoterm",
        "valuation_missing_insurance",
    }.issubset({warning.reason_code for warning in decisions.warnings})
    assert classification.allowed is True
    assert valuation.allowed is False


def test_stale_handoff_blocks_the_relevant_action() -> None:
    job = _job()
    job.approved_extraction_handoff.snapshot_sha256 = "b" * 64

    readiness = build_action_readiness(job, BatchWorkflowAction.RUN_CUSTOMS_DECISIONS)

    assert readiness.allowed is False
    assert "approved_handoff.snapshot_mismatch" in _codes(readiness)


def test_owner_mismatch_blocks_the_relevant_action() -> None:
    job = _job()
    job.packet_snapshot_ledger.owner_id = "another-owner"

    readiness = build_action_readiness(job, BatchWorkflowAction.RUN_CUSTOMS_DECISIONS)

    assert readiness.allowed is False
    assert "approved_handoff.owner_or_packet_mismatch" in _codes(readiness)


def test_line_scoped_classification_blocker_does_not_affect_another_line() -> None:
    job = _job(line_count=2)
    job.items[0].taric_code = None
    job.items[1].filing_readiness = _filing()

    first = build_action_readiness(
        job,
        BatchWorkflowAction.CONFIRM_CLASSIFICATION,
        line_id="line-1",
    )
    second = build_action_readiness(
        job,
        BatchWorkflowAction.CONFIRM_CLASSIFICATION,
        line_id="line-2",
    )

    assert first.allowed is False
    assert second.allowed is True


def test_non_final_classification_readiness_blocks_confirmation() -> None:
    job = _job()
    job.items[0].filing_readiness = _filing(classification_finality="requires_review")

    readiness = build_action_readiness(
        job,
        BatchWorkflowAction.CONFIRM_CLASSIFICATION,
        line_id="line-1",
    )

    assert readiness.allowed is False
    assert "classification.not_ready" in _codes(readiness)


def test_final_classification_with_required_evidence_blocks_confirmation() -> None:
    job = _job()
    job.items[0].filing_readiness = _filing(
        classification_required_evidence=("classification_evidence",),
    )

    readiness = build_action_readiness(
        job,
        BatchWorkflowAction.CONFIRM_CLASSIFICATION,
        line_id="line-1",
    )

    assert readiness.allowed is False
    assert "classification.not_ready" in _codes(readiness)


def test_missing_classification_domain_blocks_confirmation() -> None:
    job = _job()
    job.items[0].filing_readiness = FilingReadiness(
        status=FilingReadinessStatus.FILING_READY,
        declaration_ready=True,
        domains=[],
    )

    readiness = build_action_readiness(
        job,
        BatchWorkflowAction.CONFIRM_CLASSIFICATION,
        line_id="line-1",
    )

    assert readiness.allowed is False
    assert "classification.not_checked" in _codes(readiness)


def test_declaration_approval_delegates_to_existing_completeness_resolution() -> None:
    job = _job()
    job.declaration_completeness_resolution = SimpleNamespace(
        can_approve=False,
        blockers=[
            SimpleNamespace(
                field_key="declaration.customs_office",
                reason="Customs office is required.",
                line_id=None,
                follow_up_question="Select a customs office.",
            )
        ],
    )

    readiness = build_action_readiness(job, BatchWorkflowAction.APPROVE_FOR_DECLARATION)

    assert readiness.allowed is False
    assert "declaration.customs_office" in _codes(readiness)


def test_bg415a_snapshot_and_download_use_separate_guards() -> None:
    job = _job()
    job.domain_readiness = _bg415a_readiness()

    create = build_action_readiness(job, BatchWorkflowAction.CREATE_BG415A_SNAPSHOT)
    download = build_action_readiness(job, BatchWorkflowAction.DOWNLOAD_BG415A_DRAFT)

    authorization = Bg415ADownloadAuthorization(
        declaration_snapshot_id="declaration-snapshot-1",
        declaration_snapshot_sha256="b" * 64,
        packet_snapshot_id="snapshot-1",
        packet_snapshot_sha256=_SHA,
        owner_id=job.owner_id,
        tenant_id=job.tenant_id,
        actor_id="reviewer-1",
        declaration_approval_id="declaration-approval-1",
        declaration_approval_snapshot_id="declaration-snapshot-1",
        declaration_approval_snapshot_sha256="b" * 64,
        acknowledgement_id="acknowledgement-1",
        acknowledgement_snapshot_id="declaration-snapshot-1",
        acknowledgement_snapshot_sha256="b" * 64,
    )
    authorized_download = build_action_readiness(
        job,
        BatchWorkflowAction.DOWNLOAD_BG415A_DRAFT,
        actor_id="reviewer-1",
        bg415a_download_authorization=authorization,
    )

    assert create.allowed is True
    assert download.allowed is False
    assert "bg415a.approved_snapshot_acknowledgement_not_checked" in _codes(download)
    assert authorized_download.allowed is True


def test_bg415a_snapshot_creation_requires_current_canonical_readiness() -> None:
    job = _job()
    missing = build_action_readiness(job, BatchWorkflowAction.CREATE_BG415A_SNAPSHOT)
    issue = ReadinessIssue(
        issue_id="bg415a_readiness_missing_lodging_office",
        dimension=ReadinessDimension.BG415A_MAPPING,
        severity=ReadinessSeverity.BLOCKING,
        reason="Lodging office is required.",
        affected_field_ids=("declaration.lodging_office",),
    )
    job.domain_readiness = _bg415a_readiness(
        mapping_status=ReadinessStatus.BLOCKED,
        mapping_issues=(issue,),
    )

    readiness = build_action_readiness(job, BatchWorkflowAction.CREATE_BG415A_SNAPSHOT)

    assert missing.allowed is False
    assert "bg415a.domain_readiness_not_checked" in _codes(missing)
    assert readiness.allowed is False
    assert "bg415a_readiness_missing_lodging_office" in _codes(readiness)


def test_bg415a_snapshot_accepts_canonical_readiness_derived_for_a_normal_job() -> None:
    job = _job()
    snapshot = job.packet_snapshot_ledger.current_snapshot
    base = build_batch_job_readiness(job, snapshot)
    canonical = replace_readiness_states(
        base,
        adapt_bg415a(
            SimpleNamespace(status="ready_for_draft_export", issues=()),
            snapshot_id=snapshot.snapshot_id,
            snapshot_sha256=snapshot.content_sha256,
            xsd_validation=SimpleNamespace(valid=True, errors=()),
        ),
    )

    readiness = build_action_readiness(
        job,
        BatchWorkflowAction.CREATE_BG415A_SNAPSHOT,
        readiness_aggregate=canonical,
    )

    assert readiness.allowed is True


def test_projection_is_deterministic() -> None:
    job = _job()
    job.document_validation_report = DocumentValidationReport(
        issues=[
            DocumentValidationIssue(
                issue_id="origin_country_mismatch",
                severity=DocumentValidationSeverity.BLOCKING,
                field_key="country.origin_country",
                message="Synthetic origin warning.",
            ),
            DocumentValidationIssue(
                issue_id="valuation_missing_freight",
                severity=DocumentValidationSeverity.BLOCKING,
                field_key="valuation.freight",
                message="Synthetic valuation warning.",
            ),
        ],
        blocking_issue_count=2,
        can_process=False,
    )

    first = build_action_readiness(job, BatchWorkflowAction.RUN_CUSTOMS_DECISIONS)
    second = build_action_readiness(job, BatchWorkflowAction.RUN_CUSTOMS_DECISIONS)

    assert first.model_dump_json() == second.model_dump_json()
