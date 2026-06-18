"""Reproduce document-bundle jobs staying in the Initializing UI state."""

from __future__ import annotations

import asyncio
import sys
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))
sys.path.insert(0, str(ROOT_DIR / "tests"))

from batch_set1_helpers import hostalen_classification_result, hostalen_document_bundle
from customs_assistant.batch.declaration_classification import DocumentCodeCandidateExpansion
from customs_assistant.batch.document_intelligence.validation import (
    DocumentValidationReport,
    DocumentValidationStatus,
)
from customs_assistant.batch.models import BatchJob, ItemStatus, JobStatus, UploadedInvoice
from customs_assistant.batch.processor import BatchProcessor
from customs_assistant.core.models import ConfidenceLevel, Item, ValuationResult


class BlockingClassifier:
    """Offline classifier fake that pauses after receiving the normalized line."""

    def __init__(self) -> None:
        self.result = hostalen_classification_result()
        self.items: list[Item] = []
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def classify(self, item: Item) -> object:
        """Record input, then block until the reproduction releases processing."""

        self.items.append(item)
        self.started.set()
        await self.release.wait()
        return self.result


class FakeExpansionProvider:
    """Offline document-code expansion provider."""

    async def expand(
        self,
        code: str,
        *,
        language: str | None = None,
    ) -> list[DocumentCodeCandidateExpansion]:
        """Expand the SET_1 document CN code without live TARIC calls."""

        _ = language
        if code != "39012090":
            return []
        return [
            DocumentCodeCandidateExpansion(
                source_code=code,
                taric_code="3901209000",
                description="Polymers of ethylene, specific gravity >= 0.94",
                confidence=0.9,
            )
        ]


class FakeValuationProvider:
    """Offline valuation provider."""

    async def calculate(self, valuation_input: object, item_info: object) -> ValuationResult:
        """Return a deterministic transaction value."""

        _ = item_info
        value = Decimal(str(getattr(valuation_input, "base_price")))
        return ValuationResult(
            transaction_value=value,
            currency=str(getattr(valuation_input, "currency")),
            customs_value=value,
            valuation_method="Method A - Transaction Value",
            confidence=ConfidenceLevel.HIGH,
            finality="final",
            duty_rate=Decimal("0"),
            duty_amount=Decimal("0"),
            total_landed_cost=value,
        )


def _invoice() -> UploadedInvoice:
    bundle = hostalen_document_bundle()
    return UploadedInvoice(
        filename="set1.pdf",
        file_type="pdf",
        raw_content=b"%PDF synthetic",
        ocr_verified=True,
        document_bundle=bundle,
        document_validation_report=DocumentValidationReport(
            status=DocumentValidationStatus.PASS,
            can_process=True,
        ),
    )


async def main() -> None:
    """Run the reproduction."""

    classifier = BlockingClassifier()
    processor = BatchProcessor(
        requests_per_minute=999,
        declaration_classifier=classifier,
        document_code_expansion_provider=FakeExpansionProvider(),
        declaration_valuation_provider=FakeValuationProvider(),
    )
    processor.extractor.extract_items = AsyncMock(
        side_effect=AssertionError("legacy extractor must not run")
    )
    processor.classifier.classify_item = AsyncMock(
        side_effect=AssertionError("legacy classifier must not run")
    )
    job_id = "repro-document-bundle-initializing"
    processor.jobs[job_id] = BatchJob(job_id=job_id)
    task = asyncio.create_task(processor._process_job(job_id, _invoice()))

    await asyncio.wait_for(classifier.started.wait(), timeout=2)
    job = processor.jobs[job_id]
    assert job.status == JobStatus.PROCESSING
    assert job.total_items == 1
    assert len(job.items) == 1
    assert job.items[0].status == ItemStatus.PENDING
    assert job.items[0].line_id == "decl-line-001"

    classifier.release.set()
    await task
    assert processor.jobs[job_id].status == JobStatus.COMPLETE
    print("document-bundle progress is visible before classification completes")


if __name__ == "__main__":
    asyncio.run(main())
