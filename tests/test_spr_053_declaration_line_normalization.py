"""Tests for SPR-053 declaration line normalization."""

from decimal import Decimal

from customs_assistant.batch.declaration_lines import (
    DeclarationLineControlType,
    ProductMasterRecord,
    normalize_declaration_lines,
)
from customs_assistant.batch.document_intelligence import (
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationSourceAnchor,
    DocumentReconciler,
    DocumentType,
    GoodsDeclarationFacts,
    PackageDeclarationFacts,
)


def _fact(
    key: str,
    value: str,
    *,
    document: str,
    field_path: str | None = None,
    excerpt: str | None = None,
    category: DeclarationFactCategory = DeclarationFactCategory.GOODS,
) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=category,
        value=value,
        confidence=0.91,
        material=True,
        anchors=[
            DeclarationSourceAnchor(
                source_document=document,
                field_path=field_path or key,
                excerpt=excerpt or value,
                page_number=1,
                confidence=0.91,
            )
        ],
    )


def test_normalize_declaration_lines_carries_core_line_fields() -> None:
    """Extracted facts become stable declaration line items."""

    bundle = DocumentReconciler().reconcile_text(
        """
        Commercial Invoice
        Seller: Vietnam Laptop Co
        Country of origin: Vietnam
        Product Laptop computer SKU LAP-100 HS code 847130 quantity 10 pcs goods value 18000 EUR
        Gross weight: 120 kg
        Net weight: 100 kg
        Packages: 10 cartons
        """,
        filename="invoice.pdf",
    )

    result = normalize_declaration_lines(bundle.declaration_facts)
    line = result.lines[0]

    assert line.line_id == "decl-line-001"
    assert line.source_line_id == "goods-001"
    assert line.sku == "LAP-100"
    assert line.description == "Laptop computer SKU LAP-100"
    assert line.quantity == 10
    assert line.unit == "pcs"
    assert line.value == "18000 EUR"
    assert line.currency == "EUR"
    assert line.origin_country == "VN"
    assert line.supplier == "Vietnam Laptop Co"
    assert line.hs_code == "847130"
    assert line.net_mass == "100 KG"
    assert line.gross_mass == "120 KG"
    assert line.package_count == "10"
    assert line.package_type == "cartons"
    assert line.document_references[0].source_document == "invoice.pdf"
    assert line.confidence > 0.6


def test_normalize_declaration_lines_detects_duplicates_and_split_controls() -> None:
    """Potential duplicates and multi-product descriptions get reviewer controls."""

    invoice = "invoice-1.pdf"
    bundle = DeclarationFactBundle(
        goods=GoodsDeclarationFacts(
            lines=[
                DeclarationGoodsLine(
                    line_id=f"goods-{index:03d}",
                    description=_fact(
                        "goods.description",
                        "Steel screws and washers",
                        document=invoice,
                    ),
                    quantity=_fact("goods.quantity", "100", document=invoice),
                    unit=_fact("goods.unit", "pcs", document=invoice),
                    value=_fact("goods.value", "500 EUR", document=invoice),
                    currency=_fact("goods.currency", "EUR", document=invoice),
                    origin_country=_fact(
                        "goods.origin_country",
                        "CN",
                        document=invoice,
                    ),
                    hs_code=_fact("goods.hs_code", "731815", document=invoice),
                    source_document_type=DocumentType.COMMERCIAL_INVOICE,
                )
                for index in (1, 2)
            ]
        )
    )

    result = normalize_declaration_lines(bundle)

    assert result.duplicate_groups == {
        "dup-001": ["decl-line-001", "decl-line-002"],
    }
    assert result.lines[1].duplicate_of_line_id == "decl-line-001"
    assert any(
        control.control_type == DeclarationLineControlType.DUPLICATE_REVIEW
        and control.blocking
        for control in result.lines[0].controls
    )
    assert any(
        control.control_type == DeclarationLineControlType.SPLIT
        for control in result.split_merge_controls
    )


def test_normalize_declaration_lines_matches_product_master() -> None:
    """Reusable product-master records supply SKU and prior customs context."""

    bundle = DocumentReconciler().reconcile_text(
        """
        Commercial Invoice
        Seller: Battery Supplier Ltd
        Product rechargeable lithium ion battery pack quantity 5 pcs goods value 1200 USD
        """,
        filename="invoice.pdf",
    )
    master = [
        ProductMasterRecord(
            sku="BAT-48V",
            description="Rechargeable lithium ion battery pack",
            taric_code="8507600000",
            origin_country="South Korea",
            supplier="Battery Supplier Ltd",
            unit="pcs",
            aliases=["industrial battery pack"],
        )
    ]

    result = normalize_declaration_lines(bundle.declaration_facts, product_master=master)
    line = result.lines[0]

    assert line.sku == "BAT-48V"
    assert line.hs_code == "8507600000"
    assert line.origin_country == "KR"
    assert line.product_master_match is not None
    assert line.product_master_match.score >= 0.9
    assert any(
        control.control_type == DeclarationLineControlType.PRODUCT_MASTER_MATCH
        for control in line.controls
    )


def test_normalize_declaration_lines_preserves_missing_source_warnings() -> None:
    """Missing-source warnings from extraction survive normalization."""

    bundle = DocumentReconciler().reconcile_text(
        "Transport Invoice\nProduct Citrus fruit\nFreight 1.850,00 EUR",
        filename="freight.pdf",
    )

    result = normalize_declaration_lines(bundle.declaration_facts)

    assert {warning.field_key for warning in result.missing_source_warnings} >= {
        "invoice.goods_value",
        "country.origin_country",
    }
    assert {warning.field_key for warning in result.lines[0].missing_source_warnings} >= {
        "invoice.goods_value",
        "country.origin_country",
    }


def test_normalize_declaration_lines_attaches_classification_evidence_profile() -> None:
    """SET_1-like HDPE resin facts survive as classification evidence."""

    invoice = "commercial_invoice.pdf"
    packing = "packing_list.pdf"
    inspection = "inspection_certificate.pdf"
    bill_of_lading = "Bill_of_Landing.pdf"
    fact_bundle = DeclarationFactBundle(
        goods=GoodsDeclarationFacts(
            lines=[
                DeclarationGoodsLine(
                    line_id="goods-001",
                    description=_fact(
                        "goods.description",
                        "PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
                        document=invoice,
                    ),
                    quantity=_fact("goods.quantity", "23.375", document=invoice),
                    unit=_fact("goods.unit", "MT", document=invoice),
                    value=_fact("goods.value", "25712.50 EUR", document=invoice),
                    currency=_fact("goods.currency", "EUR", document=invoice),
                    hs_code=_fact(
                        "goods.hs_code",
                        "39012090",
                        document=invoice,
                        excerpt="HS CODE 39012090",
                    ),
                    package_count=_fact("goods.package_count", "935", document=invoice),
                    source_document_type=DocumentType.COMMERCIAL_INVOICE,
                )
            ]
        ),
        packages=PackageDeclarationFacts(
            package_type=_fact(
                "package.package_type",
                "bags",
                document=packing,
                category=DeclarationFactCategory.PACKAGE,
            ),
            net_weight=_fact(
                "package.net_weight",
                "23,375 kg",
                document=packing,
                category=DeclarationFactCategory.PACKAGE,
            ),
            gross_weight=_fact(
                "package.gross_weight",
                "23,923 kg",
                document=packing,
                category=DeclarationFactCategory.PACKAGE,
            ),
        ),
        alternatives=[
            _fact("goods.trade_name", "Hostalen CRP 100 Black", document=inspection),
            _fact("goods.material_family", "polyethylene", document=inspection),
            _fact("goods.polymer_type", "HDPE", document=inspection),
            _fact("goods.grade_or_application", "pipe grade", document=inspection),
            _fact("goods.density_value", "0.959", document=inspection),
            _fact("goods.density_unit", "g/cm3", document=inspection),
            _fact(
                "package.bags_count",
                "935",
                document=packing,
                category=DeclarationFactCategory.PACKAGE,
            ),
            _fact(
                "package.pallet_count",
                "17",
                document=packing,
                category=DeclarationFactCategory.PACKAGE,
            ),
            _fact(
                "package.physical_presentation",
                "bags on pallets",
                document=packing,
                category=DeclarationFactCategory.PACKAGE,
            ),
            _fact(
                "goods.document_hs_code",
                "39012090",
                document=bill_of_lading,
                excerpt="HS: 39012090",
            ),
        ],
    )

    result = normalize_declaration_lines(
        fact_bundle,
        source_document_types={
            invoice: DocumentType.COMMERCIAL_INVOICE,
            packing: DocumentType.PACKING_LIST,
            inspection: DocumentType.INSPECTION_CERTIFICATE,
            bill_of_lading: DocumentType.BILL_OF_LADING,
        },
    )

    profile = result.lines[0].classification_evidence

    assert profile is not None
    assert profile.trade_name == "Hostalen CRP 100 Black"
    assert profile.material_family == "polyethylene"
    assert profile.polymer_type == "HDPE"
    assert profile.density_value == Decimal("0.959")
    assert profile.density_unit == "g/cm3"
    assert profile.packaging_summary is not None
    assert "935 bags" in profile.packaging_summary
    assert "17 pallets" in profile.packaging_summary
    assert "39012090" in {code.normalized_code for code in profile.document_hs_codes}
    assert profile.primary_form_indicators
    assert {indicator.value for indicator in profile.intended_use_indicators} >= {
        "hdpe pipe",
        "pipe grade",
    }
    assert profile.finished_article_indicators == []


def test_single_eligible_document_hs_code_promotes_to_line_source_code() -> None:
    invoice = "commercial_invoice.pdf"
    certificate = "certificat_origin.pdf"
    fact_bundle = DeclarationFactBundle(
        goods=GoodsDeclarationFacts(
            lines=[
                DeclarationGoodsLine(
                    line_id="goods-001",
                    description=_fact("goods.description", "HDPE resin", document=invoice),
                    quantity=_fact("goods.quantity", "23.375", document=invoice),
                    unit=_fact("goods.unit", "MT", document=invoice),
                    value=_fact("goods.value", "25712.50", document=invoice),
                    currency=_fact("goods.currency", "EUR", document=invoice),
                    source_document_type=DocumentType.COMMERCIAL_INVOICE,
                )
            ]
        ),
        alternatives=[
            _fact(
                "goods.document_hs_code",
                "39012090",
                document=certificate,
                excerpt="HS-No 39012090",
            )
        ],
    )

    result = normalize_declaration_lines(
        fact_bundle,
        source_document_types={
            invoice: DocumentType.COMMERCIAL_INVOICE,
            certificate: DocumentType.CERTIFICATE_OF_ORIGIN,
        },
    )

    line = result.lines[0]
    assert line.hs_code == "39012090"
    assert line.classification_evidence is not None
    assert {
        code.normalized_code
        for code in line.classification_evidence.document_hs_codes
    } == {"39012090"}


def test_review_only_or_conflicting_document_codes_do_not_promote_to_line_code() -> None:
    invoice = "commercial_invoice.pdf"
    bill_of_lading = "Bill_of_Landing.pdf"
    certificate = "certificat_origin.pdf"
    base_line = DeclarationGoodsLine(
        line_id="goods-001",
        description=_fact("goods.description", "HDPE resin", document=invoice),
        quantity=_fact("goods.quantity", "23.375", document=invoice),
        unit=_fact("goods.unit", "MT", document=invoice),
        value=_fact("goods.value", "25712.50", document=invoice),
        currency=_fact("goods.currency", "EUR", document=invoice),
        source_document_type=DocumentType.COMMERCIAL_INVOICE,
    )

    review_only = normalize_declaration_lines(
        DeclarationFactBundle(
            goods=GoodsDeclarationFacts(lines=[base_line.model_copy(deep=True)]),
            alternatives=[
                _fact(
                    "goods.document_hs_code",
                    "39012090",
                    document=bill_of_lading,
                    excerpt="HS-No 39012090",
                )
            ],
        ),
        source_document_types={
            invoice: DocumentType.COMMERCIAL_INVOICE,
            bill_of_lading: DocumentType.BILL_OF_LADING,
        },
    )
    conflicting = normalize_declaration_lines(
        DeclarationFactBundle(
            goods=GoodsDeclarationFacts(lines=[base_line.model_copy(deep=True)]),
            alternatives=[
                _fact("goods.document_hs_code", "39012090", document=certificate),
                _fact("goods.document_hs_code", "39172190", document=certificate),
            ],
        ),
        source_document_types={
            invoice: DocumentType.COMMERCIAL_INVOICE,
            certificate: DocumentType.CERTIFICATE_OF_ORIGIN,
        },
    )

    assert review_only.lines[0].hs_code is None
    assert conflicting.lines[0].hs_code is None
