from customs_assistant.batch.document_intelligence import (
    DocumentType,
    ReviewTotalsMode,
    SchemaExtractionResult,
    SchemaLineItem,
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
    column_keys = [column.key for column in schema.line_item_columns]
    assert column_keys[:2] == ["description", "document_hs_code"]
    assert {
        "quantity",
        "unit",
        "origin_country",
        "line_value",
    }.issubset(column_keys)
    assert schema.totals_policy.mode == ReviewTotalsMode.COMMERCIAL_INVOICE


def test_commercial_invoice_line_schema_captures_classification_evidence() -> None:
    """Commercial invoice rows should capture source HS and product-form facts."""

    schema = get_review_schema(DocumentType.COMMERCIAL_INVOICE)
    columns = {column.key: column for column in schema.line_item_columns}

    expected_columns = {
        "document_hs_code",
        "trade_name",
        "material_family",
        "polymer_type",
        "product_form",
        "grade_or_application",
        "package_form",
        "article_dimensions_present",
        "finished_article_indicators",
        "primary_form_indicators",
    }

    assert expected_columns.issubset(columns)
    assert all(columns[key].material for key in expected_columns)


def test_inspection_certificate_schema_contains_material_goods_fields() -> None:
    """Inspection certificates should expose technical classification evidence."""

    schema = get_review_schema(DocumentType.INSPECTION_CERTIFICATE)
    fields = {field.key: field for field in schema.fields}
    expected_fields = {
        "goods.trade_name",
        "goods.material_family",
        "goods.polymer_type",
        "goods.grade_or_application",
        "goods.batch_number",
        "goods.density_value",
        "goods.density_unit",
        "goods.specific_gravity",
        "goods.mfr",
        "goods.melt_flow_rate",
        "goods.product_form",
        "goods.technical_standard",
        "certificate.type",
        "party.manufacturer",
        "country.manufacturer_country",
    }

    assert schema.fields
    assert expected_fields.issubset(fields)
    assert fields["goods.density_value"].material
    assert fields["goods.specific_gravity"].material
    assert fields["goods.product_form"].ui_section.value == "goods"


def test_packing_list_schema_captures_bags_pallets_and_physical_presentation() -> None:
    """Packing list schema should capture package form and classification cues."""

    schema = get_review_schema(DocumentType.PACKING_LIST)
    field_keys = {field.key for field in schema.fields}
    column_keys = {column.key for column in schema.line_item_columns}

    assert {
        "package.package_count",
        "package.package_type",
        "package.pallet_count",
        "package.bags_count",
        "package.net_weight",
        "package.gross_weight",
        "package.weight_unit",
        "package.package_form",
        "package.physical_presentation",
        "goods.document_hs_code",
        "goods.material_family",
        "goods.product_form",
        "goods.trade_name",
    }.issubset(field_keys)
    assert {
        "document_hs_code",
        "trade_name",
        "product_form",
        "package_form",
        "pallet_count",
        "bags_count",
        "net_weight",
        "gross_weight",
    }.issubset(column_keys)


def test_transport_and_atr_schemas_capture_goods_without_origin_proof_conflation() -> None:
    """Transport and A.TR schemas should capture goods facts while keeping A.TR legal function."""

    bill = get_review_schema(DocumentType.BILL_OF_LADING)
    atr = get_review_schema(DocumentType.ATR_MOVEMENT_CERTIFICATE)
    proof = get_review_schema(DocumentType.PROOF_OF_ORIGIN)
    bill_fields = {field.key for field in bill.fields}
    atr_fields = {field.key: field for field in atr.fields}
    proof_fields = {field.key: field for field in proof.fields}

    assert {
        "goods.document_hs_code",
        "goods.description",
        "goods.trade_name",
        "package.package_count",
        "package.package_type",
        "package.net_weight",
        "package.gross_weight",
        "transport.bl_number",
        "transport.voyage",
        "transport.port_of_loading",
        "transport.port_of_discharge",
        "transport.place_of_receipt",
        "transport.place_of_delivery",
        "reference.transport_reference",
        "transport.vessel_or_vehicle",
        "transport.container_number",
    }.issubset(bill_fields)
    assert {
        "origin.movement_certificate_number",
        "origin.legal_function",
        "country.dispatch_country",
        "country.destination_country",
        "goods.document_hs_code",
        "goods.description",
        "package.package_count",
        "package.package_type",
        "package.net_weight",
        "package.gross_weight",
    }.issubset(atr_fields)
    assert "country.origin_country" not in atr_fields
    assert "origin.proof_type" not in atr_fields
    assert DocumentType.ATR_MOVEMENT_CERTIFICATE in atr_fields[
        "origin.legal_function"
    ].source_priority
    assert DocumentType.ATR_MOVEMENT_CERTIFICATE not in proof_fields[
        "origin.proof_type"
    ].source_priority


def test_schema_line_item_preserves_optional_classification_evidence() -> None:
    """Schema extraction rows should retain optional HS/material/product-form fields."""

    extraction = SchemaExtractionResult(
        document_type=DocumentType.COMMERCIAL_INVOICE,
        line_items=[
            SchemaLineItem(
                description="PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
                document_hs_code="39012090",
                trade_name="Hostalen CRP 100 Black",
                material_family="polyethylene",
                polymer_type="HDPE",
                product_form="compound in primary form",
                package_form="bags on pallets",
                article_dimensions_present=False,
                finished_article_indicators=[],
                primary_form_indicators=["bags", "pallets", "density 0.959 g/cm3"],
                source_excerpt="PE - HDPE PIPE - HOSTALEN CRP100 BLACK 23,375 MT",
                confidence=0.9,
            )
        ],
    )

    item = extraction.line_items[0]
    assert item.document_hs_code == "39012090"
    assert item.polymer_type == "HDPE"
    assert item.article_dimensions_present is False
    assert "density 0.959 g/cm3" in item.primary_form_indicators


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
