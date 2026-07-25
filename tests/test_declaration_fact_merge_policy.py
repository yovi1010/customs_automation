"""Tests for source-prioritized declaration fact merging."""

from __future__ import annotations

import random

import pytest

from customs_assistant.batch.document_intelligence.merging import (
    merge_declaration_fact_candidates,
)
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationSourceAnchor,
    DocumentRole,
    DocumentType,
)
from customs_assistant.batch.document_intelligence.reconciler.merging import (
    ReconcilerMergingMixin,
)
from customs_assistant.batch.document_intelligence.source_priority import (
    source_authority_for_field,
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


def test_freight_invoice_can_populate_transport_container_number() -> None:
    """Freight invoices are authoritative for transport container numbers."""

    result = merge_declaration_fact_candidates(
        "transport.container_number",
        [
            _fact(
                "transport.container_number",
                "FRTU1234567",
                "freight.pdf",
                DeclarationFactCategory.TRANSPORT,
            )
        ],
        {"freight.pdf": DocumentType.FREIGHT_INVOICE},
        {"freight.pdf": DocumentRole.SUPPORTING_TRANSPORT},
    )

    assert result.selected_fact is not None
    assert result.selected_fact.value == "FRTU1234567"
    assert result.rejected_alternatives == []


def test_review_only_documents_cannot_authorize_declaration_goods_lines() -> None:
    """Review-only document families cannot create declaration goods rows."""

    for document_type in (
        DocumentType.CREDIT_NOTE,
        DocumentType.FREIGHT_INVOICE,
        DocumentType.SERVICE_INVOICE,
        DocumentType.CUSTOMS_DECLARATION,
        DocumentType.TEMPORARY_STORAGE_DECLARATION,
        DocumentType.TRANSIT_DECLARATION,
        DocumentType.TRANSIT_ITEM_LIST,
        DocumentType.CERTIFICATE_OF_ANALYSIS,
        DocumentType.CERTIFICATE_OF_QUALITY,
        DocumentType.INSPECTION_CERTIFICATE,
        DocumentType.TECHNICAL_SHEET,
        DocumentType.CERTIFICATE,
        DocumentType.PAYMENT_ORDER,
        DocumentType.RULES_OR_GUIDANCE,
        DocumentType.INSTRUCTION_PAGE,
        DocumentType.OTHER,
        DocumentType.UNKNOWN,
    ):
        for field_key in ("goods.description", "goods.goods-001.description"):
            decision = source_authority_for_field(
                field_key,
                document_type,
                DocumentRole.SUPPORTING_GOODS_DETAIL,
            )

            assert decision.selectable is False
            assert decision.reason != "source_priority_policy"


@pytest.mark.parametrize(
    "document_type,document_role",
    [
        (DocumentType.CMR, DocumentRole.SUPPORTING_TRANSPORT),
        (DocumentType.BILL_OF_LADING, DocumentRole.SUPPORTING_TRANSPORT),
        (DocumentType.AIR_WAYBILL, DocumentRole.SUPPORTING_TRANSPORT),
        (DocumentType.TRANSPORT_DOCUMENT, DocumentRole.SUPPORTING_TRANSPORT),
        (DocumentType.PACKING_LIST, DocumentRole.SUPPORTING_PACKING),
    ],
)
def test_transport_and_packing_goods_text_cannot_authorize_declaration_rows(
    document_type: DocumentType,
    document_role: DocumentRole,
) -> None:
    """Supporting logistics descriptions remain evidence, not invoice rows."""

    decision = source_authority_for_field(
        "goods.goods-001.description",
        document_type,
        document_role,
    )

    assert decision.selectable is False
    assert decision.reason == "supporting_document_goods_text_cannot_create_declaration_row"


def test_primary_invoice_scope_authorizes_goods_row_description() -> None:
    """Only a selected invoice or its scoped continuation can establish a row."""

    decision = source_authority_for_field(
        "goods.goods-001.description",
        DocumentType.COMMERCIAL_INVOICE,
        DocumentRole.SUPPORTING_GOODS_DETAIL,
        source_document="invoice-continuation",
        primary_source_documents={"invoice-continuation"},
    )

    assert decision.selectable is True
    assert decision.reason == "primary_commercial_invoice_goods_row_authority"


def test_technical_supporting_facts_do_not_authorize_declaration_goods_line() -> None:
    """Technical facts stay usable for review without creating goods lines."""

    line = DeclarationGoodsLine(
        line_id="goods-001",
        description=_fact(
            "goods.goods-001.description",
            "Support-only product row",
            "technical.pdf",
            DeclarationFactCategory.GOODS,
        ),
        supporting_facts=[
            _fact(
                "goods.density_value",
                "0.940",
                "technical.pdf",
                DeclarationFactCategory.GOODS,
            )
        ],
        source_document_type=DocumentType.CERTIFICATE_OF_ANALYSIS,
    )

    assert (
        ReconcilerMergingMixin._declaration_goods_line_has_authoritative_source(
            line,
            {"technical.pdf": DocumentType.CERTIFICATE_OF_ANALYSIS},
            {"technical.pdf": DocumentRole.SUPPORTING_GOODS_DETAIL},
        )
        is False
    )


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


def test_ca04_insurance_policy_cannot_populate_invoice_total() -> None:
    """Insurance caps are valuation support, never commercial invoice totals."""

    result = merge_declaration_fact_candidates(
        "invoice.total_amount",
        [
            _fact("invoice.total_amount", "50240.00 USD", "invoice.pdf"),
            _fact("invoice.total_amount", "21000000.00 USD", "insurance.pdf"),
        ],
        {
            "invoice.pdf": DocumentType.COMMERCIAL_INVOICE,
            "insurance.pdf": DocumentType.INSURANCE_CERTIFICATE,
        },
        {
            "invoice.pdf": DocumentRole.PRIMARY_GOODS_INVOICE,
            "insurance.pdf": DocumentRole.SUPPORTING_VALUATION,
        },
        primary_source_documents={"invoice.pdf"},
    )

    assert result.selected_fact is not None
    assert result.selected_fact.value == "50240.00 USD"
    assert result.conflict is None
    assert result.rejected_alternatives[0].value == "21000000.00 USD"
    assert "ignored_ocr_artifact" in result.rejected_alternatives[0].notes


def test_ca04_freight_invoice_cannot_populate_primary_invoice_number_or_date() -> None:
    """Freight invoices have their own identifiers and dates."""

    source_types = {
        "invoice.pdf": DocumentType.COMMERCIAL_INVOICE,
        "freight.pdf": DocumentType.FREIGHT_INVOICE,
    }
    source_roles = {
        "invoice.pdf": DocumentRole.PRIMARY_GOODS_INVOICE,
        "freight.pdf": DocumentRole.SUPPORTING_TRANSPORT,
    }
    number = merge_declaration_fact_candidates(
        "invoice.invoice_number",
        [
            _fact("invoice.invoice_number", "CI-100", "invoice.pdf"),
            _fact("invoice.invoice_number", "FR-900", "freight.pdf"),
        ],
        source_types,
        source_roles,
        primary_source_documents={"invoice.pdf"},
    )
    date = merge_declaration_fact_candidates(
        "invoice.invoice_date",
        [
            _fact("invoice.invoice_date", "2026-05-01", "invoice.pdf"),
            _fact("invoice.invoice_date", "2026-04-28", "freight.pdf"),
        ],
        source_types,
        source_roles,
        primary_source_documents={"invoice.pdf"},
    )

    assert number.selected_fact is not None
    assert number.selected_fact.value == "CI-100"
    assert number.conflict is None
    assert date.selected_fact is not None
    assert date.selected_fact.value == "2026-05-01"
    assert date.conflict is None


def test_primary_invoice_is_authoritative_for_seller_and_buyer() -> None:
    """Supporting documents must not replace the primary invoice parties."""

    source_types = {
        "commercial_invoice.pdf": DocumentType.COMMERCIAL_INVOICE,
        "packing_list.pdf": DocumentType.PACKING_LIST,
        "cmr.pdf": DocumentType.CMR,
    }
    source_roles = {
        "commercial_invoice.pdf": DocumentRole.PRIMARY_GOODS_INVOICE,
        "packing_list.pdf": DocumentRole.SUPPORTING_PACKING,
        "cmr.pdf": DocumentRole.SUPPORTING_TRANSPORT,
    }

    for field_key, primary_value, supporting_value in (
        ("party.seller", "HUZUR PLASTIK", "BULTEM LTD"),
        ("party.buyer", "BULTEM LTD", "HUZUR PLASTIK"),
    ):
        result = merge_declaration_fact_candidates(
            field_key,
            [
                _fact(field_key, supporting_value, "packing_list.pdf"),
                _fact(field_key, primary_value, "commercial_invoice.pdf"),
                _fact(field_key, supporting_value, "cmr.pdf"),
            ],
            source_types,
            source_roles,
            primary_source_documents={"commercial_invoice.pdf"},
        )

        assert result.selected_fact is not None
        assert result.selected_fact.value == primary_value
        assert result.conflict is None
        assert {fact.value for fact in result.rejected_alternatives} == {supporting_value}


def test_freight_invoice_cannot_populate_goods_value_fields() -> None:
    """Freight totals must not satisfy commercial goods-value fields."""

    source_types = {"freight.pdf": DocumentType.FREIGHT_INVOICE}
    source_roles = {"freight.pdf": DocumentRole.SUPPORTING_TRANSPORT}

    for field_key in ("invoice.goods_value", "valuation.goods_value"):
        result = merge_declaration_fact_candidates(
            field_key,
            [
                _fact(
                    field_key,
                    "1280.00 EUR",
                    "freight.pdf",
                    DeclarationFactCategory.INVOICE,
                )
            ],
            source_types,
            source_roles,
        )

        assert result.selected_fact is None
        assert [fact.value for fact in result.rejected_alternatives] == ["1280.00 EUR"]
        assert "freight_invoice_cannot_populate_non_freight_field" in result.rejected_alternatives[0].notes


def test_ca04_customs_declaration_cannot_populate_invoice_currency_or_date() -> None:
    """Calculation/helper documents must not override commercial invoice fields."""

    source_types = {
        "invoice.pdf": DocumentType.COMMERCIAL_INVOICE,
        "calculation.pdf": DocumentType.CUSTOMS_DECLARATION,
    }
    source_roles = {
        "invoice.pdf": DocumentRole.PRIMARY_GOODS_INVOICE,
        "calculation.pdf": DocumentRole.SUPPORTING_VALUATION,
    }
    currency = merge_declaration_fact_candidates(
        "currency.transaction_currency",
        [
            _fact(
                "currency.transaction_currency",
                "EUR",
                "invoice.pdf",
                DeclarationFactCategory.CURRENCY,
            ),
            _fact(
                "currency.transaction_currency",
                "PEN",
                "calculation.pdf",
                DeclarationFactCategory.CURRENCY,
            ),
        ],
        source_types,
        source_roles,
        primary_source_documents={"invoice.pdf"},
    )
    date = merge_declaration_fact_candidates(
        "invoice.invoice_date",
        [
            _fact("invoice.invoice_date", "2026-05-01", "invoice.pdf"),
            _fact("invoice.invoice_date", "2026-07-06", "calculation.pdf"),
        ],
        source_types,
        source_roles,
        primary_source_documents={"invoice.pdf"},
    )

    assert currency.selected_fact is not None
    assert currency.selected_fact.value == "EUR"
    assert currency.conflict is None
    assert date.selected_fact is not None
    assert date.selected_fact.value == "2026-05-01"
    assert date.conflict is None


def test_ca04_freight_amount_uses_transport_or_freight_authority() -> None:
    """Freight costs should come from transport/freight documents, not invoice context."""

    result = merge_declaration_fact_candidates(
        "valuation.freight_amount",
        [
            _fact(
                "valuation.freight_amount",
                "1250.00 EUR",
                "invoice.pdf",
                DeclarationFactCategory.TRANSPORT,
            ),
            _fact(
                "valuation.freight_amount",
                "1280.00 EUR",
                "freight.pdf",
                DeclarationFactCategory.TRANSPORT,
            ),
        ],
        {
            "invoice.pdf": DocumentType.COMMERCIAL_INVOICE,
            "freight.pdf": DocumentType.FREIGHT_INVOICE,
        },
        {
            "invoice.pdf": DocumentRole.PRIMARY_GOODS_INVOICE,
            "freight.pdf": DocumentRole.SUPPORTING_TRANSPORT,
        },
        primary_source_documents={"invoice.pdf"},
    )

    assert result.selected_fact is not None
    assert result.selected_fact.value == "1280.00 EUR"
    assert result.conflict is None
    assert "commercial_invoice_transport_fact_is_context_only" in result.rejected_alternatives[0].notes


def test_ca04_insurance_amount_uses_insurance_certificate_authority() -> None:
    """Insurance amount facts should come from insurance evidence, not invoice totals."""

    result = merge_declaration_fact_candidates(
        "valuation.insurance_amount",
        [
            _fact(
                "valuation.insurance_amount",
                "50240.00 USD",
                "invoice.pdf",
                DeclarationFactCategory.INVOICE,
            ),
            _fact(
                "valuation.insurance_amount",
                "21000000.00 USD",
                "insurance.pdf",
                DeclarationFactCategory.INVOICE,
            ),
        ],
        {
            "invoice.pdf": DocumentType.COMMERCIAL_INVOICE,
            "insurance.pdf": DocumentType.INSURANCE_CERTIFICATE,
        },
        {
            "invoice.pdf": DocumentRole.PRIMARY_GOODS_INVOICE,
            "insurance.pdf": DocumentRole.SUPPORTING_VALUATION,
        },
        primary_source_documents={"invoice.pdf"},
    )

    assert result.selected_fact is not None
    assert result.selected_fact.value == "21000000.00 USD"
    assert result.conflict is None
    assert "insurance_certificate_authority" in result.selected_fact.anchors[0].authority_reason


def test_ca04_atr_cannot_populate_product_origin() -> None:
    """A.TR is movement/free-circulation evidence, not product-origin evidence."""

    result = merge_declaration_fact_candidates(
        "country.origin_country",
        [
            _fact(
                "country.origin_country",
                "Turkey",
                "atr.pdf",
                DeclarationFactCategory.COUNTRY,
            )
        ],
        {"atr.pdf": DocumentType.ATR_MOVEMENT_CERTIFICATE},
        {"atr.pdf": DocumentRole.SUPPORTING_ORIGIN},
    )

    assert result.selected_fact is not None
    assert result.selected_fact.value == "Turkey"
    assert result.selected_fact.requires_confirmation is True
    assert "atr_movement_certificate_is_free_circulation_not_product_origin" in result.selected_fact.notes


def test_ca04_final_fact_provenance_carries_authority_metadata() -> None:
    """Selected facts should preserve auditable source authority metadata."""

    result = merge_declaration_fact_candidates(
        "invoice.total_amount",
        [_fact("invoice.total_amount", "100.00 EUR", "invoice.pdf")],
        {"invoice.pdf": DocumentType.COMMERCIAL_INVOICE},
        {"invoice.pdf": DocumentRole.PRIMARY_GOODS_INVOICE},
        primary_source_documents={"invoice.pdf"},
    )

    assert result.selected_fact is not None
    anchor = result.selected_fact.anchors[0]
    assert anchor.source_document_type == DocumentType.COMMERCIAL_INVOICE
    assert anchor.source_role == DocumentRole.PRIMARY_GOODS_INVOICE
    assert anchor.excerpt_hash
    assert anchor.authority_reason
