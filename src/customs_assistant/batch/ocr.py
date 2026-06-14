import base64
import asyncio
import io
import json
import logging
import re
from datetime import date
from typing import Protocol

import pandas as pd
from pydantic import BaseModel, Field

try:
    import pypdf

    HAS_PYPDF = True
except ImportError:
    HAS_PYPDF = False

HAS_MISTRAL = True


class _MistralOcrResource(Protocol):
    """Subset of the Mistral OCR client used by batch extraction."""

    async def process_async(self, *args: object, **kwargs: object) -> object:
        """Process a document with OCR."""


class _MistralClient(Protocol):
    """Mistral client surface required by this module."""

    ocr: _MistralOcrResource


class _MistralClientFactory(Protocol):
    """Callable that builds a Mistral client."""

    def __call__(self, *, api_key: str) -> _MistralClient:
        """Create a client from an API key."""


Mistral: _MistralClientFactory | None = None


def _get_mistral_client_factory() -> _MistralClientFactory | None:
    """Import and cache the Mistral client factory on first OCR use."""

    global HAS_MISTRAL, Mistral
    if not HAS_MISTRAL:
        return None
    if Mistral is None:
        try:
            from mistralai import Mistral as imported_mistral
        except ImportError:
            HAS_MISTRAL = False
            return None
        Mistral = imported_mistral
    return Mistral

from customs_assistant.batch.document_intelligence import DocumentBundle, DocumentReconciler
from customs_assistant.batch.document_intelligence.conflicts import normalize_currency_code
from customs_assistant.batch.document_intelligence.signal_dictionaries import (
    line_item_aliases,
    normalize_language_codes,
)
from customs_assistant.batch.language_detection import detect_document_languages
from customs_assistant.batch.models import UploadedInvoice
from customs_assistant.batch.ocr_quality import (
    ImagePreprocessor,
    OcrIntakePlan,
    OcrIntakePlanner,
    OcrPageQualityIssue,
    OcrPageResult,
    OcrRoutingSummary,
    OcrSelectedSource,
    extract_single_pdf_page,
    render_pdf_page_to_png,
)
from customs_assistant.batch.text_normalization import normalize_ocr_text
from customs_assistant.batch.trade_dates import (
    TradeDocumentDateParseResult,
    TradeDocumentDateStatus,
    parse_trade_document_date,
)
from customs_assistant.core.config import get_settings, get_valuation_config
from customs_assistant.core.llm_providers import get_llm_provider
from customs_assistant.core.localization import prompt_response_instruction
from customs_assistant.core.money import parse_money_amount
from customs_assistant.core.utils import retry_async
from customs_assistant.observability import record_metric_tag

logger = logging.getLogger(__name__)


class OcrResult(BaseModel):
    """Structured OCR extraction result.

    Args:
        text: Extracted OCR text when extraction succeeds.
        source: OCR source identifier, such as pypdf or mistral_ocr.
        success: Whether usable text was extracted.
        error: Structured error message when extraction fails.
        provider: Provider or library that produced the result.
        attempts: Number of OCR attempts made.
        pages: Number of pages represented when known.
        page_texts: OCR text split per page when the provider exposes it.
        page_results: OCR text and quality metadata split per page.
        quality_warnings: File-level OCR quality warnings.
        routing_summary: Aggregate page routing summary.
    """

    text: str = ""
    source: str = ""
    success: bool = False
    error: str | None = None
    provider: str = ""
    attempts: int = Field(default=0, ge=0)
    pages: int | None = Field(default=None, ge=0)
    page_texts: list[str] = Field(default_factory=list)
    page_results: list[OcrPageResult] = Field(default_factory=list)
    quality_warnings: list[str] = Field(default_factory=list)
    routing_summary: OcrRoutingSummary | None = None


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
        return self._extract_pdf_text_result(content).text

    def _extract_pdf_text_result(self, content: bytes) -> OcrResult:
        """Extract text from PDF bytes with structured failure metadata.

        Args:
            content: PDF file bytes.

        Returns:
            OCR result with text or a structured error.
        """

        if not HAS_PYPDF:
            logger.warning("pypdf not installed, cannot extract PDF text")
            return OcrResult(
                source="pypdf",
                provider="pypdf",
                success=False,
                error="pypdf_not_installed",
                attempts=0,
            )
        try:
            reader = pypdf.PdfReader(io.BytesIO(content))
            text_parts: list[str] = []
            page_results: list[OcrPageResult] = []
            for index, page in enumerate(reader.pages, 1):
                page_text = page.extract_text() or ""
                text_parts.append(page_text)
                page_results.append(
                    OcrPageResult(
                        page_number=index,
                        source="embedded_text",
                        text=page_text,
                        quality_score=0.9 if page_text.strip() else 0.0,
                        issues=[] if page_text.strip() else [OcrPageQualityIssue.OCR_EMPTY],
                    )
                )
            text = "\f".join(text_parts)  # form-feed preserves page boundaries for chunker
            if not text.strip():
                return OcrResult(
                    source="pypdf",
                    provider="pypdf",
                    success=False,
                    error="no_text_extracted",
                    attempts=1,
                    pages=len(reader.pages),
                    page_texts=text_parts,
                    page_results=page_results,
                    quality_warnings=["No embedded PDF text was extracted."],
                    routing_summary=OcrRoutingSummary(
                        embedded_text_pages=0,
                        manual_review_pages=len(reader.pages),
                    ),
                )
            return OcrResult(
                text=text,
                source="pypdf",
                provider="pypdf",
                success=True,
                attempts=1,
                pages=len(reader.pages),
                page_texts=text_parts,
                page_results=page_results,
                routing_summary=OcrRoutingSummary(
                    embedded_text_pages=len(reader.pages),
                    mixed_sources=False,
                ),
            )
        except Exception as e:
            logger.error(f"PDF extraction failed: {e}")
            return OcrResult(
                source="pypdf",
                provider="pypdf",
                success=False,
                error=f"pdf_extraction_failed: {type(e).__name__}",
                attempts=1,
            )

    def _mistral_ocr_document_payload(
        self,
        content: bytes,
        file_type: str,
        mime_type: str | None = None,
    ) -> dict[str, object]:
        """Create a Mistral OCR document payload for a PDF or image."""

        normalized_type = file_type.lower().lstrip(".")
        b64_content = base64.b64encode(content).decode("utf-8")
        if normalized_type == "pdf":
            return {
                "type": "document_url",
                "document_url": f"data:application/pdf;base64,{b64_content}",
            }
        if normalized_type in {"png", "jpg", "jpeg"}:
            detected_mime = mime_type or (
                "image/png" if normalized_type == "png" else "image/jpeg"
            )
            return {
                "type": "image_url",
                "image_url": {"url": f"data:{detected_mime};base64,{b64_content}"},
            }
        raise ValueError(f"Unsupported OCR file type: {file_type}")

    def _page_markdown_with_tables(self, page: object) -> str:
        """Return page markdown with Mistral table placeholders replaced."""

        header = getattr(page, "header", None) or ""
        footer = getattr(page, "footer", None) or ""
        page_md = f"{header}\n\n{page.markdown}" if header else str(page.markdown)
        if footer:
            page_md = f"{page_md}\n\n{footer}"

        for table in getattr(page, "tables", []) or []:
            table_id = str(getattr(table, "id", "") or "")
            table_content = str(getattr(table, "content", "") or "")
            if not table_id or not table_content:
                continue
            placeholder = f"[{table_id}]({table_id})"
            replacement = (
                f"\n\n<!-- TABLE: {table_id} -->\n"
                f"{table_content}\n"
                f"<!-- END TABLE -->\n\n"
            )
            page_md = page_md.replace(placeholder, replacement)
        return page_md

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

        parsed_text = parse_result.parsed_date.isoformat() if parse_result.parsed_date is not None else None
        for item in items:
            item["invoice_date_raw"] = parse_result.raw_text
            item["invoice_date_parsed"] = parsed_text
            item["invoice_date_parse_status"] = parse_result.status.value
            item["invoice_date_requires_confirmation"] = parse_result.requires_confirmation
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
        applied_language_codes = normalize_language_codes(language_context.applied_language_packs)
        description_labels = line_item_aliases(applied_language_codes, "description")
        items: list[dict[str, object]] = []
        seen: set[str] = set()

        for line in normalized_text.splitlines():
            product_tail = self._transport_product_tail_from_line(
                line,
                description_labels,
            )
            if product_tail is None:
                legacy_match = self._TRANSPORT_PRODUCT_TAIL_RE.search(line)
                product_tail = legacy_match.group("description") if legacy_match else None
            if product_tail is None:
                continue
            description = self._clean_transport_product_description(product_tail)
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
                    "currency": "",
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
                candidates[candidate_match.group("idx")] = candidate_match.group("value").strip()
                continue
            decision_match = re.match(
                r"\s*GOODS CANDIDATE (?P<idx>\d+) DECISION\s*:\s*(?P<value>.+?)\s*$",
                line,
                flags=re.IGNORECASE,
            )
            if decision_match:
                decisions[decision_match.group("idx")] = decision_match.group("value").strip().lower()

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
                description == candidate or candidate in description or description in candidate
                for candidate in rejected
            ):
                logger.info("Skipping reviewer-ignored goods candidate during extraction")
                continue
            filtered.append(item)
        return filtered

    def _parse_reviewer_goods_value(self, value_text: str) -> tuple[float | None, str]:
        """Parse reviewer-entered goods value text.

        Args:
            value_text: Free-form value field such as ``"2600.0 CAD"``.

        Returns:
            Tuple of numeric value, when present, and ISO currency code.
        """

        default_currency = normalize_currency_code(value_text)
        parsed = parse_money_amount(value_text, default_currency=default_currency)
        if parsed is None:
            return None, default_currency or ""
        return float(parsed.amount), parsed.currency or ""

    def _parse_reviewer_goods_quantity(self, quantity_text: str) -> float | None:
        """Parse reviewer-entered goods quantity text.

        Args:
            quantity_text: Free-form quantity field from the OCR review table.

        Returns:
            Numeric quantity when present, otherwise None.
        """

        match = re.search(r"[-+]?\d[\d\s.,]*", quantity_text or "")
        if not match:
            return None
        raw_number = match.group(0).replace(" ", "")
        if "," in raw_number and "." in raw_number:
            raw_number = raw_number.replace(".", "").replace(",", ".")
        elif "," in raw_number:
            raw_number = raw_number.replace(",", ".")
        try:
            return float(raw_number)
        except ValueError:
            return None

    def _reviewer_goods_candidate_items(
        self,
        text_content: str,
    ) -> tuple[list[dict[str, object]], bool]:
        """Return reviewer-confirmed goods candidates from verified context.

        Args:
            text_content: Verified OCR context including field_* summary lines.

        Returns:
            Tuple of accepted item dictionaries and whether reviewer candidate
            lines were present at all.
        """

        candidates: dict[str, str] = {}
        values: dict[str, str] = {}
        quantities: dict[str, str] = {}
        units: dict[str, str] = {}
        origins: dict[str, str] = {}
        decisions: dict[str, str] = {}
        removed_all_candidates = False
        for line in text_content.splitlines():
            removed_all_match = re.match(
                r"\s*GOODS CANDIDATES REMOVED ALL\s*:\s*(?P<value>.*?)\s*$",
                line,
                flags=re.IGNORECASE,
            )
            if removed_all_match:
                removed_all_candidates = removed_all_match.group("value").strip().lower() in {
                    "1",
                    "true",
                    "yes",
                }
                continue
            value_match = re.match(
                r"\s*GOODS CANDIDATE (?P<idx>\d+) VALUE\s*:\s*(?P<value>.*?)\s*$",
                line,
                flags=re.IGNORECASE,
            )
            if value_match:
                values[value_match.group("idx")] = value_match.group("value").strip()
                continue
            quantity_match = re.match(
                r"\s*GOODS CANDIDATE (?P<idx>\d+) QUANTITY\s*:\s*(?P<value>.*?)\s*$",
                line,
                flags=re.IGNORECASE,
            )
            if quantity_match:
                quantities[quantity_match.group("idx")] = quantity_match.group("value").strip()
                continue
            unit_match = re.match(
                r"\s*GOODS CANDIDATE (?P<idx>\d+) UNIT\s*:\s*(?P<value>.*?)\s*$",
                line,
                flags=re.IGNORECASE,
            )
            if unit_match:
                units[unit_match.group("idx")] = unit_match.group("value").strip()
                continue
            origin_match = re.match(
                r"\s*GOODS CANDIDATE (?P<idx>\d+) ORIGIN COUNTRY\s*:\s*(?P<value>.*?)\s*$",
                line,
                flags=re.IGNORECASE,
            )
            if origin_match:
                origins[origin_match.group("idx")] = origin_match.group("value").strip()
                continue
            decision_match = re.match(
                r"\s*GOODS CANDIDATE (?P<idx>\d+) DECISION\s*:\s*(?P<value>.*?)\s*$",
                line,
                flags=re.IGNORECASE,
            )
            if decision_match:
                decisions[decision_match.group("idx")] = decision_match.group("value").strip().lower()
                continue
            candidate_match = re.match(
                r"\s*GOODS CANDIDATE (?P<idx>\d+)\s*:\s*(?P<value>.+?)\s*$",
                line,
                flags=re.IGNORECASE,
            )
            if candidate_match:
                candidates[candidate_match.group("idx")] = candidate_match.group("value").strip()

        if removed_all_candidates:
            return [], True
        if not candidates:
            return [], removed_all_candidates

        items: list[dict[str, object]] = []
        for idx in sorted(candidates, key=lambda value: int(value)):
            decision = decisions.get(idx, "use")
            if decision in {"ignore", "reject", "rejected", "no"}:
                continue
            description = candidates[idx].strip()
            if not description:
                continue
            parsed_value, currency = self._parse_reviewer_goods_value(values.get(idx, ""))
            missing_information = []
            if parsed_value is None:
                missing_information.append("Reviewer did not provide goods value.")
            elif not currency:
                missing_information.append("Reviewer did not provide goods currency.")
            quantity = self._parse_reviewer_goods_quantity(quantities.get(idx, ""))
            unit = units.get(idx, "").strip() or None
            origin_country = origins.get(idx, "").strip() or None
            items.append(
                {
                    "description": description,
                    "value": parsed_value,
                    "currency": currency,
                    "quantity": quantity,
                    "unit": unit,
                    "incoterm": None,
                    "origin_country": origin_country,
                    "missing_information": missing_information,
                    "manual_signoff_required": bool(missing_information),
                }
            )
        return items, True

    def _deterministic_goods_are_reliable(self, bundle: DocumentBundle) -> bool:
        """Return whether deterministic goods rows are good enough to skip LLM extraction.

        Args:
            bundle: Reconciled document bundle built from OCR text.

        Returns:
            True when at least one goods candidate has table/line extraction
            confidence above the deterministic floor.

        Raises:
            None.
        """

        if not bundle.goods_candidates:
            return False
        has_primary_invoice = any(
            document.document_type.value == "commercial_invoice"
            and document.role.value == "primary_goods_invoice"
            for document in bundle.documents
        )
        if not has_primary_invoice:
            return False
        primary_candidates = bundle.primary_extraction_candidates()
        if not primary_candidates:
            return False
        has_value = any(candidate.value is not None for candidate in primary_candidates)
        if not has_value:
            return False
        return max(candidate.confidence for candidate in primary_candidates) >= 0.7

    def _mark_llm_fallback_items_for_review(
        self,
        items: list[dict],
    ) -> list[dict]:
        """Mark LLM fallback goods rows for reviewer confirmation.

        Args:
            items: LLM-extracted item dictionaries.

        Returns:
            Item dictionaries with manual review metadata attached.

        Raises:
            None.
        """

        review_note = (
            "Deterministic OCR table extraction could not verify this goods row; "
            "review the LLM-extracted item against the source document."
        )
        marked_items: list[dict] = []
        for item in items:
            item["manual_signoff_required"] = True
            missing_information = item.get("missing_information")
            if isinstance(missing_information, list):
                if review_note not in missing_information:
                    missing_information.append(review_note)
            else:
                item["missing_information"] = [review_note]
            marked_items.append(item)
        return marked_items

    def _parse_llm_json_response(self, response: str) -> dict[str, object]:
        """Parse an LLM extraction response without greedy JSON slicing.

        Args:
            response: Raw LLM response text.

        Returns:
            Parsed JSON object with at least an ``items`` list when possible.

        Raises:
            ValueError: If no extraction JSON can be parsed.
        """

        cleaned = response.replace("```json", "").replace("```", "").strip()
        try:
            parsed = json.loads(cleaned)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError as strict_error:
            logger.warning(
                "Strict OCR JSON parsing failed; attempting strict=False fallback: %s",
                strict_error,
            )

        try:
            parsed = json.loads(cleaned, strict=False)
            if isinstance(parsed, dict):
                logger.warning("OCR JSON parsed with strict=False fallback")
                return parsed
        except json.JSONDecodeError:
            pass

        objects = self._balanced_json_objects(cleaned)
        if len(objects) > 1:
            logger.warning(
                "OCR response contained %d JSON objects; selecting extraction payload",
                len(objects),
            )
        for json_text in objects:
            parsed_object = self._loads_json_object(json_text)
            if parsed_object is None:
                continue
            if "items" in parsed_object or "invoice_date" in parsed_object:
                return parsed_object

        fallback = self._regex_item_fallback(cleaned)
        if fallback.get("items"):
            return fallback

        raise ValueError(
            f"Could not parse LLM response as JSON after balanced extraction. response_length={len(cleaned)}"
        )

    def _loads_json_object(self, json_text: str) -> dict[str, object] | None:
        """Load one JSON object, logging strict fallback when needed."""

        try:
            parsed = json.loads(json_text)
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError as strict_error:
            logger.warning(
                "Strict OCR JSON object parsing failed; attempting strict=False fallback: %s",
                strict_error,
            )
        try:
            parsed = json.loads(json_text, strict=False)
            if isinstance(parsed, dict):
                logger.warning("OCR JSON object parsed with strict=False fallback")
                return parsed
        except json.JSONDecodeError:
            return None
        return None

    def _balanced_json_objects(self, text: str) -> list[str]:
        """Extract balanced top-level JSON objects from arbitrary text."""

        objects: list[str] = []
        start: int | None = None
        depth = 0
        in_string = False
        escaped = False
        for index, char in enumerate(text):
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
                continue
            if char == '"':
                in_string = True
                continue
            if char == "{":
                if depth == 0:
                    start = index
                depth += 1
            elif char == "}" and depth:
                depth -= 1
                if depth == 0 and start is not None:
                    objects.append(text[start : index + 1])
                    start = None
        return objects

    def _regex_item_fallback(self, cleaned: str) -> dict[str, object]:
        """Recover simple item fragments from malformed OCR JSON."""

        logger.warning("JSON still invalid, attempting regex item extraction fallback")
        data: dict[str, object] = {"items": []}
        date_match = re.search(r'"invoice_date"\s*:\s*"([^"]+)"', cleaned)
        if date_match:
            data["invoice_date"] = date_match.group(1)

        items: list[dict[str, object]] = []
        for json_text in self._balanced_json_objects(cleaned):
            if '"description"' not in json_text:
                continue
            parsed_object = self._loads_json_object(json_text)
            if parsed_object is not None:
                items.append(parsed_object)
        data["items"] = items
        return data

    async def _extract_with_mistral_ocr(self, content: bytes, max_retries: int = 3) -> str:
        """Extract text from PDF using Mistral OCR with retry for transient errors."""
        return (await self._extract_with_mistral_ocr_result(content, max_retries)).text

    async def _extract_with_mistral_ocr_result(
        self,
        content: bytes,
        max_retries: int = 3,
        file_type: str = "pdf",
        mime_type: str | None = None,
    ) -> OcrResult:
        """Extract text from PDF using Mistral OCR with structured errors.

        Args:
            content: PDF or image file bytes.
            max_retries: Maximum attempts for transient provider failures.
            file_type: Lowercase file extension, such as pdf, png, jpg, or jpeg.
            mime_type: Stored upload MIME type when available.

        Returns:
            OCR result with extracted text or a structured error code.
        """

        api_key = get_settings().mistral_api_key
        if not api_key:
            logger.warning("Mistral OCR requested but not available (key missing or lib missing)")
            return OcrResult(
                source="mistral_ocr",
                provider="mistral",
                success=False,
                error="mistral_unavailable",
                attempts=0,
            )

        client_factory = _get_mistral_client_factory()
        if client_factory is None:
            logger.warning("Mistral OCR requested but not available (key missing or lib missing)")
            return OcrResult(
                source="mistral_ocr",
                provider="mistral",
                success=False,
                error="mistral_unavailable",
                attempts=0,
            )

        import asyncio

        last_exception: Exception | None = None
        client = client_factory(api_key=api_key)
        document = self._mistral_ocr_document_payload(content, file_type, mime_type)
        for attempt in range(max_retries):
            try:
                response = await client.ocr.process_async(
                    document=document,
                    model="mistral-ocr-latest",
                    table_format="html",
                    include_image_base64=False,
                    extract_header=True,
                    extract_footer=True,
                )

                # Combine pages (include header/footer extracted by Mistral)
                pages = list(getattr(response, "pages", []) or [])
                page_texts = [self._page_markdown_with_tables(page) for page in pages]
                text = "\n\n".join(page_texts)
                usage = getattr(response, "usage_info", None)
                pages_processed = getattr(usage, "pages_processed", len(pages))
                page_results = [
                    OcrPageResult(
                        page_number=index,
                        source="mistral_ocr",
                        text=page_text,
                        quality_score=0.82 if page_text.strip() else 0.25,
                        issues=[] if page_text.strip() else [OcrPageQualityIssue.OCR_EMPTY],
                    )
                    for index, page_text in enumerate(page_texts, 1)
                ]

                if not text.strip():
                    return OcrResult(
                        source="mistral_ocr",
                        provider="mistral",
                        success=False,
                        error="no_text_extracted",
                        attempts=attempt + 1,
                        pages=pages_processed,
                        page_texts=page_texts,
                        page_results=page_results,
                        quality_warnings=["Mistral OCR returned no text."],
                        routing_summary=OcrRoutingSummary(
                            mistral_ocr_pages=pages_processed or len(page_texts),
                        ),
                    )
                return OcrResult(
                    text=text,
                    source="mistral_ocr",
                    provider="mistral",
                    success=True,
                    attempts=attempt + 1,
                    pages=pages_processed,
                    page_texts=page_texts,
                    page_results=page_results,
                    routing_summary=OcrRoutingSummary(
                        mistral_ocr_pages=pages_processed or len(page_texts),
                    ),
                )

            except Exception as e:
                last_exception = e
                error_str = str(e).lower()
                is_transient = any(
                    x in error_str
                    for x in [
                        "500",
                        "503",
                        "502",
                        "429",
                        "rate limit",
                        "timeout",
                        "connection",
                        "internal_server_error",
                        "service unavailable",
                        "temporarily",
                        "overloaded",
                        "capacity",
                    ]
                )
                if not is_transient or attempt == max_retries - 1:
                    logger.error(f"Mistral OCR failed (attempt {attempt + 1}/{max_retries}): {e}")
                    return OcrResult(
                        source="mistral_ocr",
                        provider="mistral",
                        success=False,
                        error=f"mistral_ocr_failed: {type(e).__name__}",
                        attempts=attempt + 1,
                    )
                delay = 2**attempt
                logger.warning(
                    f"Mistral OCR transient error (attempt {attempt + 1}/{max_retries}): {e}. Retrying in {delay}s..."
                )
                await asyncio.sleep(delay)

        logger.error(f"Mistral OCR failed after {max_retries} attempts: {last_exception}")
        return OcrResult(
            source="mistral_ocr",
            provider="mistral",
            success=False,
            error="mistral_ocr_failed",
            attempts=max_retries,
        )

    def _manual_page_result(
        self,
        page_number: int,
        issues: list[OcrPageQualityIssue],
        quality_score: float,
        message: str,
    ) -> OcrPageResult:
        """Return a manual-review page result for unreadable pages.

        Args:
            page_number: One-based page number.
            issues: Page quality issues.
            quality_score: Conservative quality score.
            message: Review-facing text to place in the OCR editor.

        Returns:
            Page OCR result carrying manual review metadata.
        """

        return OcrPageResult(
            page_number=page_number,
            source="manual",
            text=message,
            quality_score=quality_score,
            issues=issues,
        )

    def _combine_preview_page_results(
        self,
        page_results: list[OcrPageResult],
        *,
        plan: OcrIntakePlan,
        attempts: int,
        provider_failures: int = 0,
    ) -> OcrResult:
        """Combine ordered page results into an `OcrResult`.

        Args:
            page_results: Per-page OCR results.
            plan: Original intake plan.
            attempts: OCR provider attempts made.
            provider_failures: Count of pages where OCR provider failed.

        Returns:
            Compatibility result plus page-level quality metadata.
        """

        ordered_results = sorted(page_results, key=lambda result: result.page_number)
        page_texts = [result.text for result in ordered_results]
        text = "\f".join(page_texts)
        sources = {
            result.source
            for result in ordered_results
            if result.source and result.source not in {"manual", "unsupported"}
        }
        source = "mixed" if len(sources) > 1 else (next(iter(sources), "manual"))
        providers = {"mistral" if result.source == "mistral_ocr" else "local" for result in ordered_results}
        provider = "mixed" if len(providers) > 1 else next(iter(providers), "")
        warnings = list(plan.warnings)
        for result in ordered_results:
            for issue in result.issues:
                warning = f"Page {result.page_number}: {issue.value.replace('_', ' ')}"
                if warning not in warnings:
                    warnings.append(warning)
        success = bool(text.strip()) and provider_failures == 0
        error = None
        if provider_failures:
            error = "mistral_unavailable_or_failed_for_scanned_page"
        elif not text.strip():
            error = "no_text_extracted"
        return OcrResult(
            text=text,
            source=source,
            success=success,
            error=error,
            provider=provider,
            attempts=attempts,
            pages=len(ordered_results),
            page_texts=page_texts,
            page_results=ordered_results,
            quality_warnings=warnings,
            routing_summary=plan.routing_summary,
        )

    async def _mistral_page_preview_result(
        self,
        *,
        page_number: int,
        image_bytes: bytes,
        plan_issues: list[OcrPageQualityIssue],
        plan_actions: list[str],
        plan_quality_score: float,
        max_retries: int = 3,
    ) -> tuple[OcrPageResult, int, bool]:
        """Preprocess and OCR one rendered page image with Mistral.

        Args:
            page_number: One-based page number.
            image_bytes: Rendered image bytes.
            plan_issues: Issues from intake planning.
            plan_actions: Actions from intake planning.
            plan_quality_score: Intake quality score.
            max_retries: Maximum Mistral attempts.

        Returns:
            Tuple of page result, provider attempts, and provider failure flag.
        """

        try:
            preprocessed = await asyncio.to_thread(
                ImagePreprocessor().preprocess_image,
                image_bytes,
                "image/png",
            )
        except Exception:
            return (
                self._manual_page_result(
                    page_number,
                    [*plan_issues, OcrPageQualityIssue.PROVIDER_FAILURE],
                    min(plan_quality_score, 0.2),
                    f"[Page {page_number} requires manual review: image preprocessing failed.]",
                ),
                0,
                True,
            )

        mistral_result = await self._extract_with_mistral_ocr_result(
            preprocessed.image_bytes,
            max_retries=max_retries,
            file_type="png",
            mime_type=preprocessed.mime_type,
        )
        issues = list(dict.fromkeys([*plan_issues, *preprocessed.issues]))
        if not mistral_result.success or not mistral_result.text.strip():
            issues.append(OcrPageQualityIssue.PROVIDER_FAILURE)
            return (
                OcrPageResult(
                    page_number=page_number,
                    source="mistral_ocr",
                    text=(
                        f"[Page {page_number} requires manual review: "
                        f"{mistral_result.error or 'OCR returned no text'}.]"
                    ),
                    quality_score=min(plan_quality_score, 0.25),
                    preprocessing_actions=[*plan_actions, *preprocessed.preprocessing_actions],
                    issues=list(dict.fromkeys(issues)),
                    image_metadata=preprocessed.metadata,
                ),
                mistral_result.attempts,
                True,
            )

        page_text = (
            mistral_result.page_texts[0]
            if mistral_result.page_texts
            else mistral_result.text
        )
        page_quality = min(
            0.82 if page_text.strip() else 0.3,
            max(plan_quality_score, 0.3),
        )
        result_issues = list(dict.fromkeys([*issues, *[
            issue for page_result in mistral_result.page_results for issue in page_result.issues
        ]]))
        return (
            OcrPageResult(
                page_number=page_number,
                source="mistral_ocr",
                text=page_text,
                quality_score=page_quality,
                preprocessing_actions=[*plan_actions, *preprocessed.preprocessing_actions],
                issues=result_issues,
                image_metadata=preprocessed.metadata,
            ),
            mistral_result.attempts,
            False,
        )

    async def _mistral_single_pdf_page_preview_result(
        self,
        *,
        page_number: int,
        pdf_content: bytes,
        plan_issues: list[OcrPageQualityIssue],
        plan_actions: list[str],
        plan_quality_score: float,
        max_retries: int = 3,
    ) -> tuple[OcrPageResult, int, bool]:
        """OCR one PDF page through Mistral when image rendering fails.

        Args:
            page_number: One-based page number.
            pdf_content: Original multi-page PDF bytes.
            plan_issues: Issues from intake planning.
            plan_actions: Actions from intake planning or failed rendering.
            plan_quality_score: Intake quality score.
            max_retries: Maximum Mistral attempts.

        Returns:
            Tuple of page result, provider attempts, and provider failure flag.
        """

        try:
            single_page_pdf = await asyncio.to_thread(
                extract_single_pdf_page,
                pdf_content,
                page_number,
            )
        except Exception as exc:
            logger.warning(
                "PDF single-page extraction fallback failed for page %s: %s",
                page_number,
                type(exc).__name__,
            )
            return (
                self._manual_page_result(
                    page_number,
                    [*plan_issues, OcrPageQualityIssue.PROVIDER_FAILURE],
                    min(plan_quality_score, 0.2),
                    f"[Page {page_number} requires manual review: PDF page extraction failed.]",
                ),
                0,
                True,
            )

        actions = list(dict.fromkeys([*plan_actions, "single_page_pdf_fallback"]))
        mistral_result = await self._extract_with_mistral_ocr_result(
            single_page_pdf,
            max_retries=max_retries,
            file_type="pdf",
            mime_type="application/pdf",
        )
        mistral_issues = [
            issue
            for page_result in mistral_result.page_results
            for issue in page_result.issues
        ]
        issues = list(dict.fromkeys([*plan_issues, *mistral_issues]))
        if not mistral_result.success or not mistral_result.text.strip():
            issues.append(OcrPageQualityIssue.PROVIDER_FAILURE)
            return (
                OcrPageResult(
                    page_number=page_number,
                    source="mistral_ocr",
                    text=(
                        f"[Page {page_number} requires manual review: "
                        f"{mistral_result.error or 'OCR returned no text'}.]"
                    ),
                    quality_score=min(plan_quality_score, 0.25),
                    preprocessing_actions=actions,
                    issues=list(dict.fromkeys(issues)),
                ),
                mistral_result.attempts,
                True,
            )

        page_text = (
            mistral_result.page_texts[0]
            if mistral_result.page_texts
            else mistral_result.text
        )
        return (
            OcrPageResult(
                page_number=page_number,
                source="mistral_ocr",
                text=page_text,
                quality_score=min(0.78, max(plan_quality_score, 0.3)),
                preprocessing_actions=actions,
                issues=list(dict.fromkeys(issues)),
            ),
            mistral_result.attempts,
            False,
        )

    async def _extract_pdf_preview_with_routing(
        self,
        content: bytes,
        normalized_type: str,
        mime_type: str | None,
    ) -> OcrResult:
        """Extract PDF preview text using per-page balanced routing."""

        plan = await asyncio.to_thread(
            OcrIntakePlanner().plan_document,
            content,
            normalized_type,
            mime_type,
        )
        page_results: list[OcrPageResult] = []
        attempts = 0
        provider_failures = 0
        for page_plan in plan.page_plans:
            if page_plan.selected_source is OcrSelectedSource.EMBEDDED_TEXT:
                page_results.append(
                    OcrPageResult(
                        page_number=page_plan.page_number,
                        source="embedded_text",
                        text=page_plan.embedded_text,
                        quality_score=page_plan.quality_score,
                        preprocessing_actions=list(page_plan.preprocessing_actions),
                        issues=list(page_plan.issues),
                    )
                )
                continue
            if page_plan.selected_source is OcrSelectedSource.MANUAL:
                page_results.append(
                    self._manual_page_result(
                        page_plan.page_number,
                        list(page_plan.issues),
                        page_plan.quality_score,
                        f"[Page {page_plan.page_number} requires manual review: no readable content detected.]",
                    )
                )
                continue
            if page_plan.selected_source is not OcrSelectedSource.MISTRAL_OCR:
                page_results.append(
                    self._manual_page_result(
                        page_plan.page_number,
                        [*page_plan.issues, OcrPageQualityIssue.PROVIDER_FAILURE],
                        0.0,
                        f"[Page {page_plan.page_number} requires manual review: unsupported OCR page.]",
                    )
                )
                provider_failures += 1
                continue
            try:
                rendered_page = await asyncio.to_thread(
                    render_pdf_page_to_png,
                    content,
                    page_plan.page_number,
                )
            except Exception as exc:
                logger.warning(
                    "PDF page rendering failed for page %s; using single-page PDF OCR fallback: %s",
                    page_plan.page_number,
                    type(exc).__name__,
                )
                result, page_attempts, failed = await self._mistral_single_pdf_page_preview_result(
                    page_number=page_plan.page_number,
                    pdf_content=content,
                    plan_issues=list(page_plan.issues),
                    plan_actions=[
                        *page_plan.preprocessing_actions,
                        "render_pdf_page_failed",
                    ],
                    plan_quality_score=page_plan.quality_score,
                )
                attempts += page_attempts
                provider_failures += 1 if failed else 0
                page_results.append(result)
                continue
            result, page_attempts, failed = await self._mistral_page_preview_result(
                page_number=page_plan.page_number,
                image_bytes=rendered_page,
                plan_issues=list(page_plan.issues),
                plan_actions=list(page_plan.preprocessing_actions),
                plan_quality_score=page_plan.quality_score,
            )
            attempts += page_attempts
            provider_failures += 1 if failed else 0
            page_results.append(result)
        return self._combine_preview_page_results(
            page_results,
            plan=plan,
            attempts=attempts or 1,
            provider_failures=provider_failures,
        )

    async def _extract_image_preview_with_routing(
        self,
        content: bytes,
        normalized_type: str,
        mime_type: str | None,
    ) -> OcrResult:
        """Extract image preview text with preprocessing before Mistral."""

        plan = await asyncio.to_thread(
            OcrIntakePlanner().plan_document,
            content,
            normalized_type,
            mime_type,
        )
        first_plan = plan.page_plans[0]
        result, attempts, failed = await self._mistral_page_preview_result(
            page_number=1,
            image_bytes=content,
            plan_issues=list(first_plan.issues),
            plan_actions=list(first_plan.preprocessing_actions),
            plan_quality_score=first_plan.quality_score,
        )
        return self._combine_preview_page_results(
            [result],
            plan=plan,
            attempts=attempts,
            provider_failures=1 if failed else 0,
        )

    async def extract_ocr_preview_result(
        self,
        content: bytes,
        file_type: str,
        mime_type: str | None = None,
    ) -> OcrResult:
        """Extract readable OCR markdown for the human verification screen.

        Args:
            content: Uploaded file bytes.
            file_type: Lowercase file extension, such as pdf, png, jpg, or jpeg.
            mime_type: Stored upload MIME type when available.

        Returns:
            OCR result containing provider markdown, local PDF text fallback, or
            structured failure metadata for the UI.
        """

        normalized_type = file_type.lower().lstrip(".")
        if normalized_type == "pdf":
            routed_result = await self._extract_pdf_preview_with_routing(
                content,
                normalized_type,
                mime_type,
            )
            if routed_result.text.strip():
                return routed_result

            local_result = self._extract_pdf_text_result(content)
            if local_result.success and local_result.text.strip():
                return local_result

            return OcrResult(
                source=routed_result.source or local_result.source or "ocr_preview",
                provider=routed_result.provider or local_result.provider,
                success=False,
                error="; ".join(
                    error
                    for error in [routed_result.error, local_result.error]
                    if error
                )
                or "no_text_extracted",
                attempts=routed_result.attempts + local_result.attempts,
                pages=routed_result.pages or local_result.pages,
                page_texts=routed_result.page_texts or local_result.page_texts,
                page_results=routed_result.page_results or local_result.page_results,
                quality_warnings=[
                    *routed_result.quality_warnings,
                    *local_result.quality_warnings,
                ],
                routing_summary=routed_result.routing_summary or local_result.routing_summary,
            )

        if normalized_type in {"png", "jpg", "jpeg"}:
            return await self._extract_image_preview_with_routing(
                content,
                normalized_type,
                mime_type,
            )

        return OcrResult(
            source="ocr_preview",
            provider="",
            success=False,
            error=f"unsupported_file_type:{normalized_type or 'unknown'}",
            attempts=0,
        )

    async def extract_items(
        self,
        invoice: UploadedInvoice,
        rate_limiter: object | None = None,
        language: str | None = None,
    ) -> tuple[list[dict], date | None]:
        """
        Extract line items from invoice using LLM (Mistral/GPT/Gemini).
        """
        config = get_valuation_config()
        provider = get_llm_provider(config)
        output_language = language or invoice.language
        language_instruction = prompt_response_instruction(output_language)

        prompt = f"""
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
        Language instruction: {language_instruction}
        JSON ONLY. No markdown formatting.
        """

        try:
            settings = get_settings()

            text_content = ""
            source = ""
            is_image = False

            # Check if OCR is already verified - skip re-extraction
            if invoice.ocr_verified and invoice.additional_context:
                logger.info(
                    f"Using OCR-verified text, skipping re-extraction. Length: {len(invoice.additional_context)}"
                )
                text_content = invoice.additional_context
                source = "ocr_verified"  # NB: page markers from Mistral OCR are lost after user editing; chunker falls back to line-based splitting
            else:
                if invoice.file_type in ["png", "jpg", "jpeg"]:
                    is_image = True
                    source = "image"
                elif invoice.file_type == "pdf":
                    mistral_key = settings.mistral_api_key
                    if mistral_key:
                        logger.info("Attempting extraction with Mistral OCR")
                        ocr_result = await self._extract_with_mistral_ocr_result(invoice.raw_content)
                        text_content = ocr_result.text
                        source = ocr_result.source or "mistral_ocr"

                    if not text_content:  # Fallback to local
                        logger.info("Falling back to local pypdf extraction")
                        ocr_result = self._extract_pdf_text_result(invoice.raw_content)
                        text_content = ocr_result.text
                        source = ocr_result.source or "pypdf"
                        if not text_content.strip():
                            error = ocr_result.error or "no_text_extracted"
                            raise ValueError(
                                "Could not extract text from PDF. "
                                "Please use a text-based PDF or configure Mistral OCR "
                                f"for scanned documents. OCR error: {error}"
                            )
                elif invoice.file_type in ["xlsx", "xls"]:
                    text_content = self._extract_excel_text(invoice.raw_content)
                    source = "excel"
                else:
                    try:
                        text_content = invoice.raw_content.decode("utf-8")
                    except UnicodeDecodeError:
                        text_content = invoice.raw_content.decode("latin-1")
                    source = "csv"

            record_metric_tag("ocr.source_used", source or "unknown")

            deterministic_bundle: DocumentBundle | None = None
            deterministic_items: list[dict[str, object]] = []
            if not is_image and text_content:
                reviewer_items, has_reviewer_candidates = self._reviewer_goods_candidate_items(
                    text_content
                )
                if has_reviewer_candidates:
                    date_parse = parse_trade_document_date(text_content)
                    invoice_date = date_parse.parsed_date if date_parse.is_reliable else None
                    return self._annotate_invoice_date_parse_result(
                        reviewer_items,
                        date_parse,
                    ), invoice_date

                deterministic_bundle = DocumentReconciler().reconcile_text(
                    text_content,
                    filename=invoice.filename,
                    source_type=source or "ocr",
                )
                deterministic_items = deterministic_bundle.extraction_items()
                if deterministic_items and self._deterministic_goods_are_reliable(deterministic_bundle):
                    date_parse = parse_trade_document_date(text_content)
                    invoice_date = None
                    if date_parse.is_reliable:
                        invoice_date = date_parse.parsed_date
                        logger.info(
                            "Extracted invoice date from deterministic OCR text: %s",
                            invoice_date.isoformat() if invoice_date else None,
                        )
                    elif date_parse.status != TradeDocumentDateStatus.MISSING:
                        logger.warning(
                            "Invoice date requires review: raw=%r status=%s",
                            date_parse.raw_text,
                            date_parse.status.value,
                        )
                    deterministic_items = self._filter_rejected_goods_items(
                        deterministic_items,
                        text_content,
                    )
                    items = self._annotate_invoice_date_parse_result(
                        deterministic_items,
                        date_parse,
                    )
                    return items, invoice_date

            # NEW: chunking gate
            if not is_image and settings.chunking_enabled:
                from customs_assistant.batch.chunked_extractor import ChunkedExtractor
                from customs_assistant.batch.chunker import DocumentChunker

                chunker = DocumentChunker(
                    max_chars_per_chunk=settings.chunk_max_chars,
                    overlap_pages=settings.chunk_overlap_pages,
                )
                if chunker.needs_chunking(text_content):
                    logger.info(
                        f"Document exceeds chunk threshold ({len(text_content)} chars), using chunked extraction"
                    )
                    extractor = ChunkedExtractor(provider, chunker, rate_limiter)
                    return await extractor.extract_all(
                        text_content,
                        source,
                        invoice.additional_context or "",
                        language=output_language,
                    )

            # Single-call extraction path
            context_injection = ""
            if not invoice.ocr_verified and invoice.additional_context:
                context_injection = f"\n\nAdditional context from user:\n{invoice.additional_context}"
                logger.info(f"Using user context: {len(invoice.additional_context)} chars")

            if is_image:
                b64_img = base64.b64encode(invoice.raw_content).decode("utf-8")
                final_prompt = prompt + context_injection
                response = await retry_async(provider.generate_with_image, final_prompt, b64_img, json_mode=True)
            else:
                content_header = "Invoice Content (OCR):" if source == "mistral_ocr" else "Invoice Content:"
                full_prompt = f"{prompt}\n\n{content_header}\n{text_content}{context_injection}"
                response = await retry_async(provider.generate, full_prompt, json_mode=True, max_tokens=8192)

            data = self._parse_llm_json_response(response)
            raw_llm_items = data.get("items")
            if (
                not is_image
                and deterministic_bundle is not None
                and not self._deterministic_goods_are_reliable(deterministic_bundle)
                and isinstance(raw_llm_items, list)
                and raw_llm_items
            ):
                data["items"] = self._mark_llm_fallback_items_for_review(
                    [item for item in raw_llm_items if isinstance(item, dict)]
                )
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
                document_bundle = deterministic_bundle or DocumentReconciler().reconcile_text(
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
