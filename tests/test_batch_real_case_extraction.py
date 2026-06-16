"""Golden extraction coverage for the audited Batch customs document set."""

from __future__ import annotations

import pytest

from customs_assistant.batch.document_intelligence import DocumentReconciler, DocumentType
from tests.fixtures.batch_ocr_customs_case import document_by_filename, full_text


def test_commercial_invoice_table_extraction_matches_audited_goods_line() -> None:
    """The PE-HDPE commercial invoice table should extract one valued goods line."""

    document = document_by_filename("commercial_invoice.pdf")
    expected_line = document["expected_goods_line"]
    expected_invoice = document["expected_invoice"]
    assert isinstance(expected_line, dict)
    assert isinstance(expected_invoice, dict)

    bundle = DocumentReconciler().reconcile_text(
        full_text(document),
        filename="commercial_invoice.pdf",
        source_type="synthetic_ocr_layout",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert len(bundle.goods_candidates) == 1
    candidate = bundle.goods_candidates[0]
    assert candidate.description == expected_line["description"]
    assert candidate.unit == expected_line["unit"]
    assert candidate.value == pytest.approx(float(expected_line["line_value"]))
    assert candidate.currency == expected_line["currency"]
    assert candidate.source_document_type == DocumentType.COMMERCIAL_INVOICE
    assert candidate.provenance
    assert candidate.provenance[0].source_document == "commercial_invoice.pdf"
    assert candidate.provenance[0].table_id
    assert "1,100.00/MT" in candidate.provenance[0].excerpt

    assert bundle.declaration_facts.invoice.goods_value is not None
    assert bundle.declaration_facts.invoice.goods_value.value == expected_invoice["goods_value"]
    assert bundle.declaration_facts.invoice.total_amount is not None
    assert bundle.declaration_facts.invoice.total_amount.value == expected_invoice["total_amount"]
    assert bundle.declaration_facts.incoterms.incoterm is not None
    assert bundle.declaration_facts.incoterms.incoterm.value == expected_invoice["incoterm"]
    assert bundle.declaration_facts.incoterms.named_place is not None
    assert str(expected_invoice["incoterm_named_place"]) in str(
        bundle.declaration_facts.incoterms.named_place.value
    )


def test_commercial_invoice_metric_ton_decimal_quantity_matches_audited_value() -> None:
    """The audited commercial invoice quantity should stay 23.375 MT."""

    document = document_by_filename("commercial_invoice.pdf")
    expected_line = document["expected_goods_line"]
    assert isinstance(expected_line, dict)

    bundle = DocumentReconciler().reconcile_text(
        full_text(document),
        filename="commercial_invoice.pdf",
        source_type="synthetic_ocr_layout",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert len(bundle.goods_candidates) == 1
    assert bundle.goods_candidates[0].quantity == pytest.approx(
        float(expected_line["quantity"])
    )


def test_commercial_invoice_incoterm_named_place_is_cleaned() -> None:
    """The audited commercial invoice named place should normalize to Sofia."""

    document = document_by_filename("commercial_invoice.pdf")
    expected_invoice = document["expected_invoice"]
    assert isinstance(expected_invoice, dict)

    bundle = DocumentReconciler().reconcile_text(
        full_text(document),
        filename="commercial_invoice.pdf",
        source_type="synthetic_ocr_layout",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert bundle.declaration_facts.incoterms.named_place is not None
    assert bundle.declaration_facts.incoterms.named_place.value == expected_invoice[
        "incoterm_named_place"
    ]


@pytest.mark.parametrize("filename", ["A_TR.pdf", "A_TR_DE.pdf"])
def test_atr_origin_evidence_stays_atr_not_eur1_or_generic(filename: str) -> None:
    """A.TR extraction should preserve the movement-certificate subtype."""

    document = document_by_filename(filename)
    expected_proof_type = str(document["expected_origin_proof_type"])

    bundle = DocumentReconciler().reconcile_text(
        full_text(document),
        filename=filename,
        source_type="synthetic_ocr_layout",
        document_type_override=DocumentType.ATR_MOVEMENT_CERTIFICATE,
    )

    assert bundle.origin_evidence.proof_type is not None
    assert bundle.origin_evidence.proof_type.value == expected_proof_type
    context = bundle.origin_supporting_context()
    certificates = context.get("origin_certificates")
    assert isinstance(certificates, list)
    assert certificates[0]["cert_type"] == expected_proof_type
    assert certificates[0]["cert_type"] not in {"EUR.1", "proof_of_origin", "certificate_of_origin"}
    assert certificates[0]["legal_function"] == "movement/free-circulation/customs-union evidence"
    assert "Proof of origin: A.TR" not in context.get("origin_evidence", [])
    assert "Movement/free-circulation evidence: A.TR" in context.get("origin_evidence", [])
