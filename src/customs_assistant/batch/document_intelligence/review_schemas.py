"""Schema registry for OCR verification review objects."""

from __future__ import annotations

from customs_assistant.batch.document_intelligence.models import (
    DocumentReviewSchema,
    DocumentRole,
    DocumentType,
    ReviewFieldSpec,
    ReviewFieldType,
    ReviewLineItemColumnSpec,
    ReviewTotalsMode,
    ReviewTotalsPolicy,
    ReviewUiSection,
)


def _field(
    key: str,
    label: str,
    field_type: ReviewFieldType = ReviewFieldType.TEXT,
    *,
    required: bool = False,
    material: bool = False,
    section: ReviewUiSection = ReviewUiSection.SUMMARY,
    source_priority: list[DocumentType] | None = None,
    agent_fill_allowed: bool = True,
    form_field: str = "",
) -> ReviewFieldSpec:
    """Build a field spec with repository defaults.

    Args:
        key: Stable declaration field key.
        label: Human-readable fallback label.
        field_type: Primitive validation type.
        required: Whether missing values remain visible.
        material: Whether the value can affect customs processing.
        section: UI section where the field belongs.
        source_priority: Preferred document types for the field.
        agent_fill_allowed: Whether the agent may populate it.
        form_field: Existing FastHTML form field name.

    Returns:
        Review field specification.
    """

    return ReviewFieldSpec(
        key=key,
        label=label,
        field_type=field_type,
        required=required,
        material=material,
        ui_section=section,
        source_priority=source_priority or [],
        agent_fill_allowed=agent_fill_allowed,
        form_field=form_field or "field_" + key.replace(".", "_"),
    )


def _column(
    key: str,
    label: str,
    field_type: ReviewFieldType = ReviewFieldType.TEXT,
    *,
    required: bool = False,
    material: bool = False,
    form_suffix: str = "",
) -> ReviewLineItemColumnSpec:
    """Build a line item column spec.

    Args:
        key: Stable line-item field key.
        label: Human-readable fallback label.
        field_type: Primitive validation type.
        required: Whether the column is expected per row.
        material: Whether the value can affect customs processing.
        form_suffix: Existing FastHTML goods-candidate field suffix.

    Returns:
        Line-item column specification.
    """

    return ReviewLineItemColumnSpec(
        key=key,
        label=label,
        field_type=field_type,
        required=required,
        material=material,
        form_suffix=form_suffix,
    )


_CLASSIFICATION_LINE_COLUMNS = [
    _column("document_hs_code", "Document HS/CN", ReviewFieldType.IDENTIFIER, material=True),
    _column("trade_name", "Trade name", material=True),
    _column("material_family", "Material", material=True),
    _column("polymer_type", "Polymer type", material=True),
    _column("product_form", "Product form", material=True),
    _column("grade_or_application", "Grade / application", material=True),
    _column("package_form", "Package form", material=True),
    _column("article_dimensions_present", "Article dimensions visible", material=True),
    _column("finished_article_indicators", "Finished-article indicators", material=True),
    _column("primary_form_indicators", "Primary-form indicators", material=True),
]


_GOODS_CLASSIFICATION_FIELDS = [
    _field(
        "goods.description",
        "Product description",
        material=True,
        section=ReviewUiSection.GOODS,
        source_priority=[
            DocumentType.COMMERCIAL_INVOICE,
            DocumentType.PACKING_LIST,
            DocumentType.INSPECTION_CERTIFICATE,
            DocumentType.BILL_OF_LADING,
            DocumentType.CMR,
            DocumentType.TRANSPORT_DOCUMENT,
        ],
        form_field="field_goods_description",
    ),
    _field(
        "goods.document_hs_code",
        "Document HS/CN code",
        ReviewFieldType.IDENTIFIER,
        material=True,
        section=ReviewUiSection.GOODS,
        source_priority=[
            DocumentType.COMMERCIAL_INVOICE,
            DocumentType.BILL_OF_LADING,
            DocumentType.PACKING_LIST,
            DocumentType.INSPECTION_CERTIFICATE,
            DocumentType.ATR_MOVEMENT_CERTIFICATE,
            DocumentType.TRANSPORT_DOCUMENT,
        ],
        form_field="field_document_hs_code",
    ),
    _field(
        "goods.trade_name",
        "Trade name",
        material=True,
        section=ReviewUiSection.GOODS,
        source_priority=[
            DocumentType.INSPECTION_CERTIFICATE,
            DocumentType.COMMERCIAL_INVOICE,
            DocumentType.PACKING_LIST,
            DocumentType.BILL_OF_LADING,
        ],
        form_field="field_goods_trade_name",
    ),
    _field(
        "goods.material_family",
        "Material family",
        material=True,
        section=ReviewUiSection.GOODS,
        source_priority=[
            DocumentType.INSPECTION_CERTIFICATE,
            DocumentType.COMMERCIAL_INVOICE,
            DocumentType.PACKING_LIST,
        ],
        form_field="field_goods_material_family",
    ),
    _field(
        "goods.polymer_type",
        "Polymer type",
        material=True,
        section=ReviewUiSection.GOODS,
        source_priority=[
            DocumentType.INSPECTION_CERTIFICATE,
            DocumentType.COMMERCIAL_INVOICE,
            DocumentType.PACKING_LIST,
        ],
        form_field="field_goods_polymer_type",
    ),
    _field(
        "goods.product_form",
        "Product form",
        material=True,
        section=ReviewUiSection.GOODS,
        source_priority=[
            DocumentType.INSPECTION_CERTIFICATE,
            DocumentType.PACKING_LIST,
            DocumentType.COMMERCIAL_INVOICE,
            DocumentType.BILL_OF_LADING,
        ],
        form_field="field_goods_product_form",
    ),
    _field(
        "goods.grade_or_application",
        "Grade / application",
        material=True,
        section=ReviewUiSection.GOODS,
        source_priority=[
            DocumentType.INSPECTION_CERTIFICATE,
            DocumentType.COMMERCIAL_INVOICE,
            DocumentType.PACKING_LIST,
        ],
        form_field="field_goods_grade_or_application",
    ),
    _field(
        "goods.primary_form_indicators",
        "Primary-form indicators",
        material=True,
        section=ReviewUiSection.GOODS,
        source_priority=[
            DocumentType.INSPECTION_CERTIFICATE,
            DocumentType.PACKING_LIST,
            DocumentType.BILL_OF_LADING,
            DocumentType.COMMERCIAL_INVOICE,
        ],
        form_field="field_primary_form_indicators",
    ),
    _field(
        "goods.finished_article_indicators",
        "Finished-article indicators",
        material=True,
        section=ReviewUiSection.GOODS,
        source_priority=[
            DocumentType.COMMERCIAL_INVOICE,
            DocumentType.PACKING_LIST,
            DocumentType.BILL_OF_LADING,
            DocumentType.INSPECTION_CERTIFICATE,
        ],
        form_field="field_finished_article_indicators",
    ),
    _field(
        "goods.article_dimensions_present",
        "Article dimensions visible",
        material=True,
        section=ReviewUiSection.GOODS,
        source_priority=[
            DocumentType.COMMERCIAL_INVOICE,
            DocumentType.PACKING_LIST,
            DocumentType.BILL_OF_LADING,
            DocumentType.INSPECTION_CERTIFICATE,
        ],
        form_field="field_article_dimensions_present",
    ),
]


_INSPECTION_TECHNICAL_FIELDS = [
    *_GOODS_CLASSIFICATION_FIELDS,
    _field(
        "goods.batch_number",
        "Batch / lot number",
        ReviewFieldType.IDENTIFIER,
        section=ReviewUiSection.GOODS,
        source_priority=[DocumentType.INSPECTION_CERTIFICATE, DocumentType.TECHNICAL_SHEET],
        form_field="field_goods_batch_number",
    ),
    _field(
        "goods.density_value",
        "Density value",
        ReviewFieldType.NUMBER,
        material=True,
        section=ReviewUiSection.GOODS,
        source_priority=[DocumentType.INSPECTION_CERTIFICATE, DocumentType.TECHNICAL_SHEET],
        form_field="field_goods_density_value",
    ),
    _field(
        "goods.density_unit",
        "Density unit",
        material=True,
        section=ReviewUiSection.GOODS,
        source_priority=[DocumentType.INSPECTION_CERTIFICATE, DocumentType.TECHNICAL_SHEET],
        form_field="field_goods_density_unit",
    ),
    _field(
        "goods.specific_gravity",
        "Specific gravity",
        ReviewFieldType.NUMBER,
        material=True,
        section=ReviewUiSection.GOODS,
        source_priority=[DocumentType.INSPECTION_CERTIFICATE, DocumentType.TECHNICAL_SHEET],
        form_field="field_goods_specific_gravity",
    ),
    _field(
        "goods.mfr",
        "MFR",
        ReviewFieldType.RATE,
        material=True,
        section=ReviewUiSection.GOODS,
        source_priority=[DocumentType.INSPECTION_CERTIFICATE, DocumentType.TECHNICAL_SHEET],
        form_field="field_goods_mfr",
    ),
    _field(
        "goods.melt_flow_rate",
        "Melt flow rate",
        ReviewFieldType.RATE,
        material=True,
        section=ReviewUiSection.GOODS,
        source_priority=[DocumentType.INSPECTION_CERTIFICATE, DocumentType.TECHNICAL_SHEET],
        form_field="field_goods_melt_flow_rate",
    ),
    _field(
        "goods.technical_standard",
        "Technical standard",
        section=ReviewUiSection.GOODS,
        source_priority=[DocumentType.INSPECTION_CERTIFICATE, DocumentType.TECHNICAL_SHEET],
        form_field="field_goods_technical_standard",
    ),
    _field(
        "goods.cas_number",
        "CAS number",
        ReviewFieldType.IDENTIFIER,
        material=True,
        section=ReviewUiSection.GOODS,
        source_priority=[
            DocumentType.SAFETY_DATA_SHEET,
            DocumentType.CERTIFICATE_OF_ANALYSIS,
            DocumentType.CERTIFICATE_OF_QUALITY,
        ],
        form_field="field_goods_cas_number",
    ),
    _field(
        "certificate.type",
        "Certificate type",
        section=ReviewUiSection.SUMMARY,
        source_priority=[DocumentType.INSPECTION_CERTIFICATE, DocumentType.CERTIFICATE],
        form_field="field_certificate_type",
    ),
    _field(
        "party.manufacturer",
        "Manufacturer",
        section=ReviewUiSection.PARTIES,
        source_priority=[DocumentType.INSPECTION_CERTIFICATE, DocumentType.TECHNICAL_SHEET],
        form_field="field_manufacturer",
    ),
    _field(
        "country.manufacturer_country",
        "Manufacturer country",
        ReviewFieldType.COUNTRY,
        material=True,
        section=ReviewUiSection.ORIGIN,
        source_priority=[DocumentType.INSPECTION_CERTIFICATE, DocumentType.TECHNICAL_SHEET],
        form_field="field_manufacturer_country",
    ),
]


_COMMERCIAL_FIELDS = [
    _field(
        "invoice.invoice_number",
        "Invoice number",
        ReviewFieldType.IDENTIFIER,
        required=True,
        material=True,
        source_priority=[DocumentType.COMMERCIAL_INVOICE],
        form_field="field_invoice_number",
    ),
    _field(
        "invoice.invoice_date",
        "Invoice date",
        ReviewFieldType.DATE,
        required=True,
        material=True,
        source_priority=[DocumentType.COMMERCIAL_INVOICE],
        form_field="field_invoice_date",
    ),
    _field(
        "party.seller",
        "Seller",
        required=True,
        material=True,
        section=ReviewUiSection.PARTIES,
        source_priority=[DocumentType.COMMERCIAL_INVOICE],
        form_field="field_seller",
    ),
    _field(
        "party.buyer",
        "Buyer",
        required=True,
        material=True,
        section=ReviewUiSection.PARTIES,
        source_priority=[DocumentType.COMMERCIAL_INVOICE],
        form_field="field_buyer",
    ),
    _field(
        "currency.transaction_currency",
        "Currency",
        ReviewFieldType.CURRENCY,
        required=True,
        material=True,
        source_priority=[DocumentType.COMMERCIAL_INVOICE],
        form_field="field_transaction_currency",
    ),
    _field(
        "incoterm.code",
        "Incoterm",
        ReviewFieldType.INCOTERM,
        material=True,
        source_priority=[DocumentType.COMMERCIAL_INVOICE],
        form_field="field_incoterm",
    ),
    _field(
        "incoterm.named_place",
        "Incoterm named place",
        ReviewFieldType.TEXT,
        material=True,
        source_priority=[DocumentType.COMMERCIAL_INVOICE],
        form_field="field_incoterm_named_place",
    ),
    _field(
        "country.origin_country",
        "Origin country",
        ReviewFieldType.COUNTRY,
        material=True,
        section=ReviewUiSection.ORIGIN,
        source_priority=[
            DocumentType.CERTIFICATE_OF_ORIGIN,
            DocumentType.PROOF_OF_ORIGIN,
            DocumentType.SUPPLIER_DECLARATION,
            DocumentType.COMMERCIAL_INVOICE,
            DocumentType.PACKING_LIST,
            DocumentType.BILL_OF_LADING,
            DocumentType.CMR,
            DocumentType.AIR_WAYBILL,
            DocumentType.TRANSPORT_DOCUMENT,
        ],
        form_field="field_origin_country",
    ),
    _field(
        "invoice.goods_value",
        "Goods value",
        ReviewFieldType.MONEY,
        required=True,
        material=True,
        section=ReviewUiSection.TOTALS,
        source_priority=[DocumentType.COMMERCIAL_INVOICE],
        form_field="field_goods_value",
    ),
    _field(
        "invoice.tax_amount",
        "Tax / VAT",
        ReviewFieldType.MONEY,
        material=True,
        section=ReviewUiSection.TOTALS,
        source_priority=[DocumentType.COMMERCIAL_INVOICE],
        form_field="field_tax_amount",
    ),
    _field(
        "invoice.discount_amount",
        "Discount",
        ReviewFieldType.MONEY,
        material=True,
        section=ReviewUiSection.TOTALS,
        source_priority=[DocumentType.COMMERCIAL_INVOICE],
        form_field="field_discount_amount",
    ),
    _field(
        "invoice.total_amount",
        "Invoice total",
        ReviewFieldType.MONEY,
        required=True,
        material=True,
        section=ReviewUiSection.TOTALS,
        source_priority=[DocumentType.COMMERCIAL_INVOICE],
        form_field="field_invoice_total",
    ),
    _field(
        "valuation.freight_amount",
        "Freight",
        ReviewFieldType.MONEY,
        material=True,
        section=ReviewUiSection.TOTALS,
        source_priority=[DocumentType.FREIGHT_INVOICE],
        form_field="field_freight_amount",
    ),
    _field(
        "valuation.insurance_amount",
        "Insurance",
        ReviewFieldType.MONEY,
        material=True,
        section=ReviewUiSection.TOTALS,
        source_priority=[DocumentType.COMMERCIAL_INVOICE],
        form_field="field_insurance_amount",
    ),
]


_COMMERCIAL_LINE_COLUMNS = [
    _column("description", "Description", required=True),
    *_CLASSIFICATION_LINE_COLUMNS,
    _column("quantity", "Qty", ReviewFieldType.QUANTITY, form_suffix="_quantity"),
    _column("unit", "Unit", form_suffix="_unit"),
    _column("unit_price", "Unit price", ReviewFieldType.MONEY, form_suffix="_unit_price"),
    _column("unit_price_unit", "Unit price basis (e.g. tonne for USD/tonne)", form_suffix="_unit_price_unit"),
    _column("origin_country", "Origin country", ReviewFieldType.COUNTRY, form_suffix="_origin_country"),
    _column("line_value", "Value", ReviewFieldType.MONEY, required=True, form_suffix="_value"),
]


_CERTIFICATE_ORIGIN_GOODS_COLUMNS = [
    _column("description", "Goods description", required=True, material=True),
    _column("quantity", "Quantity", ReviewFieldType.QUANTITY, material=True),
    _column("unit", "Unit", material=True),
    _column("invoice_reference", "Invoice reference", ReviewFieldType.IDENTIFIER, material=True),
    _column("package_count", "Packages", ReviewFieldType.QUANTITY, material=True),
    _column("package_form", "Package form", material=True),
    _column("net_weight", "Net weight", ReviewFieldType.QUANTITY, material=True),
    _column("gross_weight", "Gross weight", ReviewFieldType.QUANTITY, material=True),
    _column("weight_unit", "Weight unit", material=True),
    _column("origin_country", "Origin country", ReviewFieldType.COUNTRY, required=True, material=True),
    _column("document_hs_code", "Printed HS/CN", ReviewFieldType.IDENTIFIER, material=True),
    _column("certificate_reference", "Certificate reference", ReviewFieldType.IDENTIFIER, material=True),
    _column("issuing_authority", "Issuing authority", material=True),
]


_TECHNICAL_ANALYSIS_LINE_COLUMNS = [
    _column("description", "Product description", material=True),
    _column("analyte", "Analyte / property", required=True, material=True),
    _column("analysis_result", "Result", required=True, material=True),
    _column("analysis_unit", "Unit", material=True),
    _column("test_method", "Method", material=True),
    _column("specification", "Specification", material=True),
    _column("lot_batch_number", "Lot / batch", material=True),
]


_TRANSPORT_FIELDS = [
    _field(
        "reference.transport_reference",
        "Transport reference",
        ReviewFieldType.IDENTIFIER,
        required=True,
        material=True,
        section=ReviewUiSection.TRANSPORT,
        source_priority=[
            DocumentType.BILL_OF_LADING,
            DocumentType.CMR,
            DocumentType.AIR_WAYBILL,
            DocumentType.TRANSPORT_DOCUMENT,
            DocumentType.FREIGHT_INVOICE,
        ],
        form_field="field_transport_reference",
    ),
    _field(
        "transport.route_from",
        "Route from",
        section=ReviewUiSection.TRANSPORT,
        source_priority=[DocumentType.BILL_OF_LADING, DocumentType.CMR, DocumentType.AIR_WAYBILL],
        form_field="field_route_from",
    ),
    _field(
        "transport.route_to",
        "Route to",
        section=ReviewUiSection.TRANSPORT,
        source_priority=[DocumentType.BILL_OF_LADING, DocumentType.CMR, DocumentType.AIR_WAYBILL],
        form_field="field_route_to",
    ),
    _field(
        "transport.carrier",
        "Carrier",
        section=ReviewUiSection.TRANSPORT,
        source_priority=[DocumentType.CMR, DocumentType.BILL_OF_LADING, DocumentType.AIR_WAYBILL],
        form_field="field_carrier",
    ),
    _field(
        "transport.vessel_or_vehicle",
        "Vessel / vehicle",
        section=ReviewUiSection.TRANSPORT,
        source_priority=[DocumentType.BILL_OF_LADING, DocumentType.CMR, DocumentType.AIR_WAYBILL],
        form_field="field_vessel_or_vehicle",
    ),
    _field(
        "transport.container_number",
        "Container number",
        ReviewFieldType.IDENTIFIER,
        section=ReviewUiSection.TRANSPORT,
        source_priority=[DocumentType.BILL_OF_LADING, DocumentType.TRANSPORT_DOCUMENT],
        form_field="field_container_number",
    ),
    _field(
        "valuation.freight_amount",
        "Freight",
        ReviewFieldType.MONEY,
        material=True,
        section=ReviewUiSection.TOTALS,
        source_priority=[DocumentType.FREIGHT_INVOICE, DocumentType.CMR, DocumentType.BILL_OF_LADING],
        form_field="field_freight_amount",
    ),
    _field(
        "currency.freight_currency",
        "Freight currency",
        ReviewFieldType.CURRENCY,
        section=ReviewUiSection.TOTALS,
        source_priority=[DocumentType.FREIGHT_INVOICE],
        form_field="field_freight_currency",
    ),
]


_BILL_OF_LADING_FIELDS = [
    _field(
        "transport.bl_number",
        "B/L number",
        ReviewFieldType.IDENTIFIER,
        material=True,
        section=ReviewUiSection.TRANSPORT,
        source_priority=[DocumentType.BILL_OF_LADING],
        form_field="field_bl_number",
    ),
    _field(
        "transport.voyage",
        "Voyage",
        ReviewFieldType.IDENTIFIER,
        section=ReviewUiSection.TRANSPORT,
        source_priority=[DocumentType.BILL_OF_LADING],
        form_field="field_voyage",
    ),
    _field(
        "transport.port_of_loading",
        "Port of loading",
        section=ReviewUiSection.TRANSPORT,
        source_priority=[DocumentType.BILL_OF_LADING],
        form_field="field_port_of_loading",
    ),
    _field(
        "transport.port_of_discharge",
        "Port of discharge",
        section=ReviewUiSection.TRANSPORT,
        source_priority=[DocumentType.BILL_OF_LADING],
        form_field="field_port_of_discharge",
    ),
    _field(
        "transport.place_of_receipt",
        "Place of receipt",
        section=ReviewUiSection.TRANSPORT,
        source_priority=[DocumentType.BILL_OF_LADING],
        form_field="field_place_of_receipt",
    ),
    _field(
        "transport.place_of_delivery",
        "Place of delivery",
        section=ReviewUiSection.TRANSPORT,
        source_priority=[DocumentType.BILL_OF_LADING],
        form_field="field_place_of_delivery",
    ),
]


_INSURANCE_FIELDS = [
    _field(
        "insurance.insured_value",
        "Insured value (coverage limit)",
        ReviewFieldType.MONEY,
        material=True,
        section=ReviewUiSection.TOTALS,
        source_priority=[DocumentType.INSURANCE_CERTIFICATE],
        form_field="field_insured_value",
    ),
    _field(
        "insurance.premium_or_cost",
        "Insurance premium / cost",
        ReviewFieldType.MONEY,
        material=True,
        section=ReviewUiSection.TOTALS,
        source_priority=[DocumentType.INSURANCE_CERTIFICATE],
        form_field="field_insurance_premium_or_cost",
    ),
    _field(
        "currency.insurance_currency",
        "Insurance currency",
        ReviewFieldType.CURRENCY,
        material=True,
        section=ReviewUiSection.TOTALS,
        source_priority=[DocumentType.INSURANCE_CERTIFICATE],
        form_field="field_insurance_currency",
    ),
    _field(
        "insurance.coverage_start",
        "Coverage start",
        ReviewFieldType.DATE,
        section=ReviewUiSection.SUMMARY,
        source_priority=[DocumentType.INSURANCE_CERTIFICATE],
        form_field="field_insurance_coverage_start",
    ),
    _field(
        "insurance.invoice_reference",
        "Invoice reference",
        ReviewFieldType.IDENTIFIER,
        material=True,
        section=ReviewUiSection.SUMMARY,
        source_priority=[DocumentType.INSURANCE_CERTIFICATE],
        form_field="field_insurance_invoice_reference",
    ),
    _field(
        "insurance.shipment_reference",
        "Shipment reference",
        ReviewFieldType.IDENTIFIER,
        material=True,
        section=ReviewUiSection.SUMMARY,
        source_priority=[DocumentType.INSURANCE_CERTIFICATE],
        form_field="field_insurance_shipment_reference",
    ),
    _field(
        "insurance.insured_party",
        "Insured party",
        section=ReviewUiSection.PARTIES,
        source_priority=[DocumentType.INSURANCE_CERTIFICATE],
        form_field="field_insured_party",
    ),
    _field(
        "insurance.goods_description",
        "Insured goods",
        section=ReviewUiSection.GOODS,
        source_priority=[DocumentType.INSURANCE_CERTIFICATE],
        form_field="field_insured_goods",
    ),
    _field(
        "insurance.route_from",
        "Coverage route from",
        section=ReviewUiSection.TRANSPORT,
        source_priority=[DocumentType.INSURANCE_CERTIFICATE],
        form_field="field_insurance_route_from",
    ),
    _field(
        "insurance.route_to",
        "Coverage route to",
        section=ReviewUiSection.TRANSPORT,
        source_priority=[DocumentType.INSURANCE_CERTIFICATE],
        form_field="field_insurance_route_to",
    ),
    _field(
        "insurance.coverage_status",
        "Coverage status",
        section=ReviewUiSection.SUMMARY,
        source_priority=[DocumentType.INSURANCE_CERTIFICATE],
        form_field="field_insurance_coverage_status",
    ),
]


_NOTICE_OF_ARRIVAL_FIELDS = [
    _field(
        "transport.eta",
        "ETA",
        ReviewFieldType.DATE,
        section=ReviewUiSection.TRANSPORT,
        source_priority=[DocumentType.NOTICE_OF_ARRIVAL],
        form_field="field_transport_eta",
    ),
    _field(
        "transport.voyage",
        "Voyage",
        ReviewFieldType.IDENTIFIER,
        section=ReviewUiSection.TRANSPORT,
        source_priority=[DocumentType.NOTICE_OF_ARRIVAL, DocumentType.BILL_OF_LADING],
        form_field="field_voyage",
    ),
]


_DISPATCH_TRANSPORT_FIELDS = [
    field.model_copy(update={"required": False}) if field.key == "reference.transport_reference" else field
    for field in _TRANSPORT_FIELDS
]
_DISPATCH_EXTRA_FIELDS = [
    _field(
        "transport.delivery_address",
        "Delivery address",
        section=ReviewUiSection.TRANSPORT,
        source_priority=[DocumentType.DISPATCH_INSTRUCTION],
        form_field="field_delivery_address",
    ),
    _field(
        "transport.appointment_datetime",
        "Appointment datetime",
        ReviewFieldType.DATE,
        section=ReviewUiSection.TRANSPORT,
        source_priority=[DocumentType.DISPATCH_INSTRUCTION],
        form_field="field_appointment_datetime",
    ),
    _field(
        "transport.seal_number",
        "Seal number",
        ReviewFieldType.IDENTIFIER,
        section=ReviewUiSection.TRANSPORT,
        source_priority=[DocumentType.DISPATCH_INSTRUCTION],
        form_field="field_seal_number",
    ),
    _field(
        "reference.customs_manifest_number",
        "Customs manifest number",
        ReviewFieldType.IDENTIFIER,
        section=ReviewUiSection.TRANSPORT,
        source_priority=[DocumentType.DISPATCH_INSTRUCTION],
        form_field="field_customs_manifest_number",
    ),
]


_TIR_CARNET_FIELDS = [
    _field(
        "reference.tir_carnet_number",
        "TIR carnet number",
        ReviewFieldType.IDENTIFIER,
        material=True,
        section=ReviewUiSection.TRANSPORT,
        source_priority=[DocumentType.TIR_CARNET],
        form_field="field_tir_carnet_number",
    ),
    _field(
        "transport.vehicle_plates",
        "Vehicle plates",
        ReviewFieldType.IDENTIFIER,
        section=ReviewUiSection.TRANSPORT,
        source_priority=[DocumentType.TIR_CARNET],
        form_field="field_vehicle_plates",
    ),
]


_PACKING_FIELDS = [
    _field(
        "reference.invoice_number",
        "Invoice reference",
        ReviewFieldType.IDENTIFIER,
        section=ReviewUiSection.PACKING,
        source_priority=[DocumentType.PACKING_LIST],
        form_field="field_invoice_reference",
    ),
    _field(
        "package.package_count",
        "Package count",
        ReviewFieldType.PACKAGE_COUNT,
        required=True,
        material=True,
        section=ReviewUiSection.PACKING,
        source_priority=[DocumentType.PACKING_LIST],
        form_field="field_package_count",
    ),
    _field(
        "package.package_type",
        "Package type",
        ReviewFieldType.PACKAGE_TYPE,
        material=True,
        section=ReviewUiSection.PACKING,
        source_priority=[DocumentType.PACKING_LIST, DocumentType.BILL_OF_LADING, DocumentType.CMR],
        form_field="field_package_type",
    ),
    _field(
        "package.pallet_count",
        "Pallet count",
        ReviewFieldType.PACKAGE_COUNT,
        material=True,
        section=ReviewUiSection.PACKING,
        source_priority=[DocumentType.PACKING_LIST, DocumentType.BILL_OF_LADING, DocumentType.CMR],
        form_field="field_pallet_count",
    ),
    _field(
        "package.bags_count",
        "Bags count",
        ReviewFieldType.PACKAGE_COUNT,
        material=True,
        section=ReviewUiSection.PACKING,
        source_priority=[DocumentType.PACKING_LIST, DocumentType.BILL_OF_LADING, DocumentType.CMR],
        form_field="field_bags_count",
    ),
    _field(
        "package.gross_weight",
        "Gross weight",
        ReviewFieldType.QUANTITY,
        material=True,
        section=ReviewUiSection.PACKING,
        source_priority=[DocumentType.PACKING_LIST, DocumentType.CMR, DocumentType.BILL_OF_LADING],
        form_field="field_gross_weight",
    ),
    _field(
        "package.net_weight",
        "Net weight",
        ReviewFieldType.QUANTITY,
        material=True,
        section=ReviewUiSection.PACKING,
        source_priority=[DocumentType.PACKING_LIST, DocumentType.CMR, DocumentType.BILL_OF_LADING],
        form_field="field_net_weight",
    ),
    _field(
        "package.weight_unit",
        "Weight unit",
        material=True,
        section=ReviewUiSection.PACKING,
        source_priority=[DocumentType.PACKING_LIST, DocumentType.BILL_OF_LADING, DocumentType.CMR],
        form_field="field_weight_unit",
    ),
    _field(
        "package.package_form",
        "Package form",
        material=True,
        section=ReviewUiSection.PACKING,
        source_priority=[DocumentType.PACKING_LIST, DocumentType.BILL_OF_LADING, DocumentType.CMR],
        form_field="field_package_form",
    ),
    _field(
        "package.physical_presentation",
        "Physical presentation",
        material=True,
        section=ReviewUiSection.PACKING,
        source_priority=[DocumentType.PACKING_LIST, DocumentType.BILL_OF_LADING, DocumentType.CMR],
        form_field="field_physical_presentation",
    ),
]


_TRANSPORT_GOODS_FIELDS = [
    _field(
        "goods.document_hs_code",
        "Document HS/CN code",
        ReviewFieldType.IDENTIFIER,
        material=True,
        section=ReviewUiSection.GOODS,
        source_priority=[
            DocumentType.BILL_OF_LADING,
            DocumentType.CMR,
            DocumentType.AIR_WAYBILL,
            DocumentType.TRANSPORT_DOCUMENT,
            DocumentType.ATR_MOVEMENT_CERTIFICATE,
        ],
        form_field="field_document_hs_code",
    ),
    _field(
        "goods.description",
        "Product description",
        material=True,
        section=ReviewUiSection.GOODS,
        source_priority=[
            DocumentType.BILL_OF_LADING,
            DocumentType.CMR,
            DocumentType.AIR_WAYBILL,
            DocumentType.TRANSPORT_DOCUMENT,
            DocumentType.ATR_MOVEMENT_CERTIFICATE,
        ],
        form_field="field_goods_description",
    ),
    _field(
        "goods.trade_name",
        "Trade name",
        material=True,
        section=ReviewUiSection.GOODS,
        source_priority=[
            DocumentType.BILL_OF_LADING,
            DocumentType.CMR,
            DocumentType.AIR_WAYBILL,
            DocumentType.TRANSPORT_DOCUMENT,
            DocumentType.ATR_MOVEMENT_CERTIFICATE,
        ],
        form_field="field_goods_trade_name",
    ),
]


_OPTIONAL_PACKING_FIELDS = [
    field.model_copy(update={"required": False})
    for field in _PACKING_FIELDS
]


_ORIGIN_FIELDS = [
    _field(
        "origin.proof_type",
        "Origin proof",
        required=True,
        material=True,
        section=ReviewUiSection.ORIGIN,
        source_priority=[
            DocumentType.PROOF_OF_ORIGIN,
            DocumentType.CERTIFICATE_OF_ORIGIN,
            DocumentType.NON_MANIPULATION_STATEMENT,
            DocumentType.SUPPLIER_DECLARATION,
        ],
        form_field="field_origin_proof_type",
    ),
    _field(
        "origin.proof_subtype",
        "Origin evidence subtype",
        material=True,
        section=ReviewUiSection.ORIGIN,
        source_priority=[
            DocumentType.PROOF_OF_ORIGIN,
            DocumentType.ATR_MOVEMENT_CERTIFICATE,
            DocumentType.CERTIFICATE_OF_ORIGIN,
            DocumentType.NON_MANIPULATION_STATEMENT,
            DocumentType.SUPPLIER_DECLARATION,
        ],
        form_field="field_origin_proof_subtype",
    ),
    _field(
        "origin.legal_function",
        "Legal function",
        material=True,
        section=ReviewUiSection.ORIGIN,
        source_priority=[
            DocumentType.PROOF_OF_ORIGIN,
            DocumentType.ATR_MOVEMENT_CERTIFICATE,
            DocumentType.CERTIFICATE_OF_ORIGIN,
            DocumentType.NON_MANIPULATION_STATEMENT,
            DocumentType.SUPPLIER_DECLARATION,
        ],
        form_field="field_origin_legal_function",
    ),
    _field(
        "party.exporter",
        "Exporter",
        material=True,
        section=ReviewUiSection.PARTIES,
        source_priority=[
            DocumentType.PROOF_OF_ORIGIN,
            DocumentType.ATR_MOVEMENT_CERTIFICATE,
            DocumentType.CERTIFICATE_OF_ORIGIN,
            DocumentType.SUPPLIER_DECLARATION,
        ],
        form_field="field_exporter",
    ),
    _field(
        "party.consignee",
        "Consignee",
        material=True,
        section=ReviewUiSection.PARTIES,
        source_priority=[
            DocumentType.PROOF_OF_ORIGIN,
            DocumentType.ATR_MOVEMENT_CERTIFICATE,
            DocumentType.CERTIFICATE_OF_ORIGIN,
            DocumentType.SUPPLIER_DECLARATION,
        ],
        form_field="field_consignee",
    ),
    _field(
        "country.origin_country",
        "Origin country",
        ReviewFieldType.COUNTRY,
        required=True,
        material=True,
        section=ReviewUiSection.ORIGIN,
        source_priority=[
            DocumentType.CERTIFICATE_OF_ORIGIN,
            DocumentType.PROOF_OF_ORIGIN,
            DocumentType.SUPPLIER_DECLARATION,
            DocumentType.COMMERCIAL_INVOICE,
            DocumentType.PACKING_LIST,
            DocumentType.BILL_OF_LADING,
            DocumentType.CMR,
            DocumentType.AIR_WAYBILL,
            DocumentType.TRANSPORT_DOCUMENT,
        ],
        form_field="field_origin_country",
    ),
    _field(
        "country.destination_country",
        "Destination country",
        ReviewFieldType.COUNTRY,
        section=ReviewUiSection.ORIGIN,
        source_priority=[
            DocumentType.PROOF_OF_ORIGIN,
            DocumentType.ATR_MOVEMENT_CERTIFICATE,
            DocumentType.CERTIFICATE_OF_ORIGIN,
        ],
        form_field="field_destination_country",
    ),
    _field(
        "country.dispatch_country",
        "Dispatch country",
        ReviewFieldType.COUNTRY,
        section=ReviewUiSection.ORIGIN,
        source_priority=[
            DocumentType.PROOF_OF_ORIGIN,
            DocumentType.ATR_MOVEMENT_CERTIFICATE,
            DocumentType.CERTIFICATE_OF_ORIGIN,
            DocumentType.NON_MANIPULATION_STATEMENT,
            DocumentType.SUPPLIER_DECLARATION,
        ],
        form_field="field_dispatch_country",
    ),
]


_CERTIFICATE_ORIGIN_HEADER_FIELDS = [
    _field(
        "reference.invoice_number",
        "Invoice reference",
        ReviewFieldType.IDENTIFIER,
        material=True,
        section=ReviewUiSection.ORIGIN,
        source_priority=[DocumentType.CERTIFICATE_OF_ORIGIN],
        form_field="field_origin_invoice_reference",
    ),
    _field(
        "certificate.reference",
        "Certificate reference",
        ReviewFieldType.IDENTIFIER,
        material=True,
        section=ReviewUiSection.ORIGIN,
        source_priority=[DocumentType.CERTIFICATE_OF_ORIGIN],
        form_field="field_certificate_reference",
    ),
    _field(
        "certificate.issuing_authority",
        "Issuing authority",
        material=True,
        section=ReviewUiSection.ORIGIN,
        source_priority=[DocumentType.CERTIFICATE_OF_ORIGIN],
        form_field="field_certificate_issuing_authority",
    ),
    _field(
        "certificate.stamp",
        "Stamp / seal evidence",
        material=True,
        section=ReviewUiSection.ORIGIN,
        source_priority=[DocumentType.CERTIFICATE_OF_ORIGIN],
        form_field="field_certificate_stamp",
    ),
]


_ATR_ORIGIN_FIELDS = [
    field
    for field in _ORIGIN_FIELDS
    if field.key not in {"origin.proof_type", "country.origin_country"}
]


_ATR_MOVEMENT_FIELDS = [
    *_ATR_ORIGIN_FIELDS,
    _field(
        "origin.movement_certificate_number",
        "Movement certificate number",
        ReviewFieldType.IDENTIFIER,
        material=True,
        section=ReviewUiSection.ORIGIN,
        source_priority=[DocumentType.ATR_MOVEMENT_CERTIFICATE],
        form_field="field_movement_certificate_number",
    ),
    *_TRANSPORT_GOODS_FIELDS,
    *_OPTIONAL_PACKING_FIELDS,
]


_SCHEMAS: dict[DocumentType, DocumentReviewSchema] = {
    DocumentType.COMMERCIAL_INVOICE: DocumentReviewSchema(
        document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE,
        title="Commercial invoice",
        fields=_COMMERCIAL_FIELDS,
        line_item_columns=_COMMERCIAL_LINE_COLUMNS,
        totals_policy=ReviewTotalsPolicy(
            mode=ReviewTotalsMode.COMMERCIAL_INVOICE,
            compare_field_keys=["invoice.goods_value", "invoice.total_amount"],
            allow_freight_total=True,
            allow_tax_total=True,
            require_balanced=True,
        ),
    ),
    DocumentType.FREIGHT_INVOICE: DocumentReviewSchema(
        document_type=DocumentType.FREIGHT_INVOICE,
        role=DocumentRole.SUPPORTING_TRANSPORT,
        title="Freight invoice",
        fields=[
            *_TRANSPORT_FIELDS,
            _field(
                "invoice.invoice_number",
                "Invoice number",
                required=True,
                material=True,
                source_priority=[DocumentType.FREIGHT_INVOICE],
                form_field="field_invoice_number",
            ),
            _field(
                "invoice.invoice_date",
                "Invoice date",
                ReviewFieldType.DATE,
                material=True,
                source_priority=[DocumentType.FREIGHT_INVOICE],
                form_field="field_invoice_date",
            ),
            _field(
                "party.seller",
                "Seller",
                material=True,
                section=ReviewUiSection.PARTIES,
                source_priority=[DocumentType.FREIGHT_INVOICE],
                form_field="field_seller",
            ),
            _field(
                "party.buyer",
                "Buyer",
                material=True,
                section=ReviewUiSection.PARTIES,
                source_priority=[DocumentType.FREIGHT_INVOICE],
                form_field="field_buyer",
            ),
        ],
        totals_policy=ReviewTotalsPolicy(mode=ReviewTotalsMode.FREIGHT),
    ),
    DocumentType.CREDIT_NOTE: DocumentReviewSchema(
        document_type=DocumentType.CREDIT_NOTE,
        role=DocumentRole.SUPPORTING_VALUATION,
        title="Credit note",
        fields=_COMMERCIAL_FIELDS,
        totals_policy=ReviewTotalsPolicy(mode=ReviewTotalsMode.COMMERCIAL_INVOICE),
    ),
    DocumentType.SERVICE_INVOICE: DocumentReviewSchema(
        document_type=DocumentType.SERVICE_INVOICE,
        role=DocumentRole.SUPPORTING_VALUATION,
        title="Service invoice",
        fields=[
            _field(
                "valuation.service_net_amount",
                "Service net amount",
                ReviewFieldType.MONEY,
                material=True,
                source_priority=[DocumentType.SERVICE_INVOICE],
            ),
            _field(
                "valuation.service_tax_amount",
                "Service tax amount",
                ReviewFieldType.MONEY,
                material=True,
                source_priority=[DocumentType.SERVICE_INVOICE],
            ),
            _field(
                "valuation.service_gross_amount",
                "Service gross amount",
                ReviewFieldType.MONEY,
                material=True,
                source_priority=[DocumentType.SERVICE_INVOICE],
            ),
            _field(
                "currency.service_currency",
                "Service currency",
                ReviewFieldType.CURRENCY,
                material=True,
                source_priority=[DocumentType.SERVICE_INVOICE],
            ),
            _field(
                "valuation.service_scope",
                "Service scope",
                material=True,
                source_priority=[DocumentType.SERVICE_INVOICE],
            ),
            _field(
                "valuation.route_leg",
                "Route leg",
                material=True,
                source_priority=[DocumentType.SERVICE_INVOICE],
            ),
        ],
    ),
    DocumentType.TRANSPORT_DOCUMENT: DocumentReviewSchema(
        document_type=DocumentType.TRANSPORT_DOCUMENT,
        role=DocumentRole.SUPPORTING_TRANSPORT,
        title="Transport document",
        fields=[*_TRANSPORT_FIELDS, *_TRANSPORT_GOODS_FIELDS, *_PACKING_FIELDS],
    ),
    DocumentType.NOTICE_OF_ARRIVAL: DocumentReviewSchema(
        document_type=DocumentType.NOTICE_OF_ARRIVAL,
        role=DocumentRole.SUPPORTING_TRANSPORT,
        title="Notice of arrival",
        fields=[
            *_NOTICE_OF_ARRIVAL_FIELDS,
            *_TRANSPORT_FIELDS,
            *_TRANSPORT_GOODS_FIELDS,
            *_PACKING_FIELDS,
        ],
    ),
    DocumentType.DISPATCH_INSTRUCTION: DocumentReviewSchema(
        document_type=DocumentType.DISPATCH_INSTRUCTION,
        role=DocumentRole.SUPPORTING_TRANSPORT,
        title="Dispatch instruction",
        fields=[
            *_DISPATCH_TRANSPORT_FIELDS,
            *_DISPATCH_EXTRA_FIELDS,
            *_TRANSPORT_GOODS_FIELDS,
            *_PACKING_FIELDS,
        ],
    ),
    DocumentType.BILL_OF_LADING: DocumentReviewSchema(
        document_type=DocumentType.BILL_OF_LADING,
        role=DocumentRole.SUPPORTING_TRANSPORT,
        title="Bill of lading",
        fields=[
            *_BILL_OF_LADING_FIELDS,
            *_TRANSPORT_FIELDS,
            *_TRANSPORT_GOODS_FIELDS,
            *_PACKING_FIELDS,
        ],
    ),
    DocumentType.CMR: DocumentReviewSchema(
        document_type=DocumentType.CMR,
        role=DocumentRole.SUPPORTING_TRANSPORT,
        title="CMR",
        fields=[*_TRANSPORT_FIELDS, *_TRANSPORT_GOODS_FIELDS, *_PACKING_FIELDS],
    ),
    DocumentType.AIR_WAYBILL: DocumentReviewSchema(
        document_type=DocumentType.AIR_WAYBILL,
        role=DocumentRole.SUPPORTING_TRANSPORT,
        title="Air waybill",
        fields=[*_TRANSPORT_FIELDS, *_TRANSPORT_GOODS_FIELDS, *_PACKING_FIELDS],
    ),
    DocumentType.INSURANCE_CERTIFICATE: DocumentReviewSchema(
        document_type=DocumentType.INSURANCE_CERTIFICATE,
        role=DocumentRole.SUPPORTING_VALUATION,
        title="Insurance certificate",
        fields=_INSURANCE_FIELDS,
    ),
    DocumentType.PACKING_LIST: DocumentReviewSchema(
        document_type=DocumentType.PACKING_LIST,
        role=DocumentRole.SUPPORTING_PACKING,
        title="Packing list",
        fields=[*_PACKING_FIELDS, *_GOODS_CLASSIFICATION_FIELDS],
        line_item_columns=[
            _column("description", "Description", required=True),
            _column("document_hs_code", "Document HS/CN", ReviewFieldType.IDENTIFIER, material=True),
            _column("trade_name", "Trade name", material=True),
            _column("product_form", "Product form", material=True),
            _column("package_form", "Package form", material=True),
            _column("quantity", "Qty", ReviewFieldType.QUANTITY, form_suffix="_quantity"),
            _column("unit", "Unit", form_suffix="_unit"),
            _column("package_count", "Packages", ReviewFieldType.PACKAGE_COUNT),
            _column("pallet_count", "Pallets", ReviewFieldType.PACKAGE_COUNT, material=True),
            _column("bags_count", "Bags", ReviewFieldType.PACKAGE_COUNT, material=True),
            _column("net_weight", "Net weight", ReviewFieldType.QUANTITY, material=True),
            _column("gross_weight", "Gross weight", ReviewFieldType.QUANTITY, material=True),
        ],
    ),
    DocumentType.PROOF_OF_ORIGIN: DocumentReviewSchema(
        document_type=DocumentType.PROOF_OF_ORIGIN,
        role=DocumentRole.SUPPORTING_ORIGIN,
        title="Proof of origin",
        fields=_ORIGIN_FIELDS,
    ),
    DocumentType.ATR_MOVEMENT_CERTIFICATE: DocumentReviewSchema(
        document_type=DocumentType.ATR_MOVEMENT_CERTIFICATE,
        role=DocumentRole.SUPPORTING_ORIGIN,
        title="A.TR movement certificate",
        fields=_ATR_MOVEMENT_FIELDS,
    ),
    DocumentType.CERTIFICATE_OF_ORIGIN: DocumentReviewSchema(
        document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
        role=DocumentRole.SUPPORTING_ORIGIN,
        title="Certificate of origin",
        fields=[*_ORIGIN_FIELDS, *_CERTIFICATE_ORIGIN_HEADER_FIELDS],
        line_item_columns=_CERTIFICATE_ORIGIN_GOODS_COLUMNS,
    ),
    DocumentType.NON_MANIPULATION_STATEMENT: DocumentReviewSchema(
        document_type=DocumentType.NON_MANIPULATION_STATEMENT,
        role=DocumentRole.SUPPORTING_ORIGIN,
        title="Non-manipulation statement",
        fields=_ORIGIN_FIELDS,
    ),
    DocumentType.SUPPLIER_DECLARATION: DocumentReviewSchema(
        document_type=DocumentType.SUPPLIER_DECLARATION,
        role=DocumentRole.SUPPORTING_ORIGIN,
        title="Supplier declaration",
        fields=_ORIGIN_FIELDS,
    ),
    DocumentType.CUSTOMS_DECLARATION: DocumentReviewSchema(
        document_type=DocumentType.CUSTOMS_DECLARATION,
        role=DocumentRole.IGNORE,
        title="Customs declaration",
        fields=[],
    ),
    DocumentType.TEMPORARY_STORAGE_DECLARATION: DocumentReviewSchema(
        document_type=DocumentType.TEMPORARY_STORAGE_DECLARATION,
        role=DocumentRole.IGNORE,
        title="Temporary storage declaration",
        fields=[],
    ),
    DocumentType.TRANSIT_DECLARATION: DocumentReviewSchema(
        document_type=DocumentType.TRANSIT_DECLARATION,
        role=DocumentRole.SUPPORTING_TRANSPORT,
        title="Transit declaration",
        fields=_TRANSPORT_FIELDS,
    ),
    DocumentType.TRANSIT_ITEM_LIST: DocumentReviewSchema(
        document_type=DocumentType.TRANSIT_ITEM_LIST,
        role=DocumentRole.SUPPORTING_TRANSPORT,
        title="Transit item list",
        fields=_TRANSPORT_FIELDS,
    ),
    DocumentType.CERTIFICATE_OF_ANALYSIS: DocumentReviewSchema(
        document_type=DocumentType.CERTIFICATE_OF_ANALYSIS,
        role=DocumentRole.SUPPORTING_GOODS_DETAIL,
        title="Certificate of analysis",
        fields=_INSPECTION_TECHNICAL_FIELDS,
        line_item_columns=_TECHNICAL_ANALYSIS_LINE_COLUMNS,
    ),
    DocumentType.CERTIFICATE_OF_QUALITY: DocumentReviewSchema(
        document_type=DocumentType.CERTIFICATE_OF_QUALITY,
        role=DocumentRole.SUPPORTING_GOODS_DETAIL,
        title="Certificate of quality",
        fields=_INSPECTION_TECHNICAL_FIELDS,
        line_item_columns=_TECHNICAL_ANALYSIS_LINE_COLUMNS,
    ),
    DocumentType.INSPECTION_CERTIFICATE: DocumentReviewSchema(
        document_type=DocumentType.INSPECTION_CERTIFICATE,
        role=DocumentRole.SUPPORTING_GOODS_DETAIL,
        title="Inspection certificate",
        fields=_INSPECTION_TECHNICAL_FIELDS,
        line_item_columns=_TECHNICAL_ANALYSIS_LINE_COLUMNS,
    ),
    DocumentType.HEALTH_CERTIFICATE: DocumentReviewSchema(
        document_type=DocumentType.HEALTH_CERTIFICATE,
        role=DocumentRole.SUPPORTING_GOODS_DETAIL,
        title="Health certificate",
        fields=_INSPECTION_TECHNICAL_FIELDS,
    ),
    DocumentType.VETERINARY_CERTIFICATE: DocumentReviewSchema(
        document_type=DocumentType.VETERINARY_CERTIFICATE,
        role=DocumentRole.SUPPORTING_GOODS_DETAIL,
        title="Veterinary certificate",
        fields=_INSPECTION_TECHNICAL_FIELDS,
    ),
    DocumentType.PHYTOSANITARY_CERTIFICATE: DocumentReviewSchema(
        document_type=DocumentType.PHYTOSANITARY_CERTIFICATE,
        role=DocumentRole.SUPPORTING_GOODS_DETAIL,
        title="Phytosanitary certificate",
        fields=_INSPECTION_TECHNICAL_FIELDS,
    ),
    DocumentType.CITES_CERTIFICATE: DocumentReviewSchema(
        document_type=DocumentType.CITES_CERTIFICATE,
        role=DocumentRole.IGNORE,
        title="CITES certificate",
        fields=_CERTIFICATE_ORIGIN_HEADER_FIELDS,
    ),
    DocumentType.FUMIGATION_CERTIFICATE: DocumentReviewSchema(
        document_type=DocumentType.FUMIGATION_CERTIFICATE,
        role=DocumentRole.SUPPORTING_PACKING,
        title="Fumigation certificate",
        fields=_PACKING_FIELDS,
    ),
    DocumentType.CERTIFICATE_OF_CONFORMITY: DocumentReviewSchema(
        document_type=DocumentType.CERTIFICATE_OF_CONFORMITY,
        role=DocumentRole.SUPPORTING_GOODS_DETAIL,
        title="Certificate of conformity",
        fields=_INSPECTION_TECHNICAL_FIELDS,
    ),
    DocumentType.MILL_TEST_CERTIFICATE: DocumentReviewSchema(
        document_type=DocumentType.MILL_TEST_CERTIFICATE,
        role=DocumentRole.SUPPORTING_GOODS_DETAIL,
        title="Mill test certificate",
        fields=_INSPECTION_TECHNICAL_FIELDS,
        line_item_columns=_TECHNICAL_ANALYSIS_LINE_COLUMNS,
    ),
    DocumentType.SAFETY_DATA_SHEET: DocumentReviewSchema(
        document_type=DocumentType.SAFETY_DATA_SHEET,
        role=DocumentRole.SUPPORTING_GOODS_DETAIL,
        title="Safety data sheet",
        fields=_INSPECTION_TECHNICAL_FIELDS,
    ),
    DocumentType.PROFORMA_INVOICE: DocumentReviewSchema(
        document_type=DocumentType.PROFORMA_INVOICE,
        role=DocumentRole.SUPPORTING_VALUATION,
        title="Proforma invoice",
        fields=_COMMERCIAL_FIELDS,
    ),
    DocumentType.CUSTOMS_VALUE_DECLARATION: DocumentReviewSchema(
        document_type=DocumentType.CUSTOMS_VALUE_DECLARATION,
        role=DocumentRole.SUPPORTING_VALUATION,
        title="Customs value declaration",
        fields=_COMMERCIAL_FIELDS,
    ),
    DocumentType.LETTER_OF_CREDIT: DocumentReviewSchema(
        document_type=DocumentType.LETTER_OF_CREDIT,
        role=DocumentRole.IGNORE,
        title="Letter of credit",
        fields=[],
    ),
    DocumentType.PURCHASE_ORDER: DocumentReviewSchema(
        document_type=DocumentType.PURCHASE_ORDER,
        role=DocumentRole.IGNORE,
        title="Purchase order",
        fields=_COMMERCIAL_FIELDS,
    ),
    DocumentType.SALES_CONTRACT: DocumentReviewSchema(
        document_type=DocumentType.SALES_CONTRACT,
        role=DocumentRole.IGNORE,
        title="Sales contract",
        fields=_COMMERCIAL_FIELDS,
    ),
    DocumentType.DELIVERY_NOTE: DocumentReviewSchema(
        document_type=DocumentType.DELIVERY_NOTE,
        role=DocumentRole.SUPPORTING_PACKING,
        title="Delivery note",
        fields=[*_PACKING_FIELDS, *_TRANSPORT_GOODS_FIELDS],
    ),
    DocumentType.WEIGHT_CERTIFICATE: DocumentReviewSchema(
        document_type=DocumentType.WEIGHT_CERTIFICATE,
        role=DocumentRole.SUPPORTING_PACKING,
        title="Weight certificate",
        fields=_PACKING_FIELDS,
    ),
    DocumentType.SEA_WAYBILL: DocumentReviewSchema(
        document_type=DocumentType.SEA_WAYBILL,
        role=DocumentRole.SUPPORTING_TRANSPORT,
        title="Sea waybill",
        fields=[
            *_BILL_OF_LADING_FIELDS,
            *_TRANSPORT_FIELDS,
            *_TRANSPORT_GOODS_FIELDS,
            *_PACKING_FIELDS,
        ],
    ),
    DocumentType.RAIL_WAYBILL: DocumentReviewSchema(
        document_type=DocumentType.RAIL_WAYBILL,
        role=DocumentRole.SUPPORTING_TRANSPORT,
        title="Rail waybill",
        fields=[*_TRANSPORT_FIELDS, *_TRANSPORT_GOODS_FIELDS, *_PACKING_FIELDS],
    ),
    DocumentType.MULTIMODAL_TRANSPORT_DOCUMENT: DocumentReviewSchema(
        document_type=DocumentType.MULTIMODAL_TRANSPORT_DOCUMENT,
        role=DocumentRole.SUPPORTING_TRANSPORT,
        title="Multimodal transport document",
        fields=[*_TRANSPORT_FIELDS, *_TRANSPORT_GOODS_FIELDS, *_PACKING_FIELDS],
    ),
    DocumentType.CARGO_MANIFEST: DocumentReviewSchema(
        document_type=DocumentType.CARGO_MANIFEST,
        role=DocumentRole.SUPPORTING_TRANSPORT,
        title="Cargo manifest",
        fields=[*_TRANSPORT_FIELDS, *_PACKING_FIELDS],
    ),
    DocumentType.DANGEROUS_GOODS_DECLARATION: DocumentReviewSchema(
        document_type=DocumentType.DANGEROUS_GOODS_DECLARATION,
        role=DocumentRole.IGNORE,
        title="Dangerous goods declaration",
        fields=_TRANSPORT_GOODS_FIELDS,
    ),
    DocumentType.ATA_CARNET: DocumentReviewSchema(
        document_type=DocumentType.ATA_CARNET,
        role=DocumentRole.IGNORE,
        title="ATA carnet",
        fields=_TRANSPORT_FIELDS,
    ),
    DocumentType.TIR_CARNET: DocumentReviewSchema(
        document_type=DocumentType.TIR_CARNET,
        role=DocumentRole.SUPPORTING_TRANSPORT,
        title="TIR carnet",
        fields=[*_TIR_CARNET_FIELDS, *_TRANSPORT_FIELDS],
    ),
    DocumentType.EUR1_MOVEMENT_CERTIFICATE: DocumentReviewSchema(
        document_type=DocumentType.EUR1_MOVEMENT_CERTIFICATE,
        role=DocumentRole.SUPPORTING_ORIGIN,
        title="EUR.1 movement certificate",
        fields=_ATR_MOVEMENT_FIELDS,
    ),
    DocumentType.EUR_MED_MOVEMENT_CERTIFICATE: DocumentReviewSchema(
        document_type=DocumentType.EUR_MED_MOVEMENT_CERTIFICATE,
        role=DocumentRole.SUPPORTING_ORIGIN,
        title="EUR-MED movement certificate",
        fields=_ATR_MOVEMENT_FIELDS,
    ),
    DocumentType.ENTRY_SUMMARY_DECLARATION: DocumentReviewSchema(
        document_type=DocumentType.ENTRY_SUMMARY_DECLARATION,
        role=DocumentRole.IGNORE,
        title="Entry summary declaration",
        fields=[],
    ),
    DocumentType.IMPORT_LICENCE: DocumentReviewSchema(
        document_type=DocumentType.IMPORT_LICENCE,
        role=DocumentRole.IGNORE,
        title="Import licence",
        fields=_CERTIFICATE_ORIGIN_HEADER_FIELDS,
    ),
    DocumentType.BILL_OF_MATERIALS: DocumentReviewSchema(
        document_type=DocumentType.BILL_OF_MATERIALS,
        role=DocumentRole.SUPPORTING_GOODS_DETAIL,
        title="Bill of materials",
        fields=_GOODS_CLASSIFICATION_FIELDS,
    ),
    DocumentType.TECHNICAL_SHEET: DocumentReviewSchema(
        document_type=DocumentType.TECHNICAL_SHEET,
        role=DocumentRole.SUPPORTING_GOODS_DETAIL,
        title="Technical sheet",
        fields=_INSPECTION_TECHNICAL_FIELDS,
    ),
    DocumentType.CERTIFICATE: DocumentReviewSchema(
        document_type=DocumentType.CERTIFICATE,
        role=DocumentRole.UNKNOWN,
        title="Certificate",
        fields=_CERTIFICATE_ORIGIN_HEADER_FIELDS,
    ),
    DocumentType.TARIFF_NOTICE: DocumentReviewSchema(
        document_type=DocumentType.TARIFF_NOTICE,
        role=DocumentRole.IGNORE,
        title="Tariff notice",
        fields=[],
    ),
    DocumentType.PRIOR_CUSTOMS_CALCULATION: DocumentReviewSchema(
        document_type=DocumentType.PRIOR_CUSTOMS_CALCULATION,
        role=DocumentRole.IGNORE,
        title="Prior customs calculation",
        fields=[],
    ),
    DocumentType.OTHER: DocumentReviewSchema(
        document_type=DocumentType.OTHER,
        role=DocumentRole.SUPPORTING_GOODS_DETAIL,
        title="Other document",
        fields=_INSPECTION_TECHNICAL_FIELDS,
        line_item_columns=_TECHNICAL_ANALYSIS_LINE_COLUMNS,
    ),
    DocumentType.UNKNOWN: DocumentReviewSchema(
        document_type=DocumentType.UNKNOWN,
        role=DocumentRole.UNKNOWN,
        title="Unknown document",
        fields=[
            _field(
                "goods.description",
                "Visible goods description",
                material=True,
                source_priority=[DocumentType.UNKNOWN],
                form_field="field_goods_description",
            ),
            _field(
                "goods.material_family",
                "Visible material or composition",
                material=True,
                source_priority=[DocumentType.UNKNOWN],
                form_field="field_goods_material_family",
            ),
            _field(
                "goods.grade_or_application",
                "Visible grade or application",
                material=True,
                source_priority=[DocumentType.UNKNOWN],
                form_field="field_goods_grade_or_application",
            ),
            _field(
                "invoice.invoice_number",
                "Reference number",
                source_priority=[DocumentType.UNKNOWN],
                form_field="field_invoice_number",
            ),
            _field(
                "invoice.invoice_date",
                "Document date",
                ReviewFieldType.DATE,
                source_priority=[DocumentType.UNKNOWN],
                form_field="field_invoice_date",
            ),
        ],
    ),
    DocumentType.PAYMENT_ORDER: DocumentReviewSchema(
        document_type=DocumentType.PAYMENT_ORDER,
        role=DocumentRole.IGNORE,
        title="Payment order",
        fields=[],
    ),
    DocumentType.RULES_OR_GUIDANCE: DocumentReviewSchema(
        document_type=DocumentType.RULES_OR_GUIDANCE,
        role=DocumentRole.IGNORE,
        title="Rules or guidance",
        fields=[],
    ),
    DocumentType.INSTRUCTION_PAGE: DocumentReviewSchema(
        document_type=DocumentType.INSTRUCTION_PAGE,
        role=DocumentRole.IGNORE,
        title="Instruction page",
        fields=[],
    ),
}


_GENERIC_SCHEMA = DocumentReviewSchema(
    document_type=DocumentType.UNKNOWN,
    role=DocumentRole.UNKNOWN,
    title="Generic document",
    fields=[
        _field(
            "invoice.invoice_number",
            "Reference number",
            source_priority=[DocumentType.UNKNOWN],
            form_field="field_invoice_number",
        ),
        _field(
            "invoice.invoice_date",
            "Document date",
            ReviewFieldType.DATE,
            source_priority=[DocumentType.UNKNOWN],
            form_field="field_invoice_date",
        ),
    ],
)


def get_review_schema(document_type: DocumentType | str | None) -> DocumentReviewSchema:
    """Return the OCR review schema for a document type.

    Args:
        document_type: Document type enum or value.

    Returns:
        Matching review schema, or a generic fallback.
    """

    try:
        resolved = (
            document_type
            if isinstance(document_type, DocumentType)
            else DocumentType(str(document_type or DocumentType.UNKNOWN.value))
        )
    except ValueError:
        resolved = DocumentType.UNKNOWN
    return _SCHEMAS.get(resolved, _GENERIC_SCHEMA)


def supported_review_document_types() -> tuple[DocumentType, ...]:
    """Return document types with explicit review schemas.

    Returns:
        Tuple of schema-supported document types.
    """

    return tuple(_SCHEMAS)
