"""Reproduce supporting-document fact leakage across batch lines."""

import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
for path in (str(ROOT), str(SRC)):
    if path in sys.path:
        sys.path.remove(path)
    sys.path.insert(0, path)

from customs_assistant.batch.classification import BatchClassifier
from customs_assistant.batch.models import BatchJob, ProcessedLineItem, SupportingDocContext
from customs_assistant.core.models import ClassificationResult, ConfidenceLevel


async def main() -> None:
    """Assert item-specific vehicle facts do not contaminate a tomato line."""

    fake_assistant = MagicMock()
    fake_assistant.classifier.classify = AsyncMock(
        return_value=ClassificationResult(
            taric_code="0702000007",
            taric_code_formatted="0702.00.00.07",
            description="Tomatoes",
            confidence=ConfidenceLevel.HIGH,
            reasoning="Test classification.",
        )
    )
    classifier = BatchClassifier(assistant=fake_assistant)
    job = BatchJob(
        job_id="context-leakage",
        check_origin=False,
        supporting_context=SupportingDocContext(
            technical_details=[
                "Ford Fusion 2017 damaged vehicle VIN 1FA6P8TH5H5300001",
            ],
            intended_use_notes=[
                "Ford Fusion 2017 damaged vehicle for dismantling",
            ],
        ),
    )
    item = ProcessedLineItem(line_number=1, description="Fresh tomatoes")

    await classifier.classify_item(item, job=job, language="en")

    classified_item = fake_assistant.classifier.classify.call_args.args[0]
    prompt_context = str(classified_item.additional_context or "")
    assert "VIN" not in prompt_context
    assert "damaged vehicle" not in prompt_context
    assert job.supporting_context is not None
    assert job.supporting_context.suppressed_context


if __name__ == "__main__":
    asyncio.run(main())
