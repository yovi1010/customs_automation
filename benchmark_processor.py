import asyncio
import time
import logging
from unittest.mock import AsyncMock, patch
from datetime import date
from src.customs_assistant.batch.processor import BatchProcessor
from src.customs_assistant.batch.models import BatchJob, ProcessedLineItem, UploadedInvoice, JobStatus

logging.basicConfig(level=logging.INFO)

async def test_performance():
    processor = BatchProcessor(requests_per_minute=6000) # High limit to avoid throttling in test

    # Mock the extractor to return a large number of raw items
    num_items = 50
    raw_items = [{"description": f"Item {i}", "value": 100, "currency": "USD", "incoterm": "FOB", "origin_country": "US"} for i in range(num_items)]
    processor.extractor.extract_items = AsyncMock(return_value=(raw_items, date.today()))

    # Mock the valuator supporting context
    processor.valuator.extract_supporting_context = AsyncMock(return_value="context")

    # Mock the individual item processing to simulate an API call taking ~0.1s
    async def mock_process_item(item, **kwargs):
        await asyncio.sleep(0.1)
        return item

    processor._process_single_item = mock_process_item

    # Create dummy invoice
    invoice = UploadedInvoice(filename="test.pdf", file_content=b"dummy", text_content="dummy", additional_context="context")

    # Submit job and get job_id
    job_id = processor.submit_job(invoice)

    start_time = time.time()

    # Wait for the job to complete
    while True:
        job = processor.get_job(job_id)
        if job and job.status in [JobStatus.COMPLETED, JobStatus.ERROR]:
            break
        await asyncio.sleep(0.1)

    end_time = time.time()
    elapsed = end_time - start_time

    print(f"\n--- BENCHMARK RESULTS ---")
    print(f"Processed {num_items} items")
    print(f"Elapsed time: {elapsed:.2f} seconds")
    print(f"Status: {processor.get_job(job_id).status}")

if __name__ == "__main__":
    # We need to run inside the existing event loop for our script
    asyncio.run(test_performance())
