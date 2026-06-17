"""Tests for source-prioritized declaration fact merging."""

from __future__ import annotations

import random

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


def _fact(
    key: str,
    value: str,
    source_document: str,
    category: DeclarationFactCategory = DeclarationFactCategory.INVOICE,
) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=category,
        value=value,
        label=key,
        confidence=0.75,
        material=True,
        anchors=[
            DeclarationSourceAnchor(
                source_document=source_document,
                field_path=key,
                excerpt=f"{key}: {value}",
                line_number=1,
                confidence=0.75,
            )
        ],
    )


def test_source_priority_matrix_for_major_field_groups() -> None:
    """Field groups use their expected highest-authority source."""

    source_types = {
        "invoice.pdf": DocumentType.COMMERCIAL_INVOICE,
        "packing.pdf": DocumentType.PACKING_LIST,
        "eur1.pdf": DocumentType.PROOF_OF_ORIGIN,
        "bol.pdf": DocumentType.BILL_OF_LADING,
    }

    invoice_value = merge_declaration_fact_candidates(
        "invoice.goods_value",
        [
            _fact("invoice.goods_value", "120 EUR", "packing.pdf"),
            _fact("invoice.goods_value", "100 EUR", "invoice.pdf"),
        ],
        source_types,
    )
    package_weight = merge_declaration_fact_candidates(
        "package.gross_weight",
        [
            _fact(
                "package.gross_weight",
                "90 KG",
                "invoice.pdf",
                DeclarationFactCategory.PACKAGE,
            ),
            _fact(
                "package.gross_weight",
                "100 KG",
                "packing.pdf",
                DeclarationFactCategory.PACKAGE,
            ),
        ],
        source_types,
    )
    origin = merge_declaration_fact_candidates(
        "country.origin_country",
        [
            _fact(
                "country.origin_country",
                "China",
                "invoice.pdf",
                DeclarationFactCategory.COUNTRY,
            ),
            _fact(
                "country.origin_country",
                "Norway",
                "eur1.pdf",
                DeclarationFactCategory.COUNTRY,
            ),
        ],
        source_types,
    )
    container = merge_declaration_fact_candidates(
        "transport.container_number",
        [
            _fact(
                "transport.container_number",
                "INV-CONTAINER",
                "invoice.pdf",
                DeclarationFactCategory.TRANSPORT,
            ),
            _fact(
                "transport.container_number",
                "BOLU1234567",
                "bol.pdf",
                DeclarationFactCategory.TRANSPORT,
            ),
        ],
        source_types,
    )

    assert invoice_value.selected_fact is not None
    assert invoice_value.selected_fact.value == "100 EUR"
    assert package_weight.selected_fact is not None
    assert package_weight.selected_fact.value == "100 KG"
    assert origin.selected_fact is not None
    assert origin.selected_fact.value == "Norway"
    assert container.selected_fact is not None
    assert container.selected_fact.value == "BOLU1234567"


def test_technical_goods_fields_prefer_inspection_certificate() -> None:
    """Material and density facts should prefer inspection/technical evidence."""

    result = merge_declaration_fact_candidates(
        "goods.density_value",
        [
            _fact(
                "goods.density_value",
                "0.940",
                "commercial_invoice.pdf",
                DeclarationFactCategory.GOODS,
            ),
            _fact(
                "goods.density_value",
                "0.959",
                "inspection_certificate.pdf",
                DeclarationFactCategory.GOODS,
            ),
        ],
        {
            "commercial_invoice.pdf": DocumentType.COMMERCIAL_INVOICE,
            "inspection_certificate.pdf": DocumentType.INSPECTION_CERTIFICATE,
        },
    )

    assert result.selected_fact is not None
    assert result.selected_fact.value == "0.959"
    assert [fact.value for fact in result.rejected_alternatives] == ["0.940"]


def test_origin_country_priority_prefers_certificate_over_atr_or_generic_proof() -> None:
    """Product origin should prefer COO evidence and exclude A.TR movement documents."""

    policy = source_priority_for_field("country.origin_country")
    goods_policy = source_priority_for_field("goods.origin_country")

    assert policy[0] == DocumentType.CERTIFICATE_OF_ORIGIN
    assert policy.index(DocumentType.CERTIFICATE_OF_ORIGIN) < policy.index(
        DocumentType.PROOF_OF_ORIGIN
    )
    assert policy.index(DocumentType.COMMERCIAL_INVOICE) < policy.index(
        DocumentType.BILL_OF_LADING
    )
    assert DocumentType.ATR_MOVEMENT_CERTIFICATE not in policy
    assert goods_policy == policy


def test_origin_country_merge_selects_certificate_over_generic_proof() -> None:
    """COO country evidence should outrank generic proof-origin country evidence."""

    result = merge_declaration_fact_candidates(
        "country.origin_country",
        [
            _fact(
                "country.origin_country",
                "Turkey",
                "proof.pdf",
                DeclarationFactCategory.COUNTRY,
            ),
            _fact(
                "country.origin_country",
                "Germany",
                "coo.pdf",
                DeclarationFactCategory.COUNTRY,
            ),
        ],
        {
            "proof.pdf": DocumentType.PROOF_OF_ORIGIN,
            "coo.pdf": DocumentType.CERTIFICATE_OF_ORIGIN,
        },
    )

    assert result.selected_fact is not None
    assert result.selected_fact.value == "Germany"
    assert [fact.value for fact in result.rejected_alternatives] == ["Turkey"]


def test_merge_policy_retains_rejected_alternatives_and_conflict() -> None:
    """Non-selected facts remain available for review."""

    result = merge_declaration_fact_candidates(
        "country.origin_country",
        [
            _fact(
                "country.origin_country",
                "China",
                "invoice.pdf",
                DeclarationFactCategory.COUNTRY,
            ),
            _fact(
                "country.origin_country",
                "Norway",
                "eur1.pdf",
                DeclarationFactCategory.COUNTRY,
            ),
        ],
        {
            "invoice.pdf": DocumentType.COMMERCIAL_INVOICE,
            "eur1.pdf": DocumentType.PROOF_OF_ORIGIN,
        },
    )

    assert result.selected_fact is not None
    assert result.selected_fact.value == "Norway"
    assert [fact.value for fact in result.rejected_alternatives] == ["China"]
    assert result.conflict is not None
    assert result.conflict.field_key == "country.origin_country"
    assert result.selected_fact.requires_confirmation is True


def test_merge_policy_is_order_invariant_under_shuffle() -> None:
    """Candidate order does not change the selected declaration fact."""

    candidates = [
        _fact(
            "invoice.goods_value",
            "100 EUR",
            "invoice.pdf",
            DeclarationFactCategory.INVOICE,
        ),
        _fact(
            "invoice.goods_value",
            "120 EUR",
            "packing.pdf",
            DeclarationFactCategory.INVOICE,
        ),
        _fact(
            "invoice.goods_value",
            "130 EUR",
            "transport.pdf",
            DeclarationFactCategory.INVOICE,
        ),
    ]
    source_types = {
        "invoice.pdf": DocumentType.COMMERCIAL_INVOICE,
        "packing.pdf": DocumentType.PACKING_LIST,
        "transport.pdf": DocumentType.TRANSPORT_DOCUMENT,
    }
    rng = random.Random(42)

    selections: set[str] = set()
    alternatives: set[tuple[str, ...]] = set()
    for _ in range(100):
        shuffled = list(candidates)
        rng.shuffle(shuffled)
        result = merge_declaration_fact_candidates(
            "invoice.goods_value",
            shuffled,
            source_types,
        )
        assert result.selected_fact is not None
        selections.add(str(result.selected_fact.value))
        alternatives.add(tuple(str(fact.value) for fact in result.rejected_alternatives))

    assert selections == {"100 EUR"}
    assert alternatives == {("120 EUR", "130 EUR")}
