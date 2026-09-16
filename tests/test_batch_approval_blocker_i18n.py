"""Tests for localized approval blocker labels in progressive review SSE payloads."""

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import ProgressiveReviewTable
from customs_assistant.batch.models import BatchJob, ItemStatus, JobStatus, ProcessedLineItem


def test_progressive_review_sse_uses_localized_blocker_labels() -> None:
    """JS-generated approval blockers should use the locale payload, not literals."""

    set_lang("bg")
    item = ProcessedLineItem(
        line_number=1,
        description="Лаптоп",
        taric_code="8471300000",
        status=ItemStatus.PENDING,
        regulatory_measure_type_ids=[552],
        regulatory_warnings=["anti-dumping measure type 552"],
    )
    html = to_xml(
        ProgressiveReviewTable(
            "job-i18n",
            BatchJob(
                job_id="job-i18n",
                status=JobStatus.PROCESSING,
                total_items=1,
                processed_items=0,
                items=[item],
            ),
        )
    )

    assert '"manufacturer_label": "Производител"' in html
    assert '"additional_taric_code_label": "Допълнителен TARIC код"' in html
    assert "missing.push('Manufacturer')" not in html
    assert "missing.push('Additional TARIC Code')" not in html
    assert "Classification candidate confirmation" not in html
