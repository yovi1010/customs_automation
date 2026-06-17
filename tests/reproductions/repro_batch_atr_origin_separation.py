"""Reproduce A.TR movement evidence leaking into product-origin priority."""

from __future__ import annotations

from customs_assistant.batch.document_intelligence.merging import (
    merge_declaration_fact_candidates,
)
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactCategory,
    DeclarationSourceAnchor,
    DocumentType,
)
from customs_assistant.batch.document_intelligence.source_priority import (
    source_priority_for_field,
)
from customs_assistant.batch.origin import build_ocr_fields_from_context


def _fact(
    value: str,
    source_document: str,
) -> DeclarationFact:
    """Build one origin-country declaration fact."""

    return DeclarationFact(
        key="country.origin_country",
        category=DeclarationFactCategory.COUNTRY,
        value=value,
        label="country.origin_country",
        confidence=0.8,
        material=True,
        anchors=[
            DeclarationSourceAnchor(
                source_document=source_document,
                field_path="country.origin_country",
                excerpt=f"Country of origin: {value}",
                line_number=1,
                confidence=0.8,
            )
        ],
    )


def _assert_certificate_priority_before_generic_proof() -> None:
    policy = source_priority_for_field("country.origin_country")

    assert policy[0] == DocumentType.CERTIFICATE_OF_ORIGIN
    assert policy.index(DocumentType.CERTIFICATE_OF_ORIGIN) < policy.index(
        DocumentType.PROOF_OF_ORIGIN
    )
    assert DocumentType.ATR_MOVEMENT_CERTIFICATE not in policy


def _assert_certificate_origin_selected_over_generic_proof() -> None:
    result = merge_declaration_fact_candidates(
        "country.origin_country",
        [
            _fact("Turkey", "atr_or_proof.pdf"),
            _fact("Germany", "certificate_of_origin.pdf"),
        ],
        {
            "atr_or_proof.pdf": DocumentType.PROOF_OF_ORIGIN,
            "certificate_of_origin.pdf": DocumentType.CERTIFICATE_OF_ORIGIN,
        },
    )

    assert result.selected_fact is not None
    assert result.selected_fact.value == "Germany"


def _assert_atr_only_does_not_set_product_origin() -> None:
    fields = build_ocr_fields_from_context(
        supporting_context={
            "origin_certificates": [
                {
                    "cert_type": "A.TR",
                    "document_type": DocumentType.ATR_MOVEMENT_CERTIFICATE.value,
                    "number": "ATR-2026-001",
                    "details": (
                        "A.TR movement certificate; country of exportation Germany; "
                        "country of destination Turkey."
                    ),
                }
            ],
            "country_of_dispatch": "Germany",
            "destination_country": "Turkey",
        }
    )

    assert fields.claimed_origin_country is None
    assert fields.proof_type_detected is None
    assert fields.proof_subtype == "A.TR"
    assert fields.movement_evidence


if __name__ == "__main__":
    _assert_certificate_priority_before_generic_proof()
    _assert_certificate_origin_selected_over_generic_proof()
    _assert_atr_only_does_not_set_product_origin()
    print("A.TR/product-origin separation reproduction passed.")
