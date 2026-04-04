import base64
import io
import json
import logging
from datetime import datetime, date
from typing import Dict, List, Optional, Tuple, Any

import pandas as pd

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

from customs_assistant.batch.models import UploadedInvoice
from customs_assistant.core.llm_providers import get_llm_provider
from customs_assistant.core.config import get_valuation_config, get_settings
from customs_assistant.core.utils import retry_async

logger = logging.getLogger(__name__)


class DocumentExtractor:
    """Extracts text and structured data from uploaded invoices."""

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
            return "\f".join(text_parts)  # form-feed preserves page boundaries for chunker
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

    async def _extract_with_mistral_ocr(self, content: bytes, max_retries: int = 3) -> str:
        """Extract text from PDF using Mistral OCR with retry for transient errors."""
        api_key = get_settings().mistral_api_key
        if not api_key or not HAS_MISTRAL:
            logger.warning("Mistral OCR requested but not available (key missing or lib missing)")
            return ""

        import asyncio
        last_exception = None
        client = Mistral(api_key=api_key)
        b64_content = base64.b64encode(content).decode('utf-8')
        for attempt in range(max_retries):
            try:
                
                # Use data URI for file content
                response = await client.ocr.process_async(
                    document={
                        "type": "document_url",
                        "document_url": f"data:application/pdf;base64,{b64_content}"
                    },
                    model="mistral-ocr-latest",
                    extract_header=True,
                    extract_footer=True,
                )
                
                # Combine pages (include header/footer extracted by Mistral)
                full_text = []
                for page in response.pages:
                    header = getattr(page, 'header', None) or ""
                    footer = getattr(page, 'footer', None) or ""
                    page_md = f"{header}\n\n{page.markdown}" if header else page.markdown
                    if footer:
                        page_md = f"{page_md}\n\n{footer}"
                    full_text.append(page_md)
                    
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
                await asyncio.sleep(delay)
        
        logger.error(f"Mistral OCR failed after {max_retries} attempts: {last_exception}")
        return ""

    async def extract_items(self, invoice: UploadedInvoice, rate_limiter: Optional[Any] = None) -> Tuple[List[Dict], Optional[date]]:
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
        
        IMPORTANT: Only extract physical GOODS line items (products, merchandise).
        Do NOT extract transport/freight charges, shipping costs, or vehicle/truck references as items.
        If the file is an image, extract purely from visual data.
        JSON ONLY. No markdown formatting.
        """
        
        try:
            settings = get_settings()
            
            text_content = ""
            source = ""
            is_image = False
            
            # Check if OCR is already verified - skip re-extraction
            if invoice.ocr_verified and invoice.additional_context:
                logger.info(f"Using OCR-verified text, skipping re-extraction. Length: {len(invoice.additional_context)}")
                text_content = invoice.additional_context
                source = "ocr_verified"  # NB: page markers from Mistral OCR are lost after user editing; chunker falls back to line-based splitting
            else:
                if invoice.file_type in ["png", "jpg", "jpeg"]:
                    is_image = True
                elif invoice.file_type == "pdf":
                    mistral_key = settings.mistral_api_key
                    if mistral_key:
                        logger.info("Attempting extraction with Mistral OCR")
                        text_content = await self._extract_with_mistral_ocr(invoice.raw_content)
                        source = "mistral_ocr"
                    
                    if not text_content: # Fallback to local
                        logger.info("Falling back to local pypdf extraction")
                        text_content = self._extract_pdf_text(invoice.raw_content)
                        source = "pypdf"
                        if not text_content.strip():
                            raise ValueError("Could not extract text from PDF. Please use a text-based PDF or configure Mistral OCR for scanned documents.")
                elif invoice.file_type in ["xlsx", "xls"]:
                    text_content = self._extract_excel_text(invoice.raw_content)
                    source = "excel"
                else:
                    try:
                        text_content = invoice.raw_content.decode('utf-8')
                    except UnicodeDecodeError:
                        text_content = invoice.raw_content.decode('latin-1')
                    source = "csv"

            # NEW: chunking gate
            if not is_image and settings.chunking_enabled:
                from customs_assistant.batch.chunker import DocumentChunker
                from customs_assistant.batch.chunked_extractor import ChunkedExtractor
                
                chunker = DocumentChunker(
                    max_chars_per_chunk=settings.chunk_max_chars,
                    overlap_pages=settings.chunk_overlap_pages,
                )
                if chunker.needs_chunking(text_content):
                    logger.info(f"Document exceeds chunk threshold "
                                f"({len(text_content)} chars), using chunked extraction")
                    extractor = ChunkedExtractor(provider, chunker, rate_limiter)
                    return await extractor.extract_all(
                        text_content, source, invoice.additional_context or "")

            # Single-call extraction path
            context_injection = ""
            if not invoice.ocr_verified and invoice.additional_context:
                context_injection = f"\n\nAdditional context from user:\n{invoice.additional_context}"
                logger.info(f"Using user context: {len(invoice.additional_context)} chars")

            if is_image:
                b64_img = base64.b64encode(invoice.raw_content).decode('utf-8')
                final_prompt = prompt + context_injection
                response = await retry_async(provider.generate_with_image, final_prompt, b64_img, json_mode=True)
            else:
                content_header = "Invoice Content (OCR):" if source == "mistral_ocr" else "Invoice Content:"
                full_prompt = f"{prompt}\n\n{content_header}\n{text_content}{context_injection}"
                response = await retry_async(provider.generate, full_prompt, json_mode=True, max_tokens=8192)

            # Clean response (remove markdown if present)
            cleaned = response.replace("```json", "").replace("```", "").strip()
            try:
                data = json.loads(cleaned, strict=False)
            except json.JSONDecodeError as je:
                logger.error(f"JSON parsing failed: {je}. Raw response: {cleaned[:500]}")
                import re
                
                # Try to extract JSON from the response if it's embedded in text
                json_match = re.search(r'\{.*\}', cleaned, re.DOTALL)
                success_overall = False
                data = {"items": []}
                
                if json_match:
                    try:
                        data = json.loads(json_match.group(), strict=False)
                        success_overall = True
                        logger.info("Successfully extracted JSON from malformed response")
                    except json.JSONDecodeError:
                        pass
                
                if not success_overall:
                    # Robust fallback: extract individual item fragments
                    logger.warning("JSON still invalid, attempting regex item extraction fallback")
                    
                    # Also attempt to find invoice_date
                    date_match = re.search(r'"invoice_date"\s*:\s*"([^"]+)"', cleaned)
                    if date_match:
                        data["invoice_date"] = date_match.group(1)
                        
                    # Extract item objects safely via regex
                    for match_obj in re.finditer(r'\{[^{}]*"description"[^{}]*\}', cleaned, re.DOTALL):
                        try:
                            # Use strict=False to handle potential control characters
                            item_data = json.loads(match_obj.group(), strict=False)
                            data["items"].append(item_data)
                        except json.JSONDecodeError:
                            pass
                    
                    if not data["items"]:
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
