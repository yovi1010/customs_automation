"""Tests for reviewer corrections applied to document bundle facts."""

from __future__ import annotations

from customs_assistant.batch.document_intelligence import (
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationMissingSourceWarning,
    DocumentBundle,
    DocumentOriginEvidence,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    DocumentValidationEngine,
    DocumentValidationStatus,
    ValuationEvidence,
)
from customs_assistant.batch.document_intelligence.review_corrections import (
    ReviewFieldCorrection,
    apply_review_corrections,
)


def _record() -> DocumentRecord:
    """Return a synthetic primary invoice document record."""

    return DocumentRecord(
        filename="synthetic_invoice.pdf",
        document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE,
        confidence=0.95,
        page_range=[1],
    )


def _fact(
    key: str,
    category: DeclarationFactCategory,
    value: object,
) -> DeclarationFact:
    """Return a synthetic declaration fact."""

    return DeclarationFact(key=key, category=category, value=value, material=True)


def _bundle_missing_review_fields() -> DocumentBundle:
    """Return a synthetic bundle with supported missing review fields."""

    return DocumentBundle(
        bundle_id="synthetic-corrections",
        documents=[_record()],
        primary_goods_document="synthetic_invoice.pdf",
        declaration_facts=DeclarationFactBundle(
            missing_source_warnings=[
                DeclarationMissingSourceWarning(
                    field_key="invoice.goods_value",
                    message="Synthetic goods value is missing.",
                    expected_sources=[DocumentType.COMMERCIAL_INVOICE],
                ),
                DeclarationMissingSourceWarning(
                    field_key="country.origin_country",
                    message="Synthetic origin country is missing.",
                    expected_sources=[DocumentType.COMMERCIAL_INVOICE],
                ),
            ],
        ),
        valuation_evidence=ValuationEvidence(missing_fields=["commercial_invoice_value"]),
        origin_evidence=DocumentOriginEvidence(missing_fields=["origin_country"]),
        missing_information=[
            "invoice.invoice_number",
            "invoice_date",
            "seller",
            "party.buyer",
            "origin_country",
            "commercial_invoice_value",
            "invoice_total",
            "package.package_count",
        ],
    )


def _correction(field_key: str, value: object) -> ReviewFieldCorrection:
    """Return a reviewer-confirmed synthetic correction."""

    return ReviewFieldCorrection(
        field_key=field_key,
        corrected_value=value,
        reviewer_id="reviewer@example.test",
        source_document="synthetic_invoice.pdf",
        page_range=[1],
    )


def test_supported_corrections_update_canonical_bundle_facts() -> None:
    """All first-pass supported fields should persist into canonical facts."""

    result = apply_review_corrections(
        _bundle_missing_review_fields(),
        [
            _correction("invoice.invoice_number", "INV-106"),
            _correction("invoice.invoice_date", "2026-06-15"),
            _correction("party.seller", "Synthetic Seller LLC"),
            _correction("party.buyer", "Synthetic Buyer GmbH"),
            _correction("country.origin_country", "TR"),
            _correction("invoice.goods_value", "1250.00"),
            _correction("invoice.total_amount", "1250.00"),
        ],
    )

    facts = result.updated_bundle.declaration_facts
    assert facts.invoice.invoice_number is not None
    assert facts.invoice.invoice_number.value == "INV-106"
    assert facts.invoice.invoice_date is not None
    assert facts.invoice.invoice_date.value == "2026-06-15"
    assert facts.parties.seller is not None
    assert facts.parties.seller.value == "Synthetic Seller LLC"
    assert facts.parties.buyer is not None
    assert facts.parties.buyer.value == "Synthetic Buyer GmbH"
    assert facts.countries.origin_country is not None
    assert facts.countries.origin_country.value == "TR"
    assert facts.invoice.goods_value is not None
    assert facts.invoice.goods_value.value == "1250.00"
    assert facts.invoice.total_amount is not None
    assert facts.invoice.total_amount.value == "1250.00"

    assert result.updated_bundle.valuation_evidence.goods_value is not None
    assert result.updated_bundle.valuation_evidence.goods_value.value == "1250.00"
    assert result.updated_bundle.origin_evidence.claimed_origin is not None
    assert result.updated_bundle.origin_evidence.claimed_origin.value == "TR"


def test_supported_corrections_remove_matching_missing_information() -> None:
    """Field-key and legacy-alias missing-info entries should be resolved."""

    result = apply_review_corrections(
        _bundle_missing_review_fields(),
        [
            _correction("invoice.invoice_number", "INV-106"),
            _correction("invoice.invoice_date", "2026-06-15"),
            _correction("party.seller", "Synthetic Seller LLC"),
            _correction("party.buyer", "Synthetic Buyer GmbH"),
            _correction("country.origin_country", "TR"),
            _correction("invoice.goods_value", "1250.00"),
            _correction("invoice.total_amount", "1250.00"),
        ],
    )

    assert result.updated_bundle.missing_information == ["package.package_count"]
    assert result.updated_bundle.valuation_evidence.missing_fields == []
    assert result.updated_bundle.origin_evidence.missing_fields == []
    assert result.updated_bundle.declaration_facts.missing_source_warnings == []


def test_unsupported_corrections_are_rejected_with_reason() -> None:
    """Unsupported field keys must be rejected rather than ignored."""

    bundle = _bundle_missing_review_fields()

    result = apply_review_corrections(
        bundle,
        [_correction("currency.transaction_currency", "EUR")],
    )

    assert result.applied_corrections == []
    assert len(result.rejected_corrections) == 1
    rejection = result.rejected_corrections[0]
    assert rejection.field_key == "currency.transaction_currency"
    assert "Unsupported" in rejection.reason
    assert result.updated_bundle.model_dump(mode="json") == bundle.model_dump(mode="json")


def test_mapping_corrections_are_coerced_into_review_models() -> None:
    """Dict-like correction payloads should use the same supported contract."""

    result = apply_review_corrections(
        _bundle_missing_review_fields(),
        [
            {
                "field_key": "invoice.invoice_number",
                "value": "INV-106",
                "document": "synthetic_invoice.pdf",
            }
        ],
    )

    invoice_number = result.updated_bundle.declaration_facts.invoice.invoice_number
    assert invoice_number is not None
    assert invoice_number.value == "INV-106"
    assert result.applied_corrections[0].source_document == "synthetic_invoice.pdf"


def test_apply_review_corrections_does_not_mutate_input_bundle() -> None:
    """Applying corrections should return a copied bundle."""

    bundle = _bundle_missing_review_fields()
    original_payload = bundle.model_dump(mode="json")

    result = apply_review_corrections(
        bundle,
        [_correction("party.seller", "Synthetic Seller LLC")],
    )
    assert result.updated_bundle.declaration_facts.parties.seller is not None
    result.updated_bundle.missing_information.append("mutated_result_only")

    assert bundle.model_dump(mode="json") == original_payload
    assert bundle.declaration_facts.parties.seller is None


def test_audit_records_are_returned_for_each_applied_correction() -> None:
    """Applied corrections should return reviewable audit records."""

    bundle = _bundle_missing_review_fields()
    bundle.declaration_facts.invoice.invoice_number = _fact(
        "invoice.invoice_number",
        DeclarationFactCategory.INVOICE,
        "OLD-INV",
    )

    result = apply_review_corrections(
        bundle,
        [
            _correction("invoice.invoice_number", "INV-106"),
            _correction("party.seller", "Synthetic Seller LLC"),
        ],
    )

    assert [record.field_key for record in result.applied_corrections] == [
        "invoice.invoice_number",
        "party.seller",
    ]
    first_record = result.applied_corrections[0]
    assert first_record.previous_value == "OLD-INV"
    assert first_record.corrected_value == "INV-106"
    assert first_record.reviewer_id == "reviewer@example.test"
    assert first_record.source_document == "synthetic_invoice.pdf"
    assert first_record.page_range == [1]


def test_revalidation_drops_corrected_missing_facts_and_keeps_unrelated_issues() -> None:
    """Corrected facts should disappear from validation while unrelated issues remain."""

    bundle = _bundle_missing_review_fields()
    before_report = DocumentValidationEngine().validate(bundle)
    before_field_keys = {issue.field_key for issue in before_report.issues}
    assert "invoice.invoice_number" in before_field_keys
    assert "party.seller" in before_field_keys
    assert "package.package_count" in before_field_keys

    result = apply_review_corrections(
        bundle,
        [
            _correction("invoice.invoice_number", "INV-106"),
            _correction("invoice.invoice_date", "2026-06-15"),
            _correction("party.seller", "Synthetic Seller LLC"),
            _correction("party.buyer", "Synthetic Buyer GmbH"),
        ],
    )

    after_field_keys = {issue.field_key for issue in result.validation_report.issues}
    assert "invoice.invoice_number" not in after_field_keys
    assert "invoice.invoice_date" not in after_field_keys
    assert "party.seller" not in after_field_keys
    assert "party.buyer" not in after_field_keys
    assert "package.package_count" in after_field_keys
    assert result.validation_report.status == DocumentValidationStatus.REVIEW_REQUIRED
