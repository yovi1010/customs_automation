import json
import logging
import re
from datetime import date
from difflib import SequenceMatcher

from customs_assistant.batch.chunker import DocumentChunker
from customs_assistant.batch.models import ChunkResult, DocumentChunk, InvoiceHeader
from customs_assistant.batch.trade_dates import parse_trade_document_date
from customs_assistant.core.config import get_settings
from customs_assistant.core.llm_providers import BaseLLMProvider
from customs_assistant.core.utils import retry_async

logger = logging.getLogger(__name__)

class ChunkedExtractor:
    """Self-contained per-chunk extraction: each chunk extracts header + items."""

    def __init__(self, provider: BaseLLMProvider, chunker: DocumentChunker, rate_limiter=None):
        self.provider = provider
        self.chunker = chunker
        self.rate_limiter = rate_limiter
        self.settings = get_settings()

    async def extract_chunk(
        self, chunk: DocumentChunk, additional_context: str = ""
    ) -> ChunkResult:
        """Extract both header metadata AND line items from a single chunk."""
        prompt = f"""
        Extract invoice data from this SECTION of a document.
        This is section {chunk.chunk_index + 1} of {chunk.total_chunks}.

        Return a JSON object with exactly TWO keys:

        1. "header": If this section contains invoice header metadata (invoice number,
           date, buyer/seller info, currency, incoterm), return an object with:
           - "invoice_number": string (or "" if not found)
           - "invoice_date": string preserving the raw document date value (or "" if not found)
           - "currency": string, ISO 4217 code (or "" if not found)
           - "incoterm": string, e.g. "CIF", "FOB" (or "" if not found)
           - "seller_name": string (or "")
           - "seller_country": string, ISO 3166-1 alpha-2 (or "")
           - "buyer_name": string (or "")
           - "buyer_country": string, ISO 3166-1 alpha-2 (or "")
           If NO invoice header info is present in this section, set "header" to null.

        2. "items": A list of line item objects. Each object must have:
           - "description": string — the product/goods description
           - "value": number — the line item value/amount
           - "currency": string — ISO 4217 (or "" to inherit from header)
           - "incoterm": string (or "" to inherit from header)
           - "origin_country": string, ISO 3166-1 alpha-2 (or "" if not stated)
           If this section contains NO line items (e.g. it is a cover letter,
           terms & conditions, or certificate), return an empty list [].

        IMPORTANT: Return ONLY valid JSON, no explanatory text.
        """

        context_injection = ""
        if additional_context:
            context_injection = f"\n\nAdditional context from user:\n{additional_context}"

        warning_injection = ""
        if chunk.chunk_warnings:
            warning_lines = "\n".join(f"- {warning}" for warning in chunk.chunk_warnings)
            warning_injection = (
                "\n\nSection provenance warnings for review:\n"
                f"{warning_lines}"
            )

        full_prompt = f"{prompt}{warning_injection}\n\nInvoice Content (Section {chunk.chunk_index + 1}):\n{chunk.text}{context_injection}"

        try:
            response = await retry_async(
                self.provider.generate,
                full_prompt,
                json_mode=True,
                max_tokens=getattr(self.settings, "invoice_extraction_max_tokens", 8192),
            )
            cleaned = response.replace("```json", "").replace("```", "").strip()

            try:
                data = json.loads(cleaned)
            except json.JSONDecodeError:
                json_match = re.search(r'\{.*\}', cleaned, re.DOTALL)
                if json_match:
                    data = json.loads(json_match.group())
                else:
                    raise ValueError("Could not parse JSON") from None

            header_data = data.get("header")
            header = InvoiceHeader(**header_data) if header_data else None
            items = data.get("items", [])

            logger.info(f"Chunk {chunk.chunk_index + 1}/{chunk.total_chunks}: pages {chunk.start_page}-{chunk.end_page}, "
                        f"{chunk.char_count} chars, extracted {len(items)} items, "
                        f"header={'found' if header else 'none'}")

            return ChunkResult(
                chunk_index=chunk.chunk_index,
                header=header,
                items=items,
                raw_response=cleaned,
                warnings=list(chunk.chunk_warnings),
            )

        except Exception as e:
            logger.error(f"Chunk {chunk.chunk_index + 1} extraction failed: {e}")
            return ChunkResult(
                chunk_index=chunk.chunk_index,
                warnings=list(chunk.chunk_warnings),
            )

    def _pick_best_header(self, chunk_results: list[ChunkResult]) -> InvoiceHeader:
        """Select the most complete header across all chunks."""
        best_header = None
        best_score = -1
        best_idx = -1

        for res in chunk_results:
            if res.header:
                score = res.header.completeness_score()
                # Ties broken by earliest chunk, so only >
                if score > best_score:
                    best_score = score
                    best_header = res.header
                    best_idx = res.chunk_index

        if best_header:
            logger.info(f"Best header from chunk {best_idx + 1}: "
                        f"invoice={'found' if best_header.invoice_number else 'missing'}, "
                        f"currency={'found' if best_header.currency else 'missing'}, "
                        f"completeness={best_score}/{len(InvoiceHeader.model_fields)}")
            return best_header

        logger.warning("No header found in any chunk")
        return InvoiceHeader()

    def _apply_header_defaults(self, items: list[dict], header: InvoiceHeader) -> list[dict]:
        """Apply header defaults (currency, incoterm) to items missing them."""
        for item in items:
            if not item.get("currency") and header.currency:
                item["currency"] = header.currency
            if not item.get("incoterm") and header.incoterm:
                item["incoterm"] = header.incoterm
        return items

    def _merge_and_deduplicate(self, chunk_results: list[ChunkResult]) -> list[dict]:
        """Merge items and deduplicate."""
        accepted_items: list[dict] = []
        accepted_keys = set()
        total_raw = sum(len(r.items) for r in chunk_results)

        dedup_sim = self.settings.chunk_dedup_similarity

        for chunk_result in chunk_results:
            for item in chunk_result.items:
                desc = str(item.get("description", "")).strip().lower()
                val = item.get("value")
                curr = item.get("currency")

                key = (desc, val, curr)
                if key in accepted_keys:
                    logger.debug(f"Dedup exact: skipping duplicate '{desc[:50]}'")
                    continue

                is_dup = False
                for accepted in accepted_items:
                    acc_desc = str(accepted.get("description", "")).strip().lower()
                    desc_sim = SequenceMatcher(None, desc, acc_desc).ratio()

                    if desc_sim > dedup_sim:
                        val_a = float(item.get("value", 0) or 0)
                        val_b = float(accepted.get("value", 0) or 0)
                        val_diff = abs(val_a - val_b) / max(val_a, val_b, 1)
                        if val_diff < 0.01:
                            logger.debug(f"Dedup fuzzy ({desc_sim:.2f}): skipping '{desc[:50]}'")
                            is_dup = True
                            break

                if not is_dup:
                    accepted_items.append(item)
                    accepted_keys.add(key)

        total_deduped = len(accepted_items)
        if total_raw > 0:
            logger.info(f"Merge: {total_raw} raw items -> {total_deduped} after dedup "
                        f"({total_raw - total_deduped} duplicates removed)")
            if (total_raw - total_deduped) / total_raw > 0.2:
                logger.warning("Dedup removed >20% of items. Check overlap/threshold.")

        return accepted_items

    def _apply_chunk_warnings(
        self,
        items: list[dict],
        chunk_results: list[ChunkResult],
    ) -> list[dict]:
        """Attach chunk provenance warnings to extracted items.

        Args:
            items: Merged extraction item dictionaries.
            chunk_results: Per-chunk extraction results with provenance warnings.

        Returns:
            Items with reviewer-visible warning text in ``missing_information``.
        """

        warnings: list[str] = []
        seen: set[str] = set()
        for result in chunk_results:
            for warning in result.warnings:
                if warning not in seen:
                    warnings.append(warning)
                    seen.add(warning)

        if not warnings:
            return items

        for item in items:
            missing = item.setdefault("missing_information", [])
            if not isinstance(missing, list):
                continue
            for warning in warnings:
                message = f"Document chunk warning: {warning}"
                if message not in missing:
                    missing.append(message)
        return items

    async def extract_all(
        self, full_text: str, source: str, additional_context: str = ""
    ) -> tuple[list[dict], date | None]:
        """Full pipeline for extraction."""
        pages = self.chunker.split_pages(full_text, source)
        chunks = self.chunker.create_chunks(pages)

        logger.info(f"Chunking: {len(pages)} pages -> {len(chunks)} chunks "
                    f"(max {self.chunker.max_chars_per_chunk} chars/chunk, "
                    f"{self.chunker.overlap_pages} overlap pages)")

        chunk_results = []
        for chunk in chunks:
            if self.rate_limiter:
                await self.rate_limiter.acquire()
            res = await self.extract_chunk(chunk, additional_context)
            chunk_results.append(res)

        best_header = self._pick_best_header(chunk_results)
        merged_items = self._merge_and_deduplicate(chunk_results)
        final_items = self._apply_header_defaults(merged_items, best_header)
        final_items = self._apply_chunk_warnings(final_items, chunk_results)

        inv_date = None
        if best_header.invoice_date:
            date_result = parse_trade_document_date(best_header.invoice_date)
            if date_result.is_reliable:
                inv_date = date_result.parsed_date
            elif date_result.requires_confirmation:
                for item in final_items:
                    item["manual_signoff_required"] = True
                    missing = item.setdefault("missing_information", [])
                    if isinstance(missing, list):
                        for message in date_result.missing_information:
                            if message not in missing:
                                missing.append(message)

        return final_items, inv_date
