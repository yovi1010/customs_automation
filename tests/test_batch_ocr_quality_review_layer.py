"""QUALITY-001 tests for OCR quality and material-field review confidence."""

from __future__ import annotations

import io

from fasthtml.core import to_xml
from PIL import Image, ImageDraw

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import DetectedDocumentsPanel, DocumentEvidencePanel
from customs_assistant.batch import ocr_quality
from customs_assistant.batch.document_intelligence import (
    DeclarationFact,
    DeclarationFactCategory,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentRecord,
    DocumentRole,
    DocumentTriageGroup,
    DocumentTriageResult,
    DocumentType,
    FieldVerificationBatch,
    FieldVerificationResult,
    FieldVerificationVerdict,
    GoodsLineCandidate,
    SchemaValidationIssue,
)
from customs_assistant.batch.document_intelligence.segments import build_document_page_segments
from customs_assistant.batch.ocr import DocumentExtractor
from customs_assistant.batch.ocr_quality import (
    ImagePreprocessor,
    OcrPageQualityIssue,
    OcrPageResult,
)
from customs_assistant.core.models import EvidenceProvenance


def _low_contrast_landscape_png() -> bytes:
    """Return a synthetic low-contrast landscape scan image."""

    image = Image.new("RGB", (520, 140), "#EEEEEE")
    draw = ImageDraw.Draw(image)
    draw.text((28, 52), "LOW CONTRAST OCR TABLE", fill="#DDDDDD")
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def _invoice_triage_result() -> DocumentTriageResult:
    """Return a one-page commercial invoice triage result."""

    return DocumentTriageResult(
        filename="commercial_invoice.pdf",
        groups=[
            DocumentTriageGroup(
                filename="commercial_invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                confidence=0.9,
                page_range=[1],
                evidence_snippets=["COMMERCIAL INVOICE PAT20240000000118"],
                needs_human_review=False,
            )
        ],
    )


def _quality_page_result() -> OcrPageResult:
    """Return synthetic OCR page metadata with reviewable quality issues."""

    return OcrPageResult(
        page_number=1,
        source="mistral_ocr",
        text=(
            "COMMERCIAL INVOICE\n"
            "Description Quantity Unit Price Amount\n"
            "PE-HDPE PIPE - HOSTALEN CRP100 BLACK 23.375 MT EUR 1,100.00/MT EUR 25,712.50"
        ),
        quality_score=0.38,
        preprocessing_actions=["deskewed:2.1"],
        issues=[
            OcrPageQualityIssue.LOW_CONTRAST,
            OcrPageQualityIssue.TABLE_FRAGMENTED,
        ],
    )


def _anchor(
    key: str,
    excerpt: str,
    *,
    confidence: float,
) -> DeclarationSourceAnchor:
    """Return one synthetic declaration source anchor."""

    return DeclarationSourceAnchor(
        source_document="commercial_invoice.pdf",
        source_type="synthetic_ocr",
        field_path=key,
        excerpt=excerpt,
        page_number=1,
        table_id="table-1",
        confidence=confidence,
    )


def _fact(
    key: str,
    category: DeclarationFactCategory,
    value: object,
    excerpt: str,
    *,
    confidence: float,
) -> DeclarationFact:
    """Return one material declaration fact with OCR provenance."""

    return DeclarationFact(
        key=key,
        category=category,
        value=value,
        label=key,
        confidence=confidence,
        anchors=[_anchor(key, excerpt, confidence=confidence)],
        material=True,
        requires_confirmation=True,
    )


def _quality_review_bundle() -> DocumentBundle:
    """Return a commercial invoice bundle with low-confidence material fields."""

    filename = "commercial_invoice.pdf"
    bundle = DocumentBundle(
        documents=[
            DocumentRecord(
                filename=filename,
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                confidence=0.68,
                page_range=[1],
                quality_warnings=[
                    "Page 1: low contrast",
                    "Page 1: table fragmented",
                ],
                quality_score=0.38,
            )
        ],
        primary_goods_document=filename,
    )
    bundle.declaration_facts.invoice.total_amount = _fact(
        "invoice.total_amount",
        DeclarationFactCategory.INVOICE,
        "EUR 25,712.50",
        "Total EUR 25,712.50",
        confidence=0.42,
    )
    bundle.declaration_facts.invoice.goods_value = _fact(
        "invoice.goods_value",
        DeclarationFactCategory.INVOICE,
        "EUR 25,712.50",
        "Goods value EUR 25,712.50",
        confidence=0.43,
    )
    bundle.goods_candidates.append(
        GoodsLineCandidate(
            description="PE-HDPE PIPE - HOSTALEN CRP100 BLACK",
            value=25712.50,
            currency="EUR",
            quantity=23.375,
            unit="MT",
            source_document_type=DocumentType.COMMERCIAL_INVOICE,
            confidence=0.44,
            requires_confirmation=True,
            provenance=[
                EvidenceProvenance(
                    source_document=filename,
                    source_type="synthetic_ocr",
                    field_path="goods.line_items[1]",
                    excerpt=(
                        "PE-HDPE PIPE - HOSTALEN CRP100 BLACK 23.375 MT "
                        "EUR 1,100.00/MT EUR 25,712.50"
                    ),
                    page_number=1,
                    table_id="table-1",
                    confidence=0.44,
                )
            ],
        )
    )
    return bundle


def _issue_values(report: object) -> set[str]:
    """Return normalized issue values from a future quality report shape."""

    source = report
    if hasattr(report, "issues"):
        source = report.issues
    elif hasattr(report, "quality_issues"):
        source = report.quality_issues
    elif hasattr(report, "warnings"):
        source = report.warnings
    if not isinstance(source, list | tuple | set):
        return {str(source)}
    values = set()
    for issue in source:
        if hasattr(issue, "value"):
            values.add(str(issue.value))
        elif hasattr(issue, "issue"):
            issue_value = issue.issue
            values.add(str(getattr(issue_value, "value", issue_value)))
        elif hasattr(issue, "issue_id"):
            values.add(str(issue.issue_id))
        else:
            values.add(str(issue))
    return values


def test_image_preprocessor_detects_low_contrast_and_possible_rotation() -> None:
    """Synthetic scan metadata should produce page-level quality warnings."""

    result = ImagePreprocessor().preprocess_image(
        _low_contrast_landscape_png(),
        "image/png",
    )

    assert OcrPageQualityIssue.LOW_CONTRAST in result.issues
    assert OcrPageQualityIssue.POSSIBLE_ROTATION in result.issues
    assert result.metadata.contrast_stddev < 35.0
    assert result.metadata.rotation_degrees == 90


def test_page_quality_warnings_carry_into_document_segments() -> None:
    """Page OCR warnings should remain attached to reviewable document segments."""

    page_result = _quality_page_result()
    segments = build_document_page_segments(
        file_id=101,
        filename="commercial_invoice.pdf",
        full_text=page_result.text,
        page_texts=[page_result.text],
        page_results=[page_result],
        triage_result=_invoice_triage_result(),
    )

    assert len(segments) == 1
    assert segments[0].page_source_summary == "ocr"
    assert segments[0].quality_score == 0.38
    assert "Page 1: low contrast" in segments[0].quality_warnings
    assert "Page 1: table fragmented" in segments[0].quality_warnings
    assert "Page 1: deskewed:2.1" in segments[0].quality_warnings
    assert segments[0].needs_human_review is True


def test_quality_planner_flags_table_fragmentation_without_structured_cells() -> None:
    """Table-like OCR text without structured cells should become a review issue."""

    detector = getattr(ocr_quality, "detect_page_quality_issues", None)
    if detector is None:
        detector = getattr(ocr_quality, "assess_page_quality", None)
    assert callable(detector)

    page_result = _quality_page_result()
    layout_page = ocr_quality.OcrPageLayout(
        page_number=1,
        width=1240,
        height=1754,
        source_provider="mistral",
        confidence=0.62,
        tables=[],
        provider_metadata={"markdown_table_detected": True},
    )
    try:
        report = detector(page_result=page_result, layout_page=layout_page)
    except TypeError:
        report = detector(page_result, layout_page)

    assert OcrPageQualityIssue.TABLE_FRAGMENTED.value in _issue_values(report)


def test_verification_ui_does_not_display_page_quality_warnings() -> None:
    """OCR quality state should not create yellow warnings in verification."""

    set_lang("en")
    page_result = _quality_page_result()
    html = to_xml(
        DetectedDocumentsPanel(
            ocr_text=page_result.text,
            filename="commercial_invoice.pdf",
            file_id=101,
            triage_result=_invoice_triage_result(),
            page_results=[page_result],
        )
    ).casefold()

    assert "page 1" not in html
    assert "low contrast" not in html
    assert "table alignment" not in html
    assert "vibe-segment-quality-warning" not in html


def test_material_fields_display_source_confidence_and_provenance() -> None:
    """Material OCR fields should show confidence and exact source provenance."""

    set_lang("en")
    html = to_xml(
        DocumentEvidencePanel(
            (
                "COMMERCIAL INVOICE\n"
                "Total EUR 25,712.50\n"
                "PE-HDPE PIPE - HOSTALEN CRP100 BLACK"
            ),
            filename="commercial_invoice.pdf",
            evidence_bundle=_quality_review_bundle(),
        )
    )

    assert "Total EUR 25,712.50" in html
    assert "table-1" in html
    assert "Field confidence" in html or "Source confidence" in html
    assert "42%" in html or "0.42" in html
    assert "Page 1" in html or 'data-source-page="1"' in html


def test_material_field_review_state_is_implicit_and_preserves_hidden_audit_state() -> None:
    """Summary fields should preserve audit state without per-field dropdown fatigue."""

    set_lang("en")
    html = to_xml(
        DocumentEvidencePanel(
            "COMMERCIAL INVOICE\nTotal EUR 25,712.50",
            filename="commercial_invoice.pdf",
            evidence_bundle=_quality_review_bundle(),
        )
    )

    assert 'data-material-field-state-control="true"' in html
    assert 'type="hidden" name="field_material_' in html
    assert 'data-implicit-review-field="true"' in html
    assert 'data-review-original=' in html
    assert 'class="form-select vibe-doc-summary-select vibe-material-field-state"' not in html
    assert '>Verified<' not in html
    assert '>Corrected<' not in html
    assert '>Unusable<' not in html


def test_terminal_verifier_failure_renders_one_document_blocker() -> None:
    """A verifier outage should render one acknowledgement, not one per field."""

    set_lang("en")
    bundle = _quality_review_bundle()
    message = (
        "Material-field verification could not complete for 2 candidate(s); "
        "review the deterministic OCR values."
    )
    bundle.field_verifications = [
        FieldVerificationBatch(
            filename="commercial_invoice.pdf",
            results=[
                FieldVerificationResult(
                    field_key="invoice.goods_value",
                    verdict=FieldVerificationVerdict.NOT_CHECKED,
                    needs_human_review=True,
                ),
                FieldVerificationResult(
                    field_key="invoice.total_amount",
                    verdict=FieldVerificationVerdict.NOT_CHECKED,
                    needs_human_review=True,
                ),
            ],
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

    html = to_xml(
        DocumentEvidencePanel(
            "COMMERCIAL INVOICE\nTotal EUR 25,712.50",
            filename="commercial_invoice.pdf",
            evidence_bundle=bundle,
        )
    )

    assert html.count('data-verification-blocking="true"') == 1
    assert 'data-verification-field-key="invoice.goods_value"' not in html
    assert 'data-verification-field-key="invoice.total_amount"' not in html


def test_unusable_material_goods_candidate_state_blocks_downstream_item() -> None:
    """Unusable OCR field state should not silently feed goods extraction."""

    items, reviewed = DocumentExtractor()._reviewer_goods_candidate_items(
        "\n".join(
            [
                "GOODS CANDIDATE 1: PE-HDPE PIPE - HOSTALEN CRP100 BLACK",
                "GOODS CANDIDATE 1 VALUE: 25712.50 EUR",
                "MATERIAL GOODS CANDIDATE 1 STATE: unusable",
            ]
        )
    )

    assert reviewed is True
    assert items == []
