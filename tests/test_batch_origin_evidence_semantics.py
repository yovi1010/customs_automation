"""ORIGIN-001 tests for A.TR and origin-country evidence semantics."""

from __future__ import annotations

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import DocumentEvidencePanel
from customs_assistant.batch.document_intelligence import DocumentReconciler, DocumentType
from customs_assistant.batch.origin import (
    build_ocr_fields_from_context,
    map_ocr_to_origin_request,
)

ATR_TEXT = """
A.TR MOVEMENT CERTIFICATE
ATR-2026-001
Exporter: PLASMAR
Consignee: SAIPOL
Country of exportation: Turkiye
Country of destination: Bulgaria
Customs endorsement and stamp area
"""

CERTIFICATE_OF_ORIGIN_TEXT = """
CERTIFICATE OF ORIGIN
Certificate No COO-2026-009
Exporter: PLASMAR
Consignee: SAIPOL
Country of origin: Germany
Issued by Chamber of Commerce
Authority stamp area
"""


def _atr_supporting_context() -> dict[str, object]:
    """Return A.TR context that should only support movement/free circulation."""

    return {
        "origin_certificates": [
            {
                "cert_type": "A.TR",
                "document_type": DocumentType.ATR_MOVEMENT_CERTIFICATE.value,
                "number": "ATR-2026-001",
                "details": (
                    "A.TR movement certificate no ATR-2026-001; country of "
                    "exportation Turkiye; country of destination Bulgaria."
                ),
                "legal_function": "movement/free-circulation/customs-union evidence",
                "citation": "A_TR.pdf page 1",
            }
        ],
        "country_of_dispatch": "Turkiye",
        "destination_country": "Bulgaria",
    }


def _certificate_of_origin_context() -> dict[str, object]:
    """Return Certificate of Origin context with explicit origin country."""

    return {
        "origin_certificates": [
            {
                "cert_type": "Certificate of Origin",
                "document_type": DocumentType.CERTIFICATE_OF_ORIGIN.value,
                "number": "COO-2026-009",
                "country": "Germany",
                "details": "Certificate of Origin states country of origin Germany.",
                "legal_function": "origin-country evidence",
                "citation": "certificat_origin.pdf page 1",
            }
        ],
    }


def _combined_origin_context() -> dict[str, object]:
    """Return A.TR movement evidence plus Certificate of Origin country evidence."""

    return {
        "origin_certificates": [
            *_atr_supporting_context()["origin_certificates"],
            *_certificate_of_origin_context()["origin_certificates"],
        ],
        "country_of_dispatch": "Turkiye",
        "destination_country": "Bulgaria",
    }


def _set1_like_origin_context() -> dict[str, object]:
    """Return COO Germany plus A.TR movement to Turkey."""

    return {
        "origin_certificates": [
            {
                "cert_type": "Certificate of Origin",
                "document_type": DocumentType.CERTIFICATE_OF_ORIGIN.value,
                "number": "COO-SET1-001",
                "country": "Germany",
                "details": "Certificate of Origin states country of origin Germany.",
                "legal_function": "origin-country evidence",
                "citation": "certificat_origin.pdf page 1",
            },
            {
                "cert_type": "A.TR",
                "document_type": DocumentType.ATR_MOVEMENT_CERTIFICATE.value,
                "number": "ATR-SET1-001",
                "details": (
                    "A.TR movement certificate; country of exportation Germany; "
                    "country of destination Turkey."
                ),
                "legal_function": "movement/free-circulation/customs-union evidence",
                "citation": "A_TR.pdf page 1",
            },
        ],
        "country_of_dispatch": "Germany",
        "destination_country": "Turkey",
    }


def test_atr_evidence_only_is_movement_not_origin_country_or_origin_proof() -> None:
    """A.TR alone should not become origin-country or origin-proof evidence."""

    fields = build_ocr_fields_from_context(
        supporting_context=_atr_supporting_context()
    )

    assert fields.claimed_origin_country is None
    assert fields.proof_type_detected is None
    assert fields.proof_subtype == "A.TR"
    assert "movement/free-circulation/customs-union evidence" in str(
        fields.legal_function
    )
    assert fields.movement_evidence
    assert fields.origin_country_evidence == []
    assert any(
        "movement/free-circulation/customs-union evidence" in item
        for item in fields.evidence
    )

    request = map_ocr_to_origin_request(
        fields,
        trade_direction="import",
        hs_code="3901209000",
    )

    assert request.partner_country == ""
    assert request.proof_of_origin_available is False
    assert "proof_or_licence_present" in request.evidence.missing_evidence
    assert not request.evidence.proofs
    assert request.evidence.movement_evidence
    assert request.evidence.movement_evidence[0].evidence_type == "atr"


def test_certificate_of_origin_can_supply_origin_country() -> None:
    """Certificate of Origin should be able to supply the origin country."""

    fields = build_ocr_fields_from_context(
        supporting_context=_certificate_of_origin_context()
    )

    assert fields.claimed_origin_country == "DE"
    assert fields.proof_subtype == "Certificate of Origin"
    assert fields.proof_type_detected is None
    assert fields.origin_country_evidence
    assert any(
        "origin-country evidence" in item for item in fields.origin_country_evidence
    )
    assert any("origin-country evidence" in item for item in fields.evidence)

    request = map_ocr_to_origin_request(
        fields,
        trade_direction="import",
        hs_code="3901209000",
    )

    assert request.partner_country == "DE"
    assert request.proof_of_origin_available is False
    assert request.proof_of_origin_type is None


def test_combined_atr_and_certificate_keep_distinct_legal_functions() -> None:
    """A.TR and COO evidence should retain separate legal functions."""

    fields = build_ocr_fields_from_context(
        supporting_context=_combined_origin_context()
    )

    assert fields.claimed_origin_country == "DE"
    assert fields.proof_type_detected is None
    assert fields.proof_subtype == "A.TR"
    assert fields.movement_evidence
    assert fields.origin_country_evidence
    assert any(
        "A.TR" in item and "movement/free-circulation/customs-union evidence" in item
        for item in fields.evidence
    )
    assert any(
        "Certificate of Origin" in item and "origin-country evidence" in item
        for item in fields.evidence
    )

    request = map_ocr_to_origin_request(
        fields,
        trade_direction="import",
        hs_code="3901209000",
    )

    assert request.partner_country == "DE"
    assert request.proof_of_origin_type is None
    assert request.evidence.movement_evidence


def test_certificate_origin_germany_not_overridden_by_atr_movement_route() -> None:
    """A.TR route countries should not override product origin from COO."""

    fields = build_ocr_fields_from_context(
        supporting_context=_set1_like_origin_context()
    )

    assert fields.claimed_origin_country == "DE"
    assert fields.proof_type_detected is None
    assert fields.movement_evidence
    assert any("A.TR" in item for item in fields.movement_evidence)
    assert all("country Turkey" not in item for item in fields.origin_country_evidence)

    request = map_ocr_to_origin_request(
        fields,
        trade_direction="import",
        hs_code="3901209000",
    )

    assert request.partner_country == "DE"
    assert request.proof_of_origin_type is None


def test_atr_is_not_relabelled_as_eur1_or_certificate_of_origin() -> None:
    """A.TR output must remain A.TR, not EUR.1 or generic origin proof."""

    bundle = DocumentReconciler().reconcile_text(
        ATR_TEXT,
        filename="A_TR.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.ATR_MOVEMENT_CERTIFICATE,
    )

    assert bundle.origin_evidence.proof_type is not None
    assert bundle.origin_evidence.proof_type.value == "A.TR"

    context = bundle.origin_supporting_context()
    certificates = context.get("origin_certificates")
    assert isinstance(certificates, list)
    assert certificates[0]["cert_type"] == "A.TR"

    fields = build_ocr_fields_from_context(supporting_context=context)
    assert fields.proof_subtype == "A.TR"
    assert fields.proof_type_detected is None
    assert fields.proof_subtype not in {
        "EUR.1",
        "certificate_of_origin",
        "Certificate of Origin",
        "proof_of_origin",
    }


def test_origin_review_panels_identify_legal_function_for_atr_and_coo() -> None:
    """Review output should show each origin document's legal function."""

    set_lang("en")
    atr_bundle = DocumentReconciler().reconcile_text(
        ATR_TEXT,
        filename="A_TR.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.ATR_MOVEMENT_CERTIFICATE,
    )
    coo_bundle = DocumentReconciler().reconcile_text(
        CERTIFICATE_OF_ORIGIN_TEXT,
        filename="certificat_origin.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.CERTIFICATE_OF_ORIGIN,
    )

    atr_html = to_xml(
        DocumentEvidencePanel(
            ATR_TEXT,
            filename="A_TR.pdf",
            evidence_bundle=atr_bundle,
        )
    )
    coo_html = to_xml(
        DocumentEvidencePanel(
            CERTIFICATE_OF_ORIGIN_TEXT,
            filename="certificat_origin.pdf",
            evidence_bundle=coo_bundle,
        )
    )

    assert "movement/free-circulation evidence" in atr_html
    assert "not itself country-of-origin proof" in atr_html
    assert "non-preferential origin evidence" in coo_html
    assert "does not prove preferential origin by itself" in coo_html
