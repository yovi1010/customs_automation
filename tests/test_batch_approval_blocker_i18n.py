"""Tests for localized approval blocker labels in progressive review SSE payloads."""

from fasthtml.core import to_xml

from app.components.batch_review_surface import (
    PacketReviewSurface,
    ReviewApprovalBlocker,
    render_packet_review_surface,
)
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


def test_packet_approval_gate_uses_localized_blocker_controls() -> None:
    """Packet blocker count and source-focus action should use the locale."""

    set_lang("bg")
    surface = PacketReviewSurface(
        packet_id="SET_8",
        revision=3,
        snapshot_id="snapshot-3",
        snapshot_sha256="8" * 64,
        readiness="blocked",
        approval_blockers=(
            ReviewApprovalBlocker(
                issue_id="invoice_line_coverage_incomplete",
                message="Synthetic material blocker.",
                field_key="goods.line_items",
            ),
        ),
    )

    html = to_xml(render_packet_review_surface(surface))

    assert "Блокери за одобрение" in html
    assert "Проверка за одобрение на пакета" in html
    assert "Отвори първото доказателство за действие" in html
    assert "Synthetic material blocker." not in html
    assert "Редове със стоки" in html
    assert "Последствие:" in html
    assert "Действие:" in html
    assert "invoice_line_coverage_incomplete" in html
    assert 'data-approval-blocker-count="1"' in html
