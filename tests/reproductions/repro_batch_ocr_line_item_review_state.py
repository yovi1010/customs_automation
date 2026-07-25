"""Reproduce OCR line-item review state being lost before batch processing."""

from __future__ import annotations

import inspect
import sys
from pathlib import Path

from fasthtml.core import to_xml

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from app.i18n import set_lang
from app.main import _primary_verified_invoice_text
from app.pages.batch.fasthtml_routes import DocumentEvidencePanel
from customs_assistant.batch.declaration_lines import normalize_declaration_lines
from customs_assistant.batch.document_intelligence import (
    DocumentBundle,
    DocumentInput,
    DocumentReconciler,
)
from customs_assistant.batch.document_intelligence.review_commands import ReviewedGoodsRow
from customs_assistant.batch.document_intelligence.review_state import (
    initialize_packet_review_state,
    project_reviewed_packet,
)
from customs_assistant.batch.ocr import DocumentExtractor
from customs_assistant.core.observations import ExactCustomsNumber

INVOICE_OCR = """
INVOICE
Seller
BETA, LLC
UKRAINA
No 456 Date 2024.09.09
Consignee
X LTD BG123456789
SOFIA
DUNAV 5, BULGARIA
Country of origin UA Country of destination BG
UKRAINA BULGARIA
Terms and time of delivery
FCA KHARKIV, UA
Currency of paymentEUR
Marks and Numbers Number and kind of package description of goods Quantity Unit Price Value
BOOKS 250.000 9.00 2 250.00
250.000 2 250.00
SAY: TWO THOUSAND TWO HUNDRED AND FIFTY EUR ONLY
Packing Freight Other costs Insurance Total amount 2 250.00
.00 .00 .00 .00 Total charges .00
Deductions Total deduct. .00
.00 .00 .00 .00 Total to pay 2 250.00
"""


def _files() -> list[dict[str, object]]:
    return [{"id": 1, "filename": "INVOICE - IM (2).jpg", "is_primary": True}]


def _review_state() -> dict[int, dict[str, object]]:
    return {
        1: {
            "field_document_type": "Commercial invoice",
            "field_document_role": "Primary goods invoice",
            "field_invoice_number": "456",
            "field_invoice_date": "2024-09-09",
            "field_currency": "EUR",
            "field_invoice_total": "2 250.00 EUR",
            "field_goods_candidate_1": "BOOKS",
            "field_goods_candidate_1_quantity": "250.000",
            "field_goods_candidate_1_unit": "pcs",
            "field_goods_candidate_1_value": "2 250.00 EUR",
            "field_goods_candidate_1_origin_country": "UA",
            "field_goods_candidate_1_decision": "use",
            "field_goods_candidates_reviewed": "true",
        }
    }


def _shipment_bundle() -> DocumentBundle:
    return DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="INVOICE - IM (2).jpg",
                text=INVOICE_OCR,
                file_id=1,
                is_primary=True,
                source_type="ocr_verified",
            )
        ]
    )


def _primary_text_with_review_state() -> str:
    kwargs: dict[str, object] = {
        "active_file_id": 1,
        "active_ocr_text": INVOICE_OCR,
        "ocr_cache": {},
        "shipment_bundle": _shipment_bundle(),
    }
    signature = inspect.signature(_primary_verified_invoice_text)
    if "review_state" in signature.parameters:
        kwargs["review_state"] = _review_state()
    return _primary_verified_invoice_text(_files(), **kwargs)


def _assert_invoice_footer_rows_are_not_goods() -> None:
    set_lang("en")
    html = to_xml(DocumentEvidencePanel(INVOICE_OCR, filename="INVOICE - IM (2).jpg"))
    bundle = DocumentReconciler().reconcile_text(
        INVOICE_OCR,
        filename="INVOICE - IM (2).jpg",
        source_type="ocr_verified",
    )
    descriptions = [candidate.description for candidate in bundle.goods_candidates]

    assert descriptions == ["BOOKS"], descriptions
    assert "Total charges" not in html
    assert "Deductions Total deduct" not in html
    assert "Total to pay" not in html
    assert "2,250.00 EUR" in html
    assert "Difference found" not in html


def _assert_reviewer_money_thousands_are_preserved() -> None:
    """Reviewer-entered CAD values should keep thousands, not become cents."""

    extractor = DocumentExtractor()
    cases = {
        "2,100.00 CAD": (2100.0, "CAD"),
        "2,600.00 CAD": (2600.0, "CAD"),
        "1,900.00 CAD": (1900.0, "CAD"),
        "2 500.00 CAD": (2500.0, "CAD"),
    }
    for raw, expected in cases.items():
        assert extractor._parse_reviewer_goods_value(raw) == expected


def _assert_reviewed_snapshot_drives_canonical_lines_without_mutating_ocr() -> None:
    """Typed review state, rather than synthetic OCR, owns downstream values."""

    raw_bundle = _shipment_bundle()
    reviewed_row = ReviewedGoodsRow(
        line_id="reviewed-row-001",
        description="REVIEWED BOOKS",
        quantity=ExactCustomsNumber.parse("260.000", locale="en-US"),
        unit="pcs",
        unit_price=ExactCustomsNumber.parse("9.00", locale="en-US", currency="EUR"),
        line_value=ExactCustomsNumber.parse("2340.00", locale="en-US", currency="EUR"),
        currency="EUR",
        origin_country="UA",
    )
    ledger, _command_log = initialize_packet_review_state(
        packet_id="ocr-review-handoff",
        owner_id="reviewer-1",
        bundle=raw_bundle,
        reviewed_ocr_rows=(reviewed_row,),
    )

    reviewed_bundle = project_reviewed_packet(raw_bundle, ledger.current_snapshot)
    normalized = normalize_declaration_lines(
        reviewed_bundle.declaration_facts,
        primary_goods_document=reviewed_bundle.primary_goods_document,
    )

    assert normalized.lines[0].description == "REVIEWED BOOKS"
    assert normalized.lines[0].quantity == 260
    assert normalized.lines[0].value == "2340.00"
    assert normalized.lines[0].currency == "EUR"
    assert normalized.lines[0].origin_country == "UA"
    assert raw_bundle.declaration_facts.goods.lines == []
    extraction_text = _primary_text_with_review_state()
    assert "VERIFIED SUMMARY" not in extraction_text
    assert "REVIEWED BOOKS" not in extraction_text
    assert "BOOKS 250.000 9.00 2 250.00" in extraction_text


def main() -> int:
    failures = 0
    checks = [
        ("footer rows are not goods", _assert_invoice_footer_rows_are_not_goods),
        ("reviewer money thousands are preserved", _assert_reviewer_money_thousands_are_preserved),
        (
            "reviewed snapshot drives canonical lines without mutating OCR",
            _assert_reviewed_snapshot_drives_canonical_lines_without_mutating_ocr,
        ),
    ]
    for label, check in checks:
        try:
            check()
        except AssertionError as exc:
            failures += 1
            print(f"FAIL: {label}: {exc}")
        else:
            print(f"PASS: {label}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
