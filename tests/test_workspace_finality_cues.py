"""Tests for contextual trust/finality cues across workspace surfaces."""

from fasthtml.core import to_xml

from app.components.banner import RESPONSIBILITY_NOTICE_BODY
from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import ReviewSecondaryActions
from app.pages.chat.fasthtml_routes import ClassificationState, ExportButton, render_chat_page
from customs_assistant.audit_pack.export import AUDIT_PACK_RESPONSIBILITY_NOTICE, build_batch_audit_pack_export
from customs_assistant.batch.models import BatchJob, ItemStatus, JobStatus, ProcessedLineItem
from customs_assistant.core.config import get_config, set_config


def test_chat_does_not_mount_large_notice_but_result_has_compact_cues() -> None:
    """Workspace entry points stay low-noise while decision panels show finality."""

    set_lang("en")
    assert RESPONSIBILITY_NOTICE_BODY not in to_xml(render_chat_page(session_id=""))

    html = to_xml(
        ClassificationState(
            {
                "classification": {
                    "taric_code": "8471300000",
                    "description": "Portable computer",
                    "confidence": "high",
                    "reasoning": "GRI 1.",
                }
            },
            include_header=False,
        )
    )
    assert "AI draft" in html
    assert "Needs reviewer confirmation" in html
    assert "ca-risk-badge" in html


def test_export_surfaces_state_workpaper_responsibility() -> None:
    """Export affordances and audit exports should not imply filing finality."""

    set_lang("en")
    assert "reviewer workpaper, not a customs filing" in to_xml(ExportButton())
    assert "reviewer workpaper, not a customs filing" in to_xml(
        ReviewSecondaryActions("job-1", include_result_exports=True)
    )

    export = build_batch_audit_pack_export(
        batch=BatchJob(
            job_id="trust-export",
            status=JobStatus.COMPLETE,
            items=[
                ProcessedLineItem(
                    line_number=1,
                    description="Portable computer",
                    taric_code="8471300000",
                    status=ItemStatus.SUCCESS,
                )
            ],
            total_items=1,
            processed_items=1,
        )
    )
    assert AUDIT_PACK_RESPONSIBILITY_NOTICE in export.markdown
    assert AUDIT_PACK_RESPONSIBILITY_NOTICE in export.json_text


def test_batch_xml_export_menu_reflects_feature_flag() -> None:
    """The review export menu should expose XML state without implying live filing."""

    set_lang("en")
    previous_config = get_config()
    try:
        set_config(previous_config.model_copy(update={"feature_xml_export": False}))
        disabled_html = to_xml(ReviewSecondaryActions("job-1", include_result_exports=True))
        assert "XML" in disabled_html
        assert "disabled" in disabled_html
        assert "XML export - Q3 roadmap" in disabled_html

        set_config(previous_config.model_copy(update={"feature_xml_export": True}))
        enabled_html = to_xml(ReviewSecondaryActions("job-1", include_result_exports=True))
        assert "/batch/export/job-1/xml/setup" in enabled_html
    finally:
        set_config(previous_config)
