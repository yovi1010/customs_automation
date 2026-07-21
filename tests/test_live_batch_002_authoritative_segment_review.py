"""Regression coverage for LIVE-BATCH-002 authoritative segmented review."""

from __future__ import annotations

import re
from pathlib import Path

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import (
    DocumentEvidencePanel,
    _project_authoritative_segment_bundle,
)
from customs_assistant.batch.document_intelligence import (
    DocumentBundle,
    DocumentPageSegment,
    DocumentReconciler,
    DocumentRecord,
    DocumentRole,
    DocumentTriageGroup,
    DocumentTriageResult,
    DocumentType,
    FieldVerificationBatch,
    FieldVerificationResult,
    FieldVerificationVerdict,
    SchemaValidationIssue,
)
from customs_assistant.batch.document_intelligence.review_corrections import (
    ReviewFieldCorrection,
    apply_review_corrections,
)
from customs_assistant.batch.ocr_quality import OcrPageResult
from customs_assistant.core.models import (
    ConfirmationRequest,
    EvidenceFact,
    EvidenceProvenance,
)

_FILENAME = "packet.pdf"
_SEGMENT_1 = "packet.pdf#pages=1"
_SEGMENT_2 = "packet.pdf#pages=2"


def _provenance(source_document: str, page_number: int, excerpt: str) -> EvidenceProvenance:
    """Return one synthetic source anchor."""

    return EvidenceProvenance(
        source_document=source_document,
        source_type="synthetic_ocr",
        field_path="party.buyer",
        excerpt=excerpt,
        page_number=page_number,
        confidence=0.98,
    )


def _authoritative_bundle() -> DocumentBundle:
    """Return an enriched two-segment bundle with verifier state."""

    bundle = DocumentBundle(
        bundle_id="authoritative-live-batch-002-v1",
        documents=[
            DocumentRecord(
                document_id="document-page-1",
                filename=_SEGMENT_1,
                parent_filename=_FILENAME,
                source_file_id=41,
                segment_id="file-41-pages-1",
                page_range=[1],
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
            ),
            DocumentRecord(
                document_id="document-page-2",
                filename=_SEGMENT_2,
                parent_filename=_FILENAME,
                source_file_id=41,
                segment_id="file-41-pages-2",
                page_range=[2],
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.SUPPORTING_GOODS_DETAIL,
            ),
        ],
        primary_goods_document=_SEGMENT_1,
        field_verifications=[
            FieldVerificationBatch(
                document_id="document-page-1",
                filename=_SEGMENT_1,
                results=[
                    FieldVerificationResult(
                        field_key="party.buyer",
                        deterministic_value="WRONG BUYER LTD",
                        verifier_value="CORRECT BUYER AD",
                        verdict=FieldVerificationVerdict.DISPUTED,
                        evidence_excerpt="Buyer: CORRECT BUYER AD",
                        reason="The deterministic buyer is the seller.",
                        confidence=0.99,
                        needs_human_review=True,
                        source_document=_SEGMENT_1,
                        page_range=[1],
                        source_provenance=[_provenance(_SEGMENT_1, 1, "Buyer: CORRECT BUYER AD")],
                    )
                ],
            ),
            FieldVerificationBatch(
                document_id="document-page-2",
                filename=_SEGMENT_2,
                results=[
                    FieldVerificationResult(
                        field_key="invoice.total_amount",
                        deterministic_value="1250.00 EUR",
                        verdict=FieldVerificationVerdict.NOT_CHECKED,
                        reason="Provider response could not be validated.",
                        needs_human_review=True,
                        source_document=_SEGMENT_2,
                        page_range=[2],
                        source_provenance=[_provenance(_SEGMENT_2, 2, "Total 1250.00 EUR")],
                    )
                ],
            ),
        ],
        confirmation_requests=[
            ConfirmationRequest(
                confirmation_id="confirm-buyer-page-1",
                field_key="party.buyer",
                proposed_value="CORRECT BUYER AD",
                question="Confirm the buyer printed on page 1.",
                evidence=[
                    EvidenceFact(
                        key="party.buyer",
                        value="CORRECT BUYER AD",
                        provenance=[_provenance(_SEGMENT_1, 1, "Buyer: CORRECT BUYER AD")],
                    )
                ],
                required=True,
            )
        ],
    )
    result = apply_review_corrections(
        bundle,
        [
            ReviewFieldCorrection(
                field_key="party.buyer",
                corrected_value="REVIEWED BUYER AD",
                reviewer_id="reviewer-1",
                source_document=_SEGMENT_1,
                page_range=[1],
                correction_id="correction-1",
            )
        ],
    )
    assert result.applied_corrections[0].correction_id == "correction-1"
    assert result.validation_report is not None
    return result.updated_bundle


def _segment(page: int) -> DocumentPageSegment:
    """Return one reviewer-visible segment matching the authoritative bundle."""

    return DocumentPageSegment(
        segment_id=f"file-41-pages-{page}",
        source_file_id=41,
        parent_filename=_FILENAME,
        filename=f"{_FILENAME}#pages={page}",
        text=f"COMMERCIAL INVOICE PAGE {page}",
        page_range=[page],
        document_type=DocumentType.COMMERCIAL_INVOICE,
        role=(DocumentRole.PRIMARY_GOODS_INVOICE if page == 1 else DocumentRole.SUPPORTING_GOODS_DETAIL),
        confidence=0.95,
        is_primary=page == 1,
    )


def _segment_html(html: str, segment_id: str) -> str:
    """Return one rendered segment fieldset."""

    match = re.search(
        rf"<fieldset[^>]*data-segment-id=\"{re.escape(segment_id)}\"[^>]*>(.*?)</fieldset>",
        html,
        flags=re.DOTALL,
    )
    assert match is not None
    return match.group(1)


def test_projection_preserves_only_authoritative_segment_review_state() -> None:
    """Projection must retain enriched state without re-running reconciliation."""

    bundle = _authoritative_bundle()

    page_1 = _project_authoritative_segment_bundle(bundle, _segment(1))
    page_2 = _project_authoritative_segment_bundle(bundle, _segment(2))

    assert page_1.bundle_id == bundle.bundle_id
    assert page_1.documents[0].document_id == "document-page-1"
    assert page_1.declaration_facts.parties.buyer is not None
    assert page_1.declaration_facts.parties.buyer.value == "REVIEWED BUYER AD"
    assert page_1.declaration_facts.parties.buyer.anchors[0].source_type == "reviewer_correction"
    assert page_1.field_verifications[0].results[0].verdict is FieldVerificationVerdict.DISPUTED
    assert page_1.confirmation_requests[0].confirmation_id == "confirm-buyer-page-1"

    assert page_2.documents[0].document_id == "document-page-2"
    assert page_2.declaration_facts.parties.buyer is None
    assert page_2.confirmation_requests == []
    assert page_2.field_verifications[0].results[0].verdict is FieldVerificationVerdict.NOT_CHECKED
    assert len(bundle.documents) == 2
    assert len(bundle.field_verifications) == 2


def test_single_segment_panel_keeps_parent_scoped_deterministic_invoice_data() -> None:
    """A one-segment review must not discard parent-PDF facts without page IDs."""

    set_lang("en")
    ocr_text = """
    COMMERCIAL INVOICE
    INVOICE NO.: INV-SINGLE-001
    DATE: AUG.10,2020
    <table>
      <tr><th>DESCRIPTION OF GOODS</th><th>QUANTITY</th><th>UNIT PRICE</th><th>AMOUNT</th></tr>
      <tr><td rowspan="2">PHOSPHORIC ACID 85% FOOD GRADE</td><td>13.3MT/380DRUMS</td><td>USD810/MT</td><td>USD 10,773.00</td></tr>
      <tr><td>39.6MT/24 IBC DRUMS</td><td>USD785/MT</td><td>USD 31,086.00</td></tr>
      <tr><td>TOTAL</td><td>52.9MT/404 DRUMS</td><td></td><td>USD 41,859.00</td></tr>
    </table>
    """
    bundle = DocumentReconciler(parallel_enabled=False).reconcile_text(
        ocr_text,
        filename=_FILENAME,
        source_type="mistral_ocr",
    )
    assert len(bundle.goods_candidates) == 2
    assert all(
        provenance.page_number is None
        for candidate in bundle.goods_candidates
        for provenance in candidate.provenance
    )
    triage = DocumentTriageResult(
        filename=_FILENAME,
        groups=[
            DocumentTriageGroup(
                filename=_FILENAME,
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                confidence=0.95,
                page_range=[1],
            )
        ],
    )

    html = to_xml(
        DocumentEvidencePanel(
            ocr_text,
            filename=_FILENAME,
            file_id=41,
            evidence_bundle=bundle,
            triage_result=triage,
            page_results=[
                OcrPageResult(
                    page_number=1,
                    source="mistral_ocr",
                    text=ocr_text,
                )
            ],
        )
    )
    segment_html = _segment_html(html, "file-41-pages-1")

    assert segment_html.count('data-goods-candidate-item="true"') == 2
    assert 'value="INV-SINGLE-001"' in segment_html
    assert "USD 41,859.00" in segment_html


def test_segmented_panel_renders_disputed_and_not_checked_states_without_false_clean_copy() -> None:
    """Known verifier uncertainty must be visible on its exact segment."""

    set_lang("en")
    triage = DocumentTriageResult(
        filename=_FILENAME,
        groups=[
            DocumentTriageGroup(
                filename=_FILENAME,
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                confidence=0.95,
                page_range=[1],
            ),
            DocumentTriageGroup(
                filename=_FILENAME,
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.SUPPORTING_GOODS_DETAIL,
                confidence=0.9,
                page_range=[2],
            ),
        ],
    )
    html = to_xml(
        DocumentEvidencePanel(
            "COMMERCIAL INVOICE PAGE 1\nCOMMERCIAL INVOICE PAGE 2",
            filename=_FILENAME,
            file_id=41,
            evidence_bundle=_authoritative_bundle(),
            triage_result=triage,
            page_results=[
                OcrPageResult(page_number=1, source="embedded_text", text="PAGE 1"),
                OcrPageResult(page_number=2, source="embedded_text", text="PAGE 2"),
            ],
        )
    )
    page_1 = _segment_html(html, "file-41-pages-1")
    page_2 = _segment_html(html, "file-41-pages-2")

    assert html.count("data-authoritative-bundle-hash=") == 1
    assert 'data-authoritative-bundle-id="authoritative-live-batch-002-v1"' in html
    assert "REVIEWED BUYER AD" in page_1
    assert "A material extracted field could not be verified against its source." in page_1
    assert "The deterministic buyer is the seller." not in page_1
    assert "Buyer: CORRECT BUYER AD" in page_1
    assert "Confirm the buyer printed on page 1." in page_1
    assert 'data-verification-blocking="true"' in page_1
    assert "REVIEWED BUYER AD" not in page_2
    assert "A material extracted field could not be verified against its source." in page_2
    assert "Provider response could not be validated." not in page_2
    assert "No exceptions detected." not in page_1
    assert "No exceptions detected." not in page_2


def test_unscoped_terminal_verifier_issue_renders_on_only_one_segment() -> None:
    """A parent-scoped verifier outage must not require one action per segment."""

    set_lang("en")
    bundle = _authoritative_bundle()
    bundle.documents[0].document_id = "parent-document"
    bundle.documents[1].document_id = "parent-document"
    message = (
        "Material-field verification could not complete for 2 candidate(s); "
        "review the deterministic OCR values."
    )
    bundle.field_verifications = [
        FieldVerificationBatch(
            document_id="parent-document",
            filename=_FILENAME,
            results=[],
            review_issues=[
                SchemaValidationIssue(
                    field_key="document.material_field_verification",
                    message=message,
                    severity="review_required",
                )
            ],
        )
    ]
    bundle.missing_information.append(message)
    triage = DocumentTriageResult(
        filename=_FILENAME,
        groups=[
            DocumentTriageGroup(
                filename=_FILENAME,
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                confidence=0.95,
                page_range=[1],
            ),
            DocumentTriageGroup(
                filename=_FILENAME,
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.SUPPORTING_GOODS_DETAIL,
                confidence=0.9,
                page_range=[2],
            ),
        ],
    )

    html = to_xml(
        DocumentEvidencePanel(
            "COMMERCIAL INVOICE PAGE 1\nCOMMERCIAL INVOICE PAGE 2",
            filename=_FILENAME,
            file_id=41,
            evidence_bundle=bundle,
            triage_result=triage,
            page_results=[
                OcrPageResult(page_number=1, source="embedded_text", text="PAGE 1"),
                OcrPageResult(page_number=2, source="embedded_text", text="PAGE 2"),
            ],
        )
    )

    assert html.count('data-verification-blocking="true"') == 1


def test_reviewer_correction_revalidates_and_retains_an_audit_record() -> None:
    """Correction results must include revalidation and source-grounded audit data."""

    bundle = DocumentBundle(
        bundle_id="correction-revalidation",
        documents=[
            DocumentRecord(
                filename=_SEGMENT_1,
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
            )
        ],
        primary_goods_document=_SEGMENT_1,
        missing_information=["buyer", "party.buyer"],
    )

    result = apply_review_corrections(
        bundle,
        [
            ReviewFieldCorrection(
                field_key="party.buyer",
                corrected_value="REVIEWED BUYER AD",
                reviewer_id="reviewer-1",
                source_document=_SEGMENT_1,
                page_range=[1],
                correction_id="correction-revalidation-1",
            )
        ],
    )

    assert result.validation_report is not None
    assert all(issue.field_key != "party.buyer" for issue in result.validation_report.issues)
    assert result.updated_bundle.missing_information == []
    assert result.applied_corrections[0].model_dump() == {
        "field_key": "party.buyer",
        "previous_value": None,
        "corrected_value": "REVIEWED BUYER AD",
        "reviewer_id": "reviewer-1",
        "source_document": _SEGMENT_1,
        "page_range": [1],
        "correction_id": "correction-revalidation-1",
        "removed_missing_information": ["buyer", "party.buyer"],
    }
    buyer = result.updated_bundle.declaration_facts.parties.buyer
    assert buyer is not None
    assert buyer.anchors[0].source_type == "reviewer_correction"


def test_segment_switch_state_is_scoped_and_confirmation_checks_blockers() -> None:
    """Client state must retain each segment and gate unresolved verifier rows."""

    route_source = Path("app/pages/batch/fasthtml_routes.py").read_text(encoding="utf-8")
    main_source = Path("app/main.py").read_text(encoding="utf-8")

    assert "segment_review::' + segmentId + '::' + input.name" in route_source
    assert "window.batchOcrActiveReviewHasBlockers = function()" in route_source
    blocker_check = main_source.index("window.batchOcrActiveReviewHasBlockers()")
    confirmed_mutation = main_source.index("window.markBatchOcrDocumentConfirmed(batchOcrActiveFileId())")
    assert blocker_check < confirmed_mutation
