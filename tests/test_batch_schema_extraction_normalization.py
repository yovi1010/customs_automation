"""Regression tests for schema extraction canonicalization."""

from __future__ import annotations

from customs_assistant.batch.document_intelligence import (
    DocumentBundle,
    DocumentRole,
    DocumentType,
    SchemaExtractionResult,
    SchemaFieldValue,
    get_review_schema,
)
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)


def test_origin_certificate_labels_normalize_to_certificate_of_origin() -> None:
    """Localized certificate headers should become stable proof identifiers."""

    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)
    bundle = agent.apply_extraction(
        base_bundle=DocumentBundle(bundle_id="origin-proof-label"),
        extraction=SchemaExtractionResult(
            document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
            role=DocumentRole.SUPPORTING_ORIGIN,
            fields=[
                SchemaFieldValue(
                    key="origin.proof_type",
                    value="MENŞE ŞAHADETNAMESİ",
                    source_excerpt="MENŞE ŞAHADETNAMESİ / CERTIFICATE OF ORIGIN",
                    confidence=0.88,
                )
            ],
            confidence=0.88,
        ),
        filename="certificat_origin.pdf",
        source_type=DocumentType.CERTIFICATE_OF_ORIGIN.value,
        schema=get_review_schema(DocumentType.CERTIFICATE_OF_ORIGIN),
    )

    assert bundle.origin_evidence.proof_type is not None
    assert bundle.origin_evidence.proof_type.value == "certificate_of_origin"


def test_atr_labels_normalize_to_movement_certificate_identifier() -> None:
    """A.TR labels should keep their stable movement-certificate identifier."""

    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)
    bundle = agent.apply_extraction(
        base_bundle=DocumentBundle(bundle_id="atr-proof-label"),
        extraction=SchemaExtractionResult(
            document_type=DocumentType.PROOF_OF_ORIGIN,
            role=DocumentRole.SUPPORTING_ORIGIN,
            fields=[
                SchemaFieldValue(
                    key="origin.proof_type",
                    value="DOLAŞIM BELGESI (MOVEMENT CERTIFICATE) A.TR",
                    source_excerpt="DOLAŞIM BELGESI (MOVEMENT CERTIFICATE) A.TR",
                    confidence=0.9,
                )
            ],
            confidence=0.9,
        ),
        filename="A_TR.pdf",
        source_type=DocumentType.PROOF_OF_ORIGIN.value,
        schema=get_review_schema(DocumentType.PROOF_OF_ORIGIN),
    )

    assert bundle.origin_evidence.proof_type is not None
    assert bundle.origin_evidence.proof_type.value == "A.TR"


def test_numeric_transport_reference_is_preserved_as_string_fact() -> None:
    """Numeric B/L references should not be rejected or coerced into amounts."""

    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)
    bundle = agent.apply_extraction(
        base_bundle=DocumentBundle(bundle_id="transport-reference"),
        extraction=SchemaExtractionResult(
            document_type=DocumentType.BILL_OF_LADING,
            role=DocumentRole.SUPPORTING_TRANSPORT,
            fields=[
                SchemaFieldValue(
                    key="reference.transport_reference",
                    value=609893963,
                    source_excerpt="B/L No: 609893963",
                    confidence=0.86,
                )
            ],
            confidence=0.86,
        ),
        filename="Bill_of_Landing.pdf",
        source_type=DocumentType.BILL_OF_LADING.value,
        schema=get_review_schema(DocumentType.BILL_OF_LADING),
    )

    assert bundle.declaration_facts.reference_numbers.transport_reference is not None
    assert bundle.declaration_facts.reference_numbers.transport_reference.value == "609893963"
    assert not bundle.missing_information
