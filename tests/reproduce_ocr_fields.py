#!/usr/bin/env python
"""Reproduction script for OCR field extraction issues."""

import re
import sys

sys.path.insert(0, "app/pages")

# Minimal reproduction of the parsing logic
def _strip_html_tables(text: str) -> str:
    """Remove all <table>…</table> blocks and table comment markers, leaving only non-table text."""
    # 1. Remove HTML comments marking tables (e.g., <!-- TABLE: tbl-0 -->) and their content
    text = re.sub(r"<!--\s*TABLE[\s\S]*?END TABLE\s*-->", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<!--\s*TABLE[\s\S]*?-->", "", text, flags=re.IGNORECASE)
    # 2. Remove the HTML table elements themselves
    text = re.sub(r"<table[\s\S]*?</table>", "", text, flags=re.IGNORECASE)
    return text.strip()


def _parse_header_fields(text: str) -> list[tuple[str, str]]:
    """
    Extract header fields from the non-table portion of extracted text.
    Groups contact/address fields under SELLER and BUYER sections and
    captures company names and addresses that appear without colons.
    """
    clean = _strip_html_tables(text)
    lines = clean.splitlines()

    # Detect SELLER / BUYER sections
    in_seller = False
    in_buyer = False
    current_block: list[str] = []
    fields: list[tuple[str, str]] = []

    # Accumulators for entity name + address
    seller_name_parts: list[str] = []
    seller_addr_parts: list[str] = []
    buyer_name_parts: list[str] = []
    buyer_addr_parts: list[str] = []

    def flush_block(is_seller: bool):
        nonlocal current_block, seller_name_parts, seller_addr_parts, buyer_name_parts, buyer_addr_parts
        if not current_block:
            return
        name_parts = seller_name_parts if is_seller else buyer_name_parts
        addr_parts = seller_addr_parts if is_seller else buyer_addr_parts

        # First non-empty non-key:value line = company name
        for line in current_block:
            line_stripped = line.strip()
            if not line_stripped:
                continue
            if ":" in line_stripped:
                break  # contact info follows
            if not name_parts:
                name_parts.append(line_stripped)
            elif not addr_parts:
                addr_parts.append(line_stripped)
            else:
                addr_parts.append(line_stripped)

        # Remaining Key: Value lines = contact metadata
        for line in current_block:
            if ":" not in line:
                continue
            key, _, value = line.partition(":")
            key = key.strip()
            value = value.strip()
            if key and value and len(key) < 50:
                prefix = "Seller" if is_seller else "Buyer"
                # Label ambiguous fields with prefix
                ambiguous = {"Contact", "Tel", "Telefon", "Fax", "Email", "E-mail",
                             "Bulstat", "EIK", "VAT", "ID", "Address"}
                label = f"{prefix} {key}" if key in ambiguous else key
                fields.append((label, value))

        current_block = []

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        upper = line.upper()
        # Section transitions
        if upper.startswith("SELLER") and not upper.endswith(":"):
            flush_block(False)
            in_seller = True
            in_buyer = False
            continue
        if upper.startswith("SELLER:") or upper.startswith("SELLER –"):
            flush_block(False)
            in_seller = True
            in_buyer = False
            continue
        if upper.startswith("BUYER") and not upper.endswith(":"):
            flush_block(True)
            in_seller = False
            in_buyer = True
            continue
        if upper.startswith("BUYER:") or upper.startswith("BUYER –"):
            flush_block(True)
            in_seller = False
            in_buyer = True
            continue
        # Generic key:value pairs (not in a detected section)
        if ":" in line and not in_seller and not in_buyer:
            key, _, value = line.partition(":")
            key = key.strip()
            value = value.strip()
            if key and value and len(key) < 50:
                fields.append((key, value))
        else:
            # Collect lines for the current seller/buyer block
            current_block.append(line)

    # Flush the last entity block
    if in_seller:
        flush_block(True)
    elif in_buyer:
        flush_block(False)

    # Add collected names and addresses as explicit fields
    if seller_name_parts:
        fields.insert(0, ("Seller Name", " ".join(seller_name_parts)))
    if seller_addr_parts:
        fields.insert(1, ("Seller Address", ", ".join(seller_addr_parts)))
    if buyer_name_parts:
        fields.append(("Buyer Name", " ".join(buyer_name_parts)))
    if buyer_addr_parts:
        fields.append(("Buyer Address", ", ".join(buyer_addr_parts)))

    return fields


# === TESTS ===

def test_html_comment_stripping():
    """Bug 3: Raw HTML comments should not appear in summary fields."""
    text = """
SELLER:
REBEL IMPEX
Ruse 7000, Bulgaria
Contact: John Doe
Tel: +359

<!-- TABLE: tbl-0.html -->
<table><thead><tr><th>Product</th></tr></thead><tbody><tr><td>Widget</td></tr></tbody></table>
<!-- END TABLE -->

BUYER:
ACME Corp
Sofia 1000, Bulgaria
Contact: Jane Smith
"""
    fields = dict(_parse_header_fields(text))

    # HTML comment markers should NOT be in any field
    for key, val in fields.items():
        assert "<!--" not in val, f"HTML comment marker found in field '{key}': {val}"
        assert "TABLE" not in val, f"TABLE marker found in field '{key}': {val}"

    print("PASS: HTML comments stripped correctly")
    print(f"  Fields: {fields}")


def test_buyer_seller_separation():
    """Bug 2: Contact/Tel/Bulstat should be clearly labeled Buyer vs Seller."""
    text = """
SELLER:
REBEL IMPEX
Ruse 7000, Bulgaria
Contact: John Doe
Tel: +359
Bulstat: 123456789

BUYER:
ACME Corp
Sofia 1000, Bulgaria
Contact: Jane Smith
Tel: +1-555-0199
Bulstat: 987654321
"""
    fields = dict(_parse_header_fields(text))

    # Ambiguous fields should have Buyer/Seller prefix
    assert "Seller Contact" in fields, f"'Seller Contact' not found. Fields: {fields}"
    assert "Buyer Contact" in fields, f"'Buyer Contact' not found. Fields: {fields}"
    assert "Seller Tel" in fields, f"'Seller Tel' not found. Fields: {fields}"
    assert "Buyer Tel" in fields, f"'Buyer Tel' not found. Fields: {fields}"
    assert "Seller Bulstat" in fields, f"'Seller Bulstat' not found. Fields: {fields}"
    assert "Buyer Bulstat" in fields, f"'Buyer Bulstat' not found. Fields: {fields}"

    print("PASS: Buyer/Seller fields properly separated")
    print(f"  Fields: {fields}")


def test_company_names_captured():
    """Bug 1: Company names (REBEL IMPEX, 9378-6135 QUEBEC INC) should be extracted."""
    text = """
SELLER:
REBEL IMPEX
Ruse 7000, Bulgaria
Tel: +359

BUYER:
9378-6135 QUEBEC INC
Montreal, Canada
Tel: +1
"""
    fields = dict(_parse_header_fields(text))

    assert "Seller Name" in fields, f"'Seller Name' not found. Fields: {fields}"
    assert "Buyer Name" in fields, f"'Buyer Name' not found. Fields: {fields}"
    assert "REBEL IMPEX" in fields.get("Seller Name", ""), f"REBEL IMPEX not captured: {fields.get('Seller Name')}"
    assert "9378-6135 QUEBEC INC" in fields.get("Buyer Name", ""), f"QUEBEC INC not captured: {fields.get('Buyer Name')}"

    print("PASS: Company names captured correctly")
    print(f"  Fields: {fields}")


def test_addresses_captured():
    """Bug 1: Addresses should be captured under Seller Address / Buyer Address."""
    text = """
SELLER:
ACME Ltd
Ruse 7000, Bulgaria
Tel: +359

BUYER:
Best Corp
Montreal QC H3Z 2Y5, Canada
"""
    fields = dict(_parse_header_fields(text))

    assert "Seller Address" in fields, f"'Seller Address' not found. Fields: {fields}"
    assert "Buyer Address" in fields, f"'Buyer Address' not found. Fields: {fields}"
    assert "Ruse 7000" in fields.get("Seller Address", ""), f"Seller address not captured: {fields.get('Seller Address')}"
    assert "Montreal" in fields.get("Buyer Address", ""), f"Buyer address not captured: {fields.get('Buyer Address')}"

    print("PASS: Addresses captured correctly")
    print(f"  Fields: {fields}")


if __name__ == "__main__":
    test_html_comment_stripping()
    print()
    test_buyer_seller_separation()
    print()
    test_company_names_captured()
    print()
    test_addresses_captured()
    print()
    print("All tests passed!")
