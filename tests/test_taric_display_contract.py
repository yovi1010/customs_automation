"""Tests for the shared TARIC display/raw-value contract."""

import io

import pandas as pd
from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import ItemDetailPanel, review_grid_row_payload
from app.pages.chat.fasthtml_routes import ClassificationState
from customs_assistant.audit_pack.export import build_batch_audit_pack_export
from customs_assistant.batch.export import generate_excel
from customs_assistant.batch.models import BatchJob, ConfidenceLevel, ItemStatus, JobStatus, ProcessedLineItem
from customs_assistant.core.display import format_taric_display


def _item() -> ProcessedLineItem:
    return ProcessedLineItem(
        line_number=1,
        description="Portable computer",
        taric_code="8471300000",
        classification_confidence=ConfidenceLevel.HIGH,
        status=ItemStatus.SUCCESS,
        invoice_value=100,
        currency="EUR",
    )


def test_format_taric_display_uses_dotted_grouping() -> None:
    """The shared formatter should produce reviewer-facing dotted TARIC codes."""

    assert format_taric_display("8471300000") == "8471.30.00.00"
    assert format_taric_display("84713000") == "8471.30.00"
    assert format_taric_display("CN pending") == "CN pending"


def test_chat_batch_detail_and_urls_use_display_without_losing_raw_value() -> None:
    """Visible UI uses dotted TARIC while URLs and edit inputs retain raw digits."""

    set_lang("en")
    chat_html = to_xml(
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
    assert "8471.30.00.00" in chat_html
    assert "Taric=8471300000" in chat_html

    panel_html = to_xml(ItemDetailPanel("job-1", 0, _item()))
    assert "8471.30.00.00" in panel_html
    assert 'name="taric_code"' in panel_html
    assert 'value="8471300000"' in panel_html


def test_batch_grid_excel_and_audit_markdown_use_dotted_display() -> None:
    """Batch grids, Excel workbooks, and audit Markdown use dotted display codes."""

    set_lang("en")
    item = _item()

    row = review_grid_row_payload(0, item)
    assert row["taric_code"] == "8471.30.00.00"
    assert row["taric_code_raw"] == "8471300000"

    workbook = generate_excel([item])
    df = pd.read_excel(io.BytesIO(workbook))
    assert df.iloc[0]["TARIC Code"] == "8471.30.00.00"
    assert df.iloc[0]["TARIC Code Raw"] == 8471300000

    export = build_batch_audit_pack_export(
        batch=BatchJob(
            job_id="audit-display",
            status=JobStatus.COMPLETE,
            total_items=1,
            processed_items=1,
            items=[item],
        )
    )
    assert "- Selected HS/TARIC code: 8471.30.00.00" in export.markdown
    assert '"selected_taric_code": "8471300000"' in export.json_text
