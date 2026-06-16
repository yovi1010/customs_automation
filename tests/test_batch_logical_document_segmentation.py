"""TRIAGE-002 regression tests for logical document segmentation."""

from __future__ import annotations

import pytest
from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import DetectedDocumentsPanel
from customs_assistant.batch.document_intelligence import (
    DocumentRole,
    DocumentTriageClassifier,
    DocumentType,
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
