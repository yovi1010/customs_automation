from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.i18n import t_strict
from customs_assistant.batch.models import BatchJob, ProcessedLineItem, UploadedInvoice
from customs_assistant.batch.processor import BatchProcessor
from customs_assistant.core.models import ClassificationResult, ConfidenceLevel, Item


@pytest.fixture
def mock_invoice():
    return UploadedInvoice(
        filename="test.pdf",
        file_type="pdf",
        raw_content=b"test content"
    )

@pytest.fixture(autouse=True)
def mock_dependencies():
    """Mock external dependencies for all tests."""
    with patch("customs_assistant.batch.processor.CustomsAssistant"), \
         patch("customs_assistant.batch.classification.CustomsAssistant"):
        yield

@pytest.mark.asyncio
async def test_submit_job_stores_language(mock_invoice):
    """Verify submit_job stores language in BatchJob."""
    processor = BatchProcessor()
    # Mock extract items to avoid API calls or threading
    # We patch _run_async_job to avoid starting a thread
    with patch.object(processor, '_run_async_job'):
        job_id = processor.submit_job(mock_invoice, language="bg")

    job = processor.get_job(job_id)
    assert job.language == "bg"

@pytest.mark.asyncio
async def test_process_single_item_passes_language():
    """Verify _process_single_item passes language to classifier."""
    processor = BatchProcessor()

    # Mock assistant and classifier internally inside BatchClassifier
    mock_classifier = MagicMock()
    processor.classifier.assistant.classifier = mock_classifier

    # Return a dummy result
    mock_classifier.classify = AsyncMock(return_value=ClassificationResult(
        taric_code="1234567890",
        taric_code_formatted="1234.56.78.90",
        description="Test description",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Test reasoning"
    ))

    # Mock origin determination to avoid errors
    processor.classifier.assistant.query_origin = AsyncMock(return_value=MagicMock(
        qualifies_preferential=False,
        agreement="None",
        explanation="None",
        confidence=ConfidenceLevel.HIGH
    ))

    processor.valuator.valuation_service.calculate = AsyncMock(return_value=MagicMock(
        customs_value=100.0,
        transaction_value=100.0,
        notes=[],
        valuation_method="Method A",
        currency="EUR",
        duty_rate=0.0,
        duty_amount=0.0
    ))

    item = ProcessedLineItem(
        line_number=1,
        description="Test item",
        invoice_value=100.0
    )

    job = BatchJob(job_id="test_job", language="bg")

    # Run _process_single_item
    await processor._process_single_item(item, job=job)

    # Verify classifier called with item having language="bg"
    mock_classifier.classify.assert_called_once()
    call_args = mock_classifier.classify.call_args
    passed_item = call_args[0][0]

    assert isinstance(passed_item, Item)
    assert passed_item.description == "Test item"
    assert passed_item.language == "bg"

@pytest.mark.asyncio
async def test_process_single_item_language_override():
    """Verify language argument overrides job language."""
    processor = BatchProcessor()

    mock_classifier = MagicMock()
    processor.classifier.assistant.classifier = mock_classifier

    mock_classifier.classify = AsyncMock(return_value=ClassificationResult(
        taric_code="1234567890",
        taric_code_formatted="1234.56.78.90",
        description="Test description",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Test reasoning"
    ))

    # Mock other calls... (same as above)
    processor.classifier.assistant.query_origin = AsyncMock(return_value=MagicMock(
        qualifies_preferential=False,
        agreement="None", confidence=ConfidenceLevel.HIGH
    ))
    processor.valuator.valuation_service.calculate = AsyncMock(return_value=MagicMock(
        customs_value=100.0,
        transaction_value=100.0,
        notes=[],
        valuation_method="Method A",
        currency="EUR",
        duty_rate=0.0,
        duty_amount=0.0
    ))

    item = ProcessedLineItem(line_number=1, description="Test item")
    job = BatchJob(job_id="test_job", language="en")

    # Call with explicit language="bg"
    await processor._process_single_item(item, job=job, language="bg")

    mock_classifier.classify.assert_called_once()
    passed_item = mock_classifier.classify.call_args[0][0]
    assert passed_item.language == "bg"

@pytest.mark.asyncio
async def test_generate_duty_breakdown_localized():
    """Verify duty breakdown uses localized strings."""
    processor = BatchProcessor()

    val_result = MagicMock(
        transaction_value=100.0,
        customs_value=100.0,
        notes=[],
        currency="EUR",
        duty_rate=0.0,
        duty_amount=0.0,
        breakdown=None,
    )
    item = ProcessedLineItem(line_number=1, description="Test")

    # English
    en_breakdown = processor.valuator._generate_duty_breakdown(val_result, item, language="en")
    assert "Base Value" in en_breakdown

    # Bulgarian
    bg_breakdown = processor.valuator._generate_duty_breakdown(val_result, item, language="bg")
    assert "Базова Стойност" in bg_breakdown


@pytest.mark.parametrize(
    "key",
    [
        "batch.review_issue_document_label",
        "batch.review_issue_field_label",
        "batch.review_issue_consequence_label",
        "batch.review_issue_action_label",
        "batch.review_issue_generic_consequence",
        "batch.review_issue_generic_action",
    ],
)
def test_reviewer_issue_translation_keys_have_en_bg_parity(key: str) -> None:
    """Trust-boundary issue copy must exist explicitly in both locales."""

    assert t_strict(key, lang="en")
    assert t_strict(key, lang="bg")
