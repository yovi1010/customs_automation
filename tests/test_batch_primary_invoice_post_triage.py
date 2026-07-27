"""BWF-002 acceptance coverage for post-triage primary-invoice resolution."""

from __future__ import annotations

import asyncio
import hashlib

import pytest

import app.main as app_main
from customs_assistant.batch.document_intelligence.models import (
    DocumentInput,
    DocumentRole,
    DocumentTriageGroup,
    DocumentTriageResult,
    DocumentType,
)
from customs_assistant.batch.document_intelligence.reconciler import DocumentReconciler
from customs_assistant.batch.document_intelligence.segments import (
    build_document_page_segments,
    document_inputs_from_page_segments,
)
from customs_assistant.batch.document_intelligence.validation import DocumentValidationEngine
from customs_assistant.batch.models import JobStatus, PacketFinalizationStatus
from customs_assistant.batch.processor import BatchProcessor

INVOICE_TEXT = """
COMMERCIAL INVOICE
Invoice No: INV-BWF-002
Invoice Date: 2026-07-01
Seller: Synthetic Exporter Ltd
Buyer: Synthetic Importer AD
Incoterms: CIF Varna
Currency: EUR
Description | Quantity | Unit Price | Amount
Industrial filter aid | 1000 KG | 1.00 EUR | 1000.00 EUR
Total Amount: 1000.00 EUR
"""


def _document(
    filename: str,
    *,
    file_id: int,
    document_type: DocumentType,
    role: DocumentRole,
    text: str = "",
    selected: bool = False,
    primary_selection_intent: bool = False,
    disagreement: list[str] | None = None,
    parent_filename: str = "",
    segment_id: str = "",
    page_range: list[int] | None = None,
    source_hash: str = "",
    source_revision: int | None = None,
    triage_confidence: float | None = None,
    triage_candidate_margin: float | None = None,
    triage_needs_human_review: bool = False,
) -> DocumentInput:
    """Build one deterministic post-triage reconciler input."""

    return DocumentInput(
        filename=filename,
        text=text or f"{document_type.value} supporting evidence",
        file_id=file_id,
        source_file_id=file_id,
        parent_filename=parent_filename,
        segment_id=segment_id,
        page_range=page_range or [],
        is_primary=selected,
        primary_selection_intent=primary_selection_intent,
        confirmed_document_type=document_type,
        confirmed_role=role,
        triage_disagreement_scope=disagreement or [],
        source_content_sha256=source_hash,
        source_revision=source_revision,
        triage_confidence=triage_confidence,
        triage_candidate_margin=triage_candidate_margin,
        triage_needs_human_review=triage_needs_human_review,
    )


def _invoice(
    filename: str = "invoice.pdf",
    *,
    file_id: int = 1,
    selected: bool = False,
    primary_selection_intent: bool = False,
    disagreement: list[str] | None = None,
    parent_filename: str = "",
    segment_id: str = "",
    page_range: list[int] | None = None,
    source_hash: str = "",
    source_revision: int | None = None,
    triage_confidence: float | None = None,
    triage_candidate_margin: float | None = None,
    triage_needs_human_review: bool = False,
) -> DocumentInput:
    """Build one eligible commercial-goods invoice input."""

    return _document(
        filename,
        file_id=file_id,
        document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE,
        text=INVOICE_TEXT,
        selected=selected,
        primary_selection_intent=primary_selection_intent,
        disagreement=disagreement,
        parent_filename=parent_filename,
        segment_id=segment_id,
        page_range=page_range,
        source_hash=source_hash,
        source_revision=source_revision,
        triage_confidence=triage_confidence,
        triage_candidate_margin=triage_candidate_margin,
        triage_needs_human_review=triage_needs_human_review,
    )


def test_invoice_packing_and_cmr_auto_resolve_after_triage() -> None:
    """One strong commercial invoice resolves without any upload selection."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            _document(
                "packing.pdf",
                file_id=2,
                document_type=DocumentType.PACKING_LIST,
                role=DocumentRole.SUPPORTING_PACKING,
            ),
            _document(
                "cmr.pdf",
                file_id=3,
                document_type=DocumentType.CMR,
                role=DocumentRole.SUPPORTING_TRANSPORT,
            ),
            _invoice(),
        ]
    )

    assert bundle.primary_goods_document == "invoice.pdf"
    primary = next(document for document in bundle.documents if document.filename == "invoice.pdf")
    assert primary.primary_invoice_selection_decision == "selected_strongest_evidence"
    assert primary.primary_invoice_selection_source == "deterministic_evidence"


def test_atr_first_is_never_selected_as_primary() -> None:
    """Upload order cannot promote an A.TR certificate to goods authority."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            _document(
                "atr.pdf",
                file_id=1,
                document_type=DocumentType.ATR_MOVEMENT_CERTIFICATE,
                role=DocumentRole.SUPPORTING_ORIGIN,
            ),
            _invoice("invoice.pdf", file_id=2),
        ]
    )

    assert bundle.primary_goods_document == "invoice.pdf"


def test_coa_first_is_never_selected_as_primary() -> None:
    """Upload order cannot promote a certificate of analysis to invoice authority."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            _document(
                "coa.pdf",
                file_id=1,
                document_type=DocumentType.CERTIFICATE_OF_ANALYSIS,
                role=DocumentRole.SUPPORTING_GOODS_DETAIL,
            ),
            _invoice("invoice.pdf", file_id=2),
        ]
    )

    assert bundle.primary_goods_document == "invoice.pdf"


def test_freight_invoice_does_not_compete_with_goods_invoice() -> None:
    """A freight invoice remains supporting valuation evidence."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            _document(
                "freight.pdf",
                file_id=2,
                document_type=DocumentType.FREIGHT_INVOICE,
                role=DocumentRole.SUPPORTING_VALUATION,
                text="FREIGHT INVOICE Carrier charge 240 EUR",
            ),
            _invoice(),
        ]
    )

    assert bundle.primary_goods_document == "invoice.pdf"


def test_two_strong_invoices_require_primary_confirmation() -> None:
    """Two eligible invoices stay review-required rather than tie-breaking by order."""

    bundle = DocumentReconciler().reconcile_documents(
        [_invoice("invoice-a.pdf", file_id=1), _invoice("invoice-b.pdf", file_id=2)]
    )
    report = DocumentValidationEngine().validate(bundle)

    assert bundle.primary_goods_document is None
    assert report.requires_primary_invoice_confirmation is True
    assert {
        document.primary_invoice_selection_decision for document in bundle.documents
    } == {"rejected_competing_strong_candidate"}


def test_no_commercial_invoice_requires_primary_confirmation() -> None:
    """A packet without an eligible invoice is explicitly review-required."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            _document(
                "packing.pdf",
                file_id=1,
                document_type=DocumentType.PACKING_LIST,
                role=DocumentRole.SUPPORTING_PACKING,
            )
        ]
    )
    report = DocumentValidationEngine().validate(bundle)

    assert bundle.primary_goods_document is None
    assert report.requires_primary_invoice_confirmation is True
    assert any(issue.issue_id == "missing_primary_goods_invoice" for issue in report.issues)


def test_valid_explicit_choice_is_preserved_and_audited() -> None:
    """An eligible selection wins over another strong invoice after triage."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            _invoice("invoice-a.pdf", file_id=1),
            _invoice(
                "invoice-b.pdf",
                file_id=2,
                selected=True,
                primary_selection_intent=True,
                source_hash="a" * 64,
                source_revision=4,
            ),
        ]
    )
    primary = next(document for document in bundle.documents if document.filename == "invoice-b.pdf")

    assert bundle.primary_goods_document == "invoice-b.pdf"
    assert primary.primary_invoice_selection_decision == "selected_explicit_user_choice"
    assert primary.primary_invoice_selection_source == "explicit_reviewer_selection"
    assert primary.primary_invoice_rejected_candidate_ids == ["upload:1"]
    assert primary.source_content_sha256 == "a" * 64
    assert primary.source_revision == 4


def test_explicit_freight_selection_is_a_blocking_review_issue() -> None:
    """An ineligible explicit selection is never silently replaced."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            _document(
                "freight.pdf",
                file_id=1,
                document_type=DocumentType.FREIGHT_INVOICE,
                role=DocumentRole.SUPPORTING_VALUATION,
                primary_selection_intent=True,
            ),
            _invoice("invoice.pdf", file_id=2),
        ]
    )
    report = DocumentValidationEngine().validate(bundle)

    assert bundle.primary_goods_document is None
    assert report.requires_primary_invoice_confirmation is True
    assert any(issue.issue_id == "invalid_primary_selection:upload:1" for issue in report.issues)
    freight = next(document for document in bundle.documents if document.filename == "freight.pdf")
    assert freight.primary_invoice_selection_decision == "rejected_explicit_primary_ineligible"


def test_material_triage_disagreement_requires_review() -> None:
    """Material deterministic-versus-LLM disagreement blocks auto-selection."""

    bundle = DocumentReconciler().reconcile_documents(
        [_invoice(disagreement=["role"])]
    )
    report = DocumentValidationEngine().validate(bundle)

    assert bundle.primary_goods_document is None
    assert report.requires_primary_invoice_confirmation is True
    assert bundle.documents[0].primary_invoice_selection_decision == "not_candidate_material_triage_disagreement"


def test_low_triage_confidence_requires_review_before_auto_selection() -> None:
    """Strong OCR facts cannot override a low-confidence triage classification."""

    bundle = DocumentReconciler().reconcile_documents(
        [_invoice(triage_confidence=0.20)]
    )
    report = DocumentValidationEngine().validate(bundle)

    assert bundle.primary_goods_document is None
    assert report.requires_primary_invoice_confirmation is True
    assert (
        bundle.documents[0].primary_invoice_selection_decision
        == "not_candidate_triage_confidence_below_threshold"
    )


def test_small_triage_candidate_margin_requires_review_before_auto_selection() -> None:
    """An ambiguous document family cannot become primary without confirmation."""

    bundle = DocumentReconciler().reconcile_documents(
        [_invoice(triage_confidence=0.99, triage_candidate_margin=0.01)]
    )
    report = DocumentValidationEngine().validate(bundle)

    assert bundle.primary_goods_document is None
    assert report.requires_primary_invoice_confirmation is True
    assert (
        bundle.documents[0].primary_invoice_selection_decision
        == "not_candidate_triage_candidate_margin_too_small"
    )


def test_triage_review_requirement_requires_confirmation_before_auto_selection() -> None:
    """Triage's explicit human-review route is never silently bypassed."""

    bundle = DocumentReconciler().reconcile_documents(
        [_invoice(triage_confidence=0.99, triage_needs_human_review=True)]
    )
    report = DocumentValidationEngine().validate(bundle)

    assert bundle.primary_goods_document is None
    assert report.requires_primary_invoice_confirmation is True
    assert (
        bundle.documents[0].primary_invoice_selection_decision
        == "not_candidate_triage_requires_human_review"
    )


def test_multi_page_invoice_keeps_its_page_scope() -> None:
    """The selected segment retains source document and page identities."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            _invoice(
                "packet.pdf#pages=1-2",
                file_id=7,
                parent_filename="packet.pdf",
                segment_id="file-7-pages-1-2",
                page_range=[1, 2],
            ),
            _document(
                "packet.pdf#pages=3",
                file_id=7,
                parent_filename="packet.pdf",
                segment_id="file-7-pages-3",
                page_range=[3],
                document_type=DocumentType.PACKING_LIST,
                role=DocumentRole.SUPPORTING_PACKING,
            ),
        ]
    )

    assert bundle.primary_goods_document_id == "file-7-pages-1-2"
    assert bundle.primary_invoice_scope.selected_primary_document == "packet.pdf#pages=1-2"
    assert [segment.page_range for segment in bundle.primary_invoice_scope.included_segments] == [[1, 2]]


@pytest.mark.parametrize(
    ("rejected_kwargs", "expected_decision"),
    [
        (
            {"triage_confidence": 0.20},
            "not_candidate_triage_confidence_below_threshold",
        ),
        (
            {"triage_confidence": 0.99, "triage_candidate_margin": 0.01},
            "not_candidate_triage_candidate_margin_too_small",
        ),
        (
            {"triage_confidence": 0.99, "triage_needs_human_review": True},
            "not_candidate_triage_requires_human_review",
        ),
        (
            {"disagreement": ["role"]},
            "not_candidate_material_triage_disagreement",
        ),
    ],
)
def test_primary_scope_excludes_unconfirmed_triage_rejected_invoice_segment(
    rejected_kwargs: dict[str, object],
    expected_decision: str,
) -> None:
    """Unconfirmed triage-rejected pages cannot re-enter invoice fact scope."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            _invoice(
                "packet.pdf#pages=1",
                file_id=7,
                parent_filename="packet.pdf",
                segment_id="file-7-pages-1",
                page_range=[1],
                triage_confidence=0.99,
            ),
            _invoice(
                "packet.pdf#pages=2",
                file_id=7,
                parent_filename="packet.pdf",
                segment_id="file-7-pages-2",
                page_range=[2],
                **rejected_kwargs,
            ),
        ]
    )

    rejected = next(document for document in bundle.documents if document.segment_id == "file-7-pages-2")

    assert bundle.primary_goods_document_id == "file-7-pages-1"
    assert rejected.primary_invoice_selection_decision == expected_decision
    assert [segment.document_id for segment in bundle.primary_invoice_scope.included_segments] == [
        "file-7-pages-1"
    ]


def test_bundled_invoice_credit_and_image_only_segments_exclude_non_invoice_pages() -> None:
    """Only invoice pages from a selected bundled file receive primary authority."""

    pages = [INVOICE_TEXT, "CREDIT NOTE\nRelated invoice INV-BWF-002", "image only"]
    triage = DocumentTriageResult(
        filename="packet.pdf",
        groups=[
            DocumentTriageGroup(
                filename="packet.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                confidence=0.98,
                page_range=[1],
                needs_human_review=False,
            ),
            DocumentTriageGroup(
                filename="packet.pdf",
                document_type=DocumentType.CREDIT_NOTE,
                role=DocumentRole.SUPPORTING_VALUATION,
                confidence=0.98,
                page_range=[2],
                needs_human_review=False,
            ),
            DocumentTriageGroup(
                filename="packet.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                confidence=0.50,
                page_range=[3],
                needs_human_review=True,
            ),
        ],
    )

    inputs = document_inputs_from_page_segments(
        build_document_page_segments(
            file_id=7,
            filename="packet.pdf",
            full_text="\n".join(pages),
            page_texts=pages,
            triage_result=triage,
            file_is_primary=True,
        )
    )
    bundle = DocumentReconciler().reconcile_documents(inputs)

    assert bundle.primary_goods_document == "packet.pdf#pages=1"
    assert bundle.primary_goods_document_id == "file-7-pages-1"
    assert [segment.page_range for segment in bundle.primary_invoice_scope.included_segments] == [[1], [2]]
    assert [segment.document_type for segment in bundle.primary_invoice_scope.included_segments] == [
        DocumentType.COMMERCIAL_INVOICE,
        DocumentType.CREDIT_NOTE,
    ]


def test_shuffled_upload_order_resolves_the_same_primary() -> None:
    """Resolver output is independent of supporting-document upload order."""

    documents = [
        _invoice("invoice.pdf", file_id=3),
        _document(
            "packing.pdf",
            file_id=2,
            document_type=DocumentType.PACKING_LIST,
            role=DocumentRole.SUPPORTING_PACKING,
        ),
        _document(
            "cmr.pdf",
            file_id=1,
            document_type=DocumentType.CMR,
            role=DocumentRole.SUPPORTING_TRANSPORT,
        ),
    ]

    forward = DocumentReconciler().reconcile_documents(documents)
    reverse = DocumentReconciler().reconcile_documents(list(reversed(documents)))

    assert forward.primary_goods_document == reverse.primary_goods_document == "invoice.pdf"
    assert forward.primary_goods_document_id == reverse.primary_goods_document_id == "upload:3"


def test_content_change_gets_a_new_confirmed_packet_identity() -> None:
    """Changed upload bytes cannot reuse a primary resolution from an old packet."""

    form: dict[str, object] = {"field_review_state_json": "{}"}
    old_files = [{"id": 1, "filename": "invoice.pdf", "content": b"old", "is_primary": False}]
    new_files = [{"id": 1, "filename": "invoice.pdf", "content": b"new", "is_primary": False}]

    old_hash = app_main._confirmed_packet_hash(old_files, form, INVOICE_TEXT)
    new_hash = app_main._confirmed_packet_hash(new_files, form, INVOICE_TEXT)
    old_key = app_main._confirmed_intake_idempotency_key(
        packet_input_hash=old_hash,
        origin_config={},
        regulatory_context=app_main.TaricRegulatoryContext(),
    )
    new_key = app_main._confirmed_intake_idempotency_key(
        packet_input_hash=new_hash,
        origin_config={},
        regulatory_context=app_main.TaricRegulatoryContext(),
    )
    bundle = DocumentReconciler().reconcile_documents(
        [
            _invoice(
                source_hash=hashlib.sha256(b"new").hexdigest(),
                source_revision=1,
            )
        ]
    )

    assert old_hash != new_hash
    assert old_key != new_key
    assert bundle.documents[0].source_content_sha256 == hashlib.sha256(b"new").hexdigest()


def test_unresolved_primary_stops_finalization_before_decisions(monkeypatch) -> None:
    """Zero/multiple primary outcomes persist review data and skip decisions."""

    processor = BatchProcessor()
    reservation = processor.reserve_job(
        owner_id="bwf-002-owner",
        intake_idempotency_key="bwf-002-unresolved",
        packet_input_hash="bwf-002-unresolved-packet",
    )
    bundle = DocumentReconciler().reconcile_documents(
        [_invoice("invoice-a.pdf", file_id=1), _invoice("invoice-b.pdf", file_id=2)]
    )
    request = app_main._ConfirmedBatchFinalizationRequest(
        job_id=reservation.job_id,
        session_id="bwf-002-owner",
        files=(),
        form={},
        ocr_text="",
        origin_config={},
        regulatory_context=app_main.TaricRegulatoryContext(),
        language="en",
        packet_input_hash="bwf-002-unresolved-packet",
    )
    decision_calls: list[str] = []

    async def no_triage(_request: object) -> None:
        return None

    async def keep_bundle(
        _request: object,
        *,
        active_file_id: int | None,
        shipment_bundle,
    ):
        _ = active_file_id
        return shipment_bundle

    def forbidden_invoice_builder(*_args: object, **_kwargs: object) -> None:
        decision_calls.append("invoice_builder")
        raise AssertionError("unresolved primary must not enter invoice building")

    monkeypatch.setattr(app_main, "batch_processor", processor)
    monkeypatch.setattr(app_main, "_triage_confirmed_packet", no_triage)
    monkeypatch.setattr(
        app_main,
        "_build_verified_documents_context",
        lambda *_args, **_kwargs: ("", None, bundle),
    )
    monkeypatch.setattr(app_main, "_enrich_finalized_shipment_bundle", keep_bundle)
    monkeypatch.setattr(app_main, "_build_finalized_uploaded_invoice", forbidden_invoice_builder)

    try:
        asyncio.run(app_main._finalize_confirmed_batch_job(request))
    except app_main._PacketFinalizationStopped:
        pass
    else:
        raise AssertionError("unresolved primary must stop finalization")

    job = processor.get_job(reservation.job_id, owner_id="bwf-002-owner")
    assert job is not None
    assert decision_calls == []
    assert job.status is JobStatus.BLOCKED_BEFORE_DECISION
    assert job.packet_finalization.status is PacketFinalizationStatus.FAILED
    assert job.document_bundle is not None
    assert job.document_validation_report is not None
    assert {
        issue.issue_id for issue in job.document_validation_report.issues
    } >= {"missing_primary_goods_invoice", "multiple_primary_goods_invoices"}
