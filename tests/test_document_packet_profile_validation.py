"""Tests for import packet expected-document profile validation."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from customs_assistant.batch.document_intelligence import (
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DocumentBundle,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    DocumentValidationEngine,
    DocumentValidationReport,
    IncotermDeclarationFacts,
    InvoiceDeclarationFacts,
    PartyDeclarationFacts,
)
from customs_assistant.batch.document_intelligence.models import (
    DocumentOriginEvidence,
    ValuationEvidence,
)
from customs_assistant.batch.document_intelligence.packet_profile import (
    infer_expected_document_keys,
)
from customs_assistant.batch.models import BatchJob, UploadedInvoice
from customs_assistant.batch.processor import BatchProcessor
from customs_assistant.core.models import EvidenceFact


def _fact(
    key: str,
    category: DeclarationFactCategory,
    value: object,
) -> DeclarationFact:
    """Return a synthetic declaration fact."""

    return DeclarationFact(key=key, category=category, value=value)


def _valid_facts(
    *,
    incoterm: str | None = None,
) -> DeclarationFactBundle:
    """Return declaration facts that avoid unrelated validation issues."""

    return DeclarationFactBundle(
        invoice=InvoiceDeclarationFacts(
            invoice_number=_fact(
                "invoice.invoice_number",
                DeclarationFactCategory.INVOICE,
                "INV-PROFILE-1",
            ),
            invoice_date=_fact(
                "invoice.invoice_date",
                DeclarationFactCategory.INVOICE,
                "2026-06-01",
            ),
            goods_value=_fact(
                "invoice.goods_value",
                DeclarationFactCategory.INVOICE,
                "100.00",
            ),
            total_amount=_fact(
                "invoice.total_amount",
                DeclarationFactCategory.INVOICE,
                "100.00",
            ),
        ),
        parties=PartyDeclarationFacts(
            seller=_fact("party.seller", DeclarationFactCategory.PARTY, "Synthetic Seller"),
            buyer=_fact("party.buyer", DeclarationFactCategory.PARTY, "Synthetic Buyer"),
        ),
        incoterms=IncotermDeclarationFacts(
            incoterm=(
                _fact("incoterm.incoterm", DeclarationFactCategory.INCOTERM, incoterm)
                if incoterm
                else None
            )
        ),
    )


def _record(
    filename: str,
    document_type: DocumentType,
    role: DocumentRole,
) -> DocumentRecord:
    """Return a synthetic document record."""

    return DocumentRecord(
        filename=filename,
        document_type=document_type,
        role=role,
        confidence=0.95,
    )


def _invoice_record() -> DocumentRecord:
    """Return a primary commercial invoice record."""

    return _record(
        "synthetic_invoice.pdf",
        DocumentType.COMMERCIAL_INVOICE,
        DocumentRole.PRIMARY_GOODS_INVOICE,
    )


def _packing_record() -> DocumentRecord:
    """Return a packing list record."""

    return _record(
        "synthetic_packing.pdf",
        DocumentType.PACKING_LIST,
        DocumentRole.SUPPORTING_PACKING,
    )


def _transport_record() -> DocumentRecord:
    """Return a transport document record."""

    return _record(
        "synthetic_cmr.pdf",
        DocumentType.CMR,
        DocumentRole.SUPPORTING_TRANSPORT,
    )


def _bundle(
    *records: DocumentRecord,
    incoterm: str | None = None,
    origin_evidence: DocumentOriginEvidence | None = None,
    valuation_evidence: ValuationEvidence | None = None,
) -> DocumentBundle:
    """Return a synthetic document bundle for profile tests."""

    return DocumentBundle(
        bundle_id="synthetic-profile-packet",
        documents=list(records),
        primary_goods_document=(
            "synthetic_invoice.pdf"
            if any(
                record.filename == "synthetic_invoice.pdf"
                and record.role == DocumentRole.PRIMARY_GOODS_INVOICE
                for record in records
            )
            else None
        ),
        declaration_facts=_valid_facts(incoterm=incoterm),
        origin_evidence=origin_evidence or DocumentOriginEvidence(),
        valuation_evidence=valuation_evidence or ValuationEvidence(),
    )


def _issue_ids(report: DocumentValidationReport) -> list[str]:
    return [issue.issue_id for issue in report.issues]


def test_happy_path_import_packet_profile_has_no_baseline_missing_documents() -> None:
    """Commercial invoice, packing list, and transport doc satisfy the import profile."""

    bundle = _bundle(_invoice_record(), _packing_record(), _transport_record())
    expected_keys = infer_expected_document_keys(bundle)

    report = DocumentValidationEngine().validate(
        bundle,
        expected_document_keys=expected_keys,
    )

    assert expected_keys[:3] == [
        "commercial_invoice",
        "packing_list",
        "transport_document",
    ]
    assert "document_checklist_missing:commercial_invoice" not in _issue_ids(report)
    assert "document_checklist_missing:packing_list" not in _issue_ids(report)
    assert "document_checklist_missing:transport_document" not in _issue_ids(report)


def test_import_packet_profile_flags_missing_packing_list() -> None:
    """Missing packing lists should become stable validation issues."""

    bundle = _bundle(_invoice_record(), _transport_record())

    report = DocumentValidationEngine().validate(
        bundle,
        expected_document_keys=infer_expected_document_keys(bundle),
    )

    assert "document_checklist_missing:packing_list" in _issue_ids(report)


def test_import_packet_profile_flags_missing_transport_document() -> None:
    """Missing transport documents should become stable validation issues."""

    bundle = _bundle(_invoice_record(), _packing_record())

    report = DocumentValidationEngine().validate(
        bundle,
        expected_document_keys=infer_expected_document_keys(bundle),
    )

    assert "document_checklist_missing:transport_document" in _issue_ids(report)


def test_origin_proof_expected_when_origin_treatment_signal_is_claimed() -> None:
    """Origin proof is expected when the packet contains origin-treatment signals."""

    bundle = _bundle(
        _invoice_record(),
        _packing_record(),
        _transport_record(),
        origin_evidence=DocumentOriginEvidence(
            proof_type=EvidenceFact(key="origin.proof_type", value="EUR.1"),
        ),
    )

    expected_keys = infer_expected_document_keys(bundle)
    report = DocumentValidationEngine().validate(
        bundle,
        expected_document_keys=expected_keys,
    )

    assert "origin_proof" in expected_keys
    assert "document_checklist_missing:origin_proof" in _issue_ids(report)


def test_freight_invoice_not_required_for_clean_fca_packet() -> None:
    """FCA/EXW context alone must not force a freight invoice checklist issue."""

    bundle = _bundle(
        _invoice_record(),
        _packing_record(),
        _transport_record(),
        incoterm="FCA",
    )

    expected_keys = infer_expected_document_keys(bundle)
    report = DocumentValidationEngine().validate(
        bundle,
        expected_document_keys=expected_keys,
    )

    assert "freight_invoice" not in expected_keys
    assert "document_checklist_missing:freight_invoice" not in _issue_ids(report)


@pytest.mark.asyncio
async def test_processor_infers_import_packet_profile_for_document_bundle() -> None:
    """The normal processor path should validate document bundles with the profile."""

    bundle = _bundle(_invoice_record(), _transport_record())
    processor = BatchProcessor(requests_per_minute=999)
    processor.jobs["profile-job"] = BatchJob(job_id="profile-job")
    processor.decision_pipeline.run = AsyncMock(
        return_value=SimpleNamespace(
            normalized_lines=[],
            line_groups=[],
            classification_workbenches=[],
            origin_preferences=[],
            taric_enrichments=[],
            group_taric_statuses=[],
            valuation_worksheet=None,
            completeness_resolution=None,
            synthesis=None,
            processed_items=[],
        )
    )
    invoice = UploadedInvoice(
        filename="profile-packet.pdf",
        file_type="pdf",
        raw_content=b"%PDF synthetic",
        ocr_verified=True,
        document_bundle=bundle,
        document_validation_report=None,
    )

    await processor._process_job("profile-job", invoice)

    job = processor.jobs["profile-job"]
    assert job.document_validation_report is not None
    assert "document_checklist_missing:packing_list" in _issue_ids(
        job.document_validation_report
    )
    assert job.packet_review_queue is not None
    assert "document_checklist_missing:packing_list" in [
        item.issue_id for item in job.packet_review_queue.items
    ]
