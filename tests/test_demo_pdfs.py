"""Tests for the demo PDF invoice generator."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).parent.parent
DEMO_DIR = PROJECT_ROOT / "data" / "demo"
GENERATE_PDFS = DEMO_DIR / "generate_pdfs.py"


@pytest.fixture
def demo_json_files() -> list[Path]:
    return sorted(DEMO_DIR.glob("*.json"))


class TestDemoPdfGeneration:
    def test_json_files_exist(self, demo_json_files: list[Path]) -> None:
        assert len(demo_json_files) >= 6, f"Expected >= 6 JSON files, found {len(demo_json_files)}"

    def test_each_json_has_matching_pdf(self, demo_json_files: list[Path]) -> None:
        for json_path in demo_json_files:
            pdf_path = json_path.with_suffix(".pdf")
            assert pdf_path.exists(), f"Missing PDF for {json_path.name}: {pdf_path}"

    def test_pdfs_are_readable(self, demo_json_files: list[Path]) -> None:
        from pypdf import PdfReader

        for json_path in demo_json_files:
            pdf_path = json_path.with_suffix(".pdf")
            reader = PdfReader(str(pdf_path))
            assert len(reader.pages) >= 1, f"PDF {pdf_path.name} has no pages"
            text = reader.pages[0].extract_text()
            assert "COMMERCIAL INVOICE" in text, f"PDF {pdf_path.name} missing header"

    def test_pdf_contains_invoice_number(self, demo_json_files: list[Path]) -> None:
        from pypdf import PdfReader

        for json_path in demo_json_files:
            with open(json_path, encoding="utf-8") as f:
                data = json.load(f)
            inv_no = data.get("invoice_number", "")
            pdf_path = json_path.with_suffix(".pdf")
            reader = PdfReader(str(pdf_path))
            text = reader.pages[0].extract_text()
            assert inv_no in text, f"PDF {pdf_path.name} missing invoice number {inv_no}"

    def test_pdf_contains_item_descriptions(self, demo_json_files: list[Path]) -> None:
        from pypdf import PdfReader

        for json_path in demo_json_files:
            with open(json_path, encoding="utf-8") as f:
                data = json.load(f)
            pdf_path = json_path.with_suffix(".pdf")
            reader = PdfReader(str(pdf_path))
            text = reader.pages[0].extract_text()
            for item in data.get("items", []):
                desc = item.get("description", "")
                assert desc[:30] in text, (
                    f"PDF {pdf_path.name} missing item description: {desc[:30]}"
                )

    def test_generate_pdfs_script_importable(self) -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location("generate_pdfs", GENERATE_PDFS)
        assert spec is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        assert hasattr(module, "generate_pdf")
        assert hasattr(module, "main")

    def test_generate_pdf_produces_valid_output(self, tmp_path: Path) -> None:
        import importlib.util
        from pypdf import PdfReader

        spec = importlib.util.spec_from_file_location("generate_pdfs", GENERATE_PDFS)
        assert spec is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        test_invoice = {
            "invoice_number": "INV-TEST-001",
            "invoice_date": "01-01-2026",
            "seller": {"name": "Test Seller", "address": "123 Test St", "country": "DE"},
            "buyer": {"name": "Test Buyer", "address": "456 Test Ave", "country": "FR"},
            "currency": "EUR",
            "incoterm": "CIF",
            "items": [
                {
                    "description": "Test product widget",
                    "hs_code_hint": "9999.99",
                    "quantity": 10,
                    "unit": "pcs",
                    "unit_price": 100.00,
                    "total_price": 1000.00,
                    "origin_country": "DE",
                    "notes": "Test note",
                }
            ],
            "additional_costs": {"freight_to_eu_border": 50.0, "insurance": 10.0, "other": 0},
        }

        json_path = tmp_path / "test_invoice.json"
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(test_invoice, f)

        pdf_path = module.generate_pdf(json_path)
        assert pdf_path.exists()
        reader = PdfReader(str(pdf_path))
        text = reader.pages[0].extract_text()
        assert "COMMERCIAL INVOICE" in text
        assert "INV-TEST-001" in text