"""PIPE-001 tests for primary invoice and evidence eligibility gating."""

from __future__ import annotations

import logging
from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import (
    DetectedDocumentsPanel,
    DocumentEvidencePanel,
)
from customs_assistant.batch.decision_pipeline import BatchDecisionPipeline
from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationCandidateSource,
    DocumentCodeCandidateExpansion,
)
from customs_assistant.batch.declaration_lines import normalize_declaration_lines
from customs_assistant.batch.declaration_valuation import (
    declaration_valuation_input_from_lines,
    declaration_valuation_shipment_input_from_bundle,
)
from customs_assistant.batch.document_intelligence import (
    CountryDeclarationFacts,
    CurrencyDeclarationFacts,
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentEvidenceUse,
    DocumentLink,
    DocumentRecord,
    DocumentRole,
    DocumentTriageGroup,
    DocumentTriageResult,
    DocumentType,
    DocumentValidationEngine,
    DocumentValidationSeverity,
    DocumentValidationStatus,
    GoodsDeclarationFacts,
    GoodsLineCandidate,
    IncotermDeclarationFacts,
    InvoiceDeclarationFacts,
    PackageDeclarationFacts,
    PartyDeclarationFacts,
    TransportDeclarationFacts,
)
from customs_assistant.batch.document_intelligence.models import (
    SupportingFactReliability,
    document_evidence_strength_for_field,
    document_evidence_uses,
    document_fact_reliability,
    document_field_evidence_uses,
    document_legal_function,
    document_source_reliability_for_field,
)
from customs_assistant.batch.models import (
    BatchJob,
    ItemStatus,
    JobStatus,
    UploadedInvoice,
)
from customs_assistant.batch.processor import BatchProcessor
from customs_assistant.core.duty_service import DutyResult
from customs_assistant.core.models import (
    Alternative,
    ClassificationResult,
    ConfidenceLevel,
    EvidenceProvenance,
    Item,
    ValuationResult,
)


def _document(
    filename: str,
    document_type: DocumentType,
    role: DocumentRole,
    *,
    page_range: list[int] | None = None,
) -> DocumentRecord:
    """Return a typed document record for eligibility tests."""

    return DocumentRecord(
        document_id=f"pipeline-document:{filename}",
        filename=filename,
        document_type=document_type,
        role=role,
        confidence=0.92,
        page_range=page_range or [1],
    )


class FakeDeclarationClassifier:
    """Deterministic declaration classifier fake for processor route tests."""

    def __init__(self) -> None:
        self.items: list[Item] = []

    async def classify(self, item: Item) -> ClassificationResult:
        """Return the SET_1 HDPE primary-form classification."""

        self.items.append(item)
        return ClassificationResult(
            taric_code="3901209000",
            taric_code_formatted="3901.20.90.00",
            description="Polymers of ethylene, specific gravity >= 0.94",
            confidence=ConfidenceLevel.HIGH,
            confidence_reasoning="Density, packing, and document CN evidence are present.",
            reasoning="HDPE in bags on pallets is primary-form polyethylene, not a finished pipe.",
            selection_decision_source="chapter39_primary_form_guardrail",
            alternatives=[
                Alternative(
                    code="3917211010",
                    description="Rigid tubes, pipes and hoses of polymers of ethylene",
                    reason_rejected=(
                        "Rejected because no finished pipe dimensions, pieces, coils, or bundles "
                        "are evidenced; bags/pallets and density 0.959 support primary-form HDPE."
                    ),
                )
            ],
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


class FakePipeDeclarationClassifier(FakeDeclarationClassifier):
    """Classifier fake that selects the unsafe finished-pipe code."""

    async def classify(self, item: Item) -> ClassificationResult:
        """Return a deterministic SET_1 mismatch classification."""

        self.items.append(item)
        return ClassificationResult(
            taric_code="3917211010",
            taric_code_formatted="3917.21.10.10",
            description="Rigid tubes, pipes and hoses of polymers of ethylene",
            confidence=ConfidenceLevel.HIGH,
            confidence_reasoning="Unsafe model result based on PIPE wording.",
            reasoning="Model treated the goods as finished pipe without resolving document evidence.",
            alternatives=[
                Alternative(
                    code="3901209000",
                    description="Polymers of ethylene, specific gravity >= 0.94",
                    reason_rejected="Model alternative conflicts with the selected pipe code.",
                )
            ],
        )


class FakeExpansionProvider:
    """Document-code expansion fake used instead of live TARIC."""

    async def expand(
        self,
        code: str,
        *,
        language: str | None = None,
        reference_date: date | None = None,
    ) -> list[DocumentCodeCandidateExpansion]:
        """Expand the SET_1 document CN to one TARIC candidate."""

        _ = language, reference_date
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
    """Declaration valuation fake used instead of live duty/FX services."""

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
            notes=list(getattr(valuation_input, "warnings", []) or []),
            duty_rate=Decimal("0"),
            duty_amount=Decimal("0"),
            total_landed_cost=customs_value,
        )


def _fact(key: str, value: object) -> DeclarationFact:
    """Return an invoice declaration fact."""

    return _declaration_fact(key, DeclarationFactCategory.INVOICE, value)


def _declaration_fact(
    key: str,
    category: DeclarationFactCategory,
    value: object,
    *,
    source_document: str = "commercial_invoice.pdf",
    source_type: str = "commercial_invoice",
    field_path: str | None = None,
    excerpt: str | None = None,
) -> DeclarationFact:
    """Return a sourced declaration fact for document-bundle tests."""

    return DeclarationFact(
        key=key,
        category=category,
        value=value,
        confidence=0.95,
        material=True,
        anchors=[
            DeclarationSourceAnchor(
                source_document=source_document,
                source_type=source_type,
                field_path=field_path or key,
                excerpt=excerpt or str(value),
                page_number=1,
                confidence=0.95,
            )
        ],
    )


def _invoice_facts() -> DeclarationFactBundle:
    """Return minimal primary commercial invoice facts."""

    return DeclarationFactBundle(
        invoice=InvoiceDeclarationFacts(
            invoice_number=_fact("invoice.invoice_number", "CI-2026-001"),
            invoice_date=_fact("invoice.invoice_date", "2026-06-01"),
            goods_value=_fact("invoice.goods_value", "25712.50"),
            total_amount=_fact("invoice.total_amount", "25712.50"),
        )
    )


def _hostalen_declaration_facts() -> DeclarationFactBundle:
    """Return declaration facts with SET_1 Hostalen classification evidence."""

    goods_line = DeclarationGoodsLine(
        line_id="goods-001",
        description=_declaration_fact(
            "goods.goods-001.description",
            DeclarationFactCategory.GOODS,
            "PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
        ),
        quantity=_declaration_fact("goods.goods-001.quantity", DeclarationFactCategory.GOODS, "23.375"),
        unit=_declaration_fact("goods.goods-001.unit", DeclarationFactCategory.GOODS, "MT"),
        value=_declaration_fact("goods.goods-001.value", DeclarationFactCategory.GOODS, "25,712.50 EUR"),
        currency=_declaration_fact("goods.goods-001.currency", DeclarationFactCategory.GOODS, "EUR"),
        origin_country=_declaration_fact("goods.goods-001.origin_country", DeclarationFactCategory.COUNTRY, "DE"),
        hs_code=_declaration_fact(
            "goods.goods-001.hs_code",
            DeclarationFactCategory.GOODS,
            "39012090",
            source_document="Bill_of_Landing.pdf",
            source_type="bill_of_lading",
            field_path="goods.hs_code",
            excerpt="HS Code: 39012090",
        ),
        package_count=_declaration_fact("goods.goods-001.package_count", DeclarationFactCategory.PACKAGE, "935"),
        source_document_type=DocumentType.COMMERCIAL_INVOICE,
    )
    return DeclarationFactBundle(
        parties=PartyDeclarationFacts(
            seller=_declaration_fact("party.seller", DeclarationFactCategory.PARTY, "Seller GmbH"),
            buyer=_declaration_fact("party.buyer", DeclarationFactCategory.PARTY, "Buyer Sofia Ltd"),
        ),
        invoice=InvoiceDeclarationFacts(
            invoice_number=_declaration_fact("invoice.invoice_number", DeclarationFactCategory.INVOICE, "INV-SET1"),
            invoice_date=_declaration_fact("invoice.invoice_date", DeclarationFactCategory.INVOICE, "2024-02-09"),
            goods_value=_declaration_fact("invoice.goods_value", DeclarationFactCategory.INVOICE, "25712.50 EUR"),
            total_amount=_declaration_fact("invoice.total_amount", DeclarationFactCategory.INVOICE, "25712.50 EUR"),
        ),
        currencies=CurrencyDeclarationFacts(
            transaction_currency=_declaration_fact("currency.transaction_currency", DeclarationFactCategory.CURRENCY, "EUR")
        ),
        incoterms=IncotermDeclarationFacts(
            incoterm=_declaration_fact("incoterm.incoterm", DeclarationFactCategory.INCOTERM, "DAP"),
            named_place=_declaration_fact("incoterm.named_place", DeclarationFactCategory.INCOTERM, "Sofia"),
        ),
        countries=CountryDeclarationFacts(
            origin_country=_declaration_fact("country.origin_country", DeclarationFactCategory.COUNTRY, "DE"),
            destination_country=_declaration_fact("country.destination_country", DeclarationFactCategory.COUNTRY, "BG"),
        ),
        transport=TransportDeclarationFacts(
            route_to=_declaration_fact("transport.route_to", DeclarationFactCategory.TRANSPORT, "Sofia, Bulgaria"),
            direct_transport=_declaration_fact(
                "transport.direct_transport",
                DeclarationFactCategory.TRANSPORT,
                "Bill of lading and CMR link the shipment to Sofia.",
            ),
        ),
        packages=PackageDeclarationFacts(
            package_count=_declaration_fact("package.package_count", DeclarationFactCategory.PACKAGE, "935"),
            package_type=_declaration_fact("package.package_type", DeclarationFactCategory.PACKAGE, "bags"),
            net_weight=_declaration_fact("package.net_weight", DeclarationFactCategory.PACKAGE, "23375 kg"),
            gross_weight=_declaration_fact("package.gross_weight", DeclarationFactCategory.PACKAGE, "24205 kg"),
        ),
        goods=GoodsDeclarationFacts(lines=[goods_line]),
        alternatives=[
            _declaration_fact("goods.trade_name", DeclarationFactCategory.GOODS, "HOSTALEN CRP100 BLACK"),
            _declaration_fact("goods.material_family", DeclarationFactCategory.GOODS, "polyethylene"),
            _declaration_fact("goods.polymer_type", DeclarationFactCategory.GOODS, "HDPE"),
            _declaration_fact("goods.product_form", DeclarationFactCategory.GOODS, "polyethylene compound in primary form"),
            _declaration_fact("goods.grade_or_application", DeclarationFactCategory.GOODS, "pipe grade/application wording"),
            _declaration_fact(
                "goods.density_value",
                DeclarationFactCategory.GOODS,
                "0.959",
                source_document="inspection_certificate.pdf",
                source_type="inspection_certificate",
                excerpt="Density 0.959 g/cm3",
            ),
            _declaration_fact(
                "goods.density_unit",
                DeclarationFactCategory.GOODS,
                "g/cm3",
                source_document="inspection_certificate.pdf",
                source_type="inspection_certificate",
                excerpt="Density 0.959 g/cm3",
            ),
            _declaration_fact(
                "goods.primary_form_indicators",
                DeclarationFactCategory.GOODS,
                "bags, pallets, compound",
                source_document="packing_list.pdf",
                source_type="packing_list",
                excerpt="935 bags / 17 pallets",
            ),
            _declaration_fact(
                "goods.finished_article_indicators",
                DeclarationFactCategory.GOODS,
                "not present",
                source_document="commercial_invoice.pdf",
                source_type="commercial_invoice",
                excerpt="No finished pipe dimensions visible",
            ),
            _declaration_fact("package.bags_count", DeclarationFactCategory.PACKAGE, "935"),
            _declaration_fact("package.pallet_count", DeclarationFactCategory.PACKAGE, "17"),
        ],
    )


def _goods_candidate(
    *,
    source_document: str,
    source_document_type: DocumentType,
    requires_confirmation: bool = False,
) -> GoodsLineCandidate:
    """Return a synthetic goods line tied to one source document."""

    return GoodsLineCandidate(
        description="PE-HDPE PIPE - HOSTALEN CRP100 BLACK",
        value=25712.50,
        currency="EUR",
        quantity=23.375,
        unit="MT",
        source_document_type=source_document_type,
        requires_confirmation=requires_confirmation,
        provenance=[
            EvidenceProvenance(
                source_document=source_document,
                source_type="synthetic_ocr",
                field_path="goods[1].description",
                excerpt="HOSTALEN CRP100 BLACK 23.375 MT EUR 25,712.50",
                page_number=1,
            )
        ],
    )


def _primary_invoice_bundle() -> DocumentBundle:
    """Return a bundle with one reviewer-confirmed primary goods invoice."""

    return DocumentBundle(
        bundle_id="pipe-primary",
        documents=[
            _document(
                "commercial_invoice.pdf",
                DocumentType.COMMERCIAL_INVOICE,
                DocumentRole.PRIMARY_GOODS_INVOICE,
            ),
            _document(
                "packing_list.pdf",
                DocumentType.PACKING_LIST,
                DocumentRole.SUPPORTING_PACKING,
            ),
            _document(
                "inspection_certificate.pdf",
                DocumentType.INSPECTION_CERTIFICATE,
                DocumentRole.SUPPORTING_GOODS_DETAIL,
            ),
            _document(
                "Bill_of_Landing.pdf",
                DocumentType.BILL_OF_LADING,
                DocumentRole.SUPPORTING_TRANSPORT,
            ),
            _document(
                "custom_import_inv.pdf",
                DocumentType.SERVICE_INVOICE,
                DocumentRole.IGNORE,
            ),
        ],
        document_links=[
            DocumentLink(
                source_filename="Bill_of_Landing.pdf",
                target_filename="commercial_invoice.pdf",
                relation="same shipment reference and destination",
                confidence=0.9,
                usable_for=[DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.VALUATION],
            )
        ],
        primary_goods_document="commercial_invoice.pdf",
        declaration_facts=_hostalen_declaration_facts(),
    )


def _invoice_with_bundle(bundle: DocumentBundle) -> UploadedInvoice:
    """Return an uploaded invoice carrying a future document bundle seam."""

    validation_report = DocumentValidationEngine().validate(bundle)
    invoice = UploadedInvoice(
        filename="batch.pdf",
        file_type="pdf",
        raw_content=b"%PDF synthetic",
        additional_context="verified OCR text",
        ocr_verified=True,
        document_bundle=bundle,
        document_validation_report=validation_report,
    )
    return invoice


async def _run_processor_with_invoice(
    invoice: UploadedInvoice,
) -> tuple[BatchProcessor, BatchJob]:
    """Run a mocked batch processor without live classification or valuation."""

    processor = BatchProcessor(
        requests_per_minute=999,
        declaration_taric_risk_provider=FakeTaricRiskProvider(),
    )
    processor.declaration_classifier = FakeDeclarationClassifier()
    processor.document_code_expansion_provider = FakeExpansionProvider()
    processor.declaration_valuation_provider = FakeValuationProvider()
    job_id = "pipe-001-job"
    processor.jobs[job_id] = BatchJob(job_id=job_id)
    processor.extractor.extract_items = AsyncMock(
        side_effect=AssertionError("document-bundle route must not call legacy extraction")
    )
    processor.classifier.classify_item = AsyncMock(
        side_effect=AssertionError("document-bundle route must not call legacy classification")
    )
    processor.valuator.extract_supporting_context = AsyncMock(
        side_effect=AssertionError("document-bundle route must not extract supporting context")
    )
    processor.valuator.valuate_item = AsyncMock(
        side_effect=AssertionError("document-bundle route must not call legacy valuation")
    )

    await processor._process_job(job_id, invoice)
    return processor, processor.jobs[job_id]


@pytest.mark.asyncio
async def test_batch_processing_blocks_without_primary_invoice_before_classification_or_valuation() -> None:
    """A blocked document bundle should stop before classification/valuation."""

    bundle = DocumentBundle(
        bundle_id="pipe-no-primary",
        documents=[
            _document(
                "CMR.pdf",
                DocumentType.CMR,
                DocumentRole.SUPPORTING_TRANSPORT,
            )
        ],
    )
    invoice = _invoice_with_bundle(bundle)

    processor, job = await _run_processor_with_invoice(invoice)

    assert processor.classifier.classify_item.call_count == 0
    assert processor.valuator.extract_supporting_context.call_count == 0
    assert processor.valuator.valuate_item.call_count == 0
    assert job.status == JobStatus.BLOCKED_BEFORE_DECISION
    assert job.error is not None
    assert "primary" in job.error.casefold()


@pytest.mark.asyncio
async def test_batch_processing_blocks_primary_invoice_with_no_goods_line_before_decision() -> None:
    """Selected primary invoices with no goods rows stop before decisions."""

    source_bundle = _primary_invoice_bundle()
    bundle = source_bundle.model_copy(
        update={
            "declaration_facts": source_bundle.declaration_facts.model_copy(
                update={"goods": GoodsDeclarationFacts(lines=[])},
                deep=True,
            )
        },
        deep=True,
    )
    invoice = _invoice_with_bundle(bundle)

    processor, job = await _run_processor_with_invoice(invoice)

    assert processor.classifier.classify_item.call_count == 0
    assert processor.valuator.extract_supporting_context.call_count == 0
    assert processor.valuator.valuate_item.call_count == 0
    assert job.status == JobStatus.BLOCKED_BEFORE_DECISION
    assert job.error is not None
    assert "goods line" in job.error.casefold()
    assert job.document_validation_report is not None
    assert any(
        issue.issue_id == "pre_decision_no_normalized_goods_lines"
        for issue in job.document_validation_report.issues
    )


@pytest.mark.asyncio
async def test_batch_processing_with_confirmed_primary_commercial_invoice_can_proceed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A reviewer-confirmed document bundle uses the declaration decision path."""

    caplog.set_level(logging.INFO, logger="customs_assistant.batch.processor")
    invoice = _invoice_with_bundle(_primary_invoice_bundle())

    processor, job = await _run_processor_with_invoice(invoice)

    assert processor.extractor.extract_items.call_count == 0
    assert processor.classifier.classify_item.call_count == 0
    assert processor.valuator.extract_supporting_context.call_count == 0
    assert processor.valuator.valuate_item.call_count == 0
    assert job.status == JobStatus.COMPLETE
    assert job.processed_items == 1
    assert job.items[0].line_id == job.normalized_declaration_lines[0].line_id
    assert job.items[0].status == ItemStatus.REQUIRES_INPUT
    assert job.items[0].taric_code == "3901209000"
    assert job.items[0].customs_value == 25712.50
    assert job.normalized_declaration_lines
    assert job.classification_workbenches
    assert job.declaration_classification_workbenches
    assert job.declaration_taric_enrichments
    assert all(
        enrichment.status != "checked" for enrichment in job.declaration_taric_enrichments
    )
    assert job.declaration_valuation_worksheet is not None
    assert job.decision_synthesis is not None
    assert job.decision_synthesis.line_summaries[0].selected_taric_code == "3901209000"

    fake_classifier = processor.declaration_classifier
    assert isinstance(fake_classifier, FakeDeclarationClassifier)
    context = fake_classifier.items[0].additional_context or ""
    assert "density 0.959 g/cm3" in context
    assert "935 bags" in context
    assert "17 pallets" in context
    assert "39012090" in context
    assert "Finished-article indicators: none evidenced" in context

    record = next(
        item
        for item in caplog.records
        if getattr(item, "event", "") == "batch.decision_pipeline.selected"
    )
    assert getattr(record, "value") == "hardened_document_bundle"
    assert getattr(record, "normalized_line_count") == 1
    assert getattr(record, "document_hs_codes_count") >= 1
    assert getattr(record, "primary_form_indicators_count") >= 1
    assert getattr(record, "density_present_count") == 1


@pytest.mark.asyncio
async def test_batch_processing_without_document_bundle_keeps_legacy_path(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Uploads without document bundles still use legacy invoice extraction."""

    caplog.set_level(logging.INFO, logger="customs_assistant.batch.processor")
    processor = BatchProcessor(requests_per_minute=999)
    processor.extractor.extract_items = AsyncMock(return_value=([], date(2024, 2, 9)))
    job_id = "legacy-job"
    processor.jobs[job_id] = BatchJob(job_id=job_id)
    invoice = UploadedInvoice(
        filename="legacy.pdf",
        file_type="pdf",
        raw_content=b"%PDF synthetic",
    )

    await processor._process_job(job_id, invoice)

    processor.extractor.extract_items.assert_awaited_once()
    assert processor.jobs[job_id].status == JobStatus.COMPLETE
    record = next(
        item
        for item in caplog.records
        if getattr(item, "event", "") == "batch.decision_pipeline.selected"
    )
    assert getattr(record, "value") == "legacy_invoice_extraction"
    assert getattr(record, "normalized_line_count") == 0
    assert getattr(record, "document_hs_codes_count") == 0
    assert getattr(record, "primary_form_indicators_count") == 0
    assert getattr(record, "density_present_count") == 0


def test_set1_bundle_valuation_input_preserves_document_facts() -> None:
    """SET_1 shipment valuation input keeps document-bundle facts intact."""

    bundle = _primary_invoice_bundle()
    normalization = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={
            document.filename: document.document_type
            for document in bundle.documents
        },
    )
    classified_lines = [
        line.model_copy(update={"hs_code": "3901209000"}, deep=True)
        for line in normalization.lines
    ]

    shipment = declaration_valuation_shipment_input_from_bundle(
        bundle,
        fallback_shipment_id="fallback-shipment",
    )
    worksheet_input = declaration_valuation_input_from_lines(classified_lines, shipment)
    line_input = worksheet_input.lines[0]

    assert shipment.shipment_id == "pipe-primary"
    assert shipment.invoice_date == date(2024, 2, 9)
    assert shipment.currency == "EUR"
    assert shipment.incoterm == "DAP"
    assert shipment.incoterm_named_place == "Sofia"
    assert line_input.invoice_value == Decimal("25712.50")
    assert line_input.currency == "EUR"
    assert line_input.taric_code == "3901209000"
    assert line_input.origin_country == "DE"


@pytest.mark.asyncio
async def test_batch_decision_pipeline_maps_hardened_outputs_to_grid_items() -> None:
    """The service maps declaration outputs to line-linked grid items."""

    bundle = _primary_invoice_bundle()
    classifier = FakeDeclarationClassifier()
    result = await BatchDecisionPipeline().run(
        job=BatchJob(job_id="pipe-pipeline", document_bundle=bundle),
        document_bundle=bundle,
        classifier=classifier,
        document_code_expansion_provider=FakeExpansionProvider(),
        valuation_provider=FakeValuationProvider(),
    )

    assert result.normalized_lines
    assert result.classification_workbenches
    assert result.valuation_worksheet is not None
    assert result.completeness_resolution is not None
    assert result.synthesis.line_summaries[0].selected_taric_code == "3901209000"
    valuation_line = result.valuation_worksheet.lines[0]
    assert valuation_line.valuation_input.base_price == Decimal("25712.50")
    assert valuation_line.valuation_input.currency == "EUR"
    assert valuation_line.valuation_result.valuation_method == "Method A - Transaction Value"

    item = result.processed_items[0]
    assert item.line_id == result.normalized_lines[0].line_id
    assert item.description == result.normalized_lines[0].description
    assert item.quantity == result.normalized_lines[0].quantity
    assert item.currency == "EUR"
    assert item.taric_code == "3901209000"
    assert item.taric_description == "Polymers of ethylene, specific gravity >= 0.94"
    assert item.classification_confidence == ConfidenceLevel.HIGH
    assert item.customs_value == 25712.50
    assert item.valuation_method_used == "Method A - Transaction Value"
    assert item.origin_country == "DE"
    assert item.status == ItemStatus.REQUIRES_INPUT
    assert item.alternatives[0].code == "3917211010"
    assert "Density about 0.959 g/cm3" in (item.classification_reasoning or "")

    context = classifier.items[0].additional_context or ""
    assert "density 0.959 g/cm3" in context


@pytest.mark.asyncio
async def test_batch_decision_pipeline_maps_bg_target_market_to_bgn_declaration_currency() -> None:
    """Bulgarian declaration jobs should expose BGN valuation worksheet totals."""

    bundle = _primary_invoice_bundle()
    result = await BatchDecisionPipeline().run(
        job=BatchJob(job_id="pipe-bg", document_bundle=bundle, target_market="BG"),
        document_bundle=bundle,
        classifier=FakeDeclarationClassifier(),
        document_code_expansion_provider=FakeExpansionProvider(),
        valuation_provider=FakeValuationProvider(),
    )

    assert result.valuation_worksheet is not None
    assert result.valuation_worksheet.declaration_currency == "BGN"
    assert result.valuation_worksheet.total_customs_value_eur == Decimal("25712.50")
    assert result.valuation_worksheet.total_customs_value_declaration_currency == Decimal("50289.28")
    assert result.valuation_worksheet.declaration_exchange_rate == Decimal("1.95583")


@pytest.mark.asyncio
async def test_batch_decision_pipeline_keeps_review_only_bol_code_out_of_candidates() -> None:
    """The pipeline does not promote a review-only B/L code into classification candidates."""

    bundle = _primary_invoice_bundle()
    result = await BatchDecisionPipeline().run(
        job=BatchJob(job_id="pipe-mismatch", document_bundle=bundle),
        document_bundle=bundle,
        classifier=FakePipeDeclarationClassifier(),
        document_code_expansion_provider=FakeExpansionProvider(),
        valuation_provider=FakeValuationProvider(),
    )

    workbench = result.classification_workbenches[0]
    candidates = {candidate.taric_code: candidate for candidate in workbench.candidates}
    assert candidates["3917211010"].selected is False
    assert "39012090" not in candidates
    assert candidates["3901209000"].source is DeclarationClassificationCandidateSource.MODEL_ALTERNATIVE
    assert candidates["3901209000"].selected is True
    assert not any(action.action_id == "source_code_mismatch" for action in workbench.review_actions)
    assert workbench.can_advance_to_taric_enrichment is False
    assert result.processed_items[0].taric_code == "3901209000"
    assert result.processed_items[0].status == ItemStatus.REQUIRES_INPUT


@pytest.mark.parametrize(
    ("filename", "document_type"),
    [
        ("custom_import_inv.pdf", DocumentType.SERVICE_INVOICE),
        ("declaration_temp_storage.pdf", DocumentType.TEMPORARY_STORAGE_DECLARATION),
    ],
)
def test_service_and_temporary_storage_documents_are_invalid_primary_sources(
    filename: str,
    document_type: DocumentType,
) -> None:
    """Customs service and temporary-storage docs cannot be primary invoices."""

    report = DocumentValidationEngine().validate(
        DocumentBundle(
            documents=[
                _document(filename, document_type, DocumentRole.PRIMARY_GOODS_INVOICE)
            ],
            primary_goods_document=filename,
        )
    )

    assert report.status == DocumentValidationStatus.BLOCKED
    assert report.can_process is False
    assert report.requires_primary_invoice_confirmation is True
    assert any(
        issue.issue_id == f"invalid_primary_type:{filename}"
        and issue.severity == DocumentValidationSeverity.BLOCKING
        for issue in report.issues
    )


@pytest.mark.parametrize(
    ("filename", "document_type", "role"),
    [
        ("custom_import_inv.pdf", DocumentType.SERVICE_INVOICE, DocumentRole.SUPPORTING_VALUATION),
        ("freight_invoice.pdf", DocumentType.FREIGHT_INVOICE, DocumentRole.SUPPORTING_TRANSPORT),
        (
            "declaration_temp_storage.pdf",
            DocumentType.TEMPORARY_STORAGE_DECLARATION,
            DocumentRole.SUPPORTING_TRANSPORT,
        ),
        (
            "certificate_of_analysis.pdf",
            DocumentType.CERTIFICATE_OF_ANALYSIS,
            DocumentRole.SUPPORTING_GOODS_DETAIL,
        ),
        (
            "certificate_of_quality.pdf",
            DocumentType.CERTIFICATE_OF_QUALITY,
            DocumentRole.SUPPORTING_GOODS_DETAIL,
        ),
        (
            "inspection_certificate.pdf",
            DocumentType.INSPECTION_CERTIFICATE,
            DocumentRole.SUPPORTING_GOODS_DETAIL,
        ),
        ("technical_sheet.pdf", DocumentType.TECHNICAL_SHEET, DocumentRole.SUPPORTING_GOODS_DETAIL),
    ],
)
def test_ineligible_documents_do_not_emit_goods_value_items(
    filename: str,
    document_type: DocumentType,
    role: DocumentRole,
) -> None:
    """Ineligible documents should not feed transaction value extraction."""

    candidate = _goods_candidate(
        source_document=filename,
        source_document_type=document_type,
    )
    bundle = DocumentBundle(
        bundle_id="pipe-ineligible-value",
        documents=[_document(filename, document_type, role)],
        goods_candidates=[candidate],
        merged_goods_candidates=[candidate],
    )

    assert bundle.extraction_items() == []


def test_legacy_unknown_candidate_can_use_commercial_invoice_source_record() -> None:
    """Older candidates with UNKNOWN type should still use typed provenance records."""

    candidate = _goods_candidate(
        source_document="commercial_invoice.pdf",
        source_document_type=DocumentType.UNKNOWN,
    )
    bundle = DocumentBundle(
        bundle_id="pipe-legacy-unknown-candidate",
        documents=[
            _document(
                "commercial_invoice.pdf",
                DocumentType.COMMERCIAL_INVOICE,
                DocumentRole.PRIMARY_GOODS_INVOICE,
            )
        ],
        primary_goods_document="commercial_invoice.pdf",
        goods_candidates=[candidate],
        merged_goods_candidates=[candidate],
    )

    items = bundle.extraction_items()

    assert len(items) == 1
    assert items[0]["description"] == "PE-HDPE PIPE - HOSTALEN CRP100 BLACK"


def test_primary_invoice_candidate_survives_support_document_provenance() -> None:
    """Support-document provenance must not veto a primary invoice goods row."""

    candidate = _goods_candidate(
        source_document="commercial_invoice.pdf",
        source_document_type=DocumentType.COMMERCIAL_INVOICE,
    )
    candidate.provenance.append(
        EvidenceProvenance(
            source_document="freight_invoice.pdf",
            source_type="synthetic_ocr",
            field_path="goods[1].description",
            excerpt="HOSTALEN CRP100 BLACK duplicate freight description",
            page_number=1,
        )
    )
    bundle = DocumentBundle(
        bundle_id="pipe-primary-with-support-provenance",
        documents=[
            _document(
                "commercial_invoice.pdf",
                DocumentType.COMMERCIAL_INVOICE,
                DocumentRole.PRIMARY_GOODS_INVOICE,
            ),
            _document(
                "freight_invoice.pdf",
                DocumentType.FREIGHT_INVOICE,
                DocumentRole.SUPPORTING_TRANSPORT,
            ),
        ],
        primary_goods_document="commercial_invoice.pdf",
        goods_candidates=[candidate],
        merged_goods_candidates=[candidate],
    )

    items = bundle.extraction_items()

    assert len(items) == 1
    assert items[0]["description"] == "PE-HDPE PIPE - HOSTALEN CRP100 BLACK"
    assert [
        provenance.source_document
        for provenance in items[0]["source_provenance"]
    ] == ["commercial_invoice.pdf", "freight_invoice.pdf"]


def test_freight_invoice_supports_only_freight_specific_fields() -> None:
    """Freight invoices cannot satisfy primary invoice or goods-value fields."""

    assert document_field_evidence_uses(
        DocumentType.FREIGHT_INVOICE,
        "valuation.freight_amount",
    ) == [DocumentEvidenceUse.VALUATION, DocumentEvidenceUse.REVIEW_ONLY]
    assert document_field_evidence_uses(
        DocumentType.FREIGHT_INVOICE,
        "transport.route_from",
    ) == [DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.REVIEW_ONLY]
    assert document_field_evidence_uses(
        DocumentType.FREIGHT_INVOICE,
        "transport.container_number",
    ) == [DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.REVIEW_ONLY]
    assert document_field_evidence_uses(
        DocumentType.FREIGHT_INVOICE,
        "reference.transport_reference",
    ) == [DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.REVIEW_ONLY]
    for field_key in (
        "invoice.goods_value",
        "invoice.total_amount",
        "valuation.goods_value",
        "currency.transaction_currency",
    ):
        assert document_field_evidence_uses(
            DocumentType.FREIGHT_INVOICE,
            field_key,
        ) == [DocumentEvidenceUse.REVIEW_ONLY]


@pytest.mark.parametrize(
    (
        "document_type",
        "misleading_role",
        "expected_legal_function",
        "expected_uses",
    ),
    [
        (
            DocumentType.FREIGHT_INVOICE,
            DocumentRole.SUPPORTING_GOODS_DETAIL,
            "transport_charge_evidence",
            [
                DocumentEvidenceUse.TRANSPORT,
                DocumentEvidenceUse.VALUATION,
                DocumentEvidenceUse.REVIEW_ONLY,
            ],
        ),
        (
            DocumentType.SERVICE_INVOICE,
            DocumentRole.SUPPORTING_GOODS_DETAIL,
            "service_charge",
            [DocumentEvidenceUse.REVIEW_ONLY],
        ),
        (
            DocumentType.OTHER,
            DocumentRole.SUPPORTING_PACKING,
            "reviewer_other_goods_context",
            [
                DocumentEvidenceUse.CLASSIFICATION,
                DocumentEvidenceUse.REVIEW_ONLY,
            ],
        ),
        (
            DocumentType.UNKNOWN,
            DocumentRole.SUPPORTING_ORIGIN,
            "unknown",
            [DocumentEvidenceUse.REVIEW_ONLY],
        ),
    ],
)
def test_document_role_contract_overrides_misleading_supporting_roles(
    document_type: DocumentType,
    misleading_role: DocumentRole,
    expected_legal_function: str,
    expected_uses: list[DocumentEvidenceUse],
) -> None:
    """Known document families keep deterministic legal uses despite bad role input."""

    assert document_legal_function(document_type) == expected_legal_function
    assert document_evidence_uses(document_type, misleading_role) == expected_uses


def test_all_document_types_have_explicit_legal_function() -> None:
    """Every public document family maps to a deterministic legal function."""

    missing = [
        document_type
        for document_type in DocumentType
        if not document_legal_function(document_type)
    ]

    assert missing == []


def test_certificate_of_analysis_supports_classification_not_invoice_fields() -> None:
    """COA evidence can support composition/classification but not primary invoice facts."""

    assert document_field_evidence_uses(
        DocumentType.CERTIFICATE_OF_ANALYSIS,
        "goods.material_family",
    ) == [DocumentEvidenceUse.CLASSIFICATION, DocumentEvidenceUse.REVIEW_ONLY]
    assert document_field_evidence_uses(
        DocumentType.CERTIFICATE_OF_ANALYSIS,
        "invoice.total_amount",
    ) == [DocumentEvidenceUse.REVIEW_ONLY]
    assert document_field_evidence_uses(
        DocumentType.CERTIFICATE_OF_ANALYSIS,
        "valuation.goods_value",
    ) == [DocumentEvidenceUse.REVIEW_ONLY]


def test_supporting_extractors_expose_only_legal_function_fields() -> None:
    """SUP-002 supporting evidence policy keeps legal functions separated."""

    atr_origin_uses = document_field_evidence_uses(
        DocumentType.ATR_MOVEMENT_CERTIFICATE,
        "origin.claimed_origin",
        value="Turkey",
    )
    assert DocumentEvidenceUse.MOVEMENT in atr_origin_uses
    assert DocumentEvidenceUse.ORIGIN not in atr_origin_uses
    assert document_source_reliability_for_field(
        DocumentType.ATR_MOVEMENT_CERTIFICATE,
        "origin.claimed_origin",
        value="Turkey",
    ) == "review_only"
    assert document_evidence_strength_for_field(
        DocumentType.ATR_MOVEMENT_CERTIFICATE,
        "origin.claimed_origin",
        value="Turkey",
    ) == "audit_only"

    certificate_origin_uses = document_field_evidence_uses(
        DocumentType.CERTIFICATE_OF_ORIGIN,
        "origin.claimed_origin",
        value="Belgium",
    )
    assert DocumentEvidenceUse.ORIGIN in certificate_origin_uses
    assert DocumentEvidenceUse.MOVEMENT not in certificate_origin_uses
    assert document_source_reliability_for_field(
        DocumentType.CERTIFICATE_OF_ORIGIN,
        "origin.claimed_origin",
        value="Belgium",
    ) == "high"

    assert document_field_evidence_uses(
        DocumentType.CERTIFICATE_OF_ANALYSIS,
        "goods.composition",
    ) == [DocumentEvidenceUse.CLASSIFICATION, DocumentEvidenceUse.REVIEW_ONLY]
    assert document_field_evidence_uses(
        DocumentType.BILL_OF_LADING,
        "transport.route_to",
    ) == [DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.REVIEW_ONLY]
    for field_key in (
        "package.package_type",
        "package.pallet_count",
        "package.bags_count",
        "package.package_form",
        "package.physical_presentation",
        "goods.package_form",
    ):
        assert document_field_evidence_uses(
            DocumentType.BILL_OF_LADING,
            field_key,
        ) == [DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.REVIEW_ONLY]
    assert document_field_evidence_uses(
        DocumentType.SERVICE_INVOICE,
        "valuation.service_charge",
    ) == [DocumentEvidenceUse.VALUATION, DocumentEvidenceUse.REVIEW_ONLY]


@pytest.mark.parametrize(
    ("document_type", "role", "field_key", "expected"),
    [
        (
            DocumentType.COMMERCIAL_INVOICE,
            DocumentRole.PRIMARY_GOODS_INVOICE,
            "invoice.total_amount",
            SupportingFactReliability.AUTHORITATIVE_FOR_FIELD,
        ),
        (
            DocumentType.PACKING_LIST,
            DocumentRole.SUPPORTING_PACKING,
            "package.net_weight",
            SupportingFactReliability.CORROBORATING,
        ),
        (
            DocumentType.BILL_OF_LADING,
            DocumentRole.SUPPORTING_TRANSPORT,
            "goods.hs_code",
            SupportingFactReliability.REVIEW_ONLY,
        ),
        (
            DocumentType.OTHER,
            DocumentRole.SUPPORTING_GOODS_DETAIL,
            "goods.description",
            SupportingFactReliability.CORROBORATING,
        ),
        (
            DocumentType.OTHER,
            DocumentRole.SUPPORTING_GOODS_DETAIL,
            "invoice.total_amount",
            SupportingFactReliability.REVIEW_ONLY,
        ),
        (
            DocumentType.CUSTOMS_DECLARATION,
            DocumentRole.IGNORE,
            "goods.hs_code",
            SupportingFactReliability.AUDIT_ONLY,
        ),
        (
            DocumentType.CERTIFICATE_OF_ANALYSIS,
            DocumentRole.SUPPORTING_GOODS_DETAIL,
            "goods.composition",
            SupportingFactReliability.CORROBORATING,
        ),
        (
            DocumentType.ATR_MOVEMENT_CERTIFICATE,
            DocumentRole.SUPPORTING_ORIGIN,
            "origin.claimed_origin",
            SupportingFactReliability.REVIEW_ONLY,
        ),
        (
            DocumentType.INSURANCE_CERTIFICATE,
            DocumentRole.SUPPORTING_VALUATION,
            "valuation.insurance_amount",
            SupportingFactReliability.AUTHORITATIVE_FOR_FIELD,
        ),
        (
            DocumentType.SERVICE_INVOICE,
            DocumentRole.IGNORE,
            "valuation.service_charge",
            SupportingFactReliability.AUTHORITATIVE_FOR_FIELD,
        ),
        (
            DocumentType.RULES_OR_GUIDANCE,
            DocumentRole.IGNORE,
            "document.legal_function",
            SupportingFactReliability.IGNORE,
        ),
    ],
)
def test_supporting_fact_reliability_policy_is_explicit(
    document_type: DocumentType,
    role: DocumentRole,
    field_key: str,
    expected: SupportingFactReliability,
) -> None:
    """SUP-003 assigns one explicit reliability level per field use."""

    assert document_fact_reliability(document_type, field_key, role=role) is expected


def test_bill_of_lading_hs_codes_are_review_only_until_validated() -> None:
    """B/L document codes stay review-only unless a later validation path approves them."""

    for field_key in (
        "hs_code",
        "document_hs_code",
        "goods.hs_code",
        "goods.document_hs_code",
        "goods.goods-001.hs_code",
        "goods.goods-001.document_hs_code",
    ):
        assert document_field_evidence_uses(
            DocumentType.BILL_OF_LADING,
            field_key,
            value="39012090",
        ) == [DocumentEvidenceUse.REVIEW_ONLY]
        assert document_source_reliability_for_field(
            DocumentType.BILL_OF_LADING,
            field_key,
            value="39012090",
        ) == "review_only"
        assert document_evidence_strength_for_field(
            DocumentType.BILL_OF_LADING,
            field_key,
            value="39012090",
        ) == "audit_only"


def test_upstream_invoice_in_inspection_bundle_is_not_transaction_value_by_default() -> None:
    """An upstream invoice page requires reviewer confirmation before valuation use."""

    upstream_invoice = "inspection_certificate.pdf#pages=2"
    candidate = _goods_candidate(
        source_document=upstream_invoice,
        source_document_type=DocumentType.COMMERCIAL_INVOICE,
        requires_confirmation=True,
    )
    bundle = DocumentBundle(
        bundle_id="pipe-upstream-invoice",
        documents=[
            _document(
                "inspection_certificate.pdf#pages=1",
                DocumentType.INSPECTION_CERTIFICATE,
                DocumentRole.SUPPORTING_GOODS_DETAIL,
                page_range=[1],
            ),
            _document(
                upstream_invoice,
                DocumentType.COMMERCIAL_INVOICE,
                DocumentRole.SUPPORTING_VALUATION,
                page_range=[2],
            ),
        ],
        goods_candidates=[candidate],
        merged_goods_candidates=[candidate],
    )

    assert bundle.primary_goods_document is None
    assert bundle.extraction_items() == []


def test_reviewer_confirmed_upstream_invoice_can_be_used_as_primary() -> None:
    """Explicit reviewer confirmation can promote an upstream invoice to primary."""

    upstream_invoice = "inspection_certificate.pdf#pages=2"
    candidate = _goods_candidate(
        source_document=upstream_invoice,
        source_document_type=DocumentType.COMMERCIAL_INVOICE,
    )
    bundle = DocumentBundle(
        bundle_id="pipe-upstream-confirmed",
        documents=[
            _document(
                upstream_invoice,
                DocumentType.COMMERCIAL_INVOICE,
                DocumentRole.PRIMARY_GOODS_INVOICE,
                page_range=[2],
            )
        ],
        primary_goods_document=upstream_invoice,
        declaration_facts=_invoice_facts(),
        goods_candidates=[candidate],
        merged_goods_candidates=[candidate],
    )

    items = bundle.extraction_items()

    assert len(items) == 1
    assert items[0]["description"] == "PE-HDPE PIPE - HOSTALEN CRP100 BLACK"
    assert items[0]["value"] == 25712.50


def test_document_evidence_panel_shows_primary_invoice_blocker() -> None:
    """The OCR review panel should show the missing-primary blocker."""

    set_lang("en")
    bundle = DocumentBundle(
        bundle_id="pipe-ui-blocked",
        documents=[
            _document(
                "Bill_of_Landing.pdf",
                DocumentType.BILL_OF_LADING,
                DocumentRole.SUPPORTING_TRANSPORT,
            )
        ],
    )
    report = DocumentValidationEngine().validate(bundle)

    html = to_xml(
        DocumentEvidencePanel(
            "BILL OF LADING\nOcean transport document",
            filename="Bill_of_Landing.pdf",
            file_id=91,
            evidence_bundle=bundle,
            validation_report=report,
        )
    )

    assert "Validation blocked" in html
    assert "No confirmed seller-to-buyer goods commercial invoice" in html
    assert "document.primary_goods_document" in html


def test_detected_documents_panel_shows_evidence_eligibility_labels() -> None:
    """Supporting/ignore documents should expose eligibility labels in review UI."""

    set_lang("en")
    triage = DocumentTriageResult(
        filename="supporting_docs.pdf",
        groups=[
            DocumentTriageGroup(
                filename="custom_import_inv.pdf",
                document_type=DocumentType.SERVICE_INVOICE,
                role=DocumentRole.IGNORE,
                page_range=[1],
                confidence=0.91,
                evidence_snippets=["Customs representation service invoice"],
            ),
            DocumentTriageGroup(
                filename="declaration_temp_storage.pdf",
                document_type=DocumentType.TEMPORARY_STORAGE_DECLARATION,
                role=DocumentRole.IGNORE,
                page_range=[2],
                confidence=0.9,
                evidence_snippets=["Temporary storage declaration"],
            ),
            DocumentTriageGroup(
                filename="inspection_certificate.pdf#pages=2",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.SUPPORTING_VALUATION,
                page_range=[3],
                confidence=0.86,
                evidence_snippets=["Upstream invoice supplied as support only"],
            ),
        ],
    )

    html = to_xml(
        DetectedDocumentsPanel(
            ocr_text="SERVICE INVOICE\fTEMPORARY STORAGE\fCOMMERCIAL INVOICE",
            filename="supporting_docs.pdf",
            file_id=55,
            triage_result=triage,
        )
    )

    assert "Not eligible as primary goods invoice" in html
    assert "Review-only for valuation" in html
    assert "Requires reviewer confirmation before transaction value use" in html
