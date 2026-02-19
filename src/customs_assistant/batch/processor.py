"""
Batch processing orchestration.
"""

import asyncio
import logging
import uuid
import json
import base64
import io
import threading
import pandas as pd
from datetime import datetime, date
from decimal import Decimal
from typing import Dict, List, Optional, Tuple

try:
    import pypdf
    HAS_PYPDF = True
except ImportError:
    HAS_PYPDF = False

try:
    from mistralai import Mistral
    HAS_MISTRAL = True
except ImportError:
    HAS_MISTRAL = False

from customs_assistant.batch.models import BatchJob, ProcessedLineItem, UploadedInvoice, JobStatus, ConfidenceLevel, ItemStatus
from customs_assistant.core.session import CustomsAssistant
from customs_assistant.core.llm_providers import get_llm_provider
from customs_assistant.core.config import get_valuation_config, get_settings
from customs_assistant.valuation.duty_service import TaricDutyService
from customs_assistant.core.models import Item
from customs_assistant.valuation.orchestrator import ValuationOrchestrator
from customs_assistant.valuation.models import ValuationInput
from customs_assistant.app.i18n import t

logger = logging.getLogger(__name__)


async def retry_async(coro_func, *args, max_retries: int = 3, base_delay: float = 1.0, **kwargs):
    """
    Retry an async function with exponential backoff.
    Handles transient LLM errors like rate limits, timeouts, etc.
    """
    last_exception = None
    for attempt in range(max_retries):
        try:
            return await coro_func(*args, **kwargs)
        except Exception as e:
            last_exception = e
            error_str = str(e).lower()
            # Only retry on transient errors
            is_transient = any(x in error_str for x in [
                'rate limit', 'timeout', 'connection', '429', '503', '502', '500',
                'temporarily', 'overloaded', 'capacity', 'internal_server_error',
                'service unavailable'
            ])
            if not is_transient or attempt == max_retries - 1:
                raise
            delay = base_delay * (2 ** attempt)
            logger.warning(f"Transient error (attempt {attempt + 1}/{max_retries}): {e}. Retrying in {delay}s...")
            await asyncio.sleep(delay)
    raise last_exception


async def generate_clarification_prompt_llm(item) -> str:
    """
    Generate targeted clarification questions using LLM based on the
    classification reasoning. Falls back to keyword-based if LLM fails.
    """
    reasoning = item.classification_reasoning or ""
    description = item.description or ""

    # Only call LLM if we have reasoning to work with
    if reasoning and len(reasoning) > 20:
        try:
            config = get_valuation_config()
            provider = get_llm_provider(config)
            prompt = f"""Given this customs classification attempt:

Product: "{description}"
Classification reasoning: "{reasoning[:1000]}"
Confidence: {item.classification_confidence}

What 1-2 specific questions would resolve the classification ambiguity?
Be concise and specific to this product. Do NOT ask generic questions.
Return ONLY the questions separated by semicolons, nothing else."""

            response = await provider.generate(
                prompt=prompt,
                system="You generate targeted customs classification clarification questions. Be specific and concise.",
                temperature=0.2,
                max_tokens=200,
            )
            questions = response.strip()
            if questions and len(questions) > 5:
                return questions
        except Exception as e:
            logger.warning(f"LLM clarification generation failed, falling back to keyword-based: {e}")

    # Fallback: keyword-based (kept as safety net)
    return generate_clarification_prompt_keyword(item)


def generate_clarification_prompt_keyword(item) -> str:
    """Keyword-based fallback for clarification prompt generation."""
    prompts = []

    if item.classification_confidence == ConfidenceLevel.LOW:
        desc_lower = (item.description or "").lower()

        if any(w in desc_lower for w in ["part", "component", "accessory"]):
            prompts.append("Specify the machine/device this is intended for")
        if any(w in desc_lower for w in ["plastic", "metal", "rubber", "wood", "textile"]):
            prompts.append("Confirm primary material composition (%)")
        elif not any(w in desc_lower for w in ["steel", "iron", "aluminium", "copper", "leather", "cotton", "polyester"]):
            prompts.append("Specify material composition")

        if any(w in desc_lower for w in ["device", "machine", "equipment", "tool"]):
            prompts.append("Clarify primary function/purpose")

        if not any(w in desc_lower for w in ["industrial", "commercial", "consumer", "household"]):
            prompts.append("Industrial or consumer use?")

    if item.origin_confidence == ConfidenceLevel.LOW:
        prompts.append("Confirm country of origin with documentation")

    if not prompts:
        prompts.append("Provide more detailed product specifications")

    return "; ".join(prompts[:3])


def generate_clarification_prompt(item) -> str:
    """Sync wrapper — kept for backward compatibility. Prefers LLM-based."""
    import asyncio
    try:
        loop = asyncio.get_running_loop()
        # Already in async context — can't await here, fall back to keyword-based
        return generate_clarification_prompt_keyword(item)
    except RuntimeError:
        # No running loop — safe to run async
        return asyncio.run(generate_clarification_prompt_llm(item))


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
        self.duty_service = TaricDutyService()
        self.valuation_orchestrator = ValuationOrchestrator()
        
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

    def _extract_pdf_text(self, content: bytes) -> str:
        """Extract text from PDF bytes."""
        if not HAS_PYPDF:
            logger.warning("pypdf not installed, cannot extract PDF text")
            return ""
        try:
            reader = pypdf.PdfReader(io.BytesIO(content))
            text_parts = []
            for page in reader.pages:
                text_parts.append(page.extract_text() or "")
            return "\n".join(text_parts)
        except Exception as e:
            logger.error(f"PDF extraction failed: {e}")
            return ""

    def _extract_excel_text(self, content: bytes) -> str:
        """Extract text from Excel bytes as CSV-like format. Reads all sheets."""
        try:
            excel_file = io.BytesIO(content)
            # Read all sheets
            all_sheets = pd.read_excel(excel_file, sheet_name=None)
            
            combined_text = []
            for sheet_name, df in all_sheets.items():
                if not df.empty:
                    combined_text.append(f"=== Sheet: {sheet_name} ===")
                    combined_text.append(df.to_csv(index=False))
            
            return "\n\n".join(combined_text) if combined_text else ""
        except Exception as e:
            logger.error(f"Excel extraction failed: {e}")
            return ""

    def _extract_with_mistral_ocr(self, content: bytes, max_retries: int = 3) -> str:
        """Extract text from PDF using Mistral OCR with retry for transient errors."""
        api_key = get_settings().mistral_api_key
        if not api_key or not HAS_MISTRAL:
            logger.warning("Mistral OCR requested but not available (key missing or lib missing)")
            return ""

        import time
        last_exception = None
        for attempt in range(max_retries):
            try:
                client = Mistral(api_key=api_key)
                b64_content = base64.b64encode(content).decode('utf-8')
                
                # Use data URI for file content
                response = client.ocr.process(
                    document={
                        "type": "document_url",
                        "document_url": f"data:application/pdf;base64,{b64_content}"
                    },
                    model="mistral-ocr-latest"
                )
                
                # Combine pages
                full_text = []
                for page in response.pages:
                    full_text.append(page.markdown)
                    
                return "\n\n".join(full_text)
                
            except Exception as e:
                last_exception = e
                error_str = str(e).lower()
                is_transient = any(x in error_str for x in [
                    '500', '503', '502', '429', 'rate limit', 'timeout',
                    'connection', 'internal_server_error', 'service unavailable',
                    'temporarily', 'overloaded', 'capacity'
                ])
                if not is_transient or attempt == max_retries - 1:
                    logger.error(f"Mistral OCR failed (attempt {attempt + 1}/{max_retries}): {e}")
                    return ""
                delay = 2 ** attempt
                logger.warning(f"Mistral OCR transient error (attempt {attempt + 1}/{max_retries}): {e}. Retrying in {delay}s...")
                time.sleep(delay)
        
        logger.error(f"Mistral OCR failed after {max_retries} attempts: {last_exception}")
        return ""


    def _get_required_documents(self, preference_eligible: bool, agreement: str) -> List[str]:
        """
        Return list of required documents based on origin/preference.
        This is critical for customs compliance - agents need to know what paperwork is required.
        """
        docs = []
        
        if not preference_eligible:
            # No preference - standard documentation
            docs.append("Commercial Invoice")
            docs.append("Packing List")
            return docs
        
        # Preference claimed - need proof of origin
        docs.append("Commercial Invoice")
        docs.append("Packing List")
        
        # Map agreement to specific document requirements
        agreement_lower = (agreement or "").lower()
        
        if "pem" in agreement_lower or "pan-euro-med" in agreement_lower:
            docs.append("EUR-MED Movement Certificate or Origin Declaration")
            docs.append("Supplier's Declaration (if not manufacturer)")
        elif "gsp" in agreement_lower:
            docs.append("Form A (GSP Certificate of Origin)")
            docs.append("Registered Exporter Statement (REX) if applicable")
        elif any(x in agreement_lower for x in ["ceta", "canada"]):
            docs.append("Origin Declaration on Invoice")
        elif any(x in agreement_lower for x in ["epa", "acp"]):
            docs.append("EUR.1 Movement Certificate")
        elif any(x in agreement_lower for x in ["uk", "tca"]):
            docs.append("Statement on Origin")
        else:
            # Generic EU FTA requirements
            docs.append("EUR.1 Movement Certificate or Origin Declaration")
            docs.append("Long-Term Supplier's Declaration (LTSD) if applicable")
        
        docs.append("Transport Documents (Bill of Lading / AWB / CMR)")
        
        return docs

    async def _process_job(self, job_id: str, invoice: UploadedInvoice):
        """Main processing pipeline."""
        job = self.jobs[job_id]
        
        try:
            # 1. Extract Items (OCR/LLM)
            logger.info(f"Extracting items from invoice {invoice.filename}")
            raw_items, invoice_date = await self._extract_items(invoice)
            
            # Store invoice date on job (fall back to today if not extracted)
            job.invoice_date = invoice_date or date.today()
            if not invoice_date:
                logger.warning(f"Invoice date not extracted from {invoice.filename}, using today's date")
            
            # Create a loop-local assistant instance
            assistant = CustomsAssistant()
            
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
                job.items.append(item)
            
            # 2. Process each item with rate limiting
            results = []
            for idx, item in enumerate(job.items):
                logger.info(f"Processing item {idx + 1}/{len(job.items)}: {item.description[:50]}...")
                await self.rate_limiter.acquire()
                try:
                    result = await self._process_single_item(item, assistant=assistant, job=job)
                    results.append(result)
                except Exception as e:
                    logger.error(f"Item {idx + 1} raised exception: {e}")
                    results.append(e)
            
            # Update job with results
            success_count = 0
            warning_count = 0
            error_count = 0
            
            for i, result in enumerate(results):
                item = job.items[i]
                if isinstance(result, Exception):
                    logger.error(f"Item {i+1} failed: {result}")
                    item.status = ItemStatus.ERROR
                    item.error_message = str(result)
                    error_count += 1
                elif item.status == ItemStatus.ERROR:
                    # Item was processed but marked as error internally
                    error_count += 1
                elif item.taric_code == "0000000000":
                    # Classification failed - mark as warning
                    item.status = ItemStatus.WARNING
                    item.error_message = "Classification failed - placeholder TARIC code"
                    warning_count += 1
                else:
                    item.status = ItemStatus.SUCCESS
                    success_count += 1
            
            job.processed_items = success_count
            job.status = JobStatus.COMPLETE
            logger.info(f"Job {job_id} complete. {success_count} successful, {warning_count} warnings, {error_count} errors (total: {job.total_items}).")
            
        except Exception as e:
            logger.error(f"Job {job_id} failed completely: {e}", exc_info=True)
            job.status = JobStatus.ERROR
            job.error = str(e)

    async def _extract_items(self, invoice: UploadedInvoice) -> Tuple[List[Dict], Optional[date]]:
        """
        Extract line items from invoice using LLM (Mistral/GPT/Gemini).
        """
        config = get_valuation_config()
        provider = get_llm_provider(config)
        
        prompt = """
        Extract all line items and the invoice date from this invoice.
        Return a JSON object with:
        - "invoice_date": string (date in DD-MM-YYYY format, extracted from the document header/metadata)
        - "items": a list of objects, each with:
          - "description": string (detailed product description)
          - "value": number (unit price * quantity, or total line value)
          - "currency": string (ISO code, e.g., EUR, USD)
          - "incoterm": string (if available, e.g., CIF, FOB)
          - "origin_country": string (ISO 2 code if available, e.g., CN, US)
        
        If the file is an image, extract purely from visual data.
        JSON ONLY. No markdown formatting.
        """
        
        try:
            # FIX: Check if OCR is already verified - skip re-extraction
            if invoice.ocr_verified and invoice.additional_context:
                logger.info(f"Using OCR-verified text, skipping re-extraction. Length: {len(invoice.additional_context)}")
                full_prompt = f"{prompt}\n\nInvoice Content:\n{invoice.additional_context}"
                response = await retry_async(provider.generate, full_prompt, json_mode=True)

            else:
                # FIX: Inject additional context for all other paths
                context_injection = ""
                if invoice.additional_context:
                    context_injection = f"\n\nAdditional context from user:\n{invoice.additional_context}"
                    logger.info(f"Using user context: {len(invoice.additional_context)} chars")

                if invoice.file_type in ["png", "jpg", "jpeg"]:
                    # Image processing
                    b64_img = base64.b64encode(invoice.raw_content).decode('utf-8')
                    # Inject context into prompt
                    final_prompt = prompt + context_injection
                    response = await retry_async(provider.generate_with_image, final_prompt, b64_img, json_mode=True)
                elif invoice.file_type == "pdf":
                    # PDF processing - Try Mistral OCR first if configured
                    mistral_key = get_settings().mistral_api_key
                    mistral_text = ""

                    if mistral_key:
                        logger.info("Attempting extraction with Mistral OCR")
                        mistral_text = self._extract_with_mistral_ocr(invoice.raw_content)

                    if mistral_text:
                        full_prompt = f"{prompt}\n\nInvoice Content (OCR):\n{mistral_text}" + context_injection
                        response = await retry_async(provider.generate, full_prompt, json_mode=True)
                    else:
                        # Fallback to local pypdf
                        logger.info("Falling back to local pypdf extraction")
                        text_content = self._extract_pdf_text(invoice.raw_content)
                        if not text_content.strip():
                            # Fail loudly instead of sending bad image to generic LLM
                            raise ValueError("Could not extract text from PDF. Please use a text-based PDF or configure Mistral OCR for scanned documents.")

                        full_prompt = f"{prompt}\n\nInvoice Content:\n{text_content[:10000]}" + context_injection
                        response = await retry_async(provider.generate, full_prompt, json_mode=True)
                elif invoice.file_type in ["xlsx", "xls"]:
                    # Excel processing
                    text_content = self._extract_excel_text(invoice.raw_content)
                    full_prompt = f"{prompt}\n\nInvoice Content:\n{text_content[:10000]}" + context_injection
                    response = await retry_async(provider.generate, full_prompt, json_mode=True)
                else:
                    # CSV/Text processing
                    try:
                        text_content = invoice.raw_content.decode('utf-8')
                    except UnicodeDecodeError:
                        text_content = invoice.raw_content.decode('latin-1')
                    
                    full_prompt = f"{prompt}\n\nInvoice Content:\n{text_content[:10000]}" + context_injection
                    response = await retry_async(provider.generate, full_prompt, json_mode=True)

            # Clean response (remove markdown if present)
            cleaned = response.replace("```json", "").replace("```", "").strip()
            try:
                data = json.loads(cleaned)
            except json.JSONDecodeError as je:
                logger.error(f"JSON parsing failed: {je}. Raw response: {cleaned[:500]}")
                # Try to extract JSON from the response if it's embedded in text
                import re
                json_match = re.search(r'\{.*\}', cleaned, re.DOTALL)
                if json_match:
                    try:
                        data = json.loads(json_match.group())
                        logger.info("Successfully extracted JSON from malformed response")
                    except json.JSONDecodeError:
                        raise ValueError(f"Could not parse LLM response as JSON. Response started with: {cleaned[:200]}")
                else:
                    raise ValueError(f"Could not parse LLM response as JSON. Response started with: {cleaned[:200]}")
            # Parse invoice date (DD-MM-YYYY format)
            invoice_date = None
            raw_date = data.get("invoice_date")
            if raw_date:
                try:
                    invoice_date = datetime.strptime(raw_date, "%d-%m-%Y").date()
                    logger.info(f"Extracted invoice date: {invoice_date.isoformat()}")
                except ValueError:
                    logger.warning(f"Could not parse invoice date '{raw_date}', falling back to today")

            return data.get("items", []), invoice_date
            
        except Exception as e:
            logger.error(f"Extraction failed: {e}")
            # Fallback/Mock for demo if extraction fails heavily
            raise e

    def _generate_duty_breakdown(self, val_result, item: ProcessedLineItem, language: str = "en") -> str:
        """Generate markdown string explaining duty calculation."""
        lines = []

        # 1. Base value
        base_val = val_result.transaction_value
        lines.append(f"**{t('breakdown.base_value', language)}**: {base_val:,.2f} {val_result.currency}")

        # 2. Adjustments (Customs Value - Base Value)
        adjustments = val_result.customs_value - val_result.transaction_value

        if abs(adjustments) > 0.01:
            lines.append(f"**{t('breakdown.adjustments', language)}**: {adjustments:+,.2f} {val_result.currency}")

            # Extract specific adjustments from notes if available
            relevant_notes = [n for n in val_result.notes if any(k in n for k in ["Additions", "Deductions", "Freight", "Insurance"])]
            for note in relevant_notes:
                lines.append(f"- {note}")
        else:
            lines.append(f"**{t('breakdown.adjustments', language)}**: 0.00 {val_result.currency}")

        lines.append(f"**{t('breakdown.customs_value', language)}**: {val_result.customs_value:,.2f} {val_result.currency}")
        lines.append("---")

        # 3. Duty
        if item.preference_eligible:
            lines.append(f"**{t('breakdown.duty_rate', language)}**: 0.0% ({t('breakdown.preferential', language)}: {item.preference_agreement})")
            lines.append(f"**{t('breakdown.duty_amount', language)}**: 0.00 {val_result.currency}")
        else:
            rate = item.duty_rate or 0.0
            amount = item.duty_amount or 0.0
            lines.append(f"**{t('breakdown.duty_rate', language)}**: {rate:.2f}%")
            lines.append(f"**{t('breakdown.duty_amount', language)}**: {val_result.customs_value:,.2f} × {rate/100:.4f} = **{amount:,.2f} {val_result.currency}**")

        return "\n\n".join(lines)

    async def _process_single_item(self, item: ProcessedLineItem, assistant: Optional[CustomsAssistant] = None, job: Optional[BatchJob] = None, language: Optional[str] = None):
        """Process a single line item: Classify -> ECJ -> Origin -> Valuation."""
        assistant = assistant or self.assistant
        lang = language or (job.language if job else "en")
        
        # 1. Classification (with retry for transient errors)
        # Create Item manually to pass language
        classification_item = Item(
            description=item.description,
            material=item.material_info,
            intended_use=item.intended_use_info,
            language=lang
        )

        cl_result = await retry_async(
            assistant.classifier.classify,
            classification_item
        )
        item.taric_code = cl_result.taric_code
        item.taric_description = cl_result.description
        item.classification_reasoning = cl_result.reasoning
        item.confidence_reasoning = cl_result.confidence_reasoning
        item.classification_confidence = cl_result.confidence
        item.legal_notes = cl_result.legal_notes_used
        item.alternatives = cl_result.alternatives
        
        # 2. Origin — skip entirely if user declined origin check
        hs_code = item.taric_code[:6]
        
        if job and not job.check_origin:
            # User declined origin check — skip API call entirely
            logger.info(f"Item {item.line_number}: Origin check skipped by user")
            item.origin_confidence = ConfidenceLevel.LOW
            item.origin_reasoning = t("origin.skipped", lang=lang)
        else:
            # Handle missing origin - flag for review instead of defaulting to CN
            if not item.origin_country:
                item.origin_country = "UNKNOWN"
                item.origin_confidence = ConfidenceLevel.LOW
                item.clarification_needed = (item.clarification_needed or "") + "; Origin country not found in invoice - must be provided for accurate duty calculation"
                logger.warning(f"Item {item.line_number}: Origin country not extracted, flagged for review")
            
            # Build enriched origin query using job-level context
            target = (job.target_market if job else None) or "EU"
            agreement = (job.trade_agreement if job else None) or "auto-detect"
            manufacturing = (job.manufacturing_location if job else None) or "unknown"

            origin_q = t("origin.query_template", lang=lang).format(
                origin=item.origin_country,
                target=target,
                agreement=agreement,
                manufacturing=manufacturing
            )
            
            origin_result = await retry_async(
                assistant.determine_origin,
                hs_code,
                origin_q,
                language=lang
            )
            item.preference_eligible = origin_result.qualifies_preferential
            item.preference_agreement = origin_result.agreement
            item.origin_reasoning = origin_result.explanation
            item.origin_confidence = origin_result.confidence
        
        # Determine required documents based on origin rule
        item.required_documents = self._get_required_documents(
            item.preference_eligible or False,
            item.preference_agreement or ""
        )
        
        # 3. Valuation & Duty using Orchestrator
        # Map batch item to ValuationInput
        val_input = ValuationInput(
            base_price=Decimal(str(item.invoice_value or 0)),
            currency=item.currency or "EUR",
            invoice_date=job.invoice_date if job and job.invoice_date else date.today(),
            incoterm=item.incoterm,
            quantity=Decimal(str(item.quantity)) if item.quantity is not None else None,
            unit=item.unit
        )
        
        # Helper wrapper for orchestrator expectation (Item-like object)
        class BatchItemWrapper:
            def __init__(self, i):
                self.taric_code = i.taric_code
                self.country_of_origin = i.origin_country
                self.description = i.description

        # Calculate Customs Value
        val_result = self.valuation_orchestrator.calculate(
            val_input, 
            BatchItemWrapper(item)
        )
        
        item.customs_value = float(val_result.customs_value)
        item.valuation_confidence = ConfidenceLevel.HIGH if val_result.valuation_method != "Failed" else ConfidenceLevel.LOW
        
        # Hard failure: if valuation failed, mark item as error to prevent 0-duty declarations
        if val_result.valuation_method == "Failed":
            item.status = ItemStatus.ERROR
            item.error_message = t("valuation.failed", lang=lang)
            logger.error(f"Item {item.line_number}: Valuation failed — marking as ERROR to prevent 0-duty declaration")
            return item
        
        # Duty is now handled by the orchestrator
        # Override to 0 if preference applies (consistency with Chat mode)
        if item.preference_eligible:
            item.duty_rate = 0.0
            item.duty_amount = 0.0
        else:
            item.duty_rate = val_result.duty_rate or 0.0
            item.duty_amount = val_result.duty_amount or 0.0
        
        # Capture breakdown string
        item.duty_breakdown = self._generate_duty_breakdown(val_result, item, language=lang)

        # Generate clarification prompt for low-confidence items
        if item.is_reclassification:
            # On reclassification: clear clarification if confidence improved
            if item.classification_confidence != ConfidenceLevel.LOW and item.origin_confidence != ConfidenceLevel.LOW:
                item.clarification_needed = ""
            # else: keep existing clarification (don't overwrite with generic prompt)
        else:
            # Initial classification: auto-generate clarification for low-confidence
            if item.classification_confidence == ConfidenceLevel.LOW or item.origin_confidence == ConfidenceLevel.LOW:
                item.clarification_needed = await generate_clarification_prompt_llm(item)
        
        return item
