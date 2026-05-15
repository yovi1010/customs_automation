"""Generate printable PDF invoices from the JSON demo seed data.

Run from the project root:

    python data/demo/generate_pdfs.py

Requires: reportlab>=4.0 (added to pyproject.toml)

Each JSON file in ``data/demo/`` is rendered into a simple, realistic-looking
commercial invoice PDF alongside the JSON.  The JSON files remain the
structured source of truth; the PDFs become the **uploadable** artefacts for
the demo, exercising the OCR/PDF ingestion pipeline.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

DEMO_DIR = Path(__file__).parent

COUNTRY_NAMES: dict[str, str] = {
    "US": "United States",
    "BR": "Brazil",
    "CN": "China",
    "CL": "Chile",
    "BD": "Bangladesh",
    "NL": "Netherlands",
    "DE": "Germany",
    "BE": "Belgium",
    "FR": "France",
    "PL": "Poland",
    "FI": "Finland",
}


def _country_name(code: str) -> str:
    return COUNTRY_NAMES.get(code, code)


def _build_header(invoice: dict) -> list:
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "InvoiceTitle",
        parent=styles["Title"],
        fontSize=18,
        spaceAfter=4 * mm,
    )
    subtitle_style = ParagraphStyle(
        "InvoiceSub",
        parent=styles["Normal"],
        fontSize=10,
        spaceAfter=8 * mm,
    )

    elements: list = []
    elements.append(Paragraph("COMMERCIAL INVOICE", title_style))

    inv_no = invoice.get("invoice_number", "N/A")
    inv_date = invoice.get("invoice_date", "N/A")
    elements.append(Paragraph(f"Invoice No: {inv_no}    Date: {inv_date}", subtitle_style))
    elements.append(Spacer(1, 4 * mm))
    return elements


def _build_parties(invoice: dict) -> list:
    seller = invoice.get("seller", {})
    buyer = invoice.get("buyer", {})

    seller_block = (
        f"<b>Seller (Exporter)</b><br/>"
        f"{seller.get('name', 'N/A')}<br/>"
        f"{seller.get('address', 'N/A')}<br/>"
        f"{_country_name(seller.get('country', 'N/A'))}"
    )

    buyer_block = (
        f"<b>Buyer (Consignee)</b><br/>"
        f"{buyer.get('name', 'N/A')}<br/>"
        f"{buyer.get('address', 'N/A')}<br/>"
        f"{_country_name(buyer.get('country', 'N/A'))}"
    )

    data = [[seller_block, buyer_block]]
    style = TableStyle(
        [
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 4 * mm),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4 * mm),
            ("TOPPADDING", (0, 0), (-1, -1), 2 * mm),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2 * mm),
            ("BOX", (0, 0), (-1, -1), 0.5, colors.grey),
            ("BACKGROUND", (0, 0), (-1, -1), colors.Color(0.97, 0.97, 0.97)),
        ]
    )
    table = Table(data, colWidths=[85 * mm, 85 * mm])
    table.setStyle(style)
    return [table, Spacer(1, 6 * mm)]


def _build_items_table(invoice: dict) -> Table:
    headers = ["#", "Description", "HS Code", "Qty", "Unit", "Unit Price", "Total"]
    rows = [headers]

    for i, item in enumerate(invoice.get("items", []), start=1):
        rows.append(
            [
                str(i),
                item.get("description", ""),
                item.get("hs_code_hint", ""),
                str(item.get("quantity", "")),
                item.get("unit", ""),
                str(item.get("unit_price", "")),
                str(item.get("total_price", "")),
            ]
        )

    currency = invoice.get("currency", "EUR")
    subtotal = sum(Decimal(str(item.get("total_price", 0))) for item in invoice.get("items", []))

    additional = invoice.get("additional_costs", {})
    freight = Decimal(str(additional.get("freight_to_eu_border", 0)))
    insurance = Decimal(str(additional.get("insurance", 0)))
    other = Decimal(str(additional.get("other", 0)))
    grand_total = subtotal + freight + insurance + other

    rows.append(["", "Subtotal", "", "", "", "", f"{subtotal:,.2f} {currency}"])
    if freight:
        rows.append(["", "Freight to EU border", "", "", "", "", f"{freight:,.2f} {currency}"])
    if insurance:
        rows.append(["", "Insurance", "", "", "", "", f"{insurance:,.2f} {currency}"])
    if other:
        rows.append(["", "Other charges", "", "", "", "", f"{other:,.2f} {currency}"])
    rows.append(["", "GRAND TOTAL", "", "", "", "", f"{grand_total:,.2f} {currency}"])

    col_widths = [8 * mm, 60 * mm, 18 * mm, 14 * mm, 12 * mm, 22 * mm, 28 * mm]
    table = Table(rows, colWidths=col_widths, repeatRows=1)

    num_items = len(invoice.get("items", []))
    style_cmds: list = [
        ("BACKGROUND", (0, 0), (-1, 0), colors.Color(0.15, 0.16, 0.20)),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, 0), 9),
        ("FONTSIZE", (0, 1), (-1, -1), 8),
        ("ALIGN", (0, 0), (0, -1), "CENTER"),
        ("ALIGN", (2, 0), (2, -1), "CENTER"),
        ("ALIGN", (3, 0), (6, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, num_items), 0.5, colors.grey),
        ("ROWBACKGROUNDS", (0, 1), (-1, num_items), [colors.white, colors.Color(0.97, 0.97, 0.97)]),
        ("LINEBELOW", (0, num_items), (-1, num_items), 1.5, colors.black),
        ("FONTNAME", (0, num_items + 1), (-1, -1), "Helvetica-Bold"),
        ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
        ("BACKGROUND", (0, -1), (-1, -1), colors.Color(0.93, 0.93, 0.93)),
        ("TOPPADDING", (0, 0), (-1, -1), 3 * mm),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3 * mm),
    ]
    table.setStyle(TableStyle(style_cmds))
    return table


def _build_footer(invoice: dict) -> list:
    styles = getSampleStyleSheet()
    note_style = ParagraphStyle(
        "NoteStyle",
        parent=styles["Normal"],
        fontSize=8,
        leading=10,
    )

    elements: list = [Spacer(1, 8 * mm)]

    incoterm = invoice.get("incoterm", "N/A")
    currency = invoice.get("currency", "EUR")
    terms_line = f"Incoterm: {incoterm}    |    Currency: {currency}"
    elements.append(Paragraph(terms_line, note_style))

    origin_lines = []
    for item in invoice.get("items", []):
        origin = item.get("origin_country", "")
        notes = item.get("notes", "")
        if origin:
            origin_lines.append(f"Origin: {_country_name(origin)} — {notes}")
    for line in origin_lines:
        elements.append(Paragraph(line, note_style))

    elements.append(Spacer(1, 12 * mm))
    elements.append(Paragraph("Authorized Signature: ___________________________", note_style))
    return elements


def generate_pdf(json_path: Path) -> Path:
    """Generate a PDF invoice from a JSON seed data file.

    Args:
        json_path: Path to the JSON invoice file.

    Returns:
        Path to the generated PDF file (same directory, .pdf extension).
    """
    with open(json_path, encoding="utf-8") as f:
        invoice = json.load(f)

    pdf_path = json_path.with_suffix(".pdf")
    doc = SimpleDocTemplate(
        str(pdf_path),
        pagesize=A4,
        leftMargin=20 * mm,
        rightMargin=20 * mm,
        topMargin=20 * mm,
        bottomMargin=20 * mm,
    )

    elements: list = []
    elements.extend(_build_header(invoice))
    elements.extend(_build_parties(invoice))
    elements.append(_build_items_table(invoice))
    elements.extend(_build_footer(invoice))

    doc.build(elements)
    return pdf_path


def main() -> None:
    """Generate PDF invoices for all JSON seed files in the demo directory."""
    json_files = sorted(DEMO_DIR.glob("*.json"))
    if not json_files:
        raise FileNotFoundError(f"No JSON files found in {DEMO_DIR}")

    generated: list[str] = []
    for json_file in json_files:
        pdf_path = generate_pdf(json_file)
        generated.append(pdf_path.name)
        print(f"  Generated {pdf_path.name} from {json_file.name}")

    print(f"\nGenerated {len(generated)} PDF invoices.")


if __name__ == "__main__":
    main()
