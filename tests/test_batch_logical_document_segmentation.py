"""TRIAGE-002 regression tests for logical document segmentation."""

from __future__ import annotations

import pytest
from fasthtml.core import to_xml

from app.i18n import set_lang
from app.main import _ReviewRoleStateConflict, _validate_review_role_state
from app.pages.batch.fasthtml_routes import DetectedDocumentsPanel, OcrTextPanel
from customs_assistant.batch.document_intelligence import (
    DocumentRole,
    DocumentTriageClassifier,
    DocumentTriageGroup,
    DocumentTriageResult,
    DocumentType,
)
from customs_assistant.batch.document_intelligence.segments import (
    _segment_reviewer_confirmed,
)
from tests.fixtures.batch_page_segmentation_case import (
    LogicalDocumentFixture,
    SegmentExpectation,
    bill_of_lading_fixture,
    fixture_full_text,
    helper_customs_document_fixture,
    logical_document_fixtures,
)


def _fixture_id(fixture: LogicalDocumentFixture) -> str:
    """Return a stable pytest id for a synthetic segmentation fixture."""

    return fixture["filename"]


def _role_cases() -> list[object]:
    """Return segment role expectations for logical-document fixtures."""

    params: list[object] = []
    for fixture in logical_document_fixtures():
        for segment in fixture["expected_segments"]:
            params.append(
                pytest.param(
                    fixture,
                    tuple(segment["page_range"]),
                    segment["role"],
                    id=f"{fixture['filename']}:{'-'.join(str(page) for page in segment['page_range'])}",
                )
            )
    return params


def _expected_group_shape(
    expected_segments: list[SegmentExpectation],
) -> list[tuple[list[int], DocumentType]]:
    """Return page-range/type tuples for segment grouping assertions."""

    return [
        (segment["page_range"], segment["document_type"])
        for segment in expected_segments
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fixture",
    logical_document_fixtures(),
    ids=_fixture_id,
)
async def test_page_first_triage_groups_logical_document_segments(
    fixture: LogicalDocumentFixture,
) -> None:
    """Synthetic multi-page PDFs should split or group into expected documents."""

    result = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_pages(
        fixture["page_texts"],
        filename=fixture["filename"],
    )

    assert [
        (group.page_range, group.document_type)
        for group in result.groups
    ] == _expected_group_shape(fixture["expected_segments"])


@pytest.mark.asyncio
async def test_bill_of_lading_terms_pages_stay_grouped_and_not_freight_invoice() -> None:
    """B/L terms and continuation pages should not split into freight invoices."""

    fixture = bill_of_lading_fixture()
    result = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_pages(
        fixture["page_texts"],
        filename=fixture["filename"],
    )

    assert len(result.groups) == 1
    assert result.groups[0].document_type == DocumentType.BILL_OF_LADING
    assert result.groups[0].role == DocumentRole.SUPPORTING_TRANSPORT
    assert result.groups[0].page_range == [1, 2, 3]
    assert DocumentType.FREIGHT_INVOICE not in {
        decision.document_type for decision in result.page_decisions
    }


@pytest.mark.asyncio
async def test_repeated_invoice_letterhead_does_not_create_an_extra_document() -> None:
    """Repeated page headers and invoice references stay in one logical segment."""

    pages = [
        "COMMERCIAL INVOICE\nInvoice No: INV-SYN-7\nSeller: Synthetic Export Ltd\nDescription: Polymer resin",
        "COMMERCIAL INVOICE\nInvoice No: INV-SYN-7\nContinuation\nQuantity 10 MT\nComposition: synthetic polymer",
        "COMMERCIAL INVOICE\nInvoice No: INV-SYN-7\nContinuation\nGrade CA-7\nTotal EUR 1200",
    ]

    result = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_pages(
        pages,
        filename="combined-attachments.pdf",
    )

    assert len(result.groups) == 1
    assert result.groups[0].page_range == [1, 2, 3]
    assert result.groups[0].document_type == DocumentType.COMMERCIAL_INVOICE


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fixture", "page_range", "expected_role"),
    _role_cases(),
)
async def test_segment_roles_keep_supporting_documents_out_of_primary_invoice(
    fixture: LogicalDocumentFixture,
    page_range: tuple[int, ...],
    expected_role: DocumentRole,
) -> None:
    """Segment roles should keep support/customs pages out of primary invoice use."""

    result = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_pages(
        fixture["page_texts"],
        filename=fixture["filename"],
    )
    group = next(group for group in result.groups if tuple(group.page_range) == page_range)

    assert group.role == expected_role


@pytest.mark.asyncio
async def test_segment_review_ui_exposes_page_ranges_and_correction_controls() -> None:
    """Detected-document review UI should expose page ranges and correction controls."""

    fixture = helper_customs_document_fixture()
    triage_result = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_pages(
        fixture["page_texts"],
        filename=fixture["filename"],
    )

    set_lang("en")
    html = to_xml(
        DetectedDocumentsPanel(
            ocr_text=fixture_full_text(fixture),
            filename=fixture["filename"],
            file_id=202,
            triage_result=triage_result,
        )
    )

    assert 'data-document-segment-row="true"' in html
    assert 'data-action="jump-page"' in html
    assert 'data-page-range="1"' in html
    assert 'data-page-range="2"' in html
    assert 'data-page-range="3"' in html
    assert 'name="field_segment_1_page_range"' in html
    assert 'name="field_segment_2_page_range"' in html
    assert 'name="field_segment_3_page_range"' in html
    assert 'name="field_segment_1_document_type"' in html
    assert 'name="field_segment_1_role"' in html
    assert 'name="field_segment_1_primary"' in html
    assert 'name="field_segment_1_ignore"' in html
    assert "bi-scissors" in html
    assert "bi-arrows-collapse" in html


def test_three_document_role_state_has_one_canonical_primary_segment() -> None:
    """A primary invoice, certificate, and supporting invoice are unambiguous."""

    files = [
        {"id": 1, "filename": "main-invoice.pdf", "is_primary": True},
        {"id": 2, "filename": "origin.pdf", "is_primary": False},
        {"id": 3, "filename": "supporting-invoice.pdf", "is_primary": False},
    ]
    state = {
        1: _single_segment_role_fields(
            "segment-main",
            document_type="commercial_invoice",
            role="primary_goods_invoice",
        ),
        2: _single_segment_role_fields(
            "segment-origin",
            document_type="certificate_of_origin",
            role="supporting_origin",
        ),
        3: _single_segment_role_fields(
            "segment-supporting",
            document_type="commercial_invoice",
            role="supporting_goods_detail",
        ),
    }

    assert _validate_review_role_state(
        files,
        state,
        require_exactly_one_primary=True,
    ) == 1


def test_explicit_segment_review_confirms_unchanged_detection() -> None:
    """Confirming a document must also confirm its unchanged logical segment."""

    confirmed = _segment_reviewer_confirmed(
        {"field_segment_1_review_confirmed": "true"},
        1,
        detected_type=DocumentType.CMR,
        detected_role=DocumentRole.SUPPORTING_TRANSPORT,
        detected_page_range=[1],
        page_range=[1],
        selected_primary=False,
        ignored=False,
    )

    assert confirmed is True


def test_contradictory_document_and_segment_roles_are_rejected_with_identity() -> None:
    """A crafted stale summary cannot override the canonical segment role."""

    files = [{"id": 7, "filename": "supporting-invoice.pdf", "is_primary": False}]
    fields = _single_segment_role_fields(
        "segment-supporting",
        document_type="commercial_invoice",
        role="supporting_goods_detail",
    )
    fields["field_document_role"] = "primary_goods_invoice"
    state = {7: fields}

    with pytest.raises(_ReviewRoleStateConflict) as caught:
        _validate_review_role_state(
            files,
            state,
            require_exactly_one_primary=False,
        )

    assert caught.value.conflicts == (
        {
            "file_id": 7,
            "segment_id": "segment-supporting",
            "field": "field_document_role",
            "code": "document_segment_role_mismatch",
        },
    )


def test_two_explicit_primary_segments_are_rejected_without_silent_demotion() -> None:
    """The server reports both reviewer-selected primaries instead of guessing."""

    files = [
        {"id": 1, "filename": "main-invoice.pdf", "is_primary": True},
        {"id": 3, "filename": "supporting-invoice.pdf", "is_primary": False},
    ]
    state = {
        1: _single_segment_role_fields(
            "segment-main",
            document_type="commercial_invoice",
            role="primary_goods_invoice",
        ),
        3: _single_segment_role_fields(
            "segment-supporting",
            document_type="commercial_invoice",
            role="primary_goods_invoice",
        ),
    }

    with pytest.raises(_ReviewRoleStateConflict) as caught:
        _validate_review_role_state(
            files,
            state,
            require_exactly_one_primary=True,
        )

    assert {
        (conflict["file_id"], conflict["segment_id"], conflict["code"])
        for conflict in caught.value.conflicts
    } == {
        (1, "segment-main", "multiple_primary_segments"),
        (3, "segment-supporting", "multiple_primary_segments"),
    }


def test_missing_primary_conflict_points_to_the_uploaded_primary_document() -> None:
    """A missing reviewed role should send the reviewer to the selected invoice."""

    files = [
        {"id": 1, "filename": "main-invoice.pdf", "is_primary": True},
        {"id": 2, "filename": "origin.pdf", "is_primary": False},
    ]
    state = {
        2: _single_segment_role_fields(
            "segment-origin",
            document_type="certificate_of_origin",
            role="supporting_origin",
        ),
    }

    with pytest.raises(_ReviewRoleStateConflict) as caught:
        _validate_review_role_state(
            files,
            state,
            require_exactly_one_primary=True,
        )

    assert caught.value.conflicts == (
        {
            "file_id": 1,
            "segment_id": "file:1",
            "field": "field_segment_role",
            "code": "primary_segment_missing",
        },
    )


def test_role_controls_expose_atomic_document_segment_synchronization() -> None:
    """Both editable role surfaces must synchronize one segment decision."""

    filename = "main-invoice.pdf"
    html = to_xml(
        OcrTextPanel(
            "COMMERCIAL INVOICE\nTOTAL EUR 100.00",
            filename=filename,
            file_id=11,
            triage_result=DocumentTriageResult(
                filename=filename,
                groups=[
                    DocumentTriageGroup(
                        filename=filename,
                        document_type=DocumentType.COMMERCIAL_INVOICE,
                        role=DocumentRole.PRIMARY_GOODS_INVOICE,
                        confidence=0.93,
                        page_range=[1],
                    )
                ],
            ),
            file_is_primary=True,
        )
    )

    assert "syncSegmentDetailSummaryFromRow" in html
    assert "syncSegmentRowFromDetailField" in html


def _single_segment_role_fields(
    segment_id: str,
    *,
    document_type: str,
    role: str,
) -> dict[str, str]:
    """Return one internally consistent synthetic role decision."""

    primary = document_type == "commercial_invoice" and role == "primary_goods_invoice"
    return {
        "field_segment_1_segment_id": segment_id,
        "field_segment_1_document_type": document_type,
        "field_segment_1_role": role,
        "field_segment_1_primary": "true" if primary else "",
        "field_document_type": document_type,
        "field_document_role": role,
        f"segment_review::{segment_id}::field_document_type": document_type,
        f"segment_review::{segment_id}::field_document_role": role,
    }
