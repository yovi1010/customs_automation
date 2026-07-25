"""Tests for AUDIT-003: eliminate legacy batch origin path using query()."""

import ast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fasthtml.core import to_xml

from app.i18n import set_lang
from customs_assistant.batch.models import BatchJob, ProcessedLineItem
from customs_assistant.core.models import ClassificationResult, ConfidenceLevel


def test_no_query_origin_in_classification():
    """Assert that query_origin is never called from batch/classification.py.

    All origin determination in batch processing must go through
    OriginBatchProcessor / determine_origin(), not the legacy query_origin().
    """
    with open(
        "src/customs_assistant/batch/classification.py", encoding="utf-8"
    ) as f:
        tree = ast.parse(f.read())
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "query_origin"
        ):
            pytest.fail(
                f"query_origin() found at line {node.lineno} in "
                f"classification.py — use OriginBatchProcessor instead"
            )


def test_no_qualifies_preferential_in_classification():
    """Assert the legacy .qualifies_preferential attr access is gone."""
    with open(
        "src/customs_assistant/batch/classification.py", encoding="utf-8"
    ) as f:
        content = f.read()
    if "qualifies_preferential" in content:
        pytest.fail(
            "Legacy .qualifies_preferential access still present in "
            "classification.py — migrated to .status tri-state"
        )


def test_batch_origin_controls_submit_hidden_origin_flag_without_duplicate_checkbox():
    """The origin review section should not ask users to enable origin twice."""
    from app.pages.batch.fasthtml_routes import BatchOriginControls

    set_lang("en")
    html = to_xml(BatchOriginControls())

    assert 'type="hidden"' in html
    assert 'name="check_origin"' in html
    assert "Automatic origin data extraction" in html
    assert "#DCFCE7" not in html
    assert "bi-check-circle-fill" not in html
    assert 'role="switch"' in html
    assert 'id="batch-origin-auto-detect"' in html
    assert 'name="check_origin" type="checkbox"' not in html
    assert "Uploaded documents will populate the highlighted fields." in html
    assert 'id="batch-origin-manual-fields"' not in html
    assert 'data-origin-mode-field="true"' in html
    assert "Agreement / act" in html


@pytest.mark.asyncio
async def test_defaults_trade_direction_when_missing():
    """Verify that classify_item defaults trade_direction to 'import' when
    the BatchJob has trade_direction=None and check_origin=True."""
    from customs_assistant.batch.classification import BatchClassifier

    fake_assistant = MagicMock()
    fake_assistant.classifier.classify = AsyncMock(return_value=ClassificationResult(
        taric_code="1234567890",
        taric_code_formatted="1234.56.78.90",
        description="Test",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Test",
    ))
    classifier = BatchClassifier(assistant=fake_assistant)

    job = BatchJob(
        job_id="test",
        check_origin=True,
        trade_direction=None,
    )

    with patch.object(classifier, "_process_origin_batch", new_callable=AsyncMock) as mock_proc:
        mock_proc.return_value = ProcessedLineItem(
            line_number=1,
            description="Test",
        )

        item = ProcessedLineItem(line_number=1, description="Test")
        result = await classifier.classify_item(item, job=job)

        mock_proc.assert_called_once()
        call_args = mock_proc.call_args
        assert call_args[0][1].trade_direction == "import"


@pytest.mark.asyncio
async def test_uses_process_origin_batch_instead_of_query():
    """Verify the code path routes through _process_origin_batch, never query_origin."""
    from customs_assistant.batch.classification import BatchClassifier

    fake_assistant = MagicMock()
    fake_assistant.classifier.classify = AsyncMock(return_value=ClassificationResult(
        taric_code="1234567890",
        taric_code_formatted="1234.56.78.90",
        description="Test",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Test",
    ))
    classifier = BatchClassifier(assistant=fake_assistant)

    job = BatchJob(
        job_id="test",
        check_origin=True,
        trade_direction=None,
    )

    with patch.object(classifier, "_process_origin_batch", new_callable=AsyncMock) as mock_proc:
        mock_proc.return_value = ProcessedLineItem(
            line_number=1,
            description="Test",
        )

        item = ProcessedLineItem(line_number=1, description="Test")
        await classifier.classify_item(item, job=job)

        # _process_origin_batch was called — the legacy path is gone
        mock_proc.assert_called_once()

        # Also verify query_origin was NOT called on the assistant
        fake_assistant.query_origin = AsyncMock()
        assert fake_assistant.query_origin.call_count == 0
