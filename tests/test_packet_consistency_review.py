"""Tests for packet-level consistency review models."""

from __future__ import annotations

import json
import logging

import pytest
from pydantic import ValidationError

from customs_assistant.batch.document_intelligence import (
    DeclarationFact,
    DeclarationFactCategory,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentRecord,
    DocumentRole,
    DocumentType,
)
from customs_assistant.batch.document_intelligence.packet_consistency import (
    PacketCheckStatus,
    PacketCheckReason,
    PacketCheckOutcome,
    PacketConsistencyIssue,
    PacketConsistencyIssueStatus,
    PacketConsistencyIssueType,
    PacketConsistencyReport,
    PacketConsistencyReviewer,
    PacketConsistencySeverity,
    PacketConsistencySourceReference,
    PacketConsistencyStatus,
    SemanticPacketReviewer,
    merge_packet_consistency_reports,
    review_packet_consistency,
    _normalize_country,
)
from customs_assistant.batch.document_intelligence.review_queue import build_review_queue
from customs_assistant.batch.document_intelligence.validation import DocumentValidationEngine
from customs_assistant.core.config import CustomsConfig, reset_config, set_config
from customs_assistant.core.mock_llm_provider import MockLLMProvider
from customs_assistant.core.models import EvidenceFact, EvidenceProvenance
from customs_assistant.observability.document_ai import PACKET_CONSISTENCY_REVIEW_COMPLETED
from tests.fixtures.golden_packet_fixtures import build_happy_path_golden_packet


def test_packet_consistency_issue_json_round_trip() -> None:
    """Packet consistency issues preserve review evidence through JSON."""

    issue = PacketConsistencyIssue(
        issue_id="value_mismatch:invoice_total:ci.pdf:packing.pdf",
        severity=PacketConsistencySeverity.REVIEW_REQUIRED,
        issue_type=PacketConsistencyIssueType.VALUE_MISMATCH,
        field_keys=["invoice.total_amount", "goods.line_value"],
        affected_documents=["ci.pdf", "packing.pdf"],
        affected_lines=["line-1"],
        source_references=[
            PacketConsistencySourceReference(
                source_document="ci.pdf",
                page_range=[1],
                field_key="invoice.total_amount",
                line_id="line-1",
            )
        ],
        evidence_snippets=["Invoice total 120.00 EUR", "Line values sum to 100.00 EUR"],
        explanation="Invoice total does not reconcile with extracted line values.",
        suggested_action="Review invoice totals and line values before declaration preparation.",
    )

    rehydrated = PacketConsistencyIssue.model_validate_json(issue.model_dump_json())

    assert rehydrated == issue
    assert rehydrated.status == PacketConsistencyIssueStatus.OPEN
    assert rehydrated.issue_id == "value_mismatch:invoice_total:ci.pdf:packing.pdf"


def test_packet_consistency_report_json_round_trip() -> None:
    """Packet consistency reports are serializable stable contracts."""

    report = PacketConsistencyReport(
        status=PacketConsistencyStatus.NEEDS_REVIEW,
        issues=[
            PacketConsistencyIssue(
                issue_id="missing_document:packing_list",
                severity=PacketConsistencySeverity.BLOCKING,
                issue_type=PacketConsistencyIssueType.MISSING_DOCUMENT,
                affected_documents=["packet"],
                explanation="Packing list is missing from the reviewed packet.",
                suggested_action="Request or upload the packing list before completing review.",
            )
        ],
    )

    rehydrated = PacketConsistencyReport.model_validate_json(report.model_dump_json())

    assert rehydrated == report
    assert rehydrated.issues[0].severity == PacketConsistencySeverity.BLOCKING


def test_packet_consistency_invalid_issue_type_fails() -> None:
    """Unknown issue types should fail instead of becoming unstable strings."""

    with pytest.raises(ValidationError):
        PacketConsistencyIssue(
            issue_id="invalid:type",
            severity=PacketConsistencySeverity.REVIEW_REQUIRED,
            issue_type="not_a_packet_issue",
            explanation="This issue type should not validate.",
        )


def test_packet_consistency_empty_report_is_valid() -> None:
    """An empty packet consistency report represents checks not yet run."""

    report = PacketConsistencyReport()

    assert report.status == PacketConsistencyStatus.NOT_CHECKED
    assert report.issues == []
    assert PacketConsistencyReport.model_validate_json(report.model_dump_json()) == report


def test_packet_consistency_issue_type_vocabulary_covers_foundation_cases() -> None:
    """The issue vocabulary covers deterministic and semantic consistency cases."""

    assert {issue_type.value for issue_type in PacketConsistencyIssueType} >= {
        "missing_document",
        "field_mismatch",
        "line_item_mismatch",
        "origin_mismatch",
        "value_mismatch",
        "weight_mismatch",
        "weight_scope_mismatch",
        "weight_source_gap",
        "party_mismatch",
        "incoterm_mismatch",
        "semantic_goods_conflict",
        "classification_evidence_gap",
        "origin_proof_limitation",
        "single_source",
    }


def test_merge_packet_consistency_reports_dedupes_semantic_issue_ids() -> None:
    """Merged reports preserve deterministic issues and skip duplicate semantic IDs."""

    deterministic = PacketConsistencyReport(
        status=PacketConsistencyStatus.NEEDS_REVIEW,
        issues=[
            PacketConsistencyIssue(
                issue_id="origin_mismatch:country_origin",
                severity=PacketConsistencySeverity.REVIEW_REQUIRED,
                issue_type=PacketConsistencyIssueType.ORIGIN_MISMATCH,
                field_keys=["country.origin_country"],
                affected_documents=["synthetic_invoice.pdf"],
                evidence_snippets=["Invoice origin DE"],
                explanation="Origin differs.",
                suggested_action="Review origin evidence.",
            )
        ],
    )
    semantic = PacketConsistencyReport(
        status=PacketConsistencyStatus.NEEDS_REVIEW,
        issues=[
            _semantic_goods_conflict_issue(),
            _semantic_goods_conflict_issue(),
        ],
    )

    merged = merge_packet_consistency_reports(deterministic, semantic)

    assert merged.status == PacketConsistencyStatus.NEEDS_REVIEW
    assert [issue.issue_id for issue in merged.issues] == [
        "origin_mismatch:country_origin",
        "semantic_goods_conflict:finished_good_vs_bom_components",
    ]


@pytest.mark.asyncio
async def test_packet_consistency_workflow_semantic_disabled_by_default() -> None:
    """Default workflow runs deterministic review without calling semantic review."""

    bundle = _happy_bundle_copy()
    bundle.declaration_facts.alternatives.append(
        _fact(
            "origin.claimed_origin",
            DeclarationFactCategory.COUNTRY,
            "TR",
            "synthetic_certificate_of_origin.pdf",
        )
    )
    reviewer = _SemanticReviewerSpy(PacketConsistencyReport())
    set_config(CustomsConfig(semantic_packet_reviewer_enabled=False))
    try:
        report = await review_packet_consistency(
            bundle,
            semantic_reviewer=reviewer,
        )
    finally:
        reset_config()

    assert reviewer.called is False
    assert [issue.issue_id for issue in report.issues] == [
        "origin_mismatch:country_origin"
    ]


@pytest.mark.asyncio
async def test_packet_consistency_workflow_calls_enabled_semantic_reviewer() -> None:
    """Enabled workflow appends semantic review issues to deterministic results."""

    reviewer = _SemanticReviewerSpy(
        PacketConsistencyReport(
            status=PacketConsistencyStatus.NEEDS_REVIEW,
            issues=[_semantic_goods_conflict_issue()],
        )
    )
    set_config(CustomsConfig(semantic_packet_reviewer_enabled=True))
    try:
        report = await review_packet_consistency(
            _semantic_conflict_bundle(),
            semantic_reviewer=reviewer,
        )
    finally:
        reset_config()

    assert reviewer.called is True
    assert [issue.issue_id for issue in report.issues] == [
        "semantic_goods_conflict:finished_good_vs_bom_components"
    ]


@pytest.mark.asyncio
async def test_packet_consistency_workflow_merges_deterministic_and_semantic_issues() -> None:
    """Deterministic origin mismatch and semantic goods conflict both surface."""

    bundle = _semantic_conflict_bundle()
    bundle.declaration_facts.alternatives.append(
        _fact(
            "origin.claimed_origin",
            DeclarationFactCategory.COUNTRY,
            "TR",
            "synthetic_certificate_of_origin.pdf",
        )
    )
    reviewer = _SemanticReviewerSpy(
        PacketConsistencyReport(
            status=PacketConsistencyStatus.NEEDS_REVIEW,
            issues=[_semantic_goods_conflict_issue()],
        )
    )
    set_config(CustomsConfig(semantic_packet_reviewer_enabled=True))
    try:
        report = await review_packet_consistency(bundle, semantic_reviewer=reviewer)
    finally:
        reset_config()

    assert [issue.issue_id for issue in report.issues] == [
        "origin_mismatch:country_origin",
        "semantic_goods_conflict:finished_good_vs_bom_components",
    ]


@pytest.mark.asyncio
async def test_packet_consistency_workflow_emits_final_merged_semantic_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Enabled semantic workflow emits a final semantic-inclusive count event."""

    emitted: list[dict[str, object]] = []

    def fake_emit_event(event_name: str, **kwargs: object) -> None:
        emitted.append({"event_name": event_name, **kwargs})

    monkeypatch.setattr(
        "customs_assistant.observability.document_ai.emit_event",
        fake_emit_event,
    )
    bundle = _semantic_conflict_bundle()
    bundle.declaration_facts.alternatives.append(
        _fact(
            "origin.claimed_origin",
            DeclarationFactCategory.COUNTRY,
            "TR",
            "synthetic_certificate_of_origin.pdf",
        )
    )
    reviewer = _SemanticReviewerSpy(
        PacketConsistencyReport(
            status=PacketConsistencyStatus.NEEDS_REVIEW,
            issues=[_semantic_goods_conflict_issue()],
        )
    )
    set_config(CustomsConfig(semantic_packet_reviewer_enabled=True))
    try:
        report = await review_packet_consistency(bundle, semantic_reviewer=reviewer)
    finally:
        reset_config()

    assert len(report.issues) == 2
    consistency_events = [
        event
        for event in emitted
        if event["event_name"] == PACKET_CONSISTENCY_REVIEW_COMPLETED
    ]
    assert len(consistency_events) == 2
    final_metadata = consistency_events[-1]["metadata"]
    assert final_metadata["review_stage"] == "merged"
    assert final_metadata["semantic_enabled"] is True
    assert final_metadata["semantic_issue_count"] == 1
    assert final_metadata["issue_count"] == 2
    assert final_metadata["review_issue_count"] == 2
    assert final_metadata["issue_type_counts"] == (
        "origin_mismatch=1,semantic_goods_conflict=1"
    )


@pytest.mark.asyncio
async def test_semantic_packet_issue_flows_to_validation_and_review_queue() -> None:
    """Merged semantic issues enter validation and packet review queue paths."""

    reviewer = _SemanticReviewerSpy(
        PacketConsistencyReport(
            status=PacketConsistencyStatus.NEEDS_REVIEW,
            issues=[_semantic_goods_conflict_issue()],
        )
    )
    set_config(CustomsConfig(semantic_packet_reviewer_enabled=True))
    try:
        bundle = _semantic_conflict_bundle()
        consistency_report = await review_packet_consistency(
            bundle,
            semantic_reviewer=reviewer,
        )
    finally:
        reset_config()

    validation_report = DocumentValidationEngine().validate(
        bundle,
        packet_consistency_report=consistency_report,
    )
    queue = build_review_queue(validation_report)

    assert "packet_consistency:semantic_goods_conflict:finished_good_vs_bom_components" in [
        issue.issue_id for issue in validation_report.issues
    ]
    assert queue.items[0].issue_id == (
        "packet_consistency:semantic_goods_conflict:finished_good_vs_bom_components"
    )
    assert queue.items[0].source_type == "packet_consistency"
    assert queue.items[0].suggested_action == (
        "Confirm whether the shipment is finished goods or components."
    )


@pytest.mark.asyncio
async def test_semantic_packet_reviewer_maps_mock_goods_conflict_issue() -> None:
    """Mock LLM semantic goods conflict maps to PacketConsistencyReport."""

    bundle = _semantic_conflict_bundle()

    report = await SemanticPacketReviewer(
        llm_provider=MockLLMProvider(),
        enabled=True,
    ).review(bundle=bundle)

    assert report.status == PacketConsistencyStatus.NEEDS_REVIEW
    assert [issue.issue_id for issue in report.issues] == [
        "semantic_goods_conflict:finished_good_vs_bom_components"
    ]
    issue = report.issues[0]
    assert issue.issue_type == PacketConsistencyIssueType.SEMANTIC_GOODS_CONFLICT
    assert issue.severity == PacketConsistencySeverity.REVIEW_REQUIRED
    assert issue.affected_documents == [
        "synthetic_bill_of_materials.pdf",
        "synthetic_invoice.pdf",
    ]
    assert issue.affected_lines == ["goods-001"]
    assert "finished good" in issue.explanation
    _assert_reviewable_issue(issue)


@pytest.mark.asyncio
async def test_semantic_timeout_survives_merge_when_deterministic_review_has_no_fields() -> None:
    """A failed semantic check remains visible when the packet has no facts."""

    class _TimeoutReviewer:
        async def review(self, **kwargs: object) -> PacketConsistencyReport:
            raise TimeoutError("synthetic timeout")

    set_config(CustomsConfig(semantic_packet_reviewer_enabled=True))
    try:
        report = await review_packet_consistency(
            DocumentBundle(), semantic_reviewer=_TimeoutReviewer()
        )
    finally:
        reset_config()

    assert report.status is PacketConsistencyStatus.NOT_CHECKED
    assert report.check_outcomes["semantic"].status is PacketCheckStatus.NOT_CHECKED
    assert report.check_outcomes["semantic"].reason is PacketCheckReason.FAILED


@pytest.mark.asyncio
async def test_semantic_packet_reviewer_no_contradiction_returns_empty_report() -> None:
    """Valid empty semantic JSON means no semantic contradictions were found."""

    report = await SemanticPacketReviewer(
        llm_provider=MockLLMProvider(),
        enabled=True,
    ).review(bundle=_happy_bundle_copy())

    assert report.status == PacketConsistencyStatus.READY
    assert report.issues == []


@pytest.mark.parametrize(
    ("response", "log_fragment"),
    [
        ("", "empty JSON"),
        ("not-json", "invalid JSON"),
    ],
)
@pytest.mark.asyncio
async def test_semantic_packet_reviewer_bad_json_logs_warning_without_crashing(
    response: str,
    log_fragment: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Invalid or empty semantic reviewer JSON does not crash packet review."""

    provider = _RecordingProvider(response)
    caplog.set_level(
        logging.WARNING,
        logger="customs_assistant.batch.document_intelligence.packet_consistency",
    )

    report = await SemanticPacketReviewer(
        llm_provider=provider,
        enabled=True,
    ).review(bundle=_semantic_conflict_bundle())

    assert report.status == PacketConsistencyStatus.NOT_CHECKED
    assert report.issues == []
    assert log_fragment in caplog.text
    if response:
        assert response not in caplog.text


@pytest.mark.asyncio
async def test_semantic_packet_reviewer_config_disable_skips_llm_call() -> None:
    """Configuration can disable semantic review without touching validation."""

    provider = _RecordingProvider(_semantic_conflict_response())
    set_config(CustomsConfig(semantic_packet_reviewer_enabled=False))
    try:
        report = await SemanticPacketReviewer(llm_provider=provider).review(
            bundle=_semantic_conflict_bundle()
        )
    finally:
        reset_config()

    assert report.status == PacketConsistencyStatus.NOT_CHECKED
    assert report.issues == []
    assert provider.calls == []
    assert report.check_outcomes["semantic"].status == PacketCheckStatus.NOT_CHECKED
    assert report.check_outcomes["semantic"].reason == PacketCheckReason.DISABLED


@pytest.mark.asyncio
async def test_semantic_empty_success_and_timeout_have_distinct_outcomes() -> None:
    """Successful no-issue review differs from a semantic request failure."""

    class _FailingProvider:
        async def generate(self, **kwargs: object) -> str:
            raise TimeoutError("synthetic timeout")

    successful = await SemanticPacketReviewer(
        llm_provider=_RecordingProvider('{"issues": []}'), enabled=True
    ).review(bundle=_semantic_conflict_bundle())
    failed = await SemanticPacketReviewer(
        llm_provider=_FailingProvider(), enabled=True
    ).review(bundle=_semantic_conflict_bundle())

    assert successful.issues == []
    assert successful.check_outcomes["semantic"].status == PacketCheckStatus.COMPLETED
    assert failed.issues == []
    assert failed.check_outcomes["semantic"].status == PacketCheckStatus.NOT_CHECKED
    assert failed.check_outcomes["semantic"].reason == PacketCheckReason.FAILED


@pytest.mark.asyncio
async def test_semantic_packet_reviewer_prompt_uses_structured_facts_only() -> None:
    """Prompt excludes full OCR text and carries only structured facts/excerpts."""

    provider = _RecordingProvider(json.dumps({"issues": []}))
    bundle = _semantic_conflict_bundle()
    raw_full_ocr_text = (
        "RAW_FULL_OCR_TEXT_BEGIN "
        + (
            "Acme Imports Ltd invoice INV-2026-000123 "
            "123 Main Street Sofia IBAN DE89370400440532013000 "
            "50000 EUR private invoice wording and table content "
            * 20
        )
        + " RAW_FULL_OCR_TEXT_END"
    )
    line = bundle.declaration_facts.goods.lines[0]
    assert line.description is not None
    line.description.anchors[0].excerpt = raw_full_ocr_text

    report = await SemanticPacketReviewer(
        llm_provider=provider,
        enabled=True,
    ).review(bundle=bundle)

    prompt = str(provider.calls[0]["prompt"])
    assert report.status == PacketConsistencyStatus.READY
    assert "Do not classify tariff codes" in prompt
    assert "Return JSON issues only" in prompt
    assert "raw OCR/PDF text" in prompt
    assert "Finished electric control module" in prompt
    assert "Loose resistors and capacitors" in prompt
    assert raw_full_ocr_text not in prompt
    assert "RAW_FULL_OCR_TEXT_BEGIN" not in prompt
    assert "RAW_FULL_OCR_TEXT_END" not in prompt
    assert "Acme Imports" not in prompt
    assert "INV-2026-000123" not in prompt
    assert "Main Street" not in prompt
    assert "DE89370400440532013000" not in prompt
    assert "50000 EUR" not in prompt


def test_packet_consistency_reviewer_matching_packet_has_no_review_issues() -> None:
    """Matching synthetic packet facts should not create review or blocking issues."""

    bundle = build_happy_path_golden_packet().document_bundle

    report = PacketConsistencyReviewer().review(bundle)

    assert report.status in {
        PacketConsistencyStatus.READY,
        PacketConsistencyStatus.NOT_CHECKED,
    }
    assert not any(
        issue.severity
        in {
            PacketConsistencySeverity.REVIEW_REQUIRED,
            PacketConsistencySeverity.BLOCKING,
        }
        for issue in report.issues
    )


def test_packet_consistency_reviewer_flags_invoice_total_mismatch() -> None:
    """Invoice total mismatch against line values creates a value issue."""

    bundle = _happy_bundle_copy()
    assert bundle.declaration_facts.invoice.total_amount is not None
    bundle.declaration_facts.invoice.total_amount.value = "2200.00"

    report = PacketConsistencyReviewer().review(bundle)

    assert report.status == PacketConsistencyStatus.NEEDS_REVIEW
    assert [issue.issue_id for issue in report.issues] == [
        "value_mismatch:invoice_total_vs_line_sum"
    ]
    issue = report.issues[0]
    assert issue.issue_type == PacketConsistencyIssueType.VALUE_MISMATCH
    assert issue.field_keys == ["invoice.total_amount", "goods.line.value"]
    _assert_reviewable_issue(issue)


def test_source_linked_credit_reconciles_invoice_total_and_is_retained_for_audit() -> None:
    """A supported credit explains the exact subtotal-to-total difference."""

    from customs_assistant.batch.document_intelligence import (
        DeclarationAmountRecord,
        DeclarationAmountSemanticLevel,
    )

    bundle = _happy_bundle_copy()
    first, second = bundle.declaration_facts.goods.lines
    first.value.value = "100.00 EUR"
    second.value.value = "200.00 EUR"
    bundle.declaration_facts.invoice.goods_value.value = "300.00 EUR"
    bundle.declaration_facts.invoice.total_amount.value = "281.20 EUR"
    credit = _fact(
        "invoice.credit_amount",
        DeclarationFactCategory.INVOICE,
        "18.80 EUR",
        "synthetic_credit_note.pdf",
    )
    bundle.declaration_facts.invoice.amount_records.append(
        DeclarationAmountRecord(
            record_id="credit-note-adjustment-18-80",
            semantic_level=DeclarationAmountSemanticLevel.ADJUSTMENT,
            amount=credit,
        )
    )
    bundle.documents.append(
        DocumentRecord(
            filename="synthetic_credit_note.pdf",
            document_type=DocumentType.CREDIT_NOTE,
            role=DocumentRole.SUPPORTING_VALUATION,
            confidence=0.99,
        )
    )

    report = PacketConsistencyReviewer().review(bundle)

    assert "value_mismatch:invoice_total_vs_line_sum" not in {
        issue.issue_id for issue in report.issues
    }
    reconciliation = _issue_by_id(report, "value_reconciled:invoice_total_after_credit")
    assert reconciliation.materiality.value == "informational"
    assert reconciliation.supporting_issue_ids == ["credit-note-adjustment-18-80"]
    assert any(
        source.source_document == "synthetic_credit_note.pdf"
        for source in reconciliation.source_references
    )
    assert "18.80 EUR" in reconciliation.explanation


def test_credit_without_source_evidence_does_not_waive_invoice_total_conflict() -> None:
    """An unsupported credit amount cannot explain a goods-total difference."""

    from customs_assistant.batch.document_intelligence import (
        DeclarationAmountRecord,
        DeclarationAmountSemanticLevel,
    )

    bundle = _happy_bundle_copy()
    first, second = bundle.declaration_facts.goods.lines
    first.value.value = "100.00 EUR"
    second.value.value = "200.00 EUR"
    bundle.declaration_facts.invoice.goods_value.value = "300.00 EUR"
    bundle.declaration_facts.invoice.total_amount.value = "281.20 EUR"
    unsupported_credit = _fact(
        "invoice.credit_amount",
        DeclarationFactCategory.INVOICE,
        "18.80 EUR",
        "",
    )
    unsupported_credit.anchors = []
    bundle.declaration_facts.invoice.amount_records.append(
        DeclarationAmountRecord(
            record_id="unsupported-credit-18-80",
            semantic_level=DeclarationAmountSemanticLevel.ADJUSTMENT,
            amount=unsupported_credit,
        )
    )

    report = PacketConsistencyReviewer().review(bundle)

    assert "value_mismatch:invoice_total_vs_line_sum" in {
        issue.issue_id for issue in report.issues
    }
    assert "value_reconciled:invoice_total_after_credit" not in {
        issue.issue_id for issue in report.issues
    }


def test_packet_consistency_reviewer_flags_invoice_vs_packing_weight_mismatch() -> None:
    """Invoice and packing mass facts with different values create a weight issue."""

    bundle = _happy_bundle_copy()
    bundle.declaration_facts.packages.gross_weight = _fact(
        "package.gross_weight",
        DeclarationFactCategory.PACKAGE,
        "1500 kg",
        "synthetic_invoice.pdf",
    )
    bundle.declaration_facts.alternatives.append(
        _fact(
            "package.gross_weight",
            DeclarationFactCategory.PACKAGE,
            "1400 kg",
            "synthetic_packing_list.pdf",
        )
    )

    report = PacketConsistencyReviewer().review(bundle)

    assert [issue.issue_id for issue in report.issues] == ["weight_mismatch:gross_weight"]
    issue = report.issues[0]
    assert issue.issue_type == PacketConsistencyIssueType.WEIGHT_MISMATCH
    assert issue.affected_documents == [
        "synthetic_invoice.pdf",
        "synthetic_packing_list.pdf",
    ]
    _assert_reviewable_issue(issue)


def test_packet_consistency_reviewer_flags_origin_mismatch() -> None:
    """Invoice and origin-proof country disagreement creates an origin issue."""

    bundle = _happy_bundle_copy()
    bundle.declaration_facts.alternatives.append(
        _fact(
            "origin.claimed_origin",
            DeclarationFactCategory.COUNTRY,
            "TR",
            "synthetic_certificate_of_origin.pdf",
        )
    )

    report = PacketConsistencyReviewer().review(bundle)

    assert [issue.issue_id for issue in report.issues] == ["origin_mismatch:country_origin"]
    issue = report.issues[0]
    assert issue.issue_type == PacketConsistencyIssueType.ORIGIN_MISMATCH
    assert issue.severity == PacketConsistencySeverity.REVIEW_REQUIRED
    assert issue.affected_documents == [
        "synthetic_certificate_of_origin.pdf",
        "synthetic_invoice.pdf",
    ]
    _assert_reviewable_issue(issue)


def test_packet_consistency_reviewer_flags_atr_only_origin_proof_limitation() -> None:
    """A.TR movement evidence alone requires review when product origin is needed."""

    bundle = _happy_bundle_copy()
    _append_atr_document(bundle)

    report = PacketConsistencyReviewer().review(bundle)

    assert report.status == PacketConsistencyStatus.NEEDS_REVIEW
    assert "origin_proof_limitation:atr_without_origin_proof" in [
        issue.issue_id for issue in report.issues
    ]
    issue = _issue_by_id(report, "origin_proof_limitation:atr_without_origin_proof")
    assert issue.issue_type == PacketConsistencyIssueType.ORIGIN_PROOF_LIMITATION
    assert issue.severity == PacketConsistencySeverity.REVIEW_REQUIRED
    assert "synthetic_atr.pdf" in issue.affected_documents
    assert "synthetic_invoice.pdf" in issue.affected_documents
    assert "movement/free-circulation evidence" in issue.explanation
    assert "limitations for product-origin proof" in issue.explanation
    assert "Confirm product origin separately" in issue.suggested_action
    _assert_reviewable_issue(issue)


def test_packet_consistency_reviewer_allows_atr_with_certificate_of_origin() -> None:
    """Independent origin proof prevents A.TR-only limitation from blocking review."""

    bundle = _happy_bundle_copy()
    _append_atr_document(bundle, atr_claimed_origin_country="TR")
    _append_certificate_of_origin_document(bundle, origin_country="DE")

    report = PacketConsistencyReviewer().review(bundle)

    assert all(
        issue.severity is not PacketConsistencySeverity.BLOCKING
        for issue in report.issues
    )
    assert "origin_proof_limitation:atr_without_origin_proof" not in [
        issue.issue_id for issue in report.issues
    ]
    assert "origin_mismatch:atr_origin_context" not in [
        issue.issue_id for issue in report.issues
    ]


def test_packet_consistency_reviewer_does_not_treat_atr_context_as_product_origin() -> None:
    """A.TR dispatch/free-circulation context is not conflicting product-origin proof."""

    bundle = _happy_bundle_copy()
    _append_atr_document(bundle, atr_claimed_origin_country="TR")

    report = PacketConsistencyReviewer().review(bundle)

    assert "origin_mismatch:atr_origin_context" not in [
        issue.issue_id for issue in report.issues
    ]
    issue = _issue_by_id(report, "origin_proof_limitation:atr_without_origin_proof")
    assert issue.issue_type == PacketConsistencyIssueType.ORIGIN_PROOF_LIMITATION
    assert issue.severity == PacketConsistencySeverity.REVIEW_REQUIRED
    _assert_reviewable_issue(issue)


def test_packet_consistency_reviewer_does_not_compare_seller_with_shipper() -> None:
    """A different transport party is not a seller conflict."""

    bundle = _happy_bundle_copy()
    bundle.declaration_facts.parties.shipper = _fact(
        "party.shipper",
        DeclarationFactCategory.PARTY,
        "Synthetic Logistics Ltd.",
        "synthetic_bill_of_lading.pdf",
    )

    report = PacketConsistencyReviewer().review(bundle)

    assert not any(issue.issue_type == PacketConsistencyIssueType.PARTY_MISMATCH for issue in report.issues)


def test_same_role_party_name_variants_do_not_create_false_mismatch() -> None:
    """Suffixes and fuller legal names for the same role should reconcile."""

    bundle = _happy_bundle_copy()
    bundle.declaration_facts.parties.seller.value = "HUZUR PLASTIK SANAYI VE TICARET LIMITED SIRKETI"
    bundle.declaration_facts.alternatives.append(_fact(
        "party.seller",
        DeclarationFactCategory.PARTY,
        "HUZUR PLASTIK LTD.",
        "synthetic_packing_list.pdf",
    ))

    report = PacketConsistencyReviewer().review(bundle)

    assert "party_mismatch:seller" not in {
        issue.issue_id for issue in report.issues
    }


def test_possible_party_alias_is_audit_only() -> None:
    """A plausible same-role alias is retained without becoming a question."""

    bundle = _happy_bundle_copy()
    bundle.declaration_facts.parties.seller.value = "ACME INTERNATIONAL LOGISTICS LTD"
    bundle.declaration_facts.alternatives.append(_fact(
        "party.seller", DeclarationFactCategory.PARTY, "ACME INTERNATIONAL", "synthetic_packing_list.pdf"
    ))

    report = PacketConsistencyReviewer().review(bundle)

    alias = _issue_by_id(report, "party_alias:seller")
    assert alias.severity is PacketConsistencySeverity.INFO
    assert alias.materiality.value == "informational"


def test_contradictory_same_role_party_identifiers_remain_reviewable() -> None:
    """Similar names must not hide contradictory explicit tax identifiers."""

    bundle = _happy_bundle_copy()
    bundle.declaration_facts.parties.seller.value = {
        "name": "HUZUR PLASTIK LTD",
        "vkn": "1234567890",
    }
    bundle.declaration_facts.alternatives.append(_fact(
        "party.seller",
        DeclarationFactCategory.PARTY,
        {"name": "HUZUR PLASTIK", "vkn": "9999999999"},
        "synthetic_packing_list.pdf",
    ))

    report = PacketConsistencyReviewer().review(bundle)

    assert "party_mismatch:seller" in {
        issue.issue_id for issue in report.issues
    }


def test_same_document_same_role_party_alternative_conflict_is_reviewable() -> None:
    """Conflicting selected/alternative identifiers in one PDF are retained."""

    bundle = _happy_bundle_copy()
    bundle.declaration_facts.parties.seller.value = {
        "name": "HUZUR PLASTIK LTD",
        "vkn": "1234567890",
    }
    bundle.declaration_facts.alternatives.append(_fact(
        "party.seller",
        DeclarationFactCategory.PARTY,
        {"name": "HUZUR PLASTIK LTD", "vkn": "9999999999"},
        "synthetic_invoice.pdf",
    ))

    report = PacketConsistencyReviewer().review(bundle)

    issue = _issue_by_id(report, "party_mismatch:seller")
    evidence = " ".join(issue.evidence_snippets)
    assert all(identifier in evidence for identifier in ("1234567890", "9999999999"))


def test_packet_consistency_reviewer_flags_incoterm_mismatch() -> None:
    """Different Incoterm codes across documents create a delivery-terms issue."""

    bundle = _happy_bundle_copy()
    bundle.declaration_facts.alternatives.append(
        _fact(
            "incoterm.code",
            DeclarationFactCategory.INCOTERM,
            "CIF Burgas",
            "synthetic_freight_invoice.pdf",
        )
    )

    report = PacketConsistencyReviewer().review(bundle)

    assert [issue.issue_id for issue in report.issues] == [
        "incoterm_mismatch:delivery_terms"
    ]
    issue = report.issues[0]
    assert issue.issue_type == PacketConsistencyIssueType.INCOTERM_MISMATCH
    assert issue.field_keys == ["incoterm.code"]
    _assert_reviewable_issue(issue)


def test_incoterm_same_code_with_different_contractual_places_requires_review() -> None:
    """Equal codes do not hide a different named contractual place."""

    bundle = _happy_bundle_copy()
    bundle.declaration_facts.incoterms.named_place = _fact(
        "incoterm.named_place",
        DeclarationFactCategory.INCOTERM,
        "Burgas",
        "synthetic_invoice.pdf",
    )
    bundle.declaration_facts.alternatives.append(
        _fact(
            "incoterm.named_place",
            DeclarationFactCategory.INCOTERM,
            "Sofia",
            "synthetic_transport_document.pdf",
        )
    )

    report = PacketConsistencyReviewer().review(bundle)

    assert "incoterm_mismatch:contractual_place" in {
        issue.issue_id for issue in report.issues
    }


def test_packet_consistency_reviewer_flags_vehicle_mismatch() -> None:
    """Different vehicle identifiers across documents create a transport issue."""

    bundle = _happy_bundle_copy()
    bundle.declaration_facts.alternatives.extend(
        [
            _fact(
                "transport.vessel_or_vehicle",
                DeclarationFactCategory.TRANSPORT,
                "34 ABC 198",
                "synthetic_invoice.pdf",
            ),
            _fact(
                "transport.vessel_or_vehicle",
                DeclarationFactCategory.TRANSPORT,
                "06 XYZ 442",
                "synthetic_cmr.pdf",
            ),
        ]
    )

    report = PacketConsistencyReviewer().review(bundle)

    assert [issue.issue_id for issue in report.issues] == [
        "transport_mismatch:vessel_or_vehicle"
    ]
    issue = report.issues[0]
    assert issue.issue_type == PacketConsistencyIssueType.TRANSPORT_MISMATCH
    assert issue.field_keys == ["transport.vessel_or_vehicle"]
    assert issue.affected_documents == [
        "synthetic_cmr.pdf",
        "synthetic_invoice.pdf",
    ]
    _assert_reviewable_issue(issue)


def test_transport_vehicle_overlapping_sets_do_not_mismatch() -> None:
    """A shared vehicle identifier across documents reconciles even with extras."""

    bundle = _happy_bundle_copy()
    bundle.declaration_facts.alternatives.extend(
        [
            _fact(
                "transport.vessel_or_vehicle",
                DeclarationFactCategory.TRANSPORT,
                "34 ABC 198",
                "synthetic_invoice.pdf",
            ),
            _fact(
                "transport.vessel_or_vehicle",
                DeclarationFactCategory.TRANSPORT,
                "34ABC198",
                "synthetic_cmr.pdf",
            ),
            _fact(
                "transport.vessel_or_vehicle",
                DeclarationFactCategory.TRANSPORT,
                "34 TRL 55",
                "synthetic_cmr.pdf",
            ),
        ]
    )

    report = PacketConsistencyReviewer().review(bundle)

    assert "transport_mismatch:vessel_or_vehicle" not in {
        issue.issue_id for issue in report.issues
    }


def test_transport_mode_synonyms_do_not_mismatch() -> None:
    """Road/truck wording differences reconcile while road/sea conflicts flag."""

    bundle = _happy_bundle_copy()
    bundle.declaration_facts.alternatives.extend(
        [
            _fact(
                "transport.mode",
                DeclarationFactCategory.TRANSPORT,
                "Road",
                "synthetic_invoice.pdf",
            ),
            _fact(
                "transport.mode",
                DeclarationFactCategory.TRANSPORT,
                "Truck",
                "synthetic_cmr.pdf",
            ),
        ]
    )

    report = PacketConsistencyReviewer().review(bundle)

    assert "transport_mismatch:mode" not in {issue.issue_id for issue in report.issues}

    bundle.declaration_facts.alternatives.append(
        _fact(
            "transport.mode",
            DeclarationFactCategory.TRANSPORT,
            "Sea freight",
            "synthetic_bill_of_lading.pdf",
        )
    )

    conflicting = PacketConsistencyReviewer().review(bundle)

    assert "transport_mismatch:mode" in {
        issue.issue_id for issue in conflicting.issues
    }


def test_transport_container_reference_alias_reconciles() -> None:
    """reference.container_number and transport.container_number compare together."""

    bundle = _happy_bundle_copy()
    bundle.declaration_facts.alternatives.extend(
        [
            _fact(
                "reference.container_number",
                DeclarationFactCategory.REFERENCE_NUMBER,
                "MSKU 123456-7",
                "synthetic_invoice.pdf",
            ),
            _fact(
                "transport.container_number",
                DeclarationFactCategory.TRANSPORT,
                "MSKU1234567",
                "synthetic_bill_of_lading.pdf",
            ),
        ]
    )

    report = PacketConsistencyReviewer().review(bundle)

    assert "transport_mismatch:container_number" not in {
        issue.issue_id for issue in report.issues
    }


def test_packet_consistency_reviewer_missing_evidence_does_not_block() -> None:
    """Missing packet evidence alone must not create false blocking issues."""

    report = PacketConsistencyReviewer().review(DocumentBundle(bundle_id="missing-evidence"))

    assert report.status == PacketConsistencyStatus.NOT_CHECKED
    assert report.issues == []
    assert not any(
        issue.severity == PacketConsistencySeverity.BLOCKING for issue in report.issues
    )


def test_packet_consistency_reviewer_issue_ids_remain_stable() -> None:
    """Deterministic issue IDs and ordering are stable for repeatable review queues."""

    bundle = _happy_bundle_copy()
    assert bundle.declaration_facts.invoice.total_amount is not None
    bundle.declaration_facts.invoice.total_amount.value = "2200.00"
    bundle.declaration_facts.packages.gross_weight = _fact(
        "package.gross_weight",
        DeclarationFactCategory.PACKAGE,
        "1500 kg",
        "synthetic_invoice.pdf",
    )
    bundle.declaration_facts.alternatives.extend(
        [
            _fact(
                "package.gross_weight",
                DeclarationFactCategory.PACKAGE,
                "1400 kg",
                "synthetic_packing_list.pdf",
            ),
            _fact(
                "origin.claimed_origin",
                DeclarationFactCategory.COUNTRY,
                "TR",
                "synthetic_certificate_of_origin.pdf",
            ),
        ]
    )
    bundle.declaration_facts.parties.shipper = _fact(
        "party.shipper",
        DeclarationFactCategory.PARTY,
        "Synthetic Logistics Ltd.",
        "synthetic_bill_of_lading.pdf",
    )

    first = PacketConsistencyReviewer().review(bundle)
    second = PacketConsistencyReviewer().review(bundle)
    first_review_ids = [
        issue.issue_id
        for issue in first.issues
        if issue.severity == PacketConsistencySeverity.REVIEW_REQUIRED
    ]

    assert first_review_ids == [
        "value_mismatch:invoice_total_vs_line_sum",
        "weight_mismatch:gross_weight",
        "origin_mismatch:country_origin",
    ]
    assert [
        issue.issue_id
        for issue in second.issues
        if issue.severity == PacketConsistencySeverity.REVIEW_REQUIRED
    ] == first_review_ids
    for issue in first.issues:
        if issue.severity == PacketConsistencySeverity.REVIEW_REQUIRED:
            _assert_reviewable_issue(issue)


def test_packet_consistency_result_is_stable_when_observations_are_reordered() -> None:
    """Reordering documents and fact observations leaves the canonical result stable."""

    bundle = _happy_bundle_copy()
    bundle.declaration_facts.alternatives.extend([
        _fact("incoterm.code", DeclarationFactCategory.INCOTERM, "CIF", "synthetic_packing_list.pdf"),
        _fact("incoterm.code", DeclarationFactCategory.INCOTERM, "DAP", "synthetic_freight_invoice.pdf"),
        _fact("party.seller", DeclarationFactCategory.PARTY, "Different Trading Ltd", "synthetic_packing_list.pdf"),
    ])
    reordered = bundle.model_copy(deep=True)
    reordered.documents.reverse()
    reordered.declaration_facts.alternatives.reverse()

    assert PacketConsistencyReviewer().review(bundle).model_dump(mode="json") == (
        PacketConsistencyReviewer().review(reordered).model_dump(mode="json")
    )


class _RecordingProvider:
    """Minimal async LLM provider double that records semantic review prompts."""

    def __init__(self, response: str) -> None:
        self.response = response
        self.calls: list[dict[str, object]] = []

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list[object] | None = None,
    ) -> str:
        self.calls.append(
            {
                "prompt": prompt,
                "system": system or "",
                "temperature": temperature,
                "max_tokens": max_tokens,
                "json_mode": json_mode,
                "tools": tools or [],
            }
        )
        return self.response


class _SemanticReviewerSpy:
    """Semantic reviewer test double for workflow wiring tests."""

    def __init__(self, report: PacketConsistencyReport) -> None:
        self.report = report
        self.called = False

    async def review(
        self,
        *,
        bundle: DocumentBundle,
        language: str | None = None,
    ) -> PacketConsistencyReport:
        """Return the configured semantic report and record the call."""

        self.called = True
        return self.report


def _semantic_conflict_response() -> str:
    """Return a synthetic semantic goods conflict JSON payload."""

    return json.dumps(
        {
            "issues": [
                {
                    "issue_id": "semantic_goods_conflict:finished_good_vs_bom_components",
                    "severity": "review_required",
                    "issue_type": "semantic_goods_conflict",
                    "field_keys": ["goods.description", "bom.components"],
                    "affected_documents": [
                        "synthetic_invoice.pdf",
                        "synthetic_bill_of_materials.pdf",
                    ],
                    "affected_lines": ["goods-001"],
                    "source_references": [
                        {
                            "source_document": "synthetic_invoice.pdf",
                            "page_range": [1],
                            "field_key": "goods.description",
                            "line_id": "goods-001",
                        }
                    ],
                    "evidence_snippets": [
                        "Invoice goods describe a finished electric control module."
                    ],
                    "explanation": "Finished good conflicts with component-level BOM support.",
                    "suggested_action": "Confirm whether the shipment is finished goods or components.",
                }
            ]
        }
    )


def _semantic_goods_conflict_issue() -> PacketConsistencyIssue:
    """Return a reusable semantic goods conflict issue."""

    return PacketConsistencyIssue(
        issue_id="semantic_goods_conflict:finished_good_vs_bom_components",
        severity=PacketConsistencySeverity.REVIEW_REQUIRED,
        issue_type=PacketConsistencyIssueType.SEMANTIC_GOODS_CONFLICT,
        field_keys=["goods.description", "bom.components"],
        affected_documents=[
            "synthetic_invoice.pdf",
            "synthetic_bill_of_materials.pdf",
        ],
        affected_lines=["goods-001"],
        source_references=[
            PacketConsistencySourceReference(
                source_document="synthetic_invoice.pdf",
                page_range=[1],
                field_key="goods.description",
                line_id="goods-001",
            )
        ],
        evidence_snippets=[
            "Invoice goods describe a finished electric control module."
        ],
        explanation="Finished good conflicts with component-level BOM support.",
        suggested_action="Confirm whether the shipment is finished goods or components.",
    )


def _semantic_conflict_bundle() -> DocumentBundle:
    """Return a synthetic packet with a semantic finished-good/BOM conflict."""

    bundle = _happy_bundle_copy()
    line = bundle.declaration_facts.goods.lines[0]
    assert line.description is not None
    line.description.value = "Finished electric control module"
    line.description.anchors[0].excerpt = (
        "Commercial invoice line: Finished electric control module."
    )
    bom_fact = _fact(
        "bom.components",
        DeclarationFactCategory.GOODS,
        "Loose resistors and capacitors",
        "synthetic_bill_of_materials.pdf",
    )
    line.supporting_facts.append(bom_fact)
    bundle.documents.append(
        DocumentRecord(
            filename="synthetic_bill_of_materials.pdf",
            document_type=DocumentType.BILL_OF_MATERIALS,
            role=DocumentRole.SUPPORTING_GOODS_DETAIL,
            confidence=0.91,
            title="Synthetic Bill of Materials",
            facts=[bom_fact.to_evidence_fact()],
            provenance=[bom_fact.anchors[0].to_provenance()],
            page_range=[1],
        )
    )
    bundle.supporting_documents.append("synthetic_bill_of_materials.pdf")
    return bundle


def _happy_bundle_copy() -> DocumentBundle:
    return build_happy_path_golden_packet().document_bundle.model_copy(deep=True)


def _fact(
    key: str,
    category: DeclarationFactCategory,
    value: object,
    source_document: str,
) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=category,
        value=value,
        confidence=0.9,
        material=True,
        anchors=[
            DeclarationSourceAnchor(
                source_document=source_document,
                field_path=key,
                excerpt=f"Synthetic evidence for {key}",
                page_number=1,
                confidence=0.9,
            )
        ],
    )


def _append_atr_document(
    bundle: DocumentBundle,
    *,
    atr_claimed_origin_country: str | None = None,
) -> None:
    facts = [
        _evidence_fact(
            "origin.proof_type",
            "A.TR",
            "synthetic_atr.pdf",
            "A.TR movement certificate",
        )
    ]
    if atr_claimed_origin_country is not None:
        facts.append(
            _evidence_fact(
                "origin.claimed_origin",
                atr_claimed_origin_country,
                "synthetic_atr.pdf",
                f"A.TR origin context: {atr_claimed_origin_country}",
            )
        )
    bundle.documents.append(
        DocumentRecord(
            filename="synthetic_atr.pdf",
            document_type=DocumentType.ATR_MOVEMENT_CERTIFICATE,
            role=DocumentRole.SUPPORTING_ORIGIN,
            title="Synthetic A.TR Movement Certificate",
            facts=facts,
            page_range=[1],
        )
    )
    bundle.origin_evidence.proof_type = facts[0]
    if atr_claimed_origin_country is not None:
        bundle.origin_evidence.claimed_origin = facts[1]


def _append_certificate_of_origin_document(
    bundle: DocumentBundle,
    *,
    origin_country: str,
) -> None:
    origin_fact = _evidence_fact(
        "origin.claimed_origin",
        origin_country,
        "synthetic_certificate_of_origin.pdf",
        f"Certificate of origin country: {origin_country}",
    )
    bundle.documents.append(
        DocumentRecord(
            filename="synthetic_certificate_of_origin.pdf",
            document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
            role=DocumentRole.SUPPORTING_ORIGIN,
            title="Synthetic Certificate of Origin",
            facts=[origin_fact],
            page_range=[1],
        )
    )
    bundle.origin_evidence.claimed_origin = origin_fact


def _evidence_fact(
    key: str,
    value: object,
    source_document: str,
    excerpt: str,
) -> EvidenceFact:
    return EvidenceFact(
        key=key,
        value=value,
        confidence=0.9,
        material=True,
        provenance=[
            EvidenceProvenance(
                source_document=source_document,
                field_path=key,
                excerpt=excerpt,
                page_number=1,
                confidence=0.9,
            )
        ],
    )


def _issue_by_id(
    report: PacketConsistencyReport,
    issue_id: str,
) -> PacketConsistencyIssue:
    return next(issue for issue in report.issues if issue.issue_id == issue_id)


def _assert_reviewable_issue(issue: PacketConsistencyIssue) -> None:
    assert issue.issue_id
    assert issue.severity == PacketConsistencySeverity.REVIEW_REQUIRED
    assert issue.field_keys
    assert issue.affected_documents
    assert issue.evidence_snippets
    assert issue.suggested_action
    assert issue.source_references


def test_single_source_weight_is_not_checked() -> None:
    """A mass stated on only one document is not a silent READY match."""

    bundle = _happy_bundle_copy()
    bundle.declaration_facts.packages.net_weight = _fact(
        "package.net_weight",
        DeclarationFactCategory.PACKAGE,
        "1000 kg",
        "synthetic_invoice.pdf",
    )
    bundle.declaration_facts.packages.gross_weight = None

    report = PacketConsistencyReviewer().review(bundle)

    issue = _issue_by_id(report, "single_source:package.net_weight")
    assert issue.issue_type == PacketConsistencyIssueType.SINGLE_SOURCE
    assert issue.severity == PacketConsistencySeverity.INFO
    assert "weight_mismatch:net_weight" not in {
        item.issue_id for item in report.issues
    }


def test_two_document_weight_match_does_not_need_review() -> None:
    """Matching masses on two documents complete a comparison."""

    bundle = _happy_bundle_copy()
    bundle.declaration_facts.packages.net_weight = _fact(
        "package.net_weight",
        DeclarationFactCategory.PACKAGE,
        "1000 kg",
        "synthetic_invoice.pdf",
    )
    bundle.declaration_facts.alternatives.append(
        _fact(
            "package.net_weight",
            DeclarationFactCategory.PACKAGE,
            "1000 KG",
            "synthetic_packing_list.pdf",
        )
    )

    report = PacketConsistencyReviewer().review(bundle)

    assert "weight_mismatch:net_weight" not in {
        issue.issue_id for issue in report.issues
    }
    assert "single_source:package.net_weight" not in {
        issue.issue_id for issue in report.issues
    }
    assert report.status == PacketConsistencyStatus.READY


def test_country_aliases_match_iso_and_cyrillic_names() -> None:
    """Germany/DE, България/BG, and Türkiye/TR compare as the same country."""

    assert _normalize_country("Germany") == _normalize_country("DE") == "DE"
    assert _normalize_country("България") == _normalize_country("BG") == "BG"
    assert _normalize_country("Türkiye") == _normalize_country("TR") == "TR"
    assert _normalize_country("България") != ""

    bundle = _happy_bundle_copy()
    bundle.declaration_facts.countries.origin_country = _fact(
        "country.origin_country",
        DeclarationFactCategory.COUNTRY,
        "Germany",
        "synthetic_invoice.pdf",
    )
    bundle.declaration_facts.alternatives.append(
        _fact(
            "country.origin_country",
            DeclarationFactCategory.COUNTRY,
            "DE",
            "synthetic_packing_list.pdf",
        )
    )

    report = PacketConsistencyReviewer().review(bundle)

    assert "single_source:country.origin_country" not in {
        issue.issue_id for issue in report.issues
    }
