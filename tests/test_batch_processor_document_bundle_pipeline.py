"""BatchProcessor document-bundle decision pipeline regressions."""

from __future__ import annotations

import asyncio
import logging
from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationCandidateSource,
    DocumentCodeCandidateExpansion,
)
from customs_assistant.batch.document_intelligence import (
    CountryDeclarationFacts,
    DeclarationFact,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    GoodsDeclarationFacts,
)
from customs_assistant.batch.declaration_lines import normalize_declaration_lines
from customs_assistant.batch.document_intelligence.validation import (
    DocumentValidationReport,
    DocumentValidationStatus,
)
from customs_assistant.batch.models import BatchJob, ItemStatus, JobStatus, UploadedInvoice
from customs_assistant.batch.processor import BatchProcessor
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
    ) -> list[DocumentCodeCandidateExpansion]:
        """Expand SET_1's source CN code to the expected TARIC code."""

        _ = language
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


class FakeValuationProvider:
    """Declaration valuation fake that avoids live duty and FX services."""

    async def calculate(self, valuation_input: object, item_info: object) -> ValuationResult:
        """Return a deterministic Method A valuation result."""

        _ = item_info
        customs_value = Decimal(str(getattr(valuation_input, "base_price")))
        return ValuationResult(
            transaction_value=customs_value,
            currency=str(getattr(valuation_input, "currency")),
            customs_value=customs_value,
            valuation_method="Method A - Transaction Value",
            confidence=ConfidenceLevel.HIGH,
            finality="final",
            duty_rate=Decimal("0"),
            duty_amount=Decimal("0"),
            total_landed_cost=customs_value,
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


def _uploaded_invoice(bundle: DocumentBundle | None = None) -> UploadedInvoice:
    """Build an uploaded invoice with an optional passing document bundle report."""

    return UploadedInvoice(
        filename="set1.pdf",
        file_type="pdf",
        raw_content=b"%PDF synthetic",
        ocr_verified=bool(bundle),
        document_bundle=bundle,
        document_validation_report=(
            DocumentValidationReport(
                status=DocumentValidationStatus.PASS,
                can_process=True,
            )
            if bundle is not None
            else None
        ),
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
        if item.message == "batch.decision_pipeline.selected"
    )
    assert getattr(record, "value") == "hardened_document_bundle"
    assert getattr(record, "normalized_line_count") == 1
    assert getattr(record, "document_hs_codes_count") == 1
    assert getattr(record, "density_present_count") == 1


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
    assert job.status == JobStatus.ERROR
    assert job.error is not None
    assert "normalized declaration lines" in job.error
    assert "Document bundle" in job.error


@pytest.mark.asyncio
async def test_document_bundle_pipeline_blocks_wrong_pipe_candidate() -> None:
    """A wrong SET_1 pipe candidate is blocked by document code and physical evidence."""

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
    mismatch = next(action for action in workbench.review_actions if action.action_id == "source_code_mismatch")
    assert mismatch.blocking is True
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
            " ".join(action.reason for action in workbench.review_actions),
        ]
    ).lower()
    assert "3917211010" in review_text
    assert "document" in review_text
    assert "physical evidence" in review_text
    assert "conflict" in review_text or "conflicts" in review_text


@pytest.mark.asyncio
async def test_document_bundle_pipeline_prefers_document_expansion_over_generic_same_hs_code() -> None:
    """Document CN expansion should supersede a generic 3901200000 guardrail result."""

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
    candidates = {candidate.taric_code: candidate for candidate in job.classification_workbenches[0].candidates}
    assert candidates["3901200000"].selected is False
    assert candidates["3901209000"].selected is True
    assert candidates["3901209000"].source is (
        DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED_EXPANDED
    )


def test_document_bundle_origin_prefers_certificate_over_movement_line_fact() -> None:
    """A.TR movement origin must not outrank certificate product-origin evidence."""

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
        if item.message == "batch.decision_pipeline.selected"
    )
    assert getattr(record, "value") == "legacy_invoice_extraction"
