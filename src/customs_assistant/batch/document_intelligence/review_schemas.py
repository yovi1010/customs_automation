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
    form_suffix: str = "",
) -> ReviewLineItemColumnSpec:
    """Build a line item column spec.

    Args:
        key: Stable line-item field key.
        label: Human-readable fallback label.
        field_type: Primitive validation type.
        required: Whether the column is expected per row.
        form_suffix: Existing FastHTML goods-candidate field suffix.

    Returns:
        Line-item column specification.
    """

    return ReviewLineItemColumnSpec(
        key=key,
        label=label,
        field_type=field_type,
        required=required,
        form_suffix=form_suffix,
    )


_COMMERCIAL_FIELDS = [
    _field(
        "invoice.invoice_number",
        "Invoice number",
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
            DocumentType.COMMERCIAL_INVOICE,
            DocumentType.PROOF_OF_ORIGIN,
            DocumentType.SUPPLIER_DECLARATION,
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
    _column("quantity", "Qty", ReviewFieldType.QUANTITY, form_suffix="_quantity"),
    _column("unit", "Unit", form_suffix="_unit"),
    _column("origin_country", "Origin country", ReviewFieldType.COUNTRY, form_suffix="_origin_country"),
    _column("line_value", "Value", ReviewFieldType.MONEY, required=True, form_suffix="_value"),
]


_TRANSPORT_FIELDS = [
    _field(
        "reference.transport_reference",
        "Transport reference",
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


_PACKING_FIELDS = [
    _field(
        "reference.invoice_number",
        "Invoice reference",
        section=ReviewUiSection.PACKING,
        source_priority=[DocumentType.PACKING_LIST],
        form_field="field_invoice_reference",
    ),
    _field(
        "package.package_count",
        "Package count",
        ReviewFieldType.QUANTITY,
        required=True,
        material=True,
        section=ReviewUiSection.PACKING,
        source_priority=[DocumentType.PACKING_LIST],
        form_field="field_package_count",
    ),
    _field(
        "package.gross_weight",
        "Gross weight",
        ReviewFieldType.QUANTITY,
        material=True,
        section=ReviewUiSection.PACKING,
        source_priority=[DocumentType.PACKING_LIST, DocumentType.BILL_OF_LADING, DocumentType.CMR],
        form_field="field_gross_weight",
    ),
    _field(
        "package.net_weight",
        "Net weight",
        ReviewFieldType.QUANTITY,
        material=True,
        section=ReviewUiSection.PACKING,
        source_priority=[DocumentType.PACKING_LIST],
        form_field="field_net_weight",
    ),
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
            DocumentType.ATR_MOVEMENT_CERTIFICATE,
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
            DocumentType.PROOF_OF_ORIGIN,
            DocumentType.CERTIFICATE_OF_ORIGIN,
            DocumentType.NON_MANIPULATION_STATEMENT,
            DocumentType.SUPPLIER_DECLARATION,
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


_ATR_ORIGIN_FIELDS = [
    field
    for field in _ORIGIN_FIELDS
    if field.key not in {"origin.proof_type", "country.origin_country"}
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
    DocumentType.SERVICE_INVOICE: DocumentReviewSchema(
        document_type=DocumentType.SERVICE_INVOICE,
        role=DocumentRole.IGNORE,
        title="Service invoice",
        fields=[],
    ),
    DocumentType.TRANSPORT_DOCUMENT: DocumentReviewSchema(
        document_type=DocumentType.TRANSPORT_DOCUMENT,
        role=DocumentRole.SUPPORTING_TRANSPORT,
        title="Transport document",
        fields=_TRANSPORT_FIELDS,
    ),
    DocumentType.BILL_OF_LADING: DocumentReviewSchema(
        document_type=DocumentType.BILL_OF_LADING,
        role=DocumentRole.SUPPORTING_TRANSPORT,
        title="Bill of lading",
        fields=[*_TRANSPORT_FIELDS, *_PACKING_FIELDS],
    ),
    DocumentType.CMR: DocumentReviewSchema(
        document_type=DocumentType.CMR,
        role=DocumentRole.SUPPORTING_TRANSPORT,
        title="CMR",
        fields=[*_TRANSPORT_FIELDS, *_PACKING_FIELDS],
    ),
    DocumentType.AIR_WAYBILL: DocumentReviewSchema(
        document_type=DocumentType.AIR_WAYBILL,
        role=DocumentRole.SUPPORTING_TRANSPORT,
        title="Air waybill",
        fields=_TRANSPORT_FIELDS,
    ),
    DocumentType.PACKING_LIST: DocumentReviewSchema(
        document_type=DocumentType.PACKING_LIST,
        role=DocumentRole.SUPPORTING_PACKING,
        title="Packing list",
        fields=_PACKING_FIELDS,
        line_item_columns=[
            _column("description", "Description", required=True),
            _column("quantity", "Qty", ReviewFieldType.QUANTITY, form_suffix="_quantity"),
            _column("unit", "Unit", form_suffix="_unit"),
            _column("package_count", "Packages", ReviewFieldType.QUANTITY),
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
        fields=_ATR_ORIGIN_FIELDS,
    ),
    DocumentType.CERTIFICATE_OF_ORIGIN: DocumentReviewSchema(
        document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
        role=DocumentRole.SUPPORTING_ORIGIN,
        title="Certificate of origin",
        fields=_ORIGIN_FIELDS,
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
    DocumentType.INSPECTION_CERTIFICATE: DocumentReviewSchema(
        document_type=DocumentType.INSPECTION_CERTIFICATE,
        role=DocumentRole.SUPPORTING_GOODS_DETAIL,
        title="Inspection certificate",
        fields=[],
    ),
    DocumentType.PAYMENT_ORDER: DocumentReviewSchema(
        document_type=DocumentType.PAYMENT_ORDER,
        role=DocumentRole.IGNORE,
        title="Payment order",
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
