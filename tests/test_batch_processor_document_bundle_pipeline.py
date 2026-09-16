"""BatchProcessor document-bundle decision pipeline regressions."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import ItemDetailPanel, review_grid_row_payload
from customs_assistant.batch.decision_pipeline import (
    _apply_declaration_origin_to_item,
    _is_valid_origin_country,
)
from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationCandidateSource,
    DocumentCodeCandidateExpansion,
    classify_declaration_line,
)
from customs_assistant.batch.declaration_lines import (
    _normalize_origin_country_text,
    normalize_declaration_lines,
)
from customs_assistant.batch.declaration_origin import (
    DeclarationOriginPreferenceResult,
    DeclarationOriginPreferenceStatus,
)
from customs_assistant.batch.document_intelligence import (
    CountryDeclarationFacts,
    DeclarationFact,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentInput,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    GoodsDeclarationFacts,
    PriorCustomsOutputField,
)
from customs_assistant.batch.document_intelligence.packet_readiness import (
    PacketReadinessStatus,
)
from customs_assistant.batch.document_intelligence.reconciler.coordinator import (
    DocumentReconciler,
)
from customs_assistant.batch.document_intelligence.review_summary import PacketReviewStatus
from customs_assistant.batch.document_intelligence.validation import (
    DocumentValidationIssue,
    DocumentValidationReport,
    DocumentValidationSeverity,
    DocumentValidationStatus,
)
from customs_assistant.batch.models import (
    BatchJob,
    ItemStatus,
    JobStatus,
    ProcessedLineItem,
    UploadedInvoice,
)
from customs_assistant.batch.processor import BatchProcessor
from customs_assistant.core.display import format_taric_display
from customs_assistant.core.duty_service import DutyResult
from customs_assistant.core.models import Alternative, ConfidenceLevel, ValuationResult

from .batch_set1_helpers import (
    FakeClassifier,
    hostalen_classification_result,
    hostalen_document_bundle,
)


class FakeExpansionProvider:
    """Fake document-code expansion provider used instead of live TARIC."""

    def __init__(self) -> None:
        """Initialize the fake provider."""

        self.codes: list[str] = []

    async def expand(
        self,
        code: str,
        *,
        language: str | None = None,
        reference_date: date | None = None,
    ) -> list[DocumentCodeCandidateExpansion]:
        """Expand SET_1's source CN code to the expected TARIC code."""

        _ = language, reference_date
        self.codes.append(code)
        if code != "39012090":
            return []
        return [
            DocumentCodeCandidateExpansion(
                source_code=code,
                taric_code="3901209000",
                description="Polymers of ethylene, specific gravity >= 0.94",
                source_document="Bill_of_Landing.pdf",
                confidence=0.9,
            )
        ]


class FailingExpansionProvider:
    """Fake document-code expansion provider that simulates TARIC outage."""

    def __init__(self) -> None:
        """Initialize the fake provider."""

        self.codes: list[str] = []

    async def expand(
        self,
        code: str,
        *,
        language: str | None = None,
        reference_date: date | None = None,
    ) -> list[DocumentCodeCandidateExpansion]:
        """Raise after recording the requested document CN."""

        _ = language, reference_date
        self.codes.append(code)
        raise OSError("TARIC expansion unavailable")


class FakeValuationProvider:
    """Declaration valuation fake that avoids live duty and FX services."""

    async def calculate(self, valuation_input: object, item_info: object) -> ValuationResult:
        """Return a deterministic Method A valuation result."""

        _ = item_info
        customs_value = Decimal(str(valuation_input.base_price))
        return ValuationResult(
            transaction_value=customs_value,
            currency=str(valuation_input.currency),
            customs_value=customs_value,
            valuation_method="Method A - Transaction Value",
            confidence=ConfidenceLevel.HIGH,
            finality="final",
            duty_rate=Decimal("0"),
            duty_amount=Decimal("0"),
            total_landed_cost=customs_value,
        )


class FakeTaricRiskProvider:
    """Deterministic TARIC fake that prevents unit-test network traffic."""

    async def get_duty_rate_with_warnings(
        self,
        taric_code: str,
        origin_country: str,
        *,
        reference_date: date | str | None = None,
    ) -> DutyResult:
        """Return a synthetic zero-duty result for pipeline isolation."""

        _ = taric_code, origin_country, reference_date
        return DutyResult(rate=0.0)


_ORIGIN_LABELS = (
    "country of origin",
    "declared origin",
    "claimed origin",
    "preferential origin",
    "origin country",
    "pays d'origine",
    "pays d origine",
    "origin",
    "ursprung",
    "origine",
)

_LIVE_RUN_SNIPPET_FIXTURE = (
    Path(__file__).parent
    / "fixtures"
    / "batch"
    / "set_1_hostalen_hdpe"
    / "live_run_20260618_snippets.json"
)


class BlockingClassifier(FakeClassifier):
    """Classifier fake that pauses after recording the request."""

    def __init__(self) -> None:
        """Initialize classifier synchronization events."""

        super().__init__(hostalen_classification_result())
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def classify(self, item: object) -> object:
        """Record the classifier input and wait until the test releases it."""

        self.items.append(item)
        self.started.set()
        await self.release.wait()
        return self.result


def _validation_issue(
    issue_id: str,
    severity: DocumentValidationSeverity,
    *,
    field_key: str = "invoice.invoice_number",
    document: str = "synthetic_invoice.pdf",
    message: str = "Synthetic validation issue for packet review.",
) -> DocumentValidationIssue:
    """Build a synthetic validation issue for document-bundle processor tests."""

    return DocumentValidationIssue(
        issue_id=issue_id,
        severity=severity,
        field_key=field_key,
        document=document,
        page_range=[1],
        message=message,
        evidence_snippets=["Synthetic evidence snippet."],
        suggested_action="Review the synthetic issue.",
    )


def _uploaded_invoice(
    bundle: DocumentBundle | None = None,
    *,
    validation_report: DocumentValidationReport | None = None,
) -> UploadedInvoice:
    """Build an uploaded invoice with an optional passing document bundle report."""

    if bundle is not None and validation_report is None:
        validation_report = DocumentValidationReport(
            status=DocumentValidationStatus.PASS,
            can_process=True,
        )

    return UploadedInvoice(
        filename="set1.pdf",
        file_type="pdf",
        raw_content=b"%PDF synthetic",
        ocr_verified=bool(bundle),
        document_bundle=bundle,
        document_validation_report=validation_report,
    )


def _supporting_fact(
    key: str,
    value: object,
    *,
    document: str = "some_helper_custom_doc.pdf",
    category: DeclarationFactCategory = DeclarationFactCategory.GOODS,
    excerpt: str | None = None,
) -> DeclarationFact:
    """Build a supporting-document fact that must not create a declaration row."""

    return DeclarationFact(
        key=key,
        category=category,
        value=value,
        confidence=0.91,
        material=True,
        anchors=[
            DeclarationSourceAnchor(
                source_document=document,
                source_type="customs_declaration",
                field_path=key,
                excerpt=excerpt or str(value),
                page_number=1,
                confidence=0.91,
            )
        ],
    )


def _bundle_with_supporting_customs_goods_row() -> DocumentBundle:
    """Return SET_1 plus a goods-like customs-declaration support row."""

    bundle = hostalen_document_bundle()
    supporting_line = DeclarationGoodsLine(
        line_id="supporting-customs-001",
        description=_supporting_fact(
            "goods.description",
            "Ticari tanimi: HOSTALEN CRP 100 BLACK",
            excerpt="Ticari tanimi: HOSTALEN CRP 100 BLACK",
        ),
        quantity=_supporting_fact("goods.quantity", "247500", category=DeclarationFactCategory.GOODS),
        unit=_supporting_fact("goods.unit", "KG"),
        value=_supporting_fact("goods.value", "237600.00 EUR"),
        currency=_supporting_fact("goods.currency", "EUR", category=DeclarationFactCategory.CURRENCY),
        hs_code=_supporting_fact(
            "goods.hs_code",
            "39012090",
            excerpt="Turkish customs declaration item includes 39012090.",
        ),
        package_count=_supporting_fact("goods.package_count", "10 containers"),
        source_document_type=DocumentType.CUSTOMS_DECLARATION,
    )
    facts = bundle.declaration_facts.model_copy(
        update={
            "goods": GoodsDeclarationFacts(
                lines=[*bundle.declaration_facts.goods.lines, supporting_line]
            )
        },
        deep=True,
    )
    documents = [
        *bundle.documents,
        DocumentRecord(
            filename="some_helper_custom_doc.pdf",
            document_type=DocumentType.CUSTOMS_DECLARATION,
            role=DocumentRole.SUPPORTING_VALUATION,
            confidence=0.95,
            page_range=[1],
        ),
    ]
    return bundle.model_copy(
        update={"documents": documents, "declaration_facts": facts},
        deep=True,
    )


def _reconciled_hostalen_bundle_with_supporting_hs(
    *,
    include_helper_document: bool = False,
) -> DocumentBundle:
    """Return a bundle where support documents carry the source CN code."""

    documents = [
        DocumentInput(
            filename="commercial_invoice.pdf",
            text="""
            Commercial Invoice
            Invoice No INV-SET1
            Product PE - HDPE PIPE - HOSTALEN CRP100 BLACK quantity 23.375 MT goods value 25712.50 EUR
            Country of origin: Germany
            """,
            is_primary=True,
            confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
            confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        ),
        DocumentInput(
            filename="bill_of_lading.pdf",
            text="""
            Bill of Lading
            Shipment reference INV-SET1
            Product HOSTALEN CRP 100 BLACK HS-No 39012090 Quantity 23375 KG
            """,
            confirmed_document_type=DocumentType.BILL_OF_LADING,
            confirmed_role=DocumentRole.SUPPORTING_TRANSPORT,
        ),
    ]
    if include_helper_document:
        documents.append(
            DocumentInput(
                filename="helper_customs_review.pdf",
                text="""
                Customs helper document for origin review
                Invoice No INV-SET1
                Product HOSTALEN CRP 100 BLACK CN 39012090 Quantity 23375 KG
                """,
                confirmed_document_type=DocumentType.PROOF_OF_ORIGIN,
                confirmed_role=DocumentRole.SUPPORTING_ORIGIN,
            )
        )
    return DocumentReconciler().reconcile_documents(documents)


def _live_run_20260618_snippet_bundle() -> DocumentBundle:
    """Build the live-run regression bundle from OCR snippets through the reconciler."""

    payload = json.loads(_LIVE_RUN_SNIPPET_FIXTURE.read_text(encoding="utf-8"))
    documents = [
        DocumentInput(
            filename=str(document["filename"]),
            text="\n".join(str(snippet) for snippet in document["snippets"]),
            is_primary=bool(document.get("is_primary", False)),
            confirmed_document_type=DocumentType(str(document["document_type"])),
            confirmed_role=DocumentRole(str(document["role"])),
            reviewer_confirmed=True,
        )
        for document in payload["documents"]
    ]
    return DocumentReconciler().reconcile_documents(documents)


def _processor(
    classifier: FakeClassifier | None = None,
    expansion_provider: FakeExpansionProvider | None = None,
    valuation_provider: FakeValuationProvider | None = None,
) -> BatchProcessor:
    """Build a processor with fake declaration providers."""

    processor = BatchProcessor(
        requests_per_minute=999,
        declaration_classifier=classifier or FakeClassifier(hostalen_classification_result()),
        document_code_expansion_provider=expansion_provider or FakeExpansionProvider(),
        declaration_valuation_provider=valuation_provider or FakeValuationProvider(),
        declaration_taric_risk_provider=FakeTaricRiskProvider(),
    )
    processor.extractor.extract_items = AsyncMock(
        side_effect=AssertionError("document-bundle route must not call legacy extraction")
    )
    processor.classifier.classify_item = AsyncMock(
        side_effect=AssertionError("document-bundle route must not call legacy classification")
    )
    processor.valuator.extract_supporting_context = AsyncMock(
        side_effect=AssertionError("document-bundle route must not extract supporting context")
    )
    return processor


async def _run_document_bundle_job(
    processor: BatchProcessor,
    invoice: UploadedInvoice,
    *,
    job_id: str = "set1-job",
) -> BatchJob:
    """Run one document-bundle job through the real processor entrypoint."""

    processor.jobs[job_id] = BatchJob(job_id=job_id)
    await processor._process_job(job_id, invoice)
    return processor.jobs[job_id]


@pytest.mark.asyncio
async def test_document_bundle_job_stores_ready_packet_review_summary() -> None:
    """Passing document validation should be exposed on batch job state."""

    processor = _processor()

    job = await _run_document_bundle_job(
        processor,
        _uploaded_invoice(hostalen_document_bundle()),
        job_id="set1-packet-ready",
    )

    assert job.status == JobStatus.COMPLETE
    assert job.packet_review_summary is not None
    assert job.packet_review_summary.status == PacketReviewStatus.READY
    assert job.packet_review_summary.validation_status == DocumentValidationStatus.PASS
    assert job.packet_review_summary.can_process is True
    assert job.packet_review_summary.issue_count == 0
    assert job.packet_review_summary.issues == []
    assert job.packet_readiness is not None
    assert job.packet_readiness.status == PacketReadinessStatus.READY_FOR_DECLARATION
    assert job.packet_decision_trace is not None
    trace = job.packet_decision_trace
    assert trace.outcome == "complete"
    assert trace.blocker_reason is None
    assert trace.document_bundle_id == "set-1-hostalen-hdpe"
    assert trace.primary_goods_document == "commercial_invoice.pdf"
    assert any(
        source.filename == "commercial_invoice.pdf"
        and source.ocr_provider_version == "not_checked"
        for source in trace.ocr_sources
    )
    assert any(
        decision.filename == "commercial_invoice.pdf"
        and decision.role == DocumentRole.PRIMARY_GOODS_INVOICE
        for decision in trace.document_role_decisions
    )
    assert any(candidate.selected for candidate in trace.primary_invoice_candidates)
    assert any(fact.key == "invoice.invoice_number" for fact in trace.extracted_facts)
    assert any(fact.key == "goods.density_value" for fact in trace.rejected_facts)
    assert [line.line_id for line in trace.normalized_lines] == ["decl-line-001"]
    assert trace.classification_dossiers[0].classification_evidence_dossier is not None
    assert any(candidate.selected for candidate in trace.classification_dossiers[0].candidates)
    assert any(
        not candidate.selected for candidate in trace.classification_dossiers[0].candidates
    )
    assert trace.taric_enrichment_traces[0].input.taric_code == "3901209000"
    assert trace.taric_enrichment_traces[0].output is not None
    assert trace.taric_enrichment_traces[0].output.status == "not_checked"
    assert trace.taric_enrichment_traces[0].status == "not_checked"
    assert trace.valuation_worksheet is not None
    assert trace.origin_workbench
    assert trace.decision_synthesis is not None


@pytest.mark.asyncio
async def test_document_bundle_review_required_validation_stores_summary_and_processes() -> None:
    """Review-required validation should preserve summary while allowing processing."""

    review_issue = _validation_issue(
        "missing_fact:invoice.invoice_number",
        DocumentValidationSeverity.REVIEW_REQUIRED,
    )
    validation_report = DocumentValidationReport(
        status=DocumentValidationStatus.REVIEW_REQUIRED,
        issues=[review_issue],
        review_issue_count=1,
        can_process=True,
    )
    processor = _processor()

    job = await _run_document_bundle_job(
        processor,
        _uploaded_invoice(
            hostalen_document_bundle(),
            validation_report=validation_report,
        ),
        job_id="set1-packet-needs-review",
    )

    assert job.status == JobStatus.COMPLETE
    assert len(job.items) == 1
    assert job.packet_review_summary is not None
    assert job.packet_review_summary.status == PacketReviewStatus.NEEDS_REVIEW
    assert job.packet_review_summary.validation_status == (
        DocumentValidationStatus.REVIEW_REQUIRED
    )
    assert job.packet_review_summary.can_process is True
    assert job.packet_review_summary.review_issue_count == 1
    assert [issue.issue_id for issue in job.packet_review_summary.issues] == [
        "missing_fact:invoice.invoice_number"
    ]
    assert job.packet_readiness is not None
    assert job.packet_readiness.status == PacketReadinessStatus.NEEDS_REVIEW
    assert job.packet_readiness.open_review_issue_ids == [
        "missing_fact:invoice.invoice_number"
    ]


@pytest.mark.asyncio
async def test_document_bundle_blocked_validation_stores_summary_before_error() -> None:
    """Blocked validation should expose packet review state before the job returns."""

    blocking_issue = _validation_issue(
        "missing_primary_goods_invoice",
        DocumentValidationSeverity.BLOCKING,
        field_key="document.primary_goods_document",
        message="Synthetic packet has no confirmed primary goods invoice.",
    )
    validation_report = DocumentValidationReport(
        status=DocumentValidationStatus.BLOCKED,
        issues=[blocking_issue],
        blocking_issue_count=1,
        can_process=False,
    )
    classifier = FakeClassifier(hostalen_classification_result())
    processor = _processor(classifier=classifier)

    job = await _run_document_bundle_job(
        processor,
        _uploaded_invoice(
            hostalen_document_bundle(),
            validation_report=validation_report,
        ),
        job_id="set1-packet-blocked",
    )

    assert job.status == JobStatus.BLOCKED_BEFORE_DECISION
    assert job.total_items == 0
    assert job.processed_items == 0
    assert job.items == []
    assert classifier.items == []
    assert processor.extractor.extract_items.call_count == 0
    assert job.packet_review_summary is not None
    assert job.packet_review_summary.status == PacketReviewStatus.BLOCKED
    assert job.packet_review_summary.validation_status == DocumentValidationStatus.BLOCKED
    assert job.packet_review_summary.can_process is False
    assert job.packet_review_summary.blocking_issue_count == 1
    assert [issue.issue_id for issue in job.packet_review_summary.issues] == [
        "missing_primary_goods_invoice"
    ]
    assert job.packet_readiness is not None
    assert job.packet_readiness.status == PacketReadinessStatus.BLOCKED
    assert job.packet_readiness.open_blocking_issue_ids == [
        "missing_primary_goods_invoice"
    ]
    assert job.packet_decision_trace is not None
    trace = job.packet_decision_trace
    assert trace.outcome == "blocked"
    assert trace.blocker_reason == job.error
    assert [issue.issue_id for issue in trace.validation_issues] == [
        "missing_primary_goods_invoice"
    ]
    assert any(
        fact.key == "invoice.invoice_number"
        for fact in trace.candidate_facts_considered
    )
    assert any(fact.key == "goods.density_value" for fact in trace.rejected_facts)
    assert trace.normalized_lines == []
    assert trace.classification_dossiers == []
    serialized = job.model_dump(mode="json")
    assert serialized["packet_decision_trace"]["outcome"] == "blocked"
    assert serialized["packet_decision_trace"]["validation_issues"][0]["issue_id"] == (
        "missing_primary_goods_invoice"
    )


@pytest.mark.asyncio
async def test_document_bundle_packet_review_summary_is_returned_in_job_snapshots() -> None:
    """Job retrieval and snapshot serialization should include packet review summary."""

    review_issue = _validation_issue(
        "invoice_total_mismatch",
        DocumentValidationSeverity.REVIEW_REQUIRED,
        field_key="invoice.total_amount",
        message="Synthetic invoice total differs from goods total.",
    )
    validation_report = DocumentValidationReport(
        status=DocumentValidationStatus.REVIEW_REQUIRED,
        issues=[review_issue],
        review_issue_count=1,
        can_process=True,
    )
    processor = _processor()
    job_id = "set1-packet-snapshot"

    await _run_document_bundle_job(
        processor,
        _uploaded_invoice(
            hostalen_document_bundle(),
            validation_report=validation_report,
        ),
        job_id=job_id,
    )

    retrieved = processor.get_job(job_id)
    snapshots = processor.snapshot_jobs()
    snapshot = next(job for job in snapshots if job.job_id == job_id)
    serialized = snapshot.model_dump(mode="json")

    assert retrieved is not None
    assert retrieved.packet_review_summary is not None
    assert retrieved.packet_review_summary.status == PacketReviewStatus.NEEDS_REVIEW
    assert snapshot.packet_review_summary is not None
    assert snapshot.packet_review_summary.status == PacketReviewStatus.NEEDS_REVIEW
    assert serialized["packet_review_summary"]["status"] == "needs_review"
    assert serialized["packet_review_summary"]["issues"][0]["issue_id"] == (
        "invoice_total_mismatch"
    )
    assert snapshot.packet_review_queue is not None
    assert snapshot.packet_review_queue.review_required_count == 1
    assert serialized["packet_review_queue"]["items"][0]["issue_id"] == (
        "invoice_total_mismatch"
    )
    assert snapshot.packet_readiness is not None
    assert snapshot.packet_readiness.status == PacketReadinessStatus.NEEDS_REVIEW
    assert serialized["packet_readiness"]["status"] == "needs_review"
    assert serialized["packet_readiness"]["open_review_issue_ids"] == [
        "invoice_total_mismatch"
    ]


@pytest.mark.asyncio
async def test_document_bundle_job_publishes_pending_rows_before_classifier_returns() -> None:
    """Document-bundle jobs should leave the initializing UI state before classification finishes."""

    classifier = BlockingClassifier()
    processor = _processor(classifier=classifier)
    job_id = "set1-progress-before-classifier"
    processor.jobs[job_id] = BatchJob(job_id=job_id)
    task = asyncio.create_task(
        processor._process_job(job_id, _uploaded_invoice(hostalen_document_bundle()))
    )

    try:
        await asyncio.wait_for(classifier.started.wait(), timeout=2)
        job = processor.jobs[job_id]
        assert job.status == JobStatus.PROCESSING
        assert job.total_items == 1
        assert job.processed_items == 0
        assert len(job.items) == 1
        pending_item = job.items[0]
        assert pending_item.status == ItemStatus.PENDING
        assert pending_item.line_id == "decl-line-001"
        assert pending_item.description == "PE - HDPE PIPE - HOSTALEN CRP100 BLACK"
        assert pending_item.invoice_value == 25712.50
        assert pending_item.currency == "EUR"
        assert job.normalized_declaration_lines[0].line_id == "decl-line-001"
    finally:
        classifier.release.set()

    await task
    assert processor.jobs[job_id].status == JobStatus.COMPLETE


@pytest.mark.asyncio
async def test_batch_processor_uses_hardened_document_bundle_pipeline_for_set1() -> None:
    """SET_1 document bundles use the hardened declaration pipeline."""

    processor = _processor()
    job = await _run_document_bundle_job(processor, _uploaded_invoice(hostalen_document_bundle()))

    assert processor.extractor.extract_items.call_count == 0
    assert processor.classifier.classify_item.call_count == 0
    assert processor.valuator.extract_supporting_context.call_count == 0
    assert job.status == JobStatus.COMPLETE
    assert len(job.items) == 1
    item = job.items[0]
    assert item.status in {ItemStatus.SUCCESS, ItemStatus.REQUIRES_INPUT}
    assert item.line_id == "decl-line-001"
    assert item.taric_code == "3901209000"
    assert item.taric_code != "3917211010"
    assert item.invoice_value == 25712.50
    assert item.currency == "EUR"
    if item.customs_value is not None:
        assert item.valuation_method_used == "Method A - Transaction Value"
    else:
        assert item.invoice_value == 25712.50
        assert any("valuation" in value for value in item.missing_information)
    assert job.decision_synthesis is not None

    normalized = job.normalized_declaration_lines[0]
    evidence = normalized.classification_evidence
    assert evidence is not None
    assert evidence.density_value == Decimal("0.959")
    assert {code.normalized_code for code in evidence.document_hs_codes} == {"39012090"}
    assert {indicator.value for indicator in evidence.primary_form_indicators}
    assert evidence.finished_article_indicators == []


@pytest.mark.asyncio
async def test_document_bundle_pipeline_uses_only_primary_invoice_goods_rows() -> None:
    """Goods-like supporting customs rows enrich evidence but do not become UI rows."""

    fake_classifier = FakeClassifier(hostalen_classification_result())
    processor = _processor(classifier=fake_classifier)

    job = await _run_document_bundle_job(
        processor,
        _uploaded_invoice(_bundle_with_supporting_customs_goods_row()),
        job_id="set1-supporting-customs-row",
    )

    assert processor.extractor.extract_items.call_count == 0
    assert processor.classifier.classify_item.call_count == 0
    assert job.status == JobStatus.COMPLETE
    assert len(job.normalized_declaration_lines) == 1
    assert len(job.items) == 1
    assert len(fake_classifier.items) == 1
    line = job.normalized_declaration_lines[0]
    assert line.line_id == "decl-line-001"
    assert line.description == "PE - HDPE PIPE - HOSTALEN CRP100 BLACK"
    assert job.items[0].taric_code == "3901209000"


@pytest.mark.asyncio
async def test_supporting_bill_of_lading_hs_code_enriches_primary_invoice_line() -> None:
    """Unvalidated B/L HS-No evidence remains review-only on the primary row."""

    bundle = _reconciled_hostalen_bundle_with_supporting_hs()

    normalization = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={
            document.filename: document.document_type
            for document in bundle.documents
        },
        primary_goods_document=bundle.primary_goods_document,
    )

    assert len(normalization.lines) == 1
    line = normalization.lines[0]
    evidence = line.classification_evidence
    assert evidence is not None
    assert "39012090" in {
        code.normalized_code for code in evidence.document_hs_codes
    }
    assert any(
        code.source_document == "bill_of_lading.pdf"
        for code in evidence.document_hs_codes
    )
    bill_code = next(
        code
        for code in evidence.document_hs_codes
        if code.source_document == "bill_of_lading.pdf"
        and code.normalized_code == "39012090"
    )
    assert bill_code.usable_for == ["review_only"]
    assert bill_code.source_reliability_for_field == "review_only"
    assert bill_code.evidence_strength == "audit_only"

    generic_result = hostalen_classification_result().model_copy(
        update={
            "taric_code": "3901200000",
            "taric_code_formatted": "3901.20.00.00",
            "description": "Polymers of ethylene, specific gravity >= 0.94",
            "selection_decision_source": "chapter39_primary_form_guardrail",
            "alternatives": [
                Alternative(
                    code="3917211010",
                    description="Rigid tubes, pipes and hoses of polymers of ethylene",
                    reason_rejected="Rejected by primary-form evidence.",
                )
            ],
        },
        deep=True,
    )
    expansion_provider = FakeExpansionProvider()
    workbench = await classify_declaration_line(
        line,
        classifier=FakeClassifier(generic_result),
        document_code_expansion_provider=expansion_provider,
    )

    candidates = {candidate.taric_code: candidate for candidate in workbench.candidates}
    assert expansion_provider.codes == []
    assert "39012090" not in candidates
    assert "3901209000" not in candidates
    assert candidates["3901200000"].selected is True


def test_supporting_helper_hs_code_enriches_without_extra_declaration_line() -> None:
    """Review-only/proof support HS evidence enriches but does not create UI rows."""

    bundle = _reconciled_hostalen_bundle_with_supporting_hs(include_helper_document=True)

    normalization = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={
            document.filename: document.document_type
            for document in bundle.documents
        },
        primary_goods_document=bundle.primary_goods_document,
    )

    assert len(normalization.lines) == 1
    evidence = normalization.lines[0].classification_evidence
    assert evidence is not None
    source_documents = {
        code.source_document
        for code in evidence.document_hs_codes
        if code.normalized_code == "39012090"
    }
    assert source_documents >= {
        "bill_of_lading.pdf",
        "helper_customs_review.pdf",
    }


@pytest.mark.asyncio
async def test_live_run_20260618_snippets_reconcile_to_hardened_set1_result() -> None:
    """Live OCR snippets isolate prepared-output CN codes from current evidence."""

    bundle = _live_run_20260618_snippet_bundle()
    source_document_types = {
        document.filename: document.document_type
        for document in bundle.documents
    }

    normalization = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types=source_document_types,
        primary_goods_document=bundle.primary_goods_document,
    )

    assert len(normalization.lines) == 1
    line = normalization.lines[0]
    assert line.description == "PE - HDPE PIPE - HOSTALEN CRP100 BLACK"
    assert line.value == "25,712.50 EUR"
    assert line.currency == "EUR"
    assert line.origin_country == "DE"
    assert line.origin_country != "Pays d"
    assert line.classification_evidence is not None
    document_codes = {
        code.normalized_code
        for code in line.classification_evidence.document_hs_codes
    }
    assert "39012090" in document_codes
    source_documents = {
        code.source_document
        for code in line.classification_evidence.document_hs_codes
        if code.normalized_code == "39012090"
    }
    assert source_documents >= {"Bill_of_Landing.pdf"}
    assert "helper_customs_review.pdf" not in source_documents
    source_codes = {
        code.source_document: code
        for code in line.classification_evidence.document_hs_codes
        if code.normalized_code == "39012090"
    }
    assert source_codes["Bill_of_Landing.pdf"].usable_for == ["review_only"]
    assert source_codes["Bill_of_Landing.pdf"].evidence_strength == "audit_only"
    prior = next(
        item
        for item in bundle.prior_customs_outputs
        if item.source_document == "helper_customs_review.pdf"
    )
    assert prior.value_for(PriorCustomsOutputField.COMMODITY_CODE).normalized_value == "39012090"

    generic_result = hostalen_classification_result().model_copy(
        update={
            "taric_code": "3901200000",
            "taric_code_formatted": "3901.20.00.00",
            "description": "Polymers of ethylene, specific gravity >= 0.94",
            "selection_decision_source": "chapter39_primary_form_guardrail",
        },
        deep=True,
    )
    processor = _processor(classifier=FakeClassifier(generic_result))

    job = await _run_document_bundle_job(
        processor,
        _uploaded_invoice(bundle),
        job_id="set1-live-snippets-20260618",
    )

    assert len(job.items) == 1
    assert job.status is JobStatus.AWAITING_REVIEW
    assert job.processed_items == 1
    assert job.line_set_integrity is not None
    # Stable source IDs now preserve the row through normalization. Missing
    # source fields and provisional classification still require human review.
    assert job.line_set_integrity.status.value == "ready"
    assert not job.line_set_integrity.issues
    assert job.approved_extraction_handoff is None
    item = job.items[0]
    assert item.description == "PE - HDPE PIPE - HOSTALEN CRP100 BLACK"
    assert item.taric_code is None
    assert item.status is ItemStatus.REQUIRES_INPUT
    assert item.origin_country is None
    assert item.origin_country != "Pays d"
    assert item.invoice_value == 25712.5
    assert item.currency == "EUR"
    assert len(job.classification_workbenches) == 1
    assert len(job.declaration_classification_workbenches) == 1
    assert len(job.declaration_taric_enrichments) == 1
    assert job.declaration_valuation_worksheet is None
    assert len(processor.declaration_classifier.items) == 1


@pytest.mark.asyncio
async def test_document_bundle_pipeline_classifier_context_contains_set1_decisive_evidence() -> None:
    """The classifier receives SET_1 density, packing, source-code, and no-article evidence."""

    fake_classifier = FakeClassifier(hostalen_classification_result())
    processor = _processor(classifier=fake_classifier)

    await _run_document_bundle_job(processor, _uploaded_invoice(hostalen_document_bundle()))

    context = fake_classifier.items[0].additional_context or ""
    assert "density 0.959 g/cm3" in context
    assert "935 bags" in context
    assert "17 pallets" in context
    assert "39012090" in context
    assert "Finished-article indicators: none evidenced" in context


@pytest.mark.asyncio
async def test_document_bundle_path_logs_hardened_pipeline_evidence_counts(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Document-bundle processing logs the selected hardened route and evidence counts."""

    caplog.set_level(logging.INFO, logger="customs_assistant.batch.processor")
    processor = _processor()

    await _run_document_bundle_job(
        processor,
        _uploaded_invoice(hostalen_document_bundle()),
        job_id="set1-logging",
    )

    record = next(
        item
        for item in caplog.records
        if getattr(item, "event", "") == "batch.decision_pipeline.selected"
    )
    assert "batch.decision_pipeline.selected" in caplog.text
    assert "hardened_document_bundle" in caplog.text
    assert "normalized_lines=1" in caplog.text
    assert "document_hs_codes=1" in caplog.text
    assert "density_present=1" in caplog.text
    assert record.value == "hardened_document_bundle"
    assert record.normalized_line_count == 1
    assert record.document_hs_codes_count == 1
    assert record.density_present_count == 1


@pytest.mark.asyncio
async def test_document_bundle_with_no_lines_does_not_silently_use_legacy_classifier() -> None:
    """Document bundles with no normalizable goods lines do not fall back to legacy."""

    source_bundle = hostalen_document_bundle()
    bundle = source_bundle.model_copy(
        update={
            "declaration_facts": source_bundle.declaration_facts.model_copy(
                update={"goods": GoodsDeclarationFacts(lines=[])},
                deep=True,
            )
        },
        deep=True,
    )
    processor = _processor()

    job = await _run_document_bundle_job(
        processor,
        _uploaded_invoice(bundle),
        job_id="set1-empty-lines",
    )

    assert processor.extractor.extract_items.call_count == 0
    assert processor.classifier.classify_item.call_count == 0
    assert processor.valuator.extract_supporting_context.call_count == 0
    assert job.status == JobStatus.BLOCKED_BEFORE_DECISION
    assert job.error is not None
    assert "goods line" in job.error.casefold()
    assert job.document_validation_report is not None
    assert any(
        issue.issue_id == "pre_decision_no_normalized_goods_lines"
        for issue in job.document_validation_report.issues
    )


@pytest.mark.asyncio
async def test_document_bundle_pipeline_promotes_document_expansion_over_wrong_pipe() -> None:
    """A wrong SET_1 pipe candidate is superseded by confirmed document expansion."""

    wrong_result = hostalen_classification_result(selected_code="3917211010").model_copy(
        update={
            "description": "Rigid tubes, pipes and hoses of polymers of ethylene",
            "reasoning": "Model treated HDPE PIPE wording as a finished pipe.",
            "alternatives": [
                Alternative(
                    code="3901209000",
                    description="Polymers of ethylene, specific gravity >= 0.94",
                    reason_rejected="Model did not use the document-supplied code.",
                )
            ],
        },
        deep=True,
    )
    processor = _processor(classifier=FakeClassifier(wrong_result))

    job = await _run_document_bundle_job(
        processor,
        _uploaded_invoice(hostalen_document_bundle()),
        job_id="set1-wrong-pipe",
    )

    workbench = job.classification_workbenches[0]
    candidates = {candidate.taric_code: candidate for candidate in workbench.candidates}
    assert "3917211010" in candidates
    assert "3901209000" in candidates
    assert candidates["3901209000"].source is (
        DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED_EXPANDED
    )
    assert candidates["3901209000"].selected is True
    assert candidates["3917211010"].selected is False
    assert not any(action.action_id == "source_code_mismatch" for action in workbench.review_actions)
    item = job.items[0]
    assert item.status == ItemStatus.REQUIRES_INPUT
    assert item.filing_readiness is not None
    assert item.filing_readiness.declaration_ready is False

    assert job.decision_synthesis is not None
    line_summary = job.decision_synthesis.line_summaries[0]
    review_text = " ".join(
        [
            line_summary.classification_decision,
            line_summary.classification_reasoning,
            " ".join(line_summary.blockers),
            " ".join(alternative.reason_rejected for alternative in item.alternatives),
            " ".join(action.reason for action in workbench.review_actions),
        ]
    ).lower()
    assert "3917211010" in review_text
    assert "document" in review_text
    assert "primary-form" in review_text or "3901209000" in review_text


@pytest.mark.asyncio
async def test_document_bundle_pipeline_prefers_document_expansion_over_generic_same_hs_code(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Document CN expansion should supersede a generic 3901200000 guardrail result."""

    caplog.set_level(logging.INFO, logger="customs_assistant.batch.declaration_classification")
    generic_result = hostalen_classification_result().model_copy(
        update={
            "taric_code": "3901200000",
            "taric_code_formatted": "3901.20.00.00",
            "description": "Polymers of ethylene, specific gravity >= 0.94",
            "selection_decision_source": "chapter39_primary_form_guardrail",
            "alternatives": [
                Alternative(
                    code="3917211010",
                    description="Rigid tubes, pipes and hoses of polymers of ethylene",
                    reason_rejected="Rejected by primary-form evidence.",
                )
            ],
        },
        deep=True,
    )
    processor = _processor(classifier=FakeClassifier(generic_result))

    job = await _run_document_bundle_job(
        processor,
        _uploaded_invoice(hostalen_document_bundle()),
        job_id="set1-generic-same-hs",
    )

    item = job.items[0]
    assert item.taric_code == "3901209000"
    assert format_taric_display(item.taric_code) == "3901.20.90.00"
    assert format_taric_display(item.taric_code) != "3901.20.00.00"
    candidates = {candidate.taric_code: candidate for candidate in job.classification_workbenches[0].candidates}
    assert candidates["3901200000"].selected is False
    assert candidates["3901209000"].selected is True
    assert candidates["3901209000"].source is (
        DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED_EXPANDED
    )
    assert candidates["3917211010"].selected is False
    messages = [record.getMessage() for record in caplog.records]
    assert any(
        "classification.normalized_line_id line_id=decl-line-001 document_hs_cn_codes=39012090"
        in message
        for message in messages
    )
    assert any(
        "classification.document_code_expansion input=39012090 output=3901209000"
        in message
        for message in messages
    )
    assert any(
        "classification.selected_candidate_before_promotion line_id=decl-line-001 code=3901200000"
        in message
        for message in messages
    )
    assert any(
        "classification.selected_candidate_after_promotion line_id=decl-line-001 code=3901209000"
        in message
        for message in messages
    )
    assert any(
        "classification.generic_placeholder_superseded from=3901200000 to=3901209000 source=document_supplied_expanded"
        in message
        for message in messages
    )


def test_document_bundle_review_ui_displays_cn_for_expanded_taric_code() -> None:
    """Review UI should show the precise CN/TARIC display, not generic 3901.20.00.00."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
        taric_code="3901209000",
        classification_candidate_confirmed=True,
        classification_confidence=ConfidenceLevel.HIGH,
        status=ItemStatus.SUCCESS,
        invoice_value=Decimal("25712.50"),
        currency="EUR",
    )

    row = review_grid_row_payload(0, item)

    assert row["taric_code"] in {"39012090", "3901.20.90", "3901.20.90.00"}
    assert row["taric_code"] != "3901.20.00.00"
    assert row["taric_code_raw"] == "3901209000"
    assert row["approval_blocked"] is False

    panel_html = to_xml(ItemDetailPanel("set1-ui-expanded", 0, item))
    assert "3901.20.00.00" not in panel_html
    assert "3901.20.90" in panel_html or "39012090" in panel_html
    assert 'value="3901209000"' in panel_html


def test_document_bundle_review_ui_blocks_intermediate_generic_taric_code() -> None:
    """A generic 0000 TARIC placeholder must not appear as an approved code."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
        taric_code="3901200000",
        classification_candidate_confirmed=True,
        classification_confidence=ConfidenceLevel.HIGH,
        status=ItemStatus.SUCCESS,
        invoice_value=Decimal("25712.50"),
        currency="EUR",
        approved=True,
    )

    row = review_grid_row_payload(0, item)

    assert row["taric_code"] != "3901.20.00.00"
    assert row["taric_code_raw"] == "3901200000"
    assert row["approval_blocked"] is True
    assert row["approved"] is False
    assert row["select"] is False
    assert row["workflow_key"] == "blocked"
    assert "Approved" not in str(row["review_reason_summary"])
    assert "declarable 10-digit TARIC code is required" in str(row["approval_missing"])

    panel_html = to_xml(ItemDetailPanel("set1-ui-intermediate", 0, item))
    assert "3901.20.00.00" not in panel_html
    assert "declarable 10-digit TARIC code is required" in panel_html
    assert 'value="3901200000"' in panel_html


@pytest.mark.asyncio
async def test_document_bundle_pipeline_does_not_display_generic_code_when_expansion_fails(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """If CN expansion fails, the UI row shows document CN and blocks TARIC review."""

    caplog.set_level(logging.INFO, logger="customs_assistant.batch.declaration_classification")
    generic_result = hostalen_classification_result().model_copy(
        update={
            "taric_code": "3901200000",
            "taric_code_formatted": "3901.20.00.00",
            "description": "Polymers of ethylene, specific gravity >= 0.94",
            "selection_decision_source": "chapter39_primary_form_guardrail",
            "alternatives": [
                Alternative(
                    code="3917211010",
                    description="Rigid tubes, pipes and hoses of polymers of ethylene",
                    reason_rejected="Rejected by primary-form evidence.",
                )
            ],
        },
        deep=True,
    )
    expansion_provider = FailingExpansionProvider()
    processor = _processor(
        classifier=FakeClassifier(generic_result),
        expansion_provider=expansion_provider,
    )

    job = await _run_document_bundle_job(
        processor,
        _uploaded_invoice(hostalen_document_bundle()),
        job_id="set1-generic-expansion-fails",
    )

    item = job.items[0]
    workbench = job.classification_workbenches[0]
    candidates = {candidate.taric_code: candidate for candidate in workbench.candidates}
    assert expansion_provider.codes == ["39012090"]
    assert item.status is ItemStatus.REQUIRES_INPUT
    assert item.taric_code == "39012090"
    assert format_taric_display(item.taric_code) == "3901.20.90"
    assert format_taric_display(item.taric_code) != "3901.20.00.00"
    assert candidates["39012090"].selected is True
    assert candidates["3901200000"].selected is False
    assert any(
        action.action_id == "declarable_taric_required" and action.blocking
        for action in workbench.review_actions
    )
    messages = [record.getMessage() for record in caplog.records]
    assert any(
        "classification.document_code_expansion input=39012090 output=(error)" in message
        for message in messages
    )


def test_document_bundle_origin_prefers_certificate_over_movement_line_fact(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A.TR movement origin must not outrank certificate product-origin evidence."""

    caplog.set_level(logging.INFO, logger="customs_assistant.batch.declaration_lines")
    bundle = hostalen_document_bundle()
    original_line = bundle.declaration_facts.goods.lines[0]
    movement_origin = DeclarationFact(
        key="goods.origin_country",
        category=DeclarationFactCategory.COUNTRY,
        value="Turkey",
        confidence=0.9,
        anchors=[
            DeclarationSourceAnchor(
                source_document="A_TR.pdf",
                source_type=DocumentType.ATR_MOVEMENT_CERTIFICATE.value,
                field_path="goods.origin_country",
                excerpt="A.TR movement certificate",
                confidence=0.9,
            )
        ],
    )
    certificate_origin = DeclarationFact(
        key="country.origin_country",
        category=DeclarationFactCategory.COUNTRY,
        value="European Union (Germany)",
        confidence=0.95,
        anchors=[
            DeclarationSourceAnchor(
                source_document="certificat_origin.pdf",
                source_type=DocumentType.CERTIFICATE_OF_ORIGIN.value,
                field_path="country.origin_country",
                excerpt="Country of Origin: European Union (Germany)",
                confidence=0.95,
            )
        ],
    )
    facts = bundle.declaration_facts.model_copy(
        update={
            "goods": GoodsDeclarationFacts(
                lines=[
                    original_line.model_copy(
                        update={"origin_country": movement_origin},
                        deep=True,
                    )
                ]
            ),
            "countries": CountryDeclarationFacts(origin_country=certificate_origin),
        },
        deep=True,
    )

    normalization = normalize_declaration_lines(
        facts,
        source_document_types={
            document.filename: document.document_type
            for document in bundle.documents
        },
        primary_goods_document=bundle.primary_goods_document,
    )

    assert normalization.lines[0].origin_country == "DE"
    messages = [record.getMessage() for record in caplog.records]
    assert any(
        "origin.candidates_found" in message
        and "candidate_count=2" in message
        and "source_count=2" in message
        for message in messages
    )
    assert any(
        (
            "origin.candidate_rejected reason=atr_movement_not_product_origin_proof "
            "source_type=atr_movement_certificate field_path=goods.origin_country confidence=0.90"
        )
        in message
        for message in messages
    )
    assert any(
        (
            "origin.product_origin_selected country=DE source_type=certificate_of_origin "
            "field_path=country.origin_country confidence=0.95 reason=accepted_certificate_origin_field"
        )
        in message
        for message in messages
    )


def _origin_result_for_mapping(
    source_country: str | None,
    *,
    required_evidence: list[str] | None = None,
) -> DeclarationOriginPreferenceResult:
    """Build a compact declaration-origin result for final item mapping tests."""

    return DeclarationOriginPreferenceResult(
        line_id="decl-line-001",
        taric_code="3901209000",
        source_country=source_country,
        destination_market="EU",
        status=DeclarationOriginPreferenceStatus.MISSING_EVIDENCE
        if required_evidence
        else DeclarationOriginPreferenceStatus.DOES_NOT_QUALIFY,
        preference_eligible=False,
        required_evidence=required_evidence or [],
        missing_evidence=required_evidence or [],
        finality="requires_input" if required_evidence else "final",
        summary="Origin mapping summary",
        explanation="Origin mapping explanation",
    )


def test_apply_declaration_origin_replaces_invalid_item_origin_with_result_source() -> None:
    """A label fragment already on the item is replaced by a valid origin result."""

    item = ProcessedLineItem(
        line_number=1,
        description="HOSTALEN CRP100 BLACK",
        origin_country="Pays d",
    )

    _apply_declaration_origin_to_item(
        item,
        _origin_result_for_mapping("DE"),
    )

    assert _is_valid_origin_country("DE") is True
    assert _is_valid_origin_country("Pays d") is False
    assert item.origin_country == "DE"
    assert any("replaced from 'Pays d'" in note for note in item.origin_evidence)


def test_apply_declaration_origin_keeps_valid_item_origin_when_result_missing() -> None:
    """A valid item origin remains when the origin result has no source country."""

    item = ProcessedLineItem(
        line_number=1,
        description="HOSTALEN CRP100 BLACK",
        origin_country="DE",
    )

    _apply_declaration_origin_to_item(
        item,
        _origin_result_for_mapping(None),
    )

    assert item.origin_country == "DE"
    assert item.origin_review_required is False


def test_apply_declaration_origin_requires_review_when_all_origin_values_invalid() -> None:
    """Missing or invalid mapped origin values force origin review."""

    item = ProcessedLineItem(
        line_number=1,
        description="HOSTALEN CRP100 BLACK",
        origin_country="Pays d",
    )

    _apply_declaration_origin_to_item(
        item,
        _origin_result_for_mapping("Country of Origin"),
    )

    assert item.origin_country is None
    assert item.origin_review_required is True
    assert "source_country" in item.missing_information
    assert any("requires review" in note for note in item.origin_evidence)


def test_atr_movement_origin_does_not_set_product_origin_without_certificate() -> None:
    """A.TR origin text is movement evidence only, not product-origin country."""

    bundle = hostalen_document_bundle()
    original_line = bundle.declaration_facts.goods.lines[0]
    movement_origin = DeclarationFact(
        key="goods.origin_country",
        category=DeclarationFactCategory.COUNTRY,
        value="Turkey",
        confidence=0.9,
        anchors=[
            DeclarationSourceAnchor(
                source_document="A_TR.pdf",
                source_type=DocumentType.ATR_MOVEMENT_CERTIFICATE.value,
                field_path="goods.origin_country",
                excerpt="A.TR movement certificate",
                confidence=0.9,
            )
        ],
    )
    facts = bundle.declaration_facts.model_copy(
        update={
            "goods": GoodsDeclarationFacts(
                lines=[
                    original_line.model_copy(
                        update={"origin_country": movement_origin},
                        deep=True,
                    )
                ]
            ),
            "countries": CountryDeclarationFacts(origin_country=None),
        },
        deep=True,
    )

    normalization = normalize_declaration_lines(
        facts,
        source_document_types={
            **{
                document.filename: document.document_type
                for document in bundle.documents
            },
            "A_TR.pdf": DocumentType.ATR_MOVEMENT_CERTIFICATE,
        },
        primary_goods_document=bundle.primary_goods_document,
    )

    assert normalization.lines[0].origin_country is None


def test_extract_country_line_value_rejects_bilingual_label_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Label-only bilingual origin lines are not origin-country values."""

    caplog.set_level(
        logging.DEBUG,
        logger="customs_assistant.batch.document_intelligence.reconciler.extractors.origin",
    )
    reconciler = DocumentReconciler()

    assert (
        reconciler._extract_country_line_value(
            "Country of Origin - Pays d'origine",
            _ORIGIN_LABELS,
        )
        is None
    )
    messages = [record.getMessage() for record in caplog.records]
    assert any(
        "origin.country_label_fragment_rejected reason=label_fragment" in message
        for message in messages
    )


def test_extract_country_line_value_uses_nearby_country_context() -> None:
    """Label-only origin rows can use nearby country cells or next lines."""

    reconciler = DocumentReconciler()

    assert (
        reconciler._extract_country_line_value(
            "Country of Origin - Pays d'origine",
            _ORIGIN_LABELS,
            context_values=["Germany"],
        )
        == "Germany"
    )
    assert (
        reconciler._extract_country_line_value(
            "Country of Origin - Pays d'origine | European Union (Germany)",
            _ORIGIN_LABELS,
        )
        == "European Union (Germany)"
    )


def test_reconciler_origin_label_only_uses_next_ocr_line() -> None:
    """The document reconciler uses the next OCR line for label-only origin rows."""

    bundle = DocumentReconciler().reconcile_text(
        """
        Certificate of Origin
        Country of Origin - Pays d'origine
        European Union (Germany)
        """,
        filename="certificat_origin.pdf",
        document_type_override=DocumentType.CERTIFICATE_OF_ORIGIN,
    )

    assert bundle.origin_evidence.claimed_origin is not None
    assert bundle.origin_evidence.claimed_origin.value == "European Union (Germany)"
    assert bundle.declaration_facts.countries.origin_country is not None
    assert bundle.declaration_facts.countries.origin_country.value == "European Union (Germany)"


def test_normalize_origin_country_rejects_labels_and_eu_without_member_state(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Origin normalization returns ISO country codes only when a country is present."""

    caplog.set_level(logging.DEBUG, logger="customs_assistant.batch.declaration_lines")
    assert _normalize_origin_country_text("Pays d") is None
    assert _normalize_origin_country_text("Country of Origin") is None
    assert _normalize_origin_country_text("Origin") is None
    assert _normalize_origin_country_text("Germany") == "DE"
    assert _normalize_origin_country_text("Deutschland") == "DE"
    assert _normalize_origin_country_text("European Union (Germany)") == "DE"
    assert _normalize_origin_country_text("EU (Germany)") == "DE"
    assert _normalize_origin_country_text("European Union") is None
    messages = [record.getMessage() for record in caplog.records]
    assert any(
        "origin.country_label_fragment_rejected reason=label_fragment" in message
        for message in messages
    )
    assert any("origin.origin_needs_review reason=eu_only" in message for message in messages)


def test_document_bundle_origin_ignores_bilingual_label_fragment() -> None:
    """Bilingual country labels must not survive as product-origin values."""

    bundle = hostalen_document_bundle()
    original_line = bundle.declaration_facts.goods.lines[0]
    extracted_value = DocumentReconciler()._extract_country_line_value(
        "Country of Origin - Pays d'origine: Germany",
        (
            "country of origin",
            "declared origin",
            "claimed origin",
            "preferential origin",
            "origin country",
            "pays d'origine",
            "pays d origine",
        ),
    )
    certificate_origin = DeclarationFact(
        key="country.origin_country",
        category=DeclarationFactCategory.COUNTRY,
        value=extracted_value,
        confidence=0.95,
        anchors=[
            DeclarationSourceAnchor(
                source_document="certificat_origin.pdf",
                source_type=DocumentType.CERTIFICATE_OF_ORIGIN.value,
                field_path="country.origin_country",
                excerpt="Country of Origin - Pays d'origine: Germany",
                confidence=0.95,
            )
        ],
    )
    facts = bundle.declaration_facts.model_copy(
        update={
            "goods": GoodsDeclarationFacts(
                lines=[
                    original_line.model_copy(
                        update={"origin_country": None},
                        deep=True,
                    )
                ]
            ),
            "countries": CountryDeclarationFacts(origin_country=certificate_origin),
        },
        deep=True,
    )

    normalization = normalize_declaration_lines(
        facts,
        source_document_types={
            document.filename: document.document_type
            for document in bundle.documents
        },
        primary_goods_document=bundle.primary_goods_document,
    )

    assert extracted_value != "Pays d"
    assert normalization.lines[0].origin_country == "DE"


@pytest.mark.asyncio
async def test_document_bundle_pipeline_origin_ui_value_uses_certificate_member_state(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Final UI-facing item origin must be DE, never a bilingual label fragment."""

    caplog.set_level(logging.INFO, logger="customs_assistant.batch.decision_pipeline")
    bundle = hostalen_document_bundle()
    original_line = bundle.declaration_facts.goods.lines[0]
    certificate_origin = DeclarationFact(
        key="country.origin_country",
        category=DeclarationFactCategory.COUNTRY,
        value="European Union (Germany)",
        confidence=0.95,
        anchors=[
            DeclarationSourceAnchor(
                source_document="certificat_origin.pdf",
                source_type=DocumentType.CERTIFICATE_OF_ORIGIN.value,
                field_path="country.origin_country",
                excerpt="Country of Origin - Pays d'origine | European Union (Germany)",
                confidence=0.95,
            )
        ],
    )
    bundle = bundle.model_copy(
        update={
            "declaration_facts": bundle.declaration_facts.model_copy(
                update={
                    "goods": GoodsDeclarationFacts(
                        lines=[
                            original_line.model_copy(
                                update={"origin_country": None},
                                deep=True,
                            )
                        ]
                    ),
                    "countries": CountryDeclarationFacts(origin_country=certificate_origin),
                },
                deep=True,
            )
        },
        deep=True,
    )
    processor = _processor()

    job = await _run_document_bundle_job(
        processor,
        _uploaded_invoice(bundle),
        job_id="set1-origin-ui-member-state",
    )

    assert job.items[0].origin_country == "DE"
    assert "Pays d" not in (job.items[0].origin_country or "")
    messages = [record.getMessage() for record in caplog.records]
    assert any("origin.normalized_origin_country country=DE source=line" in message for message in messages)


@pytest.mark.asyncio
async def test_non_document_bundle_keeps_legacy_path(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Uploads without document bundles still use the legacy extraction/classification path."""

    caplog.set_level(logging.INFO, logger="customs_assistant.batch.processor")
    processor = BatchProcessor(requests_per_minute=999)
    processor.extractor.extract_items = AsyncMock(
        return_value=(
            [
                {
                    "description": "PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
                    "value": 25712.50,
                    "currency": "EUR",
                    "quantity": 23.375,
                    "unit": "MT",
                }
            ],
            date(2024, 2, 9),
        )
    )

    async def classify_item(item: object, **_kwargs: object) -> object:
        item.taric_code = "3901209000"
        return item

    async def valuate_item(item: object, **_kwargs: object) -> object:
        item.customs_value = item.invoice_value
        return item

    processor.classifier.classify_item = AsyncMock(side_effect=classify_item)
    processor.valuator.valuate_item = AsyncMock(side_effect=valuate_item)
    job_id = "legacy-set1"
    processor.jobs[job_id] = BatchJob(job_id=job_id)

    await processor._process_job(job_id, _uploaded_invoice())

    processor.extractor.extract_items.assert_awaited_once()
    processor.classifier.classify_item.assert_awaited_once()
    processor.valuator.valuate_item.assert_awaited_once()
    job = processor.jobs[job_id]
    assert job.status == JobStatus.COMPLETE
    assert len(job.items) == 1
    record = next(
        item
        for item in caplog.records
        if getattr(item, "event", "") == "batch.decision_pipeline.selected"
    )
    assert "batch.decision_pipeline.selected" in caplog.text
    assert "legacy_invoice_extraction" in caplog.text
    assert record.value == "legacy_invoice_extraction"
    assert record.normalized_line_count == 0
    assert record.document_hs_codes_count == 0
    assert record.density_present_count == 0
