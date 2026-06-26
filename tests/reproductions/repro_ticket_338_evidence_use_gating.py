"""Reproduce issue #338 legal evidence-use leakage across document families.

Run:
    python tests/reproductions/repro_ticket_338_evidence_use_gating.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from customs_assistant.batch.document_intelligence import (  # noqa: E402
    DocumentEvidenceUse,
    DocumentReconciler,
    DocumentType,
)
from customs_assistant.batch.document_intelligence.models import (  # noqa: E402
    document_evidence_uses,
)
from customs_assistant.batch.origin import build_ocr_fields_from_context  # noqa: E402

CMR_WITH_ATR_REFERENCE = """
CMR INTERNATIONAL CONSIGNMENT NOTE
Sender: Sanitized Exporter Ltd.
Consignee: Sanitized Importer Ltd.
Place of delivery: Sofia, Bulgaria
Sender instructions: WITH ATR
Gross weight: 1,000 KG
"""

COMMERCIAL_INVOICE_WITH_ORIGIN_AND_ATTACHED_ATR = """
COMMERCIAL INVOICE
Invoice No: CI-338
Goods: Synthetic customs fixture goods
Country of Origin: Turkey
Attached documents: WITH ATR
Total amount: 1000 EUR
"""

CERTIFICATE_OF_ORIGIN = """
CERTIFICATE OF ORIGIN
Issued by Sanitized Chamber of Commerce
Country of Origin: Turkey
Goods: Synthetic customs fixture goods
"""


def main() -> None:
    """Run the #338 reproduction assertions."""

    cmr_uses = document_evidence_uses(DocumentType.CMR)
    assert DocumentEvidenceUse.TRANSPORT in cmr_uses
    assert DocumentEvidenceUse.ORIGIN not in cmr_uses

    cmr_bundle = DocumentReconciler().reconcile_text(
        CMR_WITH_ATR_REFERENCE,
        filename="cmr_with_atr.pdf",
        source_type="ocr_verified",
        document_type_override=DocumentType.CMR,
    )
    assert cmr_bundle.origin_evidence.proof_type is None
    assert "origin_certificates" not in cmr_bundle.origin_supporting_context()

    invoice_bundle = DocumentReconciler().reconcile_text(
        COMMERCIAL_INVOICE_WITH_ORIGIN_AND_ATTACHED_ATR,
        filename="invoice_with_attached_atr.pdf",
        source_type="ocr_verified",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    assert invoice_bundle.origin_evidence.proof_type is None
    fields = build_ocr_fields_from_context(
        supporting_context=invoice_bundle.origin_supporting_context()
    )
    assert fields.claimed_origin_country == "TR"
    assert fields.proof_subtype is None

    certificate_bundle = DocumentReconciler().reconcile_text(
        CERTIFICATE_OF_ORIGIN,
        filename="certificate_of_origin.pdf",
        source_type="ocr_verified",
        document_type_override=DocumentType.CERTIFICATE_OF_ORIGIN,
    )
    cert_fields = build_ocr_fields_from_context(
        supporting_context=certificate_bundle.origin_supporting_context()
    )
    assert cert_fields.claimed_origin_country == "TR"
    assert cert_fields.origin_country_evidence
    assert cert_fields.proof_subtype == "Certificate of Origin"

    print("Issue #338 evidence-use gating reproduction passed.")


if __name__ == "__main__":
    main()
