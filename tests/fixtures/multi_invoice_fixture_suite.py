"""Synthetic INV-006 invoice fixture suite for table extraction regressions."""

from __future__ import annotations

from dataclasses import dataclass

from customs_assistant.batch.document_intelligence import DocumentRole


@dataclass(frozen=True)
class ExpectedInvoiceLine:
    """Expected valued line item extracted from one invoice fixture."""

    description: str
    quantity: float
    unit: str
    value: float
    currency: str
    strategy_name: str


@dataclass(frozen=True)
class MultiInvoiceFixture:
    """Sanitized OCR/table snapshot with expected invoice extraction outputs."""

    fixture_id: str
    filename: str
    ocr_text: str
    expected_role: DocumentRole
    expected_invoice_number: str
    expected_invoice_date: str
    expected_currency: str
    expected_total_amount: str
    expected_lines: tuple[ExpectedInvoiceLine, ...]
    expected_warnings: tuple[str, ...]
    feature_tags: frozenset[str]
    source_type: str = "synthetic_inv006"


REQUIRED_INV006_FEATURES = frozenset(
    {
        "rowspans",
        "multiline_descriptions",
        "split_columns",
        "embedded_freight_text",
        "packaging_counts",
        "multilingual_labels",
    }
)


MULTI_INVOICE_FIXTURES: tuple[MultiInvoiceFixture, ...] = (
    MultiInvoiceFixture(
        fixture_id="set6_soap_noodles_plain_grid",
        filename="SET_6_synthetic_invoice.pdf",
        ocr_text="\n".join(
            [
                "Commercial Invoice",
                "Invoice Number: INV-SET6",
                "Invoice Date: 2026-02-10",
                "Seller: Synthetic Exporter TR",
                "Buyer: Synthetic Importer BG",
                "Incoterm CIF Sofia",
                "Country of origin Turkey",
                "Dispatch country Turkey",
                "Destination country Bulgaria",
                "Currency USD",
                "Description of goods Quantity Unit price Amount",
                "Soap Noodles 80/20 24000 KG 1.00 18,581.20 USD",
                "Invoice total 18,581.20 USD",
            ]
        ),
        expected_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        expected_invoice_number="INV-SET6",
        expected_invoice_date="2026-02-10",
        expected_currency="USD",
        expected_total_amount="18,581.20 USD",
        expected_lines=(
            ExpectedInvoiceLine(
                description="Soap Noodles 80/20",
                quantity=24000.0,
                unit="KG",
                value=18581.2,
                currency="USD",
                strategy_name="grid_table_rows",
            ),
        ),
        expected_warnings=(),
        feature_tags=frozenset({"plain_grid_rows"}),
    ),
    MultiInvoiceFixture(
        fixture_id="set7_eps_multilingual_net_price_table",
        filename="SET_7_synthetic_invoice.pdf",
        ocr_text="""
Commercial Invoice / Factura Comercial
Invoice Number: INV-SET7
Invoice Date: 2026-02-15
Seller: Synthetic Exporter MX
Buyer: Synthetic Importer BG
Incoterm CIF Sofia
Country of origin Mexico
Dispatch country Mexico
Destination country Bulgaria
Currency USD
<table>
  <tr>
    <th>Pos.</th><th>Cantidad / Quantity</th><th>Descripcion / Description</th>
    <th>Unit Price (USD)</th><th>Total Price (USD)</th>
  </tr>
  <tr><td>1</td><td>10000 KG</td><td>EPS grade A</td><td>1.0048</td><td>10,048.00</td></tr>
  <tr><td>2</td><td>10000 KG</td><td>EPS grade B</td><td>1.0048</td><td>10,048.00</td></tr>
  <tr><td>3</td><td>10000 KG</td><td>EPS grade C</td><td>1.0048</td><td>10,048.00</td></tr>
  <tr><td>4</td><td>10000 KG</td><td>EPS grade D</td><td>1.0048</td><td>10,048.00</td></tr>
  <tr><td>5</td><td>10000 KG</td><td>EPS grade E</td><td>1.0048</td><td>10,048.00</td></tr>
  <tr><td colspan="4"><b>Net-Price</b></td><td><b>50,240.00 USD</b></td></tr>
</table>
""",
        expected_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        expected_invoice_number="INV-SET7",
        expected_invoice_date="2026-02-15",
        expected_currency="USD",
        expected_total_amount="50,240.00 USD",
        expected_lines=(
            ExpectedInvoiceLine("EPS grade A", 10000.0, "KG", 10048.0, "USD", "html_ocr_table"),
            ExpectedInvoiceLine("EPS grade B", 10000.0, "KG", 10048.0, "USD", "html_ocr_table"),
            ExpectedInvoiceLine("EPS grade C", 10000.0, "KG", 10048.0, "USD", "html_ocr_table"),
            ExpectedInvoiceLine("EPS grade D", 10000.0, "KG", 10048.0, "USD", "html_ocr_table"),
            ExpectedInvoiceLine("EPS grade E", 10000.0, "KG", 10048.0, "USD", "html_ocr_table"),
        ),
        expected_warnings=(),
        feature_tags=frozenset({"multilingual_labels"}),
    ),
    MultiInvoiceFixture(
        fixture_id="set8_phosphoric_acid_rowspan_packaging",
        filename="SET_8_synthetic_invoice.pdf",
        ocr_text="""
# COMMERCIAL INVOICE
INVOICE NO.: INV-SET8
DATE: 2026-03-12
Seller: Synthetic Exporter CN
Buyer: Synthetic Importer BG
Incoterm CIF Varna
Country of origin China
Dispatch country China
Destination country Bulgaria
Currency USD
<table>
  <tr><th>DESCRIPTION OF GOODS</th><th>QUANTITY</th><th>UNIT PRICE</th><th>AMOUNT</th></tr>
  <tr>
    <td rowspan="2">PHOSPHORIC ACID 85% FOOD GRADE</td>
    <td>13.3MT/380DRUMS</td>
    <td>USD810/MT CIF VARNA freight included</td>
    <td>USD 10,773.00</td>
  </tr>
  <tr>
    <td>39.6MT/24 IBC DRUMS</td>
    <td>USD785/MT CIF VARNA freight included</td>
    <td>USD 31,086.00</td>
  </tr>
  <tr><td>TOTAL</td><td>52.9MT/404 DRUMS</td><td></td><td>USD 41,859.00</td></tr>
</table>
Packaging note: supplied in IBC containers, no separate charge.
""",
        expected_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        expected_invoice_number="INV-SET8",
        expected_invoice_date="2026-03-12",
        expected_currency="USD",
        expected_total_amount="41,859.00 USD",
        expected_lines=(
            ExpectedInvoiceLine(
                "PHOSPHORIC ACID 85% FOOD GRADE",
                13.3,
                "MT",
                10773.0,
                "USD",
                "html_ocr_table",
            ),
            ExpectedInvoiceLine(
                "PHOSPHORIC ACID 85% FOOD GRADE",
                39.6,
                "MT",
                31086.0,
                "USD",
                "html_ocr_table",
            ),
        ),
        expected_warnings=(),
        feature_tags=frozenset({"rowspans", "embedded_freight_text", "packaging_counts"}),
    ),
    MultiInvoiceFixture(
        fixture_id="set9_perlite_net_weight_bilingual_packaging",
        filename="SET_9_synthetic_invoice.pdf",
        ocr_text="""
Date :20.03.2020
Refrence Num : INV-SET9
COMMERCIAL INVOICE / Ticari Fatura
CONSIGNOR: Synthetic Exporter TR
CONSIGNEE: Synthetic Importer BG
Incoterm FCA Istanbul
Country of origin Turkey
Dispatch country Turkey
Destination country Bulgaria
Currency EUR
<table>
  <tr>
    <th>No</th><th>Mal Tanimi / Description of Goods</th><th>Unit Price (Ton)</th>
    <th>Quantity (box)</th><th>Net Weight</th><th>Gross Weight (kg)</th><th>Total Price</th>
  </tr>
  <tr>
    <td>1</td><td>Expanded Perlite</td><td>0.63 EUR</td>
    <td>1 pallet</td><td>500.00 kg</td><td>540.00 kg</td><td>315.00 EUR</td>
  </tr>
  <tr>
    <td colspan="7">Navlun / Freight amount 280.00 EUR is billed on a separate support invoice.</td>
  </tr>
</table>
TOTAL AMOUNT 315.00 EUR
""",
        expected_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        expected_invoice_number="INV-SET9",
        expected_invoice_date="2020-03-20",
        expected_currency="EUR",
        expected_total_amount="315.00 EUR",
        expected_lines=(
            ExpectedInvoiceLine(
                "Expanded Perlite",
                500.0,
                "kg",
                315.0,
                "EUR",
                "html_ocr_table",
            ),
        ),
        expected_warnings=(),
        feature_tags=frozenset(
            {"embedded_freight_text", "packaging_counts", "multilingual_labels"}
        ),
    ),
    MultiInvoiceFixture(
        fixture_id="hostalen_split_form_multiline_description",
        filename="HOSTALEN_synthetic_invoice.pdf",
        ocr_text="""
COMMERCIAL INVOICE
Invoice No: INV-SPLIT-001
Invoice Date: 09.02.2024
Currency: EUR
13) Description of Goods
14) Quantity/unit
15) Unit-price
16) Amount
DELIVERY TERMS: DAP SOFIA,BULGARIA,INCOTERMS 2020
PE - HDPE PIPE -
HOSTALEN CRP100 BLACK
23,375 MT
EUR 1.100,00 /MT
EUR 25.712,50
TOTAL
23,375 MT
EUR 1.100,00 /MT
EUR 25.712,50
Invoice total EUR 25,712.50
""",
        expected_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        expected_invoice_number="INV-SPLIT-001",
        expected_invoice_date="2024-02-09",
        expected_currency="EUR",
        expected_total_amount="25,712.50 EUR",
        expected_lines=(
            ExpectedInvoiceLine(
                "PE - HDPE PIPE HOSTALEN CRP100 BLACK",
                23.375,
                "MT",
                25712.5,
                "EUR",
                "label_value_split_form",
            ),
        ),
        expected_warnings=(),
        feature_tags=frozenset({"multiline_descriptions", "split_columns"}),
    ),
)
