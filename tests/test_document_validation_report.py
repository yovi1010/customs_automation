"""Tests for central batch document validation reports."""

from __future__ import annotations

from customs_assistant.batch.document_intelligence import (
    CountryDeclarationFacts,
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DocumentBundle,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    DocumentValidationEngine,
    DocumentValidationSeverity,
    DocumentValidationStatus,
    GoodsDeclarationFacts,
    InvoiceDeclarationFacts,
)


def _record(
    filename: str,
    document_type: DocumentType,
    role: DocumentRole,
    **kwargs: object,
) -> DocumentRecord:
    """Return a document record for validation tests."""

    return DocumentRecord(
        filename=filename,
        document_type=document_type,
        role=role,
        confidence=0.9,
        **kwargs,
    )


def _fact(
    key: str,
    category: DeclarationFactCategory,
    value: object,
) -> DeclarationFact:
    """Return a declaration fact."""

    return DeclarationFact(key=key, category=category, value=value)


def _valid_primary_bundle(**kwargs: object) -> DocumentBundle:
    """Return a minimally valid primary commercial-invoice bundle."""

    documents = kwargs.pop(
        "documents",
        [
            _record(
                "ci.pdf",
                DocumentType.COMMERCIAL_INVOICE,
                DocumentRole.PRIMARY_GOODS_INVOICE,
            )
        ],
    )
    declaration_facts = kwargs.pop(
        "declaration_facts",
        DeclarationFactBundle(
            invoice=InvoiceDeclarationFacts(
                invoice_number=_fact("invoice.invoice_number", DeclarationFactCategory.INVOICE, "INV-1"),
                invoice_date=_fact("invoice.invoice_date", DeclarationFactCategory.INVOICE, "2026-06-01"),
                goods_value=_fact("invoice.goods_value", DeclarationFactCategory.INVOICE, "100.00"),
                total_amount=_fact("invoice.total_amount", DeclarationFactCategory.INVOICE, "100.00"),
            )
        ),
    )
    return DocumentBundle(
        bundle_id="bundle-test",
        documents=documents,
        primary_goods_document="ci.pdf",
        declaration_facts=declaration_facts,
        **kwargs,
    )


def test_validation_blocks_when_no_confirmed_primary_invoice_exists() -> None:
    """Processing must stop without a primary goods commercial invoice."""

    report = DocumentValidationEngine().validate(
        DocumentBundle(
            documents=[
                _record("freight.pdf", DocumentType.FREIGHT_INVOICE, DocumentRole.SUPPORTING_TRANSPORT)
            ]
        )
    )

    assert report.status == DocumentValidationStatus.BLOCKED
    assert report.can_process is False
    assert report.requires_primary_invoice_confirmation is True
    assert any(issue.issue_id == "missing_primary_goods_invoice" for issue in report.issues)


def test_validation_blocks_service_invoice_marked_primary() -> None:
    """Service/freight/payment/customs documents cannot be primary."""

    report = DocumentValidationEngine().validate(
        DocumentBundle(
            documents=[
                _record(
                    "service.pdf",
                    DocumentType.SERVICE_INVOICE,
                    DocumentRole.PRIMARY_GOODS_INVOICE,
                )
            ],
            primary_goods_document="service.pdf",
        )
    )

    assert report.status == DocumentValidationStatus.BLOCKED
    assert any(issue.issue_id.startswith("invalid_primary_type:") for issue in report.issues)


def test_validation_blocks_multiple_primary_commercial_invoices() -> None:
    """Reviewer must choose one primary invoice when several are marked primary."""

    report = DocumentValidationEngine().validate(
        DocumentBundle(
            documents=[
                _record("ci-1.pdf", DocumentType.COMMERCIAL_INVOICE, DocumentRole.PRIMARY_GOODS_INVOICE),
                _record("ci-2.pdf", DocumentType.COMMERCIAL_INVOICE, DocumentRole.PRIMARY_GOODS_INVOICE),
            ],
            primary_goods_document="ci-1.pdf",
        )
    )

    assert report.status == DocumentValidationStatus.BLOCKED
    assert any(issue.issue_id == "multiple_primary_goods_invoices" for issue in report.issues)


def test_validation_requires_review_for_scanned_low_quality_primary() -> None:
    """Scanned or low-quality OCR should be review-required, not silent pass."""

    bundle = _valid_primary_bundle(
        documents=[
            _record(
                "ci.pdf",
                DocumentType.COMMERCIAL_INVOICE,
                DocumentRole.PRIMARY_GOODS_INVOICE,
                page_source_summary="mistral_ocr",
                quality_warnings=["Page 1: low contrast"],
                quality_score=0.42,
            )
        ]
    )

    report = DocumentValidationEngine().validate(bundle)

    assert report.status == DocumentValidationStatus.REVIEW_REQUIRED
    assert report.can_process is True
    assert any(issue.field_key == "ocr.routing" for issue in report.issues)
    assert any(issue.field_key == "ocr.quality" for issue in report.issues)


def test_validation_flags_invoice_total_mismatch() -> None:
    """Invoice total and goods value mismatch should create a review issue."""

    bundle = _valid_primary_bundle(
        declaration_facts=DeclarationFactBundle(
            invoice=InvoiceDeclarationFacts(
                invoice_number=_fact("invoice.invoice_number", DeclarationFactCategory.INVOICE, "INV-1"),
                invoice_date=_fact("invoice.invoice_date", DeclarationFactCategory.INVOICE, "2026-06-01"),
                goods_value=_fact("invoice.goods_value", DeclarationFactCategory.INVOICE, "100.00"),
                total_amount=_fact("invoice.total_amount", DeclarationFactCategory.INVOICE, "150.00"),
            )
        )
    )

    report = DocumentValidationEngine().validate(bundle)

    assert report.status == DocumentValidationStatus.REVIEW_REQUIRED
    assert any(issue.issue_id == "invoice_total_mismatch" for issue in report.issues)


def test_validation_flags_origin_country_mismatch() -> None:
    """Shipment origin and line origin conflicts should require review."""

    bundle = _valid_primary_bundle(
        declaration_facts=DeclarationFactBundle(
            invoice=InvoiceDeclarationFacts(
                invoice_number=_fact("invoice.invoice_number", DeclarationFactCategory.INVOICE, "INV-1"),
                invoice_date=_fact("invoice.invoice_date", DeclarationFactCategory.INVOICE, "2026-06-01"),
                goods_value=_fact("invoice.goods_value", DeclarationFactCategory.INVOICE, "100.00"),
                total_amount=_fact("invoice.total_amount", DeclarationFactCategory.INVOICE, "100.00"),
            ),
            countries=CountryDeclarationFacts(
                origin_country=_fact("country.origin_country", DeclarationFactCategory.COUNTRY, "Turkey")
            ),
            goods=GoodsDeclarationFacts(
                lines=[
                    DeclarationGoodsLine(
                        line_id="1",
                        origin_country=_fact(
                            "goods[1].origin_country",
                            DeclarationFactCategory.GOODS,
                            "Germany",
                        ),
                    )
                ]
            ),
        )
    )

    report = DocumentValidationEngine().validate(bundle)

    assert report.status == DocumentValidationStatus.REVIEW_REQUIRED
    assert any(issue.issue_id == "origin_country_mismatch" for issue in report.issues)


def test_confirmation_requests_are_review_not_blocking() -> None:
    """V1 allows processing after reviewer confirmation unless a blocking rule fails."""

    bundle = _valid_primary_bundle(missing_information=["invoice_total"])

    report = DocumentValidationEngine().validate(bundle)

    assert report.status == DocumentValidationStatus.REVIEW_REQUIRED
    assert report.can_process is True
    assert all(issue.severity is not DocumentValidationSeverity.BLOCKING for issue in report.issues)


def test_validation_flags_certificate_missing_date_signature_or_stamp() -> None:
    """Certificate-style support docs need visible completeness markers."""

    bundle = _valid_primary_bundle(
        documents=[
            _record("ci.pdf", DocumentType.COMMERCIAL_INVOICE, DocumentRole.PRIMARY_GOODS_INVOICE),
            _record("coo.pdf", DocumentType.CERTIFICATE_OF_ORIGIN, DocumentRole.SUPPORTING_ORIGIN),
        ]
    )

    report = DocumentValidationEngine().validate(bundle)

    assert report.status == DocumentValidationStatus.REVIEW_REQUIRED
    assert any(
        issue.issue_id.startswith("certificate_markers_missing:")
        for issue in report.issues
    )
