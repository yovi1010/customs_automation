import asyncio
import base64
import hashlib
import inspect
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
from customs_assistant.batch.models import OcrResult, UploadedInvoice
from customs_assistant.batch.text_normalization import normalize_ocr_text
from customs_assistant.batch.trade_dates import (
    TradeDocumentDateParseResult,
    TradeDocumentDateStatus,
    parse_trade_document_date,
)
from customs_assistant.core.config import get_settings, get_valuation_config
from customs_assistant.core.llm_providers import get_llm_provider
from customs_assistant.core.utils import RETRYABLE_STATUS_CODES, retry_async

logger = logging.getLogger(__name__)

INVOICE_EXTRACTION_PROMPT = """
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

REJECTION_SIMILARITY_THRESHOLD = 0.8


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
        """Extract text from PDF bytes.

        Args:
            content: PDF bytes.

        Returns:
            Extracted text with form-feed page separators, or an empty string.

        Raises:
            This compatibility wrapper logs extraction failures and returns an
            empty string instead of raising.
        """

        self._last_pdf_error = None
        self._last_pdf_error_type = None
        if not HAS_PYPDF:
            logger.warning("pypdf not installed, cannot extract PDF text")
            self._last_pdf_error = "pypdf is not installed"
            self._last_pdf_error_type = "provider_unavailable"
            return ""
        try:
            reader = pypdf.PdfReader(io.BytesIO(content))
            text_parts = []
            for page in reader.pages:
                text_parts.append(page.extract_text() or "")
            return "\f".join(text_parts)  # form-feed preserves page boundaries for chunker
        except Exception as e:
            logger.error(f"PDF extraction failed: {e}")
            self._last_pdf_error = str(e)
            self._last_pdf_error_type = type(e).__name__
            return ""

    def _extract_excel_text(self, content: bytes) -> str:
        """Extract text from Excel bytes as CSV-like format. Reads all sheets.

        Args:
            content: Excel workbook bytes.

        Returns:
            CSV-like text for all non-empty sheets, or an empty string.

        Raises:
            This compatibility wrapper logs extraction failures and returns an
            empty string instead of raising.
        """

        self._last_excel_error = None
        self._last_excel_error_type = None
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
            self._last_excel_error = str(e)
            self._last_excel_error_type = type(e).__name__
            return ""

    def _extract_pypdf_result(self, content: bytes) -> OcrResult:
        """Extract PDF text with structured failure and empty-document metadata.

        Args:
            content: PDF bytes.

        Returns:
            Structured OCR result for local pypdf extraction.

        Raises:
            This method does not raise provider errors; failures are encoded in
            ``OcrResult.error`` and ``OcrResult.error_type``.
        """

        text = self._extract_pdf_text(content)
        error = getattr(self, "_last_pdf_error", None)
        error_type = getattr(self, "_last_pdf_error_type", None)
        if error:
            return OcrResult(
                text=text,
                source="pypdf",
                error=error,
                error_type=error_type,
                retries_attempted=0,
                page_confidences=[],
                warnings=["Local PDF text extraction failed."],
            )
        if not text.strip():
            return OcrResult(
                text="",
                source="empty",
                error=None,
                error_type=None,
                retries_attempted=0,
                page_confidences=[],
                warnings=["Document contains no extractable text."],
            )
        return OcrResult(
            text=text,
            source="pypdf",
            error=None,
            error_type=None,
            retries_attempted=0,
            page_confidences=[],
            warnings=[],
        )

    def _extract_excel_result(self, content: bytes) -> OcrResult:
        """Extract Excel text with structured failure and empty-document metadata.

        Args:
            content: Excel workbook bytes.

        Returns:
            Structured OCR result for Excel extraction.

        Raises:
            This method does not raise provider errors; failures are encoded in
            ``OcrResult.error`` and ``OcrResult.error_type``.
        """

        text = self._extract_excel_text(content)
        error = getattr(self, "_last_excel_error", None)
        error_type = getattr(self, "_last_excel_error_type", None)
        if error:
            return OcrResult(
                text=text,
                source="excel",
                error=error,
                error_type=error_type,
                retries_attempted=0,
                page_confidences=[],
                warnings=["Excel text extraction failed."],
            )
        if not text.strip():
            return OcrResult(
                text="",
                source="empty",
                error=None,
                error_type=None,
                retries_attempted=0,
                page_confidences=[],
                warnings=["Document contains no extractable text."],
            )
        return OcrResult(
            text=text,
            source="excel",
            error=None,
            error_type=None,
            retries_attempted=0,
            page_confidences=[],
            warnings=[],
        )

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
                rejected.add(self._normalize_rejection_text(candidates[idx]))
        return rejected

    def _normalize_rejection_text(self, value: str) -> str:
        """Normalize goods text for exact rejection matching.

        Args:
            value: Goods description candidate.

        Returns:
            Lowercase alphanumeric token string with normalized whitespace.

        Raises:
            This method does not raise.
        """

        return " ".join(self._rejection_tokens(value))

    def _rejection_tokens(self, value: str) -> list[str]:
        """Tokenize goods text for set-similarity rejection matching.

        Args:
            value: Goods description candidate.

        Returns:
            Stable alphanumeric tokens with very short noise tokens removed.

        Raises:
            This method does not raise.
        """

        return [
            token
            for token in re.split(r"\W+", value.casefold())
            if len(token) > 1
        ]

    def _matches_rejected_candidate(self, description: str, candidate: str) -> bool:
        """Return whether an extracted item matches a rejected candidate.

        Args:
            description: Extracted item description.
            candidate: Normalized rejected goods candidate.

        Returns:
            True for exact normalized equality or high Jaccard token similarity.

        Raises:
            This method does not raise.
        """

        normalized_description = self._normalize_rejection_text(description)
        if not normalized_description or not candidate:
            return False
        if normalized_description == candidate:
            return True

        description_tokens = set(normalized_description.split())
        candidate_tokens = set(candidate.split())
        if not description_tokens or not candidate_tokens:
            return False
        similarity = len(description_tokens & candidate_tokens) / len(
            description_tokens | candidate_tokens
        )
        return similarity >= REJECTION_SIMILARITY_THRESHOLD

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
            description = str(item.get("description", ""))
            if any(
                self._matches_rejected_candidate(description, candidate)
                for candidate in rejected
            ):
                logger.info(
                    "Skipping reviewer-ignored goods candidate during extraction"
                )
                continue
            filtered.append(item)
        return filtered

    def _is_transient_ocr_error(self, exc: Exception) -> bool:
        """Determine whether an OCR provider error should be retried.

        Args:
            exc: Provider or SDK exception raised by the OCR call.

        Returns:
            True when the exception carries a retryable HTTP status or transient
            transport error type.

        Raises:
            This method does not raise.
        """

        status = getattr(exc, "status_code", None)
        if isinstance(status, int):
            return status in RETRYABLE_STATUS_CODES

        response = getattr(exc, "response", None)
        response_status = getattr(response, "status_code", None)
        if isinstance(response_status, int):
            return response_status in RETRYABLE_STATUS_CODES

        if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
            return True

        exc_name = type(exc).__module__ + "." + type(exc).__qualname__
        if "RateLimit" in exc_name:
            return True
        return "Timeout" in exc_name

    def _mistral_page_confidence(self, page: object) -> float | None:
        """Read a page confidence value from common Mistral response shapes.

        Args:
            page: Page object returned by the Mistral OCR SDK.

        Returns:
            Confidence value normalized to 0.0-1.0, or None when absent.

        Raises:
            This method does not raise.
        """

        candidates = (
            getattr(page, "confidence", None),
            getattr(page, "page_confidence", None),
            getattr(page, "ocr_confidence", None),
            getattr(page, "score", None),
        )
        metadata = getattr(page, "metadata", None)
        if metadata is not None:
            candidates += (
                getattr(metadata, "confidence", None),
                getattr(metadata, "page_confidence", None),
            )
        for candidate in candidates:
            if isinstance(candidate, int | float):
                confidence = float(candidate)
                if confidence > 1:
                    confidence = confidence / 100
                return max(0.0, min(1.0, confidence))
        return None

    def _mistral_page_text(self, page: object) -> str:
        """Render one Mistral OCR page as markdown text.

        Args:
            page: Page object returned by the Mistral OCR SDK.

        Returns:
            Page text with header and footer included when available.

        Raises:
            This method does not raise.
        """

        header = getattr(page, "header", None) or ""
        footer = getattr(page, "footer", None) or ""
        markdown = getattr(page, "markdown", None) or ""
        page_md = f"{header}\n\n{markdown}" if header else markdown
        if footer:
            page_md = f"{page_md}\n\n{footer}"
        return page_md

    async def _extract_mistral_ocr_result(
        self,
        content: bytes,
        max_retries: int = 3,
        retry_base_delay: float = 1.0,
    ) -> OcrResult:
        """Extract text from PDF using Mistral OCR with structured retry data.

        Args:
            content: PDF bytes.
            max_retries: Maximum attempts including the first call.
            retry_base_delay: Exponential retry delay base in seconds.

        Returns:
            Structured OCR result with provider errors, retries, page confidence,
            and reviewer warnings.

        Raises:
            This method captures OCR provider errors into ``OcrResult``.
        """

        settings = get_settings()
        api_key = settings.mistral_api_key
        if not api_key or not HAS_MISTRAL:
            logger.warning(
                "Mistral OCR requested but not available (key missing or lib missing)"
            )
            return OcrResult(
                text="",
                source="mistral_ocr",
                error="Mistral OCR is unavailable.",
                error_type="provider_unavailable",
                retries_attempted=0,
                page_confidences=[],
                warnings=["Mistral OCR was unavailable; local PDF fallback is required."],
            )

        last_exception: Exception | None = None
        retries_attempted = 0
        client = Mistral(api_key=api_key)
        b64_content = base64.b64encode(content).decode("utf-8")
        for attempt in range(max_retries):
            try:
                response = await client.ocr.process_async(
                    document={
                        "type": "document_url",
                        "document_url": f"data:application/pdf;base64,{b64_content}",
                    },
                    model="mistral-ocr-latest",
                    extract_header=True,
                    extract_footer=True,
                )

                full_text: list[str] = []
                confidences: list[float] = []
                warnings: list[str] = []
                low_confidence_threshold = float(
                    getattr(settings, "ocr_low_confidence_threshold", 0.85)
                )
                for page_index, page in enumerate(response.pages, 1):
                    full_text.append(self._mistral_page_text(page))
                    confidence = self._mistral_page_confidence(page)
                    if confidence is None:
                        continue
                    confidences.append(confidence)
                    if confidence < low_confidence_threshold:
                        warnings.append(
                            f"OCR confidence is low on page {page_index} "
                            f"({confidence:.2f}); review this page manually."
                        )

                text = "\n\n---\n\n".join(full_text)
                source = "mistral_ocr" if text.strip() else "empty"
                if not text.strip():
                    warnings.append("Mistral OCR returned no extractable text.")
                return OcrResult(
                    text=text,
                    source=source,
                    error=None,
                    error_type=None,
                    retries_attempted=retries_attempted,
                    page_confidences=confidences,
                    warnings=warnings,
                )

            except Exception as e:
                last_exception = e
                if self._is_transient_ocr_error(e) and attempt < max_retries - 1:
                    retries_attempted += 1
                    delay = retry_base_delay * (2**attempt)
                    logger.warning(
                        "Mistral OCR transient error (attempt %d/%d): %s. "
                        "Retrying in %.1fs.",
                        attempt + 1,
                        max_retries,
                        e,
                        delay,
                    )
                    await asyncio.sleep(delay)
                    continue

                logger.error(
                    "Mistral OCR failed (attempt %d/%d): %s",
                    attempt + 1,
                    max_retries,
                    e,
                )
                return OcrResult(
                    text="",
                    source="mistral_ocr",
                    error=str(e),
                    error_type=type(e).__name__,
                    retries_attempted=retries_attempted,
                    page_confidences=[],
                    warnings=["Mistral OCR failed; local PDF fallback is required."],
                )

        return OcrResult(
            text="",
            source="mistral_ocr",
            error=str(last_exception) if last_exception else "Mistral OCR failed.",
            error_type=type(last_exception).__name__ if last_exception else "UnknownError",
            retries_attempted=retries_attempted,
            page_confidences=[],
            warnings=["Mistral OCR failed; local PDF fallback is required."],
        )

    async def _extract_with_mistral_ocr(
        self,
        content: bytes,
        max_retries: int = 3,
    ) -> str:
        """Extract text from PDF using Mistral OCR.

        Args:
            content: PDF bytes.
            max_retries: Maximum attempts including the first call.

        Returns:
            Extracted OCR text, or an empty string on failure.

        Raises:
            This compatibility wrapper captures OCR failures as empty text.
        """

        return (
            await self._extract_mistral_ocr_result(content, max_retries=max_retries)
        ).text

    def _decode_plain_text_result(self, content: bytes) -> OcrResult:
        """Decode uploaded plain text or CSV content.

        Args:
            content: Uploaded file bytes.

        Returns:
            Structured extraction result for decoded text.

        Raises:
            This method does not raise for encoding fallback failures.
        """

        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            text = content.decode("latin-1")

        if not text.strip():
            return OcrResult(
                text="",
                source="empty",
                error=None,
                error_type=None,
                retries_attempted=0,
                page_confidences=[],
                warnings=["Document contains no extractable text."],
            )
        return OcrResult(
            text=text,
            source="excel",
            error=None,
            error_type=None,
            retries_attempted=0,
            page_confidences=[],
            warnings=["Plain text/CSV input has no original page provenance."],
        )

    def _merge_ocr_warnings(self, *results: OcrResult) -> list[str]:
        """Merge structured OCR warnings without duplicates.

        Args:
            *results: OCR results whose warnings should be combined.

        Returns:
            Warning messages in first-seen order.

        Raises:
            This method does not raise.
        """

        warnings: list[str] = []
        seen: set[str] = set()
        for result in results:
            for warning in result.warnings:
                if warning not in seen:
                    warnings.append(warning)
                    seen.add(warning)
        return warnings

    async def _resolve_invoice_text(
        self,
        invoice: UploadedInvoice,
    ) -> tuple[OcrResult, str, bool]:
        """Resolve invoice text and chunking source for extraction.

        Args:
            invoice: Uploaded invoice metadata and bytes.

        Returns:
            Tuple of structured OCR result, source string for chunking, and
            whether the upload should use image extraction.

        Raises:
            This method does not raise OCR provider failures; they are encoded
            in the returned ``OcrResult``.
        """

        settings = get_settings()
        if invoice.ocr_verified and invoice.additional_context:
            logger.info(
                "Using OCR-verified text, skipping re-extraction. Length: %d",
                len(invoice.additional_context),
            )
            return (
                OcrResult(
                    text=invoice.additional_context,
                    source="ocr_verified",
                    error=None,
                    error_type=None,
                    retries_attempted=0,
                    page_confidences=[],
                    warnings=[
                        "Reviewer-edited OCR text may have degraded page provenance."
                    ],
                ),
                "ocr_verified",
                False,
            )

        if invoice.file_type in ["png", "jpg", "jpeg"]:
            return (
                OcrResult(
                    text="",
                    source="empty",
                    error=None,
                    error_type=None,
                    retries_attempted=0,
                    page_confidences=[],
                    warnings=[],
                ),
                "empty",
                True,
            )

        if invoice.file_type == "pdf":
            if settings.mistral_api_key:
                logger.info("Attempting extraction with Mistral OCR")
                mistral_result = await self._extract_mistral_ocr_result(
                    invoice.raw_content
                )
                if mistral_result.text.strip():
                    return mistral_result, "mistral_ocr", False

                logger.warning(
                    "Mistral OCR failed or returned empty text; falling back to local pypdf extraction."
                )
                pypdf_result = self._extract_pypdf_result(invoice.raw_content)
                warnings = self._merge_ocr_warnings(mistral_result, pypdf_result)
                if pypdf_result.text.strip():
                    return (
                        pypdf_result.model_copy(update={"warnings": warnings}),
                        "pypdf",
                        False,
                    )
                if pypdf_result.error:
                    return (
                        pypdf_result.model_copy(update={"warnings": warnings}),
                        "pypdf",
                        False,
                    )
                return (
                    pypdf_result.model_copy(
                        update={
                            "error": mistral_result.error,
                            "error_type": mistral_result.error_type,
                            "warnings": [
                                *warnings,
                                "Mistral OCR failed and local PDF fallback returned no text."
                            ],
                        }
                    ),
                    "empty",
                    False,
                )

            return self._extract_pypdf_result(invoice.raw_content), "pypdf", False

        if invoice.file_type in ["xlsx", "xls"]:
            return self._extract_excel_result(invoice.raw_content), "excel", False

        return self._decode_plain_text_result(invoice.raw_content), "csv", False

    async def extract_document_text(self, invoice: UploadedInvoice) -> OcrResult:
        """Extract uploaded invoice text as a structured OCR result.

        Args:
            invoice: Uploaded invoice metadata and bytes.

        Returns:
            Structured extraction result for downstream error handling.

        Raises:
            This method does not raise OCR provider failures; they are encoded
            in the returned ``OcrResult``.
        """

        result, _source, _is_image = await self._resolve_invoice_text(invoice)
        return result

    def _estimate_invoice_line_count(self, text_content: str) -> int:
        """Estimate how many invoice line rows are present in extracted text.

        Args:
            text_content: OCR or text invoice content.

        Returns:
            Approximate count of line-item-looking rows.

        Raises:
            This method does not raise.
        """

        line_pattern = re.compile(
            r"^\s*(?:line\s+)?\d{1,4}(?:[\s,.;:\-|)]|$)",
            re.IGNORECASE,
        )
        currency_pattern = re.compile(
            r"\b(?:EUR|USD|GBP|BGN|CHF|TRY|CNY|JPY)\b|[$€£]\s*\d|\d\s*[$€£]",
            re.IGNORECASE,
        )
        quantity_pattern = re.compile(
            r"\b\d+(?:[.,]\d+)?\s*"
            r"(?:pcs?|pieces?|units?|kg|g|m|cm|l|litres?|liters?|boxes?|"
            r"cartons?|ctn|sets?|pairs?|ea)\b",
            re.IGNORECASE,
        )
        count = 0
        for raw_line in text_content.splitlines():
            line = raw_line.strip()
            if line_pattern.match(line):
                count += 1
                continue
            if not any(char.isalpha() for char in line):
                continue
            has_table_delimiter = "|" in line or "\t" in line or line.count(",") >= 2
            if (
                currency_pattern.search(line)
                and (quantity_pattern.search(line) or has_table_delimiter)
            ):
                count += 1
        return count

    def _invoice_extraction_max_tokens(self, estimated_lines: int) -> int:
        """Calculate a dynamic token budget for invoice extraction.

        Args:
            estimated_lines: Approximate invoice line count.

        Returns:
            Configured base token budget increased for larger invoices.

        Raises:
            This method does not raise.
        """

        settings = get_settings()
        configured_tokens = getattr(settings, "invoice_extraction_max_tokens", 8192)
        if not isinstance(configured_tokens, int):
            configured_tokens = 8192
        valuation_tokens = getattr(get_valuation_config(), "max_tokens", 8192)
        if not isinstance(valuation_tokens, int):
            valuation_tokens = 8192
        base_tokens = max(
            configured_tokens,
            valuation_tokens,
        )
        line_threshold = getattr(settings, "invoice_extraction_large_line_threshold", 40)
        if not isinstance(line_threshold, int):
            line_threshold = 40
        token_cap = getattr(settings, "invoice_extraction_max_token_cap", 16384)
        if not isinstance(token_cap, int):
            token_cap = 16384
        if estimated_lines <= line_threshold:
            return base_tokens
        estimated_tokens = 2048 + estimated_lines * 256
        return min(token_cap, max(base_tokens, estimated_tokens))

    def _apply_extraction_warnings(
        self,
        items: list[dict],
        warnings: list[str],
    ) -> list[dict]:
        """Attach extraction warnings to item review metadata.

        Args:
            items: Extracted item dictionaries.
            warnings: Reviewer-facing warnings to add.

        Returns:
            Items with warnings included in ``missing_information``.

        Raises:
            This method does not raise.
        """

        if not warnings:
            return items
        for item in items:
            missing = item.setdefault("missing_information", [])
            if not isinstance(missing, list):
                continue
            for warning in warnings:
                if warning not in missing:
                    missing.append(warning)
        return items

    def _provider_accepts_max_tokens(self, generate_callable: Any) -> bool:
        """Return whether a provider generate method accepts max_tokens.

        Args:
            generate_callable: Provider ``generate`` method.

        Returns:
            True when the callable signature exposes ``max_tokens`` or accepts
            arbitrary keyword arguments.

        Raises:
            This method does not raise.
        """

        try:
            signature = inspect.signature(generate_callable)
        except (TypeError, ValueError):
            return True
        for parameter in signature.parameters.values():
            if parameter.kind is inspect.Parameter.VAR_KEYWORD:
                return True
            if parameter.name == "max_tokens":
                return True
        return False

    def _parse_invoice_json_response(self, response: str) -> tuple[dict, list[str]]:
        """Parse invoice extraction JSON with regex fallback.

        Args:
            response: Raw LLM response text.

        Returns:
            Parsed response data and warnings generated by fallback parsing.

        Raises:
            ValueError: If no JSON object or item fragments can be parsed.
        """

        cleaned = response.replace("```json", "").replace("```", "").strip()
        warnings: list[str] = []
        try:
            return json.loads(cleaned, strict=False), warnings
        except json.JSONDecodeError as je:
            response_hash = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:12]
            logger.error(
                "Invoice extraction JSON parsing failed: %s. "
                "response_len=%d response_sha=%s",
                je,
                len(cleaned),
                response_hash,
            )
            logger.debug("Raw malformed invoice extraction response: %s", cleaned)
            warnings.append(
                "LLM extraction response was malformed; regex fallback was used and output may be incomplete."
            )

        json_match = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if json_match:
            try:
                data = json.loads(json_match.group(), strict=False)
                logger.info("Successfully extracted JSON from malformed response")
                return data, warnings
            except json.JSONDecodeError:
                pass

        logger.warning("JSON still invalid, attempting regex item extraction fallback")
        data = {"items": []}
        date_match = re.search(r'"invoice_date"\s*:\s*"([^"]+)"', cleaned)
        if date_match:
            data["invoice_date"] = date_match.group(1)

        for match_obj in re.finditer(r'\{[^{}]*"description"[^{}]*\}', cleaned, re.DOTALL):
            try:
                item_data = json.loads(match_obj.group(), strict=False)
                data["items"].append(item_data)
            except json.JSONDecodeError:
                pass

        if not data["items"]:
            raise ValueError(
                "Could not parse LLM response as JSON. "
                f"Response started with: {cleaned[:200]}"
            ) from None
        return data, warnings

    async def _extract_large_invoice_line_chunks(
        self,
        provider: Any,
        prompt: str,
        text_content: str,
        context_injection: str,
    ) -> tuple[dict, list[str]]:
        """Extract a large invoice through line chunks when token control is unavailable.

        Args:
            provider: LLM provider abstraction.
            prompt: Base extraction prompt.
            text_content: Invoice text to split by lines.
            context_injection: Additional context prompt fragment.

        Returns:
            Merged invoice JSON data and warnings.

        Raises:
            ValueError: If any chunk cannot be parsed.
        """

        settings = get_settings()
        lines = text_content.splitlines()
        line_count = max(
            1,
            getattr(settings, "invoice_extraction_chunk_line_count", 30),
        )
        merged_items: list[dict] = []
        invoice_date: str | None = None
        warnings = [
            "Provider does not expose dynamic max_tokens; invoice lines were chunked before extraction."
        ]

        for chunk_index, start in enumerate(range(0, len(lines), line_count), 1):
            chunk_lines = lines[start:start + line_count]
            chunk_text = "\n".join(chunk_lines)
            chunk_prompt = (
                f"{prompt}\n\nInvoice Content (line chunk {chunk_index}):\n"
                f"{chunk_text}{context_injection}"
            )
            response = await retry_async(provider.generate, chunk_prompt, json_mode=True)
            chunk_data, parse_warnings = self._parse_invoice_json_response(response)
            warnings.extend(parse_warnings)
            if not invoice_date and chunk_data.get("invoice_date"):
                invoice_date = str(chunk_data.get("invoice_date"))
            merged_items.extend(list(chunk_data.get("items", []) or []))

        return {"invoice_date": invoice_date, "items": merged_items}, warnings

    async def extract_items(self, invoice: UploadedInvoice, rate_limiter: Any | None = None) -> tuple[list[dict], date | None]:
        """
        Extract line items from invoice using LLM (Mistral/GPT/Gemini).
        """
        config = get_valuation_config()
        provider = get_llm_provider(config)
        prompt = INVOICE_EXTRACTION_PROMPT

        try:
            settings = get_settings()

            ocr_result, source, is_image = await self._resolve_invoice_text(invoice)
            text_content = ocr_result.text
            extraction_warnings = list(ocr_result.warnings)
            if ocr_result.error and not text_content.strip() and not is_image:
                raise ValueError(
                    "Could not extract text from document. "
                    f"{ocr_result.error_type or 'ExtractionError'}: {ocr_result.error}"
                )
            if (
                not text_content.strip()
                and not is_image
                and ocr_result.source == "empty"
            ):
                raise ValueError(
                    "Document contains no extractable text. Please upload a text-based "
                    "file, verify OCR text, or configure OCR for scanned documents."
                )

            # NEW: chunking gate
            if not is_image and getattr(settings, "chunking_enabled", False):
                from customs_assistant.batch.chunked_extractor import ChunkedExtractor
                from customs_assistant.batch.chunker import DocumentChunker

                chunker = DocumentChunker(
                    max_chars_per_chunk=getattr(settings, "chunk_max_chars", 30000),
                    overlap_pages=getattr(settings, "chunk_overlap_pages", 1),
                )
                if chunker.needs_chunking(text_content):
                    logger.info(f"Document exceeds chunk threshold "
                                f"({len(text_content)} chars), using chunked extraction")
                    extractor = ChunkedExtractor(provider, chunker, rate_limiter)
                    items, invoice_date = await extractor.extract_all(
                        text_content, source, invoice.additional_context or "")
                    return (
                        self._apply_extraction_warnings(items, extraction_warnings),
                        invoice_date,
                    )

            # Single-call extraction path
            context_injection = ""
            if not invoice.ocr_verified and invoice.additional_context:
                context_injection = f"\n\nAdditional context from user:\n{invoice.additional_context}"
                logger.info(f"Using user context: {len(invoice.additional_context)} chars")

            estimated_lines = 0
            if is_image:
                b64_img = base64.b64encode(invoice.raw_content).decode('utf-8')
                final_prompt = prompt + context_injection
                response = await retry_async(provider.generate_with_image, final_prompt, b64_img, json_mode=True)
                data, parse_warnings = self._parse_invoice_json_response(response)
                extraction_warnings.extend(parse_warnings)
            else:
                content_header = "Invoice Content (OCR):" if source == "mistral_ocr" else "Invoice Content:"
                full_prompt = f"{prompt}\n\n{content_header}\n{text_content}{context_injection}"
                estimated_lines = self._estimate_invoice_line_count(text_content)
                max_tokens = self._invoice_extraction_max_tokens(estimated_lines)
                supports_max_tokens = self._provider_accepts_max_tokens(provider.generate)
                if (
                    not supports_max_tokens
                    and estimated_lines >= getattr(
                        settings,
                        "invoice_extraction_large_line_threshold",
                        40,
                    )
                ):
                    logger.warning(
                        "Provider does not expose max_tokens; chunking large invoice lines before extraction."
                    )
                    data, chunk_warnings = await self._extract_large_invoice_line_chunks(
                        provider,
                        prompt,
                        text_content,
                        context_injection,
                    )
                    extraction_warnings.extend(chunk_warnings)
                else:
                    if supports_max_tokens:
                        response = await retry_async(
                            provider.generate,
                            full_prompt,
                            json_mode=True,
                            max_tokens=max_tokens,
                        )
                    else:
                        extraction_warnings.append(
                            "Provider does not expose dynamic max_tokens; extraction output may be incomplete."
                        )
                        response = await retry_async(
                            provider.generate,
                            full_prompt,
                            json_mode=True,
                        )
                    data, parse_warnings = self._parse_invoice_json_response(response)
                    extraction_warnings.extend(parse_warnings)
            if not is_image:
                extracted_count = len(data.get("items", []) or [])
                if (
                    estimated_lines >= getattr(
                        settings,
                        "invoice_extraction_large_line_threshold",
                        40,
                    )
                    and extracted_count < estimated_lines
                ):
                    warning = (
                        "LLM extraction may be incomplete: extracted "
                        f"{extracted_count} items from approximately {estimated_lines} "
                        "invoice lines."
                    )
                    logger.warning(warning)
                    extraction_warnings.append(warning)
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
            items = self._apply_extraction_warnings(items, extraction_warnings)
            return items, invoice_date

        except Exception as e:
            logger.error(f"Extraction failed: {e}")
            # Fallback/Mock for demo if extraction fails heavily
            raise e
