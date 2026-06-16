"""PIPE-001 tests for primary invoice and evidence eligibility gating."""

from __future__ import annotations

from datetime import date
from unittest.mock import AsyncMock

import pytest
from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import (
    DetectedDocumentsPanel,
    DocumentEvidencePanel,
)
from customs_assistant.batch.document_intelligence import (
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DocumentBundle,
    DocumentRecord,
    DocumentRole,
    DocumentTriageGroup,
    DocumentTriageResult,
    DocumentType,
    DocumentValidationEngine,
    DocumentValidationSeverity,
    DocumentValidationStatus,
    GoodsLineCandidate,
    InvoiceDeclarationFacts,
)
from customs_assistant.batch.models import (
    BatchJob,
    JobStatus,
    ProcessedLineItem,
    UploadedInvoice,
)
from customs_assistant.batch.processor import BatchProcessor
from customs_assistant.core.models import EvidenceProvenance


def _document(
    filename: str,
    document_type: DocumentType,
    role: DocumentRole,
    *,
    page_range: list[int] | None = None,
) -> DocumentRecord:
    """Return a typed document record for eligibility tests."""

    return DocumentRecord(
        filename=filename,
        document_type=document_type,
        role=role,
        confidence=0.92,
        page_range=page_range or [1],
    )


def _fact(key: str, value: object) -> DeclarationFact:
    """Return an invoice declaration fact."""

    return DeclarationFact(
        key=key,
        category=DeclarationFactCategory.INVOICE,
        value=value,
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
            )
        ],
        primary_goods_document="commercial_invoice.pdf",
        declaration_facts=_invoice_facts(),
        goods_candidates=[
            _goods_candidate(
                source_document="commercial_invoice.pdf",
                source_document_type=DocumentType.COMMERCIAL_INVOICE,
            )
        ],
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

    processor = BatchProcessor(requests_per_minute=999)
    job_id = "pipe-001-job"
    processor.jobs[job_id] = BatchJob(job_id=job_id)
    processor.extractor.extract_items = AsyncMock(
        return_value=(
            [
                {
                    "description": "PE-HDPE PIPE - HOSTALEN CRP100 BLACK",
                    "value": 25712.50,
                    "currency": "EUR",
                    "quantity": 23.375,
                    "unit": "MT",
                }
            ],
            date(2024, 2, 9),
        )
    )

    async def classify_item(
        item: ProcessedLineItem,
        **_kwargs: object,
    ) -> ProcessedLineItem:
        item.taric_code = "3901209000"
        return item

    async def valuate_item(
        item: ProcessedLineItem,
        **_kwargs: object,
    ) -> ProcessedLineItem:
        item.customs_value = item.invoice_value
        return item

    processor.classifier.classify_item = AsyncMock(side_effect=classify_item)
    processor.valuator.valuate_item = AsyncMock(side_effect=valuate_item)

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
    assert processor.valuator.valuate_item.call_count == 0
    assert job.status == JobStatus.ERROR
    assert job.error is not None
    assert "primary" in job.error.casefold()


@pytest.mark.asyncio
async def test_batch_processing_with_confirmed_primary_commercial_invoice_can_proceed() -> None:
    """A reviewer-confirmed commercial goods invoice remains processable."""

    invoice = _invoice_with_bundle(_primary_invoice_bundle())

    processor, job = await _run_processor_with_invoice(invoice)

    assert processor.classifier.classify_item.call_count == 1
    assert processor.valuator.valuate_item.call_count == 1
    assert job.status == JobStatus.COMPLETE
    assert job.processed_items == 1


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
    ("filename", "document_type"),
    [
        ("custom_import_inv.pdf", DocumentType.SERVICE_INVOICE),
        ("declaration_temp_storage.pdf", DocumentType.TEMPORARY_STORAGE_DECLARATION),
    ],
)
def test_ineligible_documents_do_not_emit_goods_value_items(
    filename: str,
    document_type: DocumentType,
) -> None:
    """Ineligible documents should not feed transaction value extraction."""

    candidate = _goods_candidate(
        source_document=filename,
        source_document_type=document_type,
    )
    bundle = DocumentBundle(
        bundle_id="pipe-ineligible-value",
        documents=[_document(filename, document_type, DocumentRole.IGNORE)],
        goods_candidates=[candidate],
        merged_goods_candidates=[candidate],
    )

    assert bundle.extraction_items() == []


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
