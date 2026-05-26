import base64
import io
import json
import logging
import re
from datetime import date
from typing import Any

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

from customs_assistant.batch.document_intelligence import DocumentReconciler
from customs_assistant.batch.document_intelligence.signal_dictionaries import (
    line_item_aliases,
    normalize_language_codes,
)
from customs_assistant.batch.language_detection import detect_document_languages
from customs_assistant.batch.models import UploadedInvoice
from customs_assistant.batch.text_normalization import normalize_ocr_text
from customs_assistant.batch.trade_dates import (
    TradeDocumentDateParseResult,
    TradeDocumentDateStatus,
    parse_trade_document_date,
)
from customs_assistant.core.config import get_settings, get_valuation_config
from customs_assistant.core.llm_providers import get_llm_provider
from customs_assistant.core.utils import retry_async

logger = logging.getLogger(__name__)


class DocumentExtractor:
    """Extracts text and structured data from uploaded invoices."""

    _TRANSPORT_PRODUCT_LABEL_RE = re.compile(r"\b(?:produkt|product)\b", re.IGNORECASE)
    _TRANSPORT_PRODUCT_TAIL_RE = re.compile(
        r"\b(?:produkt|product)\b\s*[:\-]?\s*(?P<description>.+)",
        re.IGNORECASE,
    )
    _TRANSPORT_STOP_TERMS = (
        "fracht",
        "freight",
        "transport",
        "lkw",
        "truck",
        "aufl",
        "cont",
        "container",
        "gewicht",
        "weight",
        "betrag",
        "amount",
        "netto",
        "brutto",
        "umsatzsteuer",
        "lade-nr",
        "ref.nr",
        "auftragsnr",
        "von:",
        "nach:",
        "транспорт",
        "превоз",
        "тегло",
        "сума",
        "от:",
        "до:",
    )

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

    def _normalize_ocr_text(self, text_content: str) -> str:
        """Convert OCR HTML/markdown fragments into line-oriented plain text.

        Args:
            text_content: Raw OCR text, possibly containing HTML table tags.

        Returns:
            Plain text with table rows and line breaks preserved where possible.
        """

        return normalize_ocr_text(text_content).normalized_text

    def _annotate_invoice_date_parse_result(
        self,
        items: list[dict],
        parse_result: TradeDocumentDateParseResult,
    ) -> list[dict]:
        """Attach invoice-date review metadata to extracted legacy items.

        Args:
            items: Extracted item dictionaries.
            parse_result: Structured date parse result.

        Returns:
            Items with invoice date metadata and review messages added.
        """

        parsed_text = (
            parse_result.parsed_date.isoformat()
            if parse_result.parsed_date is not None
            else None
        )
        for item in items:
            item["invoice_date_raw"] = parse_result.raw_text
            item["invoice_date_parsed"] = parsed_text
            item["invoice_date_parse_status"] = parse_result.status.value
            item["invoice_date_requires_confirmation"] = (
                parse_result.requires_confirmation
            )
            if parse_result.requires_confirmation:
                item["manual_signoff_required"] = True
                missing = item.setdefault("missing_information", [])
                if isinstance(missing, list):
                    for message in parse_result.missing_information:
                        if message not in missing:
                            missing.append(message)
        return items

    def _clean_transport_product_description(self, raw_description: str) -> str | None:
        """Clean a product descriptor found inside a transport invoice row.

        Args:
            raw_description: Text following a product label.

        Returns:
            A goods description, or None when the candidate is not classifiable goods.
        """

        description = re.sub(r"\s+", " ", raw_description).strip(" :-")
        description = re.sub(
            r"\b(?:gewicht|weight|fracht|freight|betrag|amount|netto)\b.*$|"
            r"(?:тегло|транспорт|превоз|сума).*$",
            "",
            description,
            flags=re.IGNORECASE,
        )
        description = re.sub(
            r"\b\d{1,3}(?:[.,]\d{2})?\s*(?:EUR|USD|GBP|BGN)\b.*$",
            "",
            description,
            flags=re.IGNORECASE,
        )
        description = re.sub(
            r"^\d+(?:[.,]\d+)?\s*(?:EWP|PAL|PK|CT|COLLI|KOLLI|PCS|PCE|STK|KRT|BOX|CARTONS?|PALETTEN?)?\s*",
            "",
            description,
            flags=re.IGNORECASE,
        ).strip(" :-")
        description = re.sub(
            r"^(?:EWP|PAL|PK|CT|COLLI|KOLLI|PCS|PCE|STK|KRT|BOX|CARTONS?|PALETTEN?)\s+",
            "",
            description,
            flags=re.IGNORECASE,
        ).strip(" :-")

        if len(description) < 3 or not any(char.isalpha() for char in description):
            return None

        lowered = description.lower()
        if any(term in lowered for term in self._TRANSPORT_STOP_TERMS):
            return None

        return description

    def _transport_product_tail_from_line(
        self,
        line: str,
        labels: list[str],
    ) -> str | None:
        """Extract goods text after a multilingual transport product label.

        Args:
            line: OCR line.
            labels: Applied line-item description labels.

        Returns:
            Product description tail, or None.
        """

        for label in sorted(labels, key=len, reverse=True):
            pattern = re.compile(
                rf"(?<![\w-]){re.escape(label)}(?![\w-])"
                rf"\s*[:#№-]?\s*(?P<description>.+)$",
                re.IGNORECASE,
            )
            match = pattern.search(line)
            if match:
                return match.group("description")
        return None

    def _extract_transport_goods_items(self, text_content: str) -> list[dict[str, object]]:
        """Extract goods descriptors from transport invoices when LLM extraction is empty.

        Transport/freight invoices can name the shipped goods without being the
        commercial invoice. In that case the goods should remain classifiable,
        but the freight amount must not be reused as the goods value.

        Args:
            text_content: OCR text used for extraction.

        Returns:
            Deduplicated item dictionaries suitable for the batch pipeline.
        """

        normalized_text = self._normalize_ocr_text(text_content)
        language_context = detect_document_languages(normalized_text)
        applied_language_codes = normalize_language_codes(
            language_context.applied_language_packs
        )
        description_labels = line_item_aliases(applied_language_codes, "description")
        currency_match = re.search(r"\b(EUR|USD|GBP|BGN|CHF|TRY)\b", normalized_text)
        currency = currency_match.group(1) if currency_match else "EUR"
        items: list[dict[str, object]] = []
        seen: set[str] = set()

        for line in normalized_text.splitlines():
            product_tail = self._transport_product_tail_from_line(
                line,
                description_labels,
            )
            if product_tail is None:
                legacy_match = self._TRANSPORT_PRODUCT_TAIL_RE.search(line)
                product_tail = (
                    legacy_match.group("description") if legacy_match else None
                )
            if product_tail is None:
                continue
            description = self._clean_transport_product_description(
                product_tail
            )
            if description is None:
                continue

            key = description.casefold()
            if key in seen:
                continue
            seen.add(key)
            items.append(
                {
                    "description": description,
                    "value": None,
                    "currency": currency,
                    "incoterm": None,
                    "origin_country": None,
                    "missing_information": [
                        "Commercial invoice value missing; product detected from transport/freight document.",
                        "Review commercial invoice, quantity, and goods value before valuation.",
                    ],
                    "manual_signoff_required": True,
                }
            )

        return items

    def _rejected_goods_candidates(self, text_content: str) -> set[str]:
        """Return goods candidate descriptions explicitly ignored by the reviewer.

        Args:
            text_content: Verified OCR context including field_* summary lines.

        Returns:
            Case-folded goods descriptions the reviewer rejected.
        """

        candidates: dict[str, str] = {}
        decisions: dict[str, str] = {}
        for line in text_content.splitlines():
            candidate_match = re.match(
                r"\s*GOODS CANDIDATE (?P<idx>\d+)\s*:\s*(?P<value>.+?)\s*$",
                line,
                flags=re.IGNORECASE,
            )
            if candidate_match:
                candidates[candidate_match.group("idx")] = candidate_match.group(
                    "value"
                ).strip()
                continue
            decision_match = re.match(
                r"\s*GOODS CANDIDATE (?P<idx>\d+) DECISION\s*:\s*(?P<value>.+?)\s*$",
                line,
                flags=re.IGNORECASE,
            )
            if decision_match:
                decisions[decision_match.group("idx")] = decision_match.group(
                    "value"
                ).strip().lower()

        rejected: set[str] = set()
        for idx, decision in decisions.items():
            if decision in {"ignore", "reject", "rejected", "no"} and candidates.get(idx):
                rejected.add(candidates[idx].casefold())
        return rejected

    def _filter_rejected_goods_items(
        self,
        items: list[dict],
        text_content: str,
    ) -> list[dict]:
        """Remove items the reviewer explicitly ignored in the evidence panel.

        Args:
            items: Extracted item dictionaries.
            text_content: Verified OCR context including field_* summary lines.

        Returns:
            Items excluding rejected goods candidates.
        """

        rejected = self._rejected_goods_candidates(text_content)
        if not rejected:
            return items

        filtered: list[dict] = []
        for item in items:
            description = str(item.get("description", "")).casefold()
            if any(
                description == candidate
                or candidate in description
                or description in candidate
                for candidate in rejected
            ):
                logger.info(
                    "Skipping reviewer-ignored goods candidate during extraction"
                )
                continue
            filtered.append(item)
        return filtered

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

    async def extract_items(self, invoice: UploadedInvoice, rate_limiter: Any | None = None) -> tuple[list[dict], date | None]:
        """
        Extract line items from invoice using LLM (Mistral/GPT/Gemini).
        """
        config = get_valuation_config()
        provider = get_llm_provider(config)

        prompt = """
        Extract all line items and the invoice date from this invoice.
        Return a JSON object with:
        - "invoice_date": string (preserve the raw document date value; do not invent a date)
        - "items": a list of objects, each with:
          - "description": string (detailed product description)
          - "value": number or null (unit price * quantity, or total line value)
          - "currency": string (ISO code, e.g., EUR, USD)
          - "incoterm": string (if available, e.g., CIF, FOB)
          - "origin_country": string (ISO 2 code if available, e.g., CN, US)
          - "missing_information": list of strings (only if a required data point is missing)

        IMPORTANT: Only extract physical GOODS line items (products, merchandise).
        Do NOT extract transport/freight charges, shipping costs, or vehicle/truck references as items.
        If a freight/transport document names the physical shipped goods, extract that goods
        descriptor, set "value" to null, and add missing_information explaining that the
        commercial invoice value is missing. Never use a freight charge as goods value.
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
                from customs_assistant.batch.chunked_extractor import ChunkedExtractor
                from customs_assistant.batch.chunker import DocumentChunker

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
                        raise ValueError(
                            "Could not parse LLM response as JSON. "
                            f"Response started with: {cleaned[:200]}"
                        ) from None
            invoice_date = None
            raw_date = data.get("invoice_date")
            date_source = str(raw_date) if raw_date else text_content
            date_parse = parse_trade_document_date(date_source)
            if date_parse.is_reliable:
                invoice_date = date_parse.parsed_date
                logger.info(
                    "Extracted invoice date from document OCR: %s",
                    invoice_date.isoformat() if invoice_date else None,
                )
            elif date_parse.status != TradeDocumentDateStatus.MISSING:
                logger.warning(
                    "Invoice date requires review: raw=%r status=%s",
                    date_parse.raw_text,
                    date_parse.status.value,
                )

            if not data.get("items") and text_content:
                document_bundle = DocumentReconciler().reconcile_text(
                    text_content,
                    filename=invoice.filename,
                    source_type=source or "ocr",
                )
                fallback_items = document_bundle.extraction_items()
                if not fallback_items:
                    fallback_items = self._extract_transport_goods_items(text_content)
                if fallback_items:
                    logger.warning(
                        "LLM extraction returned no goods; recovered %d goods descriptor(s) "
                        "from transport/freight document text",
                        len(fallback_items),
                    )
                    data["items"] = fallback_items

            if data.get("items") and text_content:
                data["items"] = self._filter_rejected_goods_items(
                    data.get("items", []),
                    text_content,
                )

            items = self._annotate_invoice_date_parse_result(
                data.get("items", []),
                date_parse,
            )
            return items, invoice_date

        except Exception as e:
            logger.error(f"Extraction failed: {e}")
            # Fallback/Mock for demo if extraction fails heavily
            raise e
