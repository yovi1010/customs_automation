"""UI regression tests for OCR routing quality metadata."""

from __future__ import annotations

import re

from fasthtml.common import to_xml

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import DetectedDocumentsPanel, DocumentEvidencePanel
from customs_assistant.batch.document_intelligence import (
    DocumentBundle,
    DocumentReconciler,
    DocumentRecord,
    DocumentRole,
    DocumentTriageGroup,
    DocumentTriageResult,
    DocumentType,
    DocumentValidationIssue,
    DocumentValidationReport,
    DocumentValidationSeverity,
    DocumentValidationStatus,
    FieldVerificationResult,
    FieldVerificationVerdict,
)
from customs_assistant.batch.document_intelligence.segments import (
    build_document_page_segments,
    document_inputs_from_page_segments,
)
from customs_assistant.batch.ocr_quality import (
    OcrPageImageMetadata,
    OcrPageQualityIssue,
    OcrPageResult,
    detect_page_quality_issues,
)
from customs_assistant.core.models import EvidenceConflict


def test_detected_document_cards_show_page_routing_and_quality_metadata() -> None:
    """Segment cards should surface user-facing quality without provider noise."""

    set_lang("en")
    triage = DocumentTriageResult(
        filename="bundle.pdf",
        groups=[
            DocumentTriageGroup(
                filename="bundle.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                confidence=0.92,
                page_range=[1],
                evidence_snippets=["Commercial invoice INV-1"],
                needs_human_review=False,
            ),
            DocumentTriageGroup(
                filename="bundle.pdf",
                document_type=DocumentType.FREIGHT_INVOICE,
                role=DocumentRole.SUPPORTING_TRANSPORT,
                confidence=0.74,
                page_range=[2],
                evidence_snippets=["Freight invoice total"],
                needs_human_review=True,
            ),
        ],
    )
    page_results = [
        OcrPageResult(page_number=1, source="embedded_text", text="Commercial invoice INV-1"),
        OcrPageResult(
            page_number=2,
            source="mistral_ocr",
            text="Freight invoice total",
            quality_score=0.41,
            issues=[OcrPageQualityIssue.LOW_CONTRAST],
        ),
    ]

    html = to_xml(
        DetectedDocumentsPanel(
            ocr_text="Commercial invoice INV-1\fFreight invoice total",
            filename="bundle.pdf",
            file_id=42,
            triage_result=triage,
            page_results=page_results,
        )
    )

    assert "vibe-segment-card-list" in html
    assert "vibe-segment-card-body" in html
    assert "vibe-segment-footer" in html
    assert "vibe-segment-footer-fields" in html
    assert "vibe-segment-page-link" in html
    assert "Mistral Ocr" not in html
    assert "1 quality" not in html
    assert "Detected name" not in html
    assert "Commercial invoice · Primary" not in html
    assert "Scan quality: low" not in html
    assert "OCR quality" not in html
    assert "Page 2: Low contrast" in html
    assert "vibe-segment-quality-warning" in html
    assert "vibe-warning-chip" not in html
    assert "Low contrastPage" not in html
    assert "low contrastPage" not in html
    assert "vibe-segment-actions-label" not in html


def test_landscape_bill_of_lading_metadata_rotation_is_not_noisy() -> None:
    """Legitimate landscape B/L PDF rotation metadata should not render as skew."""

    set_lang("en")
    triage = DocumentTriageResult(
        filename="bill_of_lading.pdf",
        groups=[
            DocumentTriageGroup(
                filename="bill_of_lading.pdf",
                document_type=DocumentType.BILL_OF_LADING,
                role=DocumentRole.SUPPORTING_TRANSPORT,
                confidence=0.91,
                page_range=[1],
                evidence_snippets=["OCEAN BILL OF LADING"],
                needs_human_review=False,
            )
        ],
    )
    page_result = OcrPageResult(
        page_number=1,
        source="embedded_text",
        text="OCEAN BILL OF LADING\nB/L No: BL-SAFE-001",
        quality_score=0.94,
        image_metadata=OcrPageImageMetadata(
            width=1600,
            height=900,
            rotation_degrees=90,
            contrast_stddev=45.0,
        ),
    )
    quality_report = detect_page_quality_issues(page_result=page_result)
    reviewed_page = page_result.model_copy(
        update={
            "issues": quality_report.issues,
            "quality_score": quality_report.quality_score or page_result.quality_score,
        }
    )

    html = to_xml(
        DetectedDocumentsPanel(
            ocr_text=page_result.text,
            filename="bill_of_lading.pdf",
            file_id=42,
            triage_result=triage,
            page_results=[reviewed_page],
        )
    )

    assert "Document appears skewed" not in html
    assert "possible rotation" not in html.casefold()
    assert "OCR quality" not in html


def test_ignored_detected_document_card_is_dimmed_but_classification_actionable() -> None:
    """Ignored segment cards should remain editable so reviewers can recover them."""

    set_lang("en")
    triage = DocumentTriageResult(
        filename="bundle.pdf",
        groups=[
            DocumentTriageGroup(
                filename="bundle.pdf",
                document_type=DocumentType.OTHER,
                role=DocumentRole.IGNORE,
                confidence=0.36,
                page_range=[3],
                evidence_snippets=["Unclassified page"],
                needs_human_review=True,
            )
        ],
    )

    html = to_xml(
        DetectedDocumentsPanel(
            ocr_text="Unclassified page",
            filename="bundle.pdf",
            file_id=42,
            triage_result=triage,
        )
    )

    assert 'class="vibe-segment-row ignored"' in html
    assert 'name="field_segment_1_document_type"' in html
    type_select = re.search(
        r'<select(?=[^>]*name="field_segment_1_document_type")[^>]*>',
        html,
    )
    role_select = re.search(
        r'<select(?=[^>]*name="field_segment_1_role")[^>]*>',
        html,
    )
    assert type_select is not None
    assert role_select is not None
    assert "disabled" not in type_select.group(0)
    assert "disabled" not in role_select.group(0)
    assert ">Ignore</option>" in html


def test_detected_document_cards_use_bulgarian_review_copy() -> None:
    """Bulgarian review surfaces should not leak English table chrome."""

    set_lang("bg")
    triage = DocumentTriageResult(
        filename="bundle.pdf",
        groups=[
            DocumentTriageGroup(
                filename="bundle.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                confidence=0.92,
                page_range=[1],
                evidence_snippets=["Commercial invoice INV-1"],
                needs_human_review=False,
            )
        ],
    )

    html = to_xml(
        DetectedDocumentsPanel(
            ocr_text="Commercial invoice INV-1",
            filename="bundle.pdf",
            file_id=42,
            triage_result=triage,
        )
    )

    assert "Разпознати документи" in html
    assert "1 сегмент" in html
    assert "Стр. 1" in html
    assert "Тип" in html
    assert "Роля" in html
    assert "Включи" in html
    assert re.search(
        r'<input(?=[^>]*name="field_segment_1_primary")(?=[^>]*type="hidden")[^>]*>',
        html,
    )
    assert "Detected documents" not in html
    assert "TYPE" not in html
    assert "Include" not in html
    assert "ACTIONS" not in html
    set_lang("en")


def test_document_evidence_panel_renders_segment_scoped_detail_panels() -> None:
    """Each detected segment should own the extracted fields shown below the cards."""

    set_lang("en")
    triage = DocumentTriageResult(
        filename="bundle.pdf",
        groups=[
            DocumentTriageGroup(
                filename="bundle.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                confidence=0.92,
                page_range=[1],
                evidence_snippets=["Commercial invoice CI-100"],
                needs_human_review=False,
            ),
            DocumentTriageGroup(
                filename="bundle.pdf",
                document_type=DocumentType.FREIGHT_INVOICE,
                role=DocumentRole.SUPPORTING_TRANSPORT,
                confidence=0.90,
                page_range=[2],
                evidence_snippets=["Freight invoice FR-200"],
                needs_human_review=True,
            ),
        ],
    )
    page_results = [
        OcrPageResult(
            page_number=1,
            source="embedded_text",
            text=(
                "COMMERCIAL INVOICE\n"
                "Invoice Number: CI-100\n"
                "Seller: Acme Foods\n"
                "Buyer: Beta Market\n"
                "Item tomatoes 10 kg 25.00 EUR\n"
                "Invoice Total 25.00 EUR"
            ),
        ),
        OcrPageResult(
            page_number=2,
            source="mistral_ocr",
            text=(
                "FREIGHT INVOICE\n"
                "Invoice Number: FR-200\n"
                "Carrier: Fast Truck\n"
                "Route from Antalya to Svilengrad\n"
                "Freight 15.00 EUR"
            ),
        ),
    ]

    segments = build_document_page_segments(
        file_id=42,
        filename="bundle.pdf",
        full_text="\f".join(page.text for page in page_results),
        page_texts=[page.text for page in page_results],
        page_results=page_results,
        triage_result=triage,
    )
    authoritative_bundle = DocumentReconciler().reconcile_documents(
        document_inputs_from_page_segments(segments)
    )
    html = to_xml(
        DocumentEvidencePanel(
            "\f".join(page.text for page in page_results),
            filename="bundle.pdf",
            file_id=42,
            evidence_bundle=authoritative_bundle,
            triage_result=triage,
            page_results=page_results,
        )
    )

    assert html.count('data-segment-detail-panel="true"') == 2
    assert "CI-100" in html
    assert "FR-200" in html
    assert "vibe-segment-detail-panel active" in html
    assert "disabled" in html
    assert "hidden" in html
    assert 'data-segment-page-summary="true"' not in html




def test_document_exception_cards_localize_backend_keys_and_sanitize_logs() -> None:
    """Exceptions should render as readable localized cards, not debug grids."""

    from app.pages.batch.fasthtml_routes import (
        _field_verification_field_label,
        _field_verification_review_row,
    )

    set_lang("bg")
    html = to_xml(
        _field_verification_review_row(
            FieldVerificationResult(
                field_key="origin.proof_type",
                verdict=FieldVerificationVerdict.DISPUTED,
                reason="Field verification disputed for party.buyer against source values",
                needs_human_review=True,
                evidence_excerpt="Field verification disputed for party.buyer",
            )
        )
    )

    assert "flex flex-col gap-2 p-3 mb-3 border border-slate-200 rounded-md bg-white" in html
    assert "vibe-field-verification-header" in html
    assert "Тип доказателство за произход" in html
    assert "Данните в това поле се разминават с други документи. Моля, проверете." in html
    assert "Field verification disputed" not in html
    assert "vibe-verification-state" in html
    assert re.search(
        r'<div class="[^"]*vibe-field-verification-header[^"]*">.*?'
        r'<strong>Тип доказателство за произход</strong>.*?'
        r'<div class="vibe-material-field-state-wrap">\s*<select.*?</select>\s*</div>\s*</div>',
        html,
        re.DOTALL,
    )
    assert (
        'aria-label="Състояние за преглед на Тип доказателство за произход"' in html
    )
    assert "origin.proof_type review state" not in html
    assert _field_verification_field_label("party.exporter") == "Износител"
    assert _field_verification_field_label("Party / Consignee") == "Получател"
    assert (
        _field_verification_field_label("Origin / Proof Type")
        == "Тип доказателство за произход"
    )


def test_confidence_label_accepts_ratios_and_percent_values() -> None:
    """Material-field confidence should always be formatted as percentage copy."""

    from app.pages.batch.fasthtml_routes import _confidence_label

    assert _confidence_label(0.86) == "86%"
    assert _confidence_label(86) == "86%"
    assert _confidence_label("75%") == "75%"


def test_material_field_metadata_aligns_percentage_and_styled_review_select() -> None:
    """Confidence metadata and review controls should share one aligned row."""

    from app.pages.batch.fasthtml_routes import _material_field_review_metadata

    set_lang("en")
    html = to_xml(
        _material_field_review_metadata(
            field_key="party.seller",
            confidence=0.86,
            source_excerpt="Synthetic seller evidence",
        )
    )

    assert 'class="flex items-center justify-between mt-1 vibe-material-field-review"' in html
    assert ">86%</span>" in html
    assert 'aria-label="Seller review state"' in html
    assert (
        "bg-white border border-slate-300 text-slate-700 text-sm rounded-md "
        "focus:ring-2 focus:ring-blue-500 focus:border-blue-500 py-1.5 px-2"
        in html
    )


def test_conflict_state_does_not_color_the_document_review_panel() -> None:
    """Document conflicts should affect the badge, not the whole panel surface."""

    bundle = DocumentBundle(
        conflicts=[
            EvidenceConflict(
                field_key="party.buyer",
                values=["Synthetic buyer A", "Synthetic buyer B"],
                explanation="Synthetic conflict",
            )
        ]
    )

    html = to_xml(
        DocumentEvidencePanel(
            "COMMERCIAL INVOICE\nSynthetic buyer data",
            filename="synthetic.pdf",
            evidence_bundle=bundle,
        )
    )

    assert 'class="vibe-doc-evidence-card"' in html
    assert "vibe-doc-evidence-card danger" not in html
    assert "vibe-doc-evidence-badge danger" in html

def test_document_evidence_panel_renders_validation_summary() -> None:
    """Blocked validation should return inside the existing evidence panel."""

    set_lang("en")
    report = DocumentValidationReport(
        status=DocumentValidationStatus.BLOCKED,
        issues=[
            DocumentValidationIssue(
                issue_id="missing_primary_goods_invoice",
                severity=DocumentValidationSeverity.BLOCKING,
                field_key="document.primary_goods_document",
                message="No confirmed seller-to-buyer goods commercial invoice is selected.",
                suggested_action="Mark exactly one goods commercial invoice segment as primary.",
            )
        ],
        blocking_issue_count=1,
        review_issue_count=0,
        can_process=False,
        requires_primary_invoice_confirmation=True,
    )

    html = to_xml(
        DocumentEvidencePanel(
            "FREIGHT INVOICE\nTransport service only",
            filename="freight.pdf",
            file_id=7,
            evidence_bundle=DocumentBundle(),
            validation_report=report,
        )
    )

    assert "Validation blocked" in html
    assert "No confirmed seller-to-buyer goods commercial invoice is selected." in html
    assert "Suggested action: Mark exactly one goods commercial invoice segment as primary." in html
    assert "vibe-validation-summary" in html


def test_document_evidence_panel_renders_multiple_validation_evidence_items() -> None:
    """Multiple-primary blockers should name the selected invoice segments."""

    set_lang("en")
    report = DocumentValidationReport(
        status=DocumentValidationStatus.BLOCKED,
        issues=[
            DocumentValidationIssue(
                issue_id="multiple_primary_goods_invoices",
                severity=DocumentValidationSeverity.BLOCKING,
                field_key="document.primary_goods_document",
                message="Multiple primary commercial invoice segments are selected.",
                evidence_snippets=[
                    "commercial_invoice.pdf#pages=1",
                    "A_TR.pdf#pages=1",
                ],
                suggested_action="Keep one primary invoice and set the others to supporting or ignore.",
            )
        ],
        blocking_issue_count=1,
        review_issue_count=0,
        can_process=False,
        requires_primary_invoice_confirmation=True,
    )

    html = to_xml(
        DocumentEvidencePanel(
            "COMMERCIAL INVOICE\nA.TR CERTIFICATE",
            filename="packet.pdf",
            file_id=7,
            evidence_bundle=DocumentBundle(),
            validation_report=report,
        )
    )

    assert "Multiple primary commercial invoices are selected." in html
    assert "Evidence: commercial_invoice.pdf | A_TR.pdf" in html
    assert "#pages=1" not in html
    assert (
        "Suggested action: Keep one primary invoice and set the others to supporting or ignore."
        in html
    )


def test_validation_summary_filters_redundant_approved_ocr_warnings() -> None:
    """Post-OCR validation should hide OCR quality/routing noise and keep logic issues."""

    set_lang("bg")
    report = DocumentValidationReport(
        status=DocumentValidationStatus.BLOCKED,
        issues=[
            DocumentValidationIssue(
                issue_id="ocr_routing_review:commercial_invoice.pdf#pages=1",
                severity=DocumentValidationSeverity.REVIEW_REQUIRED,
                field_key="ocr.routing",
                document="commercial_invoice.pdf#pages=1",
                page_range=[1],
                message="This segment uses scanned, mixed, or manual OCR routing and needs reviewer confirmation.",
                evidence_snippets=["mistral_ocr"],
                suggested_action="Review the PDF page and extracted text for this segment.",
            ),
            DocumentValidationIssue(
                issue_id="ocr_quality:commercial_invoice.pdf#pages=1:1",
                severity=DocumentValidationSeverity.REVIEW_REQUIRED,
                field_key="ocr.quality",
                document="commercial_invoice.pdf#pages=1",
                page_range=[1],
                message="Page 1: low contrast",
                evidence_snippets=["low text density"],
                suggested_action="Confirm or correct the OCR text before processing.",
            ),
            DocumentValidationIssue(
                issue_id="multiple_primary_goods_invoices",
                severity=DocumentValidationSeverity.BLOCKING,
                field_key="document.primary_goods_document",
                message="Multiple primary commercial invoice segments are selected.",
                evidence_snippets=[
                    "commercial_invoice.pdf#pages=1",
                    "e_faktura.pdf#pages=1",
                ],
                suggested_action="Keep one primary invoice and set the others to supporting or ignore.",
            ),
        ],
        blocking_issue_count=1,
        review_issue_count=2,
        can_process=False,
    )

    html = to_xml(
        DocumentEvidencePanel(
            "COMMERCIAL INVOICE\nPACKING LIST",
            filename="packet.pdf",
            file_id=7,
            evidence_bundle=DocumentBundle(),
            validation_report=report,
        )
    )

    assert "Избрани са няколко основни търговски фактури." in html
    assert "Доказателства: commercial_invoice.pdf | e_faktura.pdf" in html
    assert "Оставете една основна фактура" in html
    assert "mistral_ocr" not in html
    assert "ocr.routing" not in html
    assert "ocr.quality" not in html
    assert "low contrast" not in html
    assert "low text density" not in html
    assert "#pages=1" not in html
    assert "document.primary_goods_document" not in html


def test_document_quality_warnings_render_as_separate_compact_items() -> None:
    """Document warnings should not concatenate page-level OCR quality messages."""

    set_lang("en")
    bundle = DocumentBundle(
        documents=[
            DocumentRecord(
                filename="commercial_invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                confidence=0.92,
                quality_warnings=[
                    "Page 1: low text densityPage 1: low contrast",
                    "table_fragmented",
                    "Page 1: deskewed:-1.02",
                ],
            )
        ],
        primary_goods_document="commercial_invoice.pdf",
    )

    html = to_xml(
        DocumentEvidencePanel(
            "COMMERCIAL INVOICE\nTOTAL EUR 25,712.50",
            filename="commercial_invoice.pdf",
            evidence_bundle=bundle,
        )
    )

    assert "Page 1: low text densityPage 1: low contrast" not in html
    assert "Page 1: Low text density" in html
    assert "Page 1: Low contrast" in html
    assert "Low text densityPage" not in html
    assert "Table alignment" in html
    assert "deskewed:-1.02" not in html
    assert "Document appears skewed" in html
    assert "vibe-warning-chip" in html


def test_document_quality_warning_page_prefix_is_localized_in_bulgarian() -> None:
    """OCR warning pills should use the compact Bulgarian page prefix."""

    set_lang("bg")
    bundle = DocumentBundle(
        documents=[
            DocumentRecord(
                filename="packing_list.pdf",
                document_type=DocumentType.PACKING_LIST,
                role=DocumentRole.SUPPORTING_PACKING,
                confidence=0.82,
                quality_warnings=["Page 1: low text density", "Page 1: low contrast"],
            )
        ],
        primary_goods_document="packing_list.pdf",
    )

    html = to_xml(
        DocumentEvidencePanel(
            "PACKING LIST\nTOTAL 18 BIGBAGS",
            filename="packing_list.pdf",
            evidence_bundle=bundle,
        )
    )

    assert "Стр. 1: Ниска плътност на текста" in html
    assert "Стр. 1: Нисък контраст" in html
    assert "Page 1:" not in html
