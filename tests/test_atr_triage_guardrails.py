# ruff: noqa: RUF001

import pytest

from customs_assistant.batch.document_intelligence import (
    DocumentEvidenceUse,
    DocumentRole,
    DocumentTriageClassifier,
    DocumentTriageDecision,
    DocumentType,
    ExtractionProfile,
)

ENGLISH_TURKISH_ATR_TEXT = """
A.TR Movement Certificate
Dolaşım Belgesi
Exporter: Sanitized Exporter Ltd.
Consignee: Sanitized Importer Ltd.
Box 1 A.TR No ATR-2026-001
Goods description: Synthetic customs fixture goods
"""


GERMAN_ATR_TEXT = """
A.TR
Warenverkehrsbescheinigung
Ausführer: Sanitized Exporter Ltd.
Empfänger: Sanitized Importer Ltd.
Bescheinigung Nr. ATR-DE-2026-001
Ware: Synthetic customs fixture goods
"""


SPLIT_HEADER_ATR_TEXT = """
A.TR
Movement Certificate
Exporter: Sanitized Exporter Ltd.
Consignee: Sanitized Importer Ltd.
Certificate No: ATR-2026-002
Goods description: Synthetic customs fixture goods
"""


DOTTED_ATR_TEXT = """
A.T.R.
Movement Certificate
Exporter: Sanitized Exporter Ltd.
Consignee: Sanitized Importer Ltd.
Certificate No: ATR-2026-003
Goods description: Synthetic customs fixture goods
"""


CERTIFICATE_OF_ORIGIN_TEXT = """
Certificate of Origin
Issued by Sanitized Chamber of Commerce
Issuing authority certifies the non-preferential origin of the goods.
Country of origin: TR
Goods description: Synthetic customs fixture goods
"""


CUSTOMS_DECLARATION_REFERENCING_ATR_TEXT = """
CUSTOMS DECLARATION
MRN 26BG005807H000001
Procedure: 40 00 Release for free circulation
Attached documents: A.TR certificate no ATR-2026-001
Previous document: A.TR reference listed in box 44
Declaration goods item: Synthetic customs fixture goods
"""


CUSTOMS_DECLARATION_REFERENCING_ATR_FORM_TITLE_TEXT = """
CUSTOMS DECLARATION
MRN 26BG005807H000002
Procedure: 40 00 Release for free circulation
Box 44 Attached documents: Dolaşım Belgesi A.TR no ATR-2026-001
Previous document: A.TR movement certificate listed as support only
Declaration goods item: Synthetic customs fixture goods
"""


async def _classify(text: str, *, filename: str) -> DocumentTriageDecision:
    """Classify sanitized OCR text without LLM fallback."""

    classifier = DocumentTriageClassifier(llm_fallback_enabled=False)
    return await classifier.classify_document(text, filename=filename, page_number=1)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("filename", "text"),
    [
        ("A_TR.pdf", ENGLISH_TURKISH_ATR_TEXT),
        ("A_TR_DE.pdf", GERMAN_ATR_TEXT),
        ("A_T_R.pdf", DOTTED_ATR_TEXT),
    ],
)
async def test_atr_forms_with_strong_title_anchors_are_specific_subtype(
    filename: str,
    text: str,
) -> None:
    """A.TR form headers should classify as the A.TR subtype, not generic origin."""

    decision = await _classify(text, filename=filename)

    assert decision.document_type == DocumentType.ATR_MOVEMENT_CERTIFICATE
    assert decision.document_type not in {
        DocumentType.PROOF_OF_ORIGIN,
        DocumentType.CERTIFICATE_OF_ORIGIN,
        DocumentType.UNKNOWN,
    }
    assert decision.role == DocumentRole.SUPPORTING_ORIGIN
    assert decision.recommended_extraction_profile == ExtractionProfile.ORIGIN
    assert decision.legal_function == "movement_free_circulation"
    assert decision.usable_for == [
        DocumentEvidenceUse.MOVEMENT,
        DocumentEvidenceUse.TRANSPORT,
        DocumentEvidenceUse.REVIEW_ONLY,
    ]
    assert DocumentEvidenceUse.ORIGIN not in decision.usable_for
    assert decision.confidence >= 0.85
    assert decision.needs_human_review is False


@pytest.mark.asyncio
async def test_split_atr_header_does_not_fall_back_to_generic_origin() -> None:
    """Split A.TR title lines should still be guarded as A.TR subtype evidence."""

    decision = await _classify(SPLIT_HEADER_ATR_TEXT, filename="A_TR_split_header.pdf")

    assert decision.document_type == DocumentType.ATR_MOVEMENT_CERTIFICATE
    assert decision.document_type not in {
        DocumentType.PROOF_OF_ORIGIN,
        DocumentType.CERTIFICATE_OF_ORIGIN,
        DocumentType.UNKNOWN,
    }
    assert decision.role == DocumentRole.SUPPORTING_ORIGIN
    assert decision.recommended_extraction_profile == ExtractionProfile.ORIGIN


@pytest.mark.asyncio
async def test_sparse_atr_filename_routes_to_movement_certificate() -> None:
    """A standalone A.TR filename is movement/free-circulation evidence."""

    decision = await _classify(
        """
        Certificate
        Exporter: Sanitized Exporter Ltd.
        Consignee: Sanitized Importer Ltd.
        Goods description: Synthetic customs fixture goods
        """,
        filename="A.TR.pdf",
    )

    assert decision.document_type == DocumentType.ATR_MOVEMENT_CERTIFICATE
    assert decision.role == DocumentRole.SUPPORTING_ORIGIN
    assert decision.legal_function == "movement_free_circulation"
    assert DocumentEvidenceUse.ORIGIN not in decision.usable_for


@pytest.mark.asyncio
async def test_certificate_of_origin_stays_distinct_from_atr() -> None:
    """Non-preferential certificate of origin text must not become A.TR."""

    decision = await _classify(
        CERTIFICATE_OF_ORIGIN_TEXT,
        filename="certificat_origin.pdf",
    )

    assert decision.document_type == DocumentType.CERTIFICATE_OF_ORIGIN
    assert decision.document_type != DocumentType.ATR_MOVEMENT_CERTIFICATE
    assert decision.role == DocumentRole.SUPPORTING_ORIGIN
    assert decision.recommended_extraction_profile == ExtractionProfile.ORIGIN
    assert decision.needs_human_review is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case_name", "text"),
    [
        ("plain_atr_attachment_reference", CUSTOMS_DECLARATION_REFERENCING_ATR_TEXT),
        ("atr_form_title_attachment_reference", CUSTOMS_DECLARATION_REFERENCING_ATR_FORM_TITLE_TEXT),
    ],
)
async def test_customs_declaration_reference_noise_does_not_classify_as_atr(
    case_name: str,
    text: str,
) -> None:
    """Declaration pages that only reference A.TR attachments remain declarations."""

    decision = await _classify(text, filename=f"{case_name}.pdf")

    assert decision.document_type == DocumentType.CUSTOMS_DECLARATION
    assert decision.document_type != DocumentType.ATR_MOVEMENT_CERTIFICATE
    assert decision.role == DocumentRole.IGNORE
    assert decision.recommended_extraction_profile == ExtractionProfile.IGNORE
