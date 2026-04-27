"""Tests for AUDIT-008: ECJ rulings propagation in batch output."""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from customs_assistant.batch.models import ProcessedLineItem, BatchJob
from customs_assistant.batch.classification import BatchClassifier
from customs_assistant.core.models import ClassificationResult, ConfidenceLevel, ECJRuling


def _make_ecj_ruling(case: str) -> ECJRuling:
    return ECJRuling(
        case_number=case,
        title=f"Ruling {case}",
        summary=f"Summary of {case}",
        relevance="supports",
    )


@pytest.fixture(autouse=True)
def mock_deps():
    with patch("customs_assistant.batch.classification.CustomsAssistant"):
        yield


def _run_classify(classifier, item, job, ecj_rulings):
    """Helper: set up classify mock and run classify_item."""
    mock_result = ClassificationResult(
        taric_code="1234567890",
        taric_code_formatted="1234.56.78.90",
        description="Test",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Test",
        ecj_rulings=ecj_rulings,
        needs_clarification=False,
    )
    classifier.assistant.classifier.classify = AsyncMock(return_value=mock_result)
    classifier.assistant.classifier.classify.return_value.needs_clarification = False

    with patch.object(classifier, "_process_origin_batch", new_callable=AsyncMock) as mock_origin:
        mock_origin.return_value = item
        return classifier.classify_item(item, job=job)


@pytest.mark.asyncio
async def test_ecj_rulings_propagated_to_item():
    """ECJ rulings from classifier are mapped onto ProcessedLineItem."""
    classifier = BatchClassifier()
    item = ProcessedLineItem(line_number=1, description="Test")
    job = BatchJob(job_id="test")
    result = await _run_classify(
        classifier, item, job,
        [_make_ecj_ruling("C-123/20"), _make_ecj_ruling("C-456/21")],
    )
    assert len(result.ecj_rulings) == 2
    assert result.ecj_rulings[0].case_number == "C-123/20"
    assert result.ecj_rulings[1].case_number == "C-456/21"


@pytest.mark.asyncio
async def test_ecj_rulings_skipped_when_disabled():
    """include_ecj_rulings=False skips attaching rulings."""
    classifier = BatchClassifier()
    item = ProcessedLineItem(line_number=1, description="Test")
    job = BatchJob(job_id="test", include_ecj_rulings=False)
    result = await _run_classify(
        classifier, item, job,
        [_make_ecj_ruling("C-123/20")],
    )
    assert len(result.ecj_rulings) == 0


@pytest.mark.asyncio
async def test_duty_breakdown_includes_ecj_rulings():
    """Duty breakdown markdown includes ECJ ruling section when rulings present."""
    from customs_assistant.batch.valuation import BatchValuator

    valuator = BatchValuator()
    val_result = MagicMock(
        customs_value=950.0,
        transaction_value=1000.0,
        valuation_method="Method A",
        currency="EUR",
        duty_rate=5.0,
        duty_amount=50.0,
        notes=[],
        breakdown=None,
    )
    item = ProcessedLineItem(
        line_number=1,
        description="Test",
        ecj_rulings=[
            ECJRuling(
                case_number="C-100/22",
                title="Test ruling",
                summary="Important precedent about classification",
                relevance="supports",
            ),
        ],
    )
    breakdown = valuator._generate_duty_breakdown(val_result, item)
    assert "C-100/22" in breakdown
    assert "Important precedent" in breakdown
