"""Tests for SPR-041 ERP and product spreadsheet import mappings."""

from __future__ import annotations

from decimal import Decimal

from customs_assistant.core.product_import import (
    HistoricalClassificationSystem,
    ProductImportField,
    ProductImportIssueSeverity,
    map_product_import_row,
    map_product_import_rows,
)


def test_maps_common_erp_catalog_headers_to_canonical_product_record() -> None:
    """Common ERP aliases map into the canonical product import contract."""

    result = map_product_import_row(
        {
            "Item No.": "PSU-100",
            "Mfr Part Number": "MPN-9000",
            "Vendor Name": "Power Components Ltd",
            "Long Description": "AC/DC power supply for industrial control cabinet",
            "Material Composition": "Aluminium housing, copper windings",
            "End Use": "Industrial automation cabinet",
            "Country of Origin": "vn",
            "Unit Price": "1,234.50 USD",
            "Net Weight kg": "2.5 kg",
            "TARIC Code": "8504.40.90.90",
        },
        row_number=2,
        source_name="catalog.xlsx",
    )

    assert result.accepted is True
    assert result.row_number == 2
    assert result.source_name == "catalog.xlsx"
    assert result.product is not None
    assert result.product.sku == "PSU-100"
    assert result.product.part_number == "MPN-9000"
    assert result.product.supplier == "Power Components Ltd"
    assert result.product.description == "AC/DC power supply for industrial control cabinet"
    assert result.product.material == "Aluminium housing, copper windings"
    assert result.product.intended_use == "Industrial automation cabinet"
    assert result.product.origin_country == "VN"
    assert result.product.value == Decimal("1234.50")
    assert result.product.currency == "USD"
    assert result.product.weight == Decimal("2.5")
    assert result.product.historical_classification is not None
    assert result.product.historical_classification.code == "8504409090"
    assert result.product.historical_classification.code_system == HistoricalClassificationSystem.TARIC
    assert {mapped.field for mapped in result.product.mapped_fields} >= {
        ProductImportField.SKU,
        ProductImportField.PART_NUMBER,
        ProductImportField.SUPPLIER,
        ProductImportField.DESCRIPTION,
        ProductImportField.MATERIAL,
        ProductImportField.INTENDED_USE,
        ProductImportField.ORIGIN_COUNTRY,
        ProductImportField.VALUE,
        ProductImportField.WEIGHT,
        ProductImportField.HISTORICAL_CLASSIFICATION,
    }


def test_header_mapping_override_supports_customer_specific_columns() -> None:
    """Explicit header mapping lets adapters normalize customer-specific exports."""

    result = map_product_import_row(
        {
            "Legacy Item": "FUSE-10A",
            "Long Text": "Ceramic cartridge fuse",
            "Commodity": "8536 10 10",
            "Catalog Value": "42,75",
            "Currency": "eur",
        },
        header_mapping={
            "Legacy Item": ProductImportField.SKU,
            "Long Text": ProductImportField.DESCRIPTION,
            "Commodity": ProductImportField.HISTORICAL_CLASSIFICATION,
            "Catalog Value": ProductImportField.VALUE,
        },
    )

    assert result.accepted is True
    assert result.product is not None
    assert result.product.sku == "FUSE-10A"
    assert result.product.description == "Ceramic cartridge fuse"
    assert result.product.value == Decimal("42.75")
    assert result.product.currency == "EUR"
    assert result.product.historical_classification is not None
    assert result.product.historical_classification.code == "85361010"
    assert result.product.historical_classification.code_system == HistoricalClassificationSystem.CN


def test_batch_mapping_reports_accepted_and_rejected_rows() -> None:
    """Batch results retain accepted product rows and rejected row issues."""

    result = map_product_import_rows(
        [
            {"SKU": "WIDGET-001", "Currency": "GBP"},
            {"Supplier": "Supplier Only Ltd", "Currency": "EUR"},
        ],
        source_name="erp-export",
        first_row_number=5,
    )

    assert result.source_name == "erp-export"
    assert result.accepted_count == 1
    assert result.rejected_count == 1
    assert result.rows[0].row_number == 5
    assert result.rows[0].accepted is True
    assert result.rows[0].product is not None
    assert result.rows[0].product.identity_key == "WIDGET-001"
    assert {issue.code for issue in result.rows[0].issues} == {"missing_description"}
    assert result.rows[1].row_number == 6
    assert result.rows[1].accepted is False
    assert result.rows[1].product is None
    assert result.rows[1].issues[0].severity == ProductImportIssueSeverity.ERROR
    assert result.rows[1].issues[0].code == "missing_product_identity"
    assert [product.sku for product in result.accepted_products()] == ["WIDGET-001"]


def test_invalid_optional_values_create_review_warnings_without_rejecting_row() -> None:
    """Malformed optional fields are surfaced as warnings while identity rows survive."""

    result = map_product_import_row(
        {
            "SKU": "BAD-VALUES",
            "Description": "Reviewable product row",
            "Value": "not money",
            "Currency": "Bitcoin",
            "Weight": "heavy",
            "HS Code": "85",
        }
    )

    assert result.accepted is True
    assert result.product is not None
    assert result.product.value is None
    assert result.product.currency is None
    assert result.product.weight is None
    assert result.product.historical_classification is None
    assert {
        (issue.severity, issue.code, issue.field)
        for issue in result.issues
    } == {
        (ProductImportIssueSeverity.WARNING, "invalid_value", ProductImportField.VALUE),
        (ProductImportIssueSeverity.WARNING, "invalid_currency", ProductImportField.CURRENCY),
        (ProductImportIssueSeverity.WARNING, "invalid_weight", ProductImportField.WEIGHT),
        (
            ProductImportIssueSeverity.WARNING,
            "invalid_historical_classification",
            ProductImportField.HISTORICAL_CLASSIFICATION,
        ),
    }
