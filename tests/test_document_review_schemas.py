from customs_assistant.batch.document_intelligence import (
    DocumentType,
    ReviewTotalsMode,
    get_review_schema,
    supported_review_document_types,
)


def test_review_schema_registry_covers_invoice_led_v1_document_types() -> None:
    """Every v1 review document type should resolve to an explicit schema."""

    expected = {
        DocumentType.COMMERCIAL_INVOICE,
        DocumentType.FREIGHT_INVOICE,
        DocumentType.PACKING_LIST,
        DocumentType.BILL_OF_LADING,
        DocumentType.CMR,
        DocumentType.AIR_WAYBILL,
        DocumentType.PROOF_OF_ORIGIN,
        DocumentType.SUPPLIER_DECLARATION,
    }

    assert expected.issubset(set(supported_review_document_types()))
    for document_type in expected:
        schema = get_review_schema(document_type)
        assert schema.document_type == document_type
        assert schema.fields


def test_commercial_invoice_schema_contains_required_review_fields() -> None:
    """Commercial invoices should expose the core customs review fields."""

    schema = get_review_schema(DocumentType.COMMERCIAL_INVOICE)
    required_keys = {field.key for field in schema.fields if field.required}

    assert {
        "invoice.invoice_number",
        "invoice.invoice_date",
        "party.seller",
        "party.buyer",
        "currency.transaction_currency",
        "invoice.goods_value",
        "invoice.total_amount",
    }.issubset(required_keys)
    optional_keys = {field.key for field in schema.fields if not field.required}
    assert {
        "invoice.tax_amount",
        "invoice.discount_amount",
        "valuation.freight_amount",
        "valuation.insurance_amount",
    }.issubset(optional_keys)
    assert [column.key for column in schema.line_item_columns] == [
        "description",
        "quantity",
        "unit",
        "origin_country",
        "line_value",
    ]
    assert schema.totals_policy.mode == ReviewTotalsMode.COMMERCIAL_INVOICE


def test_supporting_schemas_do_not_show_invoice_only_workspace_by_default() -> None:
    """Supporting docs should stay lightweight and avoid irrelevant invoice fields."""

    freight = get_review_schema(DocumentType.FREIGHT_INVOICE)
    origin = get_review_schema(DocumentType.PROOF_OF_ORIGIN)
    packing = get_review_schema(DocumentType.PACKING_LIST)

    assert not freight.line_item_columns
    assert "invoice.goods_value" not in {field.key for field in freight.fields}
    assert "invoice.total_amount" not in {field.key for field in origin.fields}
    assert "origin.proof_type" in {field.key for field in origin.fields}
    assert "origin.proof_type" not in {field.key for field in packing.fields}
