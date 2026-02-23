"""
Batch processing orchestration.
"""

import asyncio
import logging
import uuid
import threading
from datetime import date
from typing import Dict, Optional

from customs_assistant.batch.models import BatchJob, ProcessedLineItem, UploadedInvoice, JobStatus, ConfidenceLevel, ItemStatus
from customs_assistant.core.session import CustomsAssistant
from customs_assistant.core.config import get_settings
from customs_assistant.batch.ocr import DocumentExtractor
from customs_assistant.batch.classification import BatchClassifier
from customs_assistant.batch.valuation import BatchValuator
from customs_assistant.batch.aggregator import ResultAggregator

logger = logging.getLogger(__name__)


class RateLimiter:
    """
    Token bucket rate limiter for API calls.
    Ensures requests are spaced to stay under RPM limits.
    """
    
    def __init__(self, requests_per_minute: int = 30):
        self.rpm = requests_per_minute
        self.min_interval = 60.0 / requests_per_minute  # seconds between requests
        self._lock = threading.Lock()
        self._last_request_time = 0.0
    
    async def acquire(self):
        """Wait until it's safe to make the next request."""
        import time
        wait_time = 0.0
        
        with self._lock:
            now = time.time()
            elapsed = now - self._last_request_time
            
            if elapsed < self.min_interval:
                wait_time = self.min_interval - elapsed
                # Reserve the time slot immediately
                self._last_request_time = now + wait_time
            else:
                self._last_request_time = now
                
        if wait_time > 0:
            logger.debug(f"Rate limiter: waiting {wait_time:.1f}s before next request")
            await asyncio.sleep(wait_time)


class BatchProcessor:
    """
    Orchestrates batch processing of invoices.
    """
    
    def __init__(self, requests_per_minute: Optional[int] = None):
        """
        Initialize batch processor.
        
        Args:
            requests_per_minute: API rate limit. If None, reads from config 
                                 (CUSTOMS_BATCH_RPM env var, default 30).
                                 Increase for paid API tiers.
        """
        self.jobs: Dict[str, BatchJob] = {}
        self.assistant = CustomsAssistant()
        
        self.extractor = DocumentExtractor()
        self.classifier = BatchClassifier(self.assistant)
        self.valuator = BatchValuator()
        self.aggregator = ResultAggregator()
        
        # Use provided RPM or fall back to config
        rpm = requests_per_minute or get_settings().batch_requests_per_minute
        self.rate_limiter = RateLimiter(rpm)
        logger.info(f"BatchProcessor initialized with {rpm} RPM limit")
        
    def submit_job(self, invoice: UploadedInvoice, origin_config: Optional[dict] = None, language: str = "en") -> str:
        """
        Submit an invoice for batch processing.
        Returns job_id.
        """
        job_id = str(uuid.uuid4())
        job = BatchJob(job_id=job_id, status=JobStatus.PROCESSING, language=language)
        if origin_config:
            job.check_origin = origin_config.get("check_origin", False)
            job.target_market = origin_config.get("target_market")
            job.trade_agreement = origin_config.get("trade_agreement")
            job.manufacturing_location = origin_config.get("manufacturing_location")
        self.jobs[job_id] = job
        
        # Start processing in background thread
        thread = threading.Thread(
            target=self._run_async_job,
            args=(job_id, invoice),
            daemon=True
        )
        thread.start()
        
        return job_id
    
    def _run_async_job(self, job_id: str, invoice: UploadedInvoice):
        """Run async processing in a new event loop (for thread safety)."""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._process_job(job_id, invoice))
        finally:
            # Properly clean up async resources before closing loop
            try:
                # Shutdown async generators
                loop.run_until_complete(loop.shutdown_asyncgens())
                
                # Give pending tasks a chance to complete
                pending = asyncio.all_tasks(loop)
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception as e:
                logger.debug(f"Error during event loop cleanup: {e}")
            finally:
                loop.close()
        
    def get_job(self, job_id: str) -> Optional[BatchJob]:
        """Get job status and results."""
        return self.jobs.get(job_id)
        
    def update_item(self, job_id: str, line_number: int, updates: Dict) -> bool:
        """Update a specific line item (user edit)."""
        job = self.jobs.get(job_id)
        if not job:
            return False
            
        for item in job.items:
            if item.line_number == line_number:
                # Update fields
                item.user_edited = True
                for k, v in updates.items():
                    if hasattr(item, k):
                        # Convert string confidence values to enum
                        if k in ('classification_confidence', 'origin_confidence', 'valuation_confidence') and isinstance(v, str):
                            try:
                                v = ConfidenceLevel(v.lower())
                            except ValueError:
                                logger.warning(f"Invalid confidence value '{v}' for {k}")
                                continue
                        setattr(item, k, v)
                return True
        return False

    async def _process_job(self, job_id: str, invoice: UploadedInvoice):
        """Main processing pipeline."""
        job = self.jobs[job_id]
        
        try:
            # 1. Extract Items (OCR/LLM)
            logger.info(f"Extracting items from invoice {invoice.filename}")
            raw_items, invoice_date = await self.extractor.extract_items(invoice, rate_limiter=self.rate_limiter)
            
            # Store invoice date on job (fall back to today if not extracted)
            job.invoice_date = invoice_date or date.today()
            if not invoice_date:
                logger.warning(f"Invoice date not extracted from {invoice.filename}, using today's date")
            
            # 1b. Extract structured context from supporting documents (one-time)
            if invoice.additional_context and len(invoice.additional_context.strip()) > 20:
                logger.info(f"Extracting structured context from supporting docs ({len(invoice.additional_context)} chars)")
                job.supporting_context = await self.valuator.extract_supporting_context(invoice.additional_context)
            
            job.total_items = len(raw_items)
            logger.info(f"Extracted {job.total_items} items")
            
            # Create initial ProcessedLineItems
            for i, raw in enumerate(raw_items, 1):
                item = ProcessedLineItem(
                    line_number=i,
                    description=raw.get("description", "Unknown Item"),
                    invoice_value=raw.get("value"),
                    currency=raw.get("currency", "EUR"),
                    incoterm=raw.get("incoterm"),
                    origin_country=raw.get("origin_country")
                )
                logger.debug(f"Extracted item {i}: desc='{item.description[:80]}', "
                            f"value={item.invoice_value}, currency={item.currency}, "
                            f"incoterm={item.incoterm}, origin={item.origin_country}")
                job.items.append(item)
            
            # 2. Process each item with rate limiting
            results = []
            for idx, item in enumerate(job.items):
                logger.info(f"Processing item {idx + 1}/{len(job.items)}: {item.description[:50]}...")
                await self.rate_limiter.acquire()
                try:
                    result = await self._process_single_item(item, job=job)
                    results.append(result)
                except Exception as e:
                    logger.error(f"Item {idx + 1} raised exception: {e}")
                    results.append(e)
            
            # Update job with results
            self.aggregator.aggregate(job, results)
            
        except Exception as e:
            logger.error(f"Job {job_id} failed completely: {e}", exc_info=True)
            job.status = JobStatus.ERROR
            job.error = str(e)

    async def _process_single_item(self, item: ProcessedLineItem, job: Optional[BatchJob] = None, language: Optional[str] = None):
        """Process a single line item: Classify -> ECJ -> Origin -> Valuation."""
        # Note: the `assistant` object passed to inner classifiers is created
        # and managed inside BatchClassifier.
        
        # 1. Classification & Origin
        item = await self.classifier.classify_item(item, job=job, language=language)
        
        # 2. Valuation
        item = await self.valuator.valuate_item(item, job=job, language=language)
        
        return item
