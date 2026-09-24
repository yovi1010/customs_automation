import asyncio
import base64
import inspect
import io
import json
import logging
import re
from datetime import date
from html.parser import HTMLParser
from typing import Protocol

import pandas as pd
from pydantic import BaseModel, Field

from customs_assistant.batch.document_intelligence import DocumentBundle, DocumentReconciler
from customs_assistant.batch.document_intelligence.conflicts import normalize_currency_code
from customs_assistant.batch.document_intelligence.signal_dictionaries import (
    line_item_aliases,
    normalize_language_codes,
)
from customs_assistant.batch.language_detection import detect_document_languages
from customs_assistant.batch.models import UploadedInvoice
from customs_assistant.batch.ocr_artifacts import combine_layout_artifacts
from customs_assistant.batch.mistral_ocr_client import (
    MISTRAL_OCR_MODEL,
    MISTRAL_OCR_PROFILE_VERSION,
    MistralOcrClient,
)
from customs_assistant.batch.ocr_quality import (
    ImagePreprocessor,
    OcrBoundingBox,
    OcrIntakePlan,
    OcrIntakePlanner,
    OcrLayoutArtifact,
    OcrLayoutBlock,
    OcrLayoutTable,
    OcrLayoutToken,
    OcrPageImageMetadata,
    OcrPageLayout,
    OcrPageQualityIssue,
    OcrPageResult,
    OcrRoutingSummary,
    OcrSelectedSource,
    OcrTableCell,
    assess_text_lexical_quality,
    detect_page_quality_issues,
    embedded_text_quality_issues,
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
from customs_assistant.core.log_safety import log_safe_event
from customs_assistant.core.money import parse_money_amount
from customs_assistant.core.utils import retry_async
from customs_assistant.observability import record_metric_tag

try:
    import pypdf

    HAS_PYPDF = True
except ImportError:
    HAS_PYPDF = False

HAS_MISTRAL = True

logger = logging.getLogger(__name__)


def _provider_value(provider: object, key: str, default: object = None) -> object:
    """Read one provider field from a mapping or SDK-style object."""

    if isinstance(provider, dict):
        return provider.get(key, default)
    return getattr(provider, key, default)


class _HtmlTableParser(HTMLParser):
    """Minimal HTML table parser for OCR provider table fallbacks."""

    def __init__(self) -> None:
        """Initialize empty parser state."""

        super().__init__()
        self.rows: list[list[str]] = []
        self.spanned_rows: list[list[tuple[str, int, int]]] = []
        self._current_row: list[tuple[str, int, int]] | None = None
        self._current_cell_parts: list[str] | None = None
        self._current_row_span = 1
        self._current_column_span = 1

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Track row and cell starts."""

        if tag.lower() == "tr":
            self._current_row = []
        elif tag.lower() in {"td", "th"}:
            self._current_cell_parts = []
            attributes = dict(attrs)
            self._current_row_span = _positive_span(attributes.get("rowspan"))
            self._current_column_span = _positive_span(attributes.get("colspan"))

    def handle_data(self, data: str) -> None:
        """Append data to the active cell."""

        if self._current_cell_parts is not None:
            self._current_cell_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        """Finalize cells and rows."""

        lowered = tag.lower()
        if lowered in {"td", "th"} and self._current_cell_parts is not None:
            if self._current_row is not None:
                cell_text = " ".join(" ".join(self._current_cell_parts).split())
                self._current_row.append(
                    (cell_text, self._current_row_span, self._current_column_span)
                )
            self._current_cell_parts = None
        elif lowered == "tr" and self._current_row is not None:
            self.spanned_rows.append(self._current_row)
            if any(cell[0].strip() for cell in self._current_row):
                self.rows.append([cell[0] for cell in self._current_row])
            self._current_row = None


def _positive_span(value: str | None) -> int:
    """Return a safe positive HTML table span, defaulting malformed values."""

    try:
        return max(1, int(value or "1"))
    except (TypeError, ValueError):
        return 1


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
        layout_artifact: Optional canonical layout-aware OCR artifact.
    """

    text: str = ""
    source: str = ""
    success: bool = False
    error: str | None = None
    retryable: bool = False
    provider: str = ""
    attempts: int = Field(default=0, ge=0)
    pages: int | None = Field(default=None, ge=0)
    page_texts: list[str] = Field(default_factory=list)
    page_results: list[OcrPageResult] = Field(default_factory=list)
    quality_warnings: list[str] = Field(default_factory=list)
    routing_summary: OcrRoutingSummary | None = None
    layout_artifact: OcrLayoutArtifact | None = None


class OcrProvider(Protocol):
    """Provider-neutral OCR interface consumed by the fallback router."""

    async def extract(
        self,
        content: bytes,
        *,
        filename: str,
        file_type: str,
        mime_type: str | None = None,
    ) -> OcrResult:
        """Extract canonical OCR text/layout from one document."""


class OcrFallbackRouter:
    """Route low-confidence OCR table/form pages to an optional fallback provider.

    Args:
        primary_provider: Current/default OCR provider object.
        fallback_provider: Optional alternate OCR provider object.
        fallback_enabled: Explicit fallback enablement override. Defaults to
            ``CUSTOMS_OCR_FALLBACK_ENABLED``.
        confidence_threshold: Page confidence threshold below which table/form
            pages are eligible for fallback or manual review.
        fallback_confidence_threshold: Backward-compatible alias for
            ``confidence_threshold``.
        current_provider: Alias for ``primary_provider``.
        default_provider: Alias for ``primary_provider``.
    """

    def __init__(
        self,
        *,
        primary_provider: object | None = None,
        fallback_provider: object | None = None,
        fallback_enabled: bool | None = None,
        confidence_threshold: float | None = None,
        fallback_confidence_threshold: float | None = None,
        current_provider: object | None = None,
        default_provider: object | None = None,
    ) -> None:
        """Initialize the fallback router.

        Args:
            primary_provider: Current/default OCR provider object.
            fallback_provider: Optional alternate OCR provider object.
            fallback_enabled: Explicit fallback enablement override.
            confidence_threshold: Page confidence threshold.
            fallback_confidence_threshold: Alias for confidence threshold.
            current_provider: Alias for primary provider.
            default_provider: Alias for primary provider.

        Raises:
            ValueError: If no primary provider is supplied.
        """

        settings = get_settings()
        provider = primary_provider or current_provider or default_provider
        if provider is None:
            raise ValueError("primary_provider is required")
        threshold = (
            fallback_confidence_threshold
            if fallback_confidence_threshold is not None
            else confidence_threshold
        )
        self.primary_provider = provider
        self.fallback_provider = fallback_provider
        self.fallback_enabled = (
            settings.ocr_fallback_enabled if fallback_enabled is None else fallback_enabled
        )
        self.confidence_threshold = (
            settings.ocr_fallback_confidence_threshold
            if threshold is None
            else max(0.0, min(float(threshold), 1.0))
        )

    async def route_document(
        self,
        content: bytes,
        *,
        filename: str = "",
        file_type: str = "pdf",
        mime_type: str | None = None,
    ) -> OcrResult:
        """Return OCR result from primary provider, fallback, or manual review.

        Args:
            content: Uploaded document bytes.
            filename: Source filename for provider calls.
            file_type: Normalized file type such as ``pdf``.
            mime_type: Optional MIME type for image/PDF provider routing.

        Returns:
            Canonical OCR result with layout/text fields preserved.
        """

        primary_result = await self._provider_result(
            self.primary_provider,
            content,
            filename=filename,
            file_type=file_type,
            mime_type=mime_type,
        )
        candidate_pages = self._fallback_candidate_pages(primary_result)
        if not candidate_pages:
            return primary_result

        if self.fallback_enabled and self.fallback_provider is not None:
            fallback_result = await self._provider_result(
                self.fallback_provider,
                content,
                filename=filename,
                file_type=file_type,
                mime_type=mime_type,
            )
            if fallback_result.success and self._has_canonical_layout(fallback_result):
                return fallback_result
            log_safe_event(
                logger,
                logging.WARNING,
                "ocr.fallback_unusable",
                content=filename,
            )
        return self._mark_manual_review_required(primary_result, candidate_pages)

    async def extract(
        self,
        content: bytes,
        *,
        filename: str = "",
        file_type: str = "pdf",
        mime_type: str | None = None,
    ) -> OcrResult:
        """Compatibility alias for ``route_document``."""

        return await self.route_document(
            content,
            filename=filename,
            file_type=file_type,
            mime_type=mime_type,
        )

    async def ocr_document(
        self,
        content: bytes,
        *,
        filename: str = "",
        file_type: str = "pdf",
        mime_type: str | None = None,
    ) -> OcrResult:
        """Compatibility alias for provider-like call sites."""

        return await self.route_document(
            content,
            filename=filename,
            file_type=file_type,
            mime_type=mime_type,
        )

    async def run(
        self,
        content: bytes,
        *,
        filename: str = "",
        file_type: str = "pdf",
        mime_type: str | None = None,
    ) -> OcrResult:
        """Compatibility alias for generic router call sites."""

        return await self.route_document(
            content,
            filename=filename,
            file_type=file_type,
            mime_type=mime_type,
        )

    async def _provider_result(
        self,
        provider: object,
        content: bytes,
        *,
        filename: str,
        file_type: str,
        mime_type: str | None,
    ) -> OcrResult:
        """Call one provider and normalize its return into ``OcrResult``."""

        result = await self._call_provider(
            provider,
            content,
            filename=filename,
            file_type=file_type,
            mime_type=mime_type,
        )
        return self._normalize_provider_result(result)

    async def _call_provider(
        self,
        provider: object,
        content: bytes,
        *,
        filename: str,
        file_type: str,
        mime_type: str | None,
    ) -> object:
        """Call a provider method using the common OCR provider method names."""

        for method_name in ("extract", "ocr_document", "route_document", "run"):
            method = getattr(provider, method_name, None)
            if callable(method):
                return await self._call_provider_method(
                    method,
                    content,
                    filename=filename,
                    file_type=file_type,
                    mime_type=mime_type,
                )
        if callable(provider):
            return await self._call_provider_method(
                provider,
                content,
                filename=filename,
                file_type=file_type,
                mime_type=mime_type,
            )
        raise TypeError("OCR provider must expose extract(), ocr_document(), route_document(), or be callable")

    async def _call_provider_method(
        self,
        method: object,
        content: bytes,
        *,
        filename: str,
        file_type: str,
        mime_type: str | None,
    ) -> object:
        """Call one provider method with supported arguments only."""

        if not callable(method):
            raise TypeError("OCR provider method is not callable")
        signature = inspect.signature(method)
        parameters = signature.parameters
        accepts_kwargs = any(
            parameter.kind == inspect.Parameter.VAR_KEYWORD
            for parameter in parameters.values()
        )
        kwargs: dict[str, object] = {}
        aliases = {
            "content": content,
            "document_bytes": content,
            "file_bytes": content,
            "filename": filename,
            "file_name": filename,
            "file_type": file_type,
            "mime_type": mime_type,
        }
        for key, value in aliases.items():
            if accepts_kwargs or key in parameters:
                kwargs[key] = value
        has_content_keyword = any(key in kwargs for key in ("content", "document_bytes", "file_bytes"))
        maybe_result = method(**kwargs) if has_content_keyword else method(content, **kwargs)
        if inspect.isawaitable(maybe_result):
            return await maybe_result
        return maybe_result

    @staticmethod
    def _normalize_provider_result(result: object) -> OcrResult:
        """Normalize provider output into the canonical OCR result model."""

        if isinstance(result, OcrResult):
            if result.layout_artifact is not None and not result.text:
                return result.model_copy(update={"text": result.layout_artifact.normalized_text})
            if result.layout_artifact is None:
                return result.model_copy(
                    update={
                        "layout_artifact": OcrFallbackRouter._layout_artifact_from_result(result),
                    }
                )
            return result
        if isinstance(result, OcrLayoutArtifact):
            return OcrResult(
                text=result.normalized_text,
                source=result.source,
                provider=result.provider,
                success=bool(result.normalized_text or result.pages),
                attempts=1,
                pages=len(result.pages),
                page_texts=[result.normalized_text] if result.normalized_text else [],
                layout_artifact=result,
            )
        if isinstance(result, dict):
            return OcrResult.model_validate(result)
        raise TypeError("OCR provider returned unsupported output; expected OcrResult or OcrLayoutArtifact")

    @staticmethod
    def _layout_artifact_from_result(result: OcrResult) -> OcrLayoutArtifact:
        """Build a minimal canonical layout artifact from text-only OCR output."""

        normalized_text = result.text or "\f".join(result.page_texts)
        page_texts = result.page_texts or ([result.text] if result.text else [])
        pages: list[OcrPageLayout] = []
        for index, page_text in enumerate(page_texts, 1):
            page_result = next(
                (candidate for candidate in result.page_results if candidate.page_number == index),
                None,
            )
            confidence = page_result.quality_score if page_result is not None else (0.8 if page_text.strip() else 0.0)
            blocks = [
                OcrLayoutBlock(
                    block_id=f"line-{line_number}",
                    kind="line",
                    text=line.strip(),
                    confidence=confidence,
                )
                for line_number, line in enumerate(page_text.splitlines(), 1)
                if line.strip()
            ]
            pages.append(
                OcrPageLayout(
                    page_number=index,
                    source_provider=result.provider,
                    confidence=confidence,
                    blocks=blocks,
                    provider_metadata={"normalized_from_text_only_result": True},
                )
            )
        confidence_values = [page.confidence for page in pages if page.confidence]
        return OcrLayoutArtifact(
            provider=result.provider,
            source=result.source,
            normalized_text=normalized_text,
            pages=pages,
            provider_metadata={"normalized_from_text_only_result": True},
            confidence=min(confidence_values) if confidence_values else (0.8 if normalized_text.strip() else 0.0),
        )

    def _fallback_candidate_pages(self, result: OcrResult) -> set[int]:
        """Return pages eligible for fallback or manual review."""

        pages: set[int] = set()
        for page_result in result.page_results:
            if self._page_result_requires_fallback(page_result):
                pages.add(page_result.page_number)
        artifact = result.layout_artifact
        if artifact is not None:
            if artifact.confidence and artifact.confidence < self.confidence_threshold and artifact.pages:
                pages.update(page.page_number for page in artifact.pages)
            for page in artifact.pages:
                if self._layout_page_requires_fallback(page):
                    pages.add(page.page_number)
        if not result.success:
            page_count = result.pages or len(result.page_results) or 1
            pages.update(range(1, page_count + 1))
        return pages

    def _page_result_requires_fallback(self, page_result: OcrPageResult) -> bool:
        """Return whether page quality metadata should trigger fallback/review."""

        issue_set = set(page_result.issues)
        hard_issues = {
            OcrPageQualityIssue.TABLE_FRAGMENTED,
            OcrPageQualityIssue.PROVIDER_FAILURE,
            OcrPageQualityIssue.OCR_EMPTY,
            OcrPageQualityIssue.GARBAGE_TEXT,
            OcrPageQualityIssue.LOW_CONFIDENCE_EMBEDDED_TEXT,
        }
        if issue_set.intersection(hard_issues):
            return True
        return page_result.quality_score < self.confidence_threshold

    def _layout_page_requires_fallback(self, page: OcrPageLayout) -> bool:
        """Return whether canonical layout evidence should trigger fallback/review."""

        has_structured_table = any(table.cells for table in page.tables)
        has_table_shell = bool(page.tables)
        has_form_fields = bool(page.form_fields)
        table_fragmented = any(
            bool(page.provider_metadata.get(key))
            for key in ("table_fragmented", "table_like_text_detected", "markdown_table_detected")
        )
        low_confidence = page.confidence < self.confidence_threshold
        if table_fragmented and not has_structured_table:
            return True
        return low_confidence and (has_table_shell or has_form_fields)

    @staticmethod
    def _has_canonical_layout(result: OcrResult) -> bool:
        """Return whether a provider result exposes canonical layout or text."""

        return result.layout_artifact is not None

    @staticmethod
    def _mark_manual_review_required(result: OcrResult, pages: set[int]) -> OcrResult:
        """Return a copy of an OCR result marked for manual review."""

        review_pages = sorted(pages) or [1]
        updated = result.model_copy(deep=True)
        summary = updated.routing_summary or OcrRoutingSummary()
        updated.routing_summary = summary.model_copy(
            update={
                "manual_review_pages": max(summary.manual_review_pages, len(review_pages)),
                "mixed_sources": summary.mixed_sources
                or bool(summary.embedded_text_pages or summary.mistral_ocr_pages),
            }
        )
        warnings = list(updated.quality_warnings)
        for page_number in review_pages:
            warning = f"Page {page_number}: OCR fallback unavailable or disabled; manual review required."
            if warning not in warnings:
                warnings.append(warning)
        updated.quality_warnings = warnings
        return updated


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
                lexical_metrics = assess_text_lexical_quality(page_text)
                lexical_issues = embedded_text_quality_issues(page_text)
                page_results.append(
                    OcrPageResult(
                        page_number=index,
                        source="embedded_text",
                        text=page_text,
                        quality_score=(
                            min(0.9, lexical_metrics.quality_score)
                            if page_text.strip()
                            else 0.0
                        ),
                        issues=(
                            lexical_issues
                            if page_text.strip()
                            else [OcrPageQualityIssue.OCR_EMPTY]
                        ),
                        source_decision="embedded_text",
                        debug_metadata={
                            "lexical_quality": lexical_metrics.model_dump(
                                exclude={"char_count", "token_count"}
                            ),
                            "embedded_text_chars": len(page_text),
                        },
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
            log_safe_event(logger, logging.ERROR, "ocr.pdf_extraction_failed", error=e)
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

        header = _provider_value(page, "header", "") or ""
        footer = _provider_value(page, "footer", "") or ""
        markdown = _provider_value(page, "markdown", "") or ""
        page_md = f"{header}\n\n{markdown}" if header else str(markdown)
        if footer:
            page_md = f"{page_md}\n\n{footer}"

        for table in _provider_value(page, "tables", []) or []:
            table_id = str(_provider_value(table, "id", "") or "")
            table_content = str(_provider_value(table, "content", "") or "")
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

    def _page_layout_from_mistral_page(
        self,
        page: object,
        *,
        page_number: int,
        source_provider: str,
    ) -> OcrPageLayout:
        """Convert one Mistral OCR page into the canonical layout model.

        Args:
            page: Provider page object.
            page_number: One-based page number.
            source_provider: Provider name for provenance.

        Returns:
            Provider-neutral page layout artifact.
        """

        markdown = str(_provider_value(page, "markdown", "") or "")
        dimensions = _provider_value(page, "dimensions", None)
        width = self._provider_number(page, "width") or self._provider_number(dimensions, "width")
        height = self._provider_number(page, "height") or self._provider_number(dimensions, "height")
        provider_index = _provider_value(page, "index", None)
        tables = [
            self._layout_table_from_mistral_table(
                table,
                page_number=page_number,
            )
            for table in (_provider_value(page, "tables", []) or [])
        ]
        blocks = self._layout_blocks_from_provider_page(page, markdown)
        tokens = self._layout_tokens_from_provider_page(page)
        warnings = []
        confidence_missing = any(not block.confidence_available for block in blocks)
        if confidence_missing:
            warnings.append("provider_confidence_missing")
        confidence_values = [block.confidence for block in blocks]
        confidence = min(confidence_values) if confidence_values and not confidence_missing else 0.0
        has_region_geometry = (
            any(block.bbox is not None for block in blocks)
            or any(token.bbox is not None for token in tokens)
            or any(table.bbox is not None for table in tables)
        )
        if not has_region_geometry:
            warnings.append("provider_geometry_missing")
        return OcrPageLayout(
            page_number=page_number,
            page_id=f"page-{page_number}",
            width=width,
            height=height,
            source_provider=source_provider,
            confidence=confidence,
            blocks=blocks,
            tokens=tokens,
            tables=tables,
            provider_metadata={
                "provider_page_index": provider_index,
                "markdown_chars": len(markdown),
                "table_count": len(tables),
                "markdown_table_detected": self._markdown_has_table_shape(markdown),
                "header": str(_provider_value(page, "header", "") or ""),
                "footer": str(_provider_value(page, "footer", "") or ""),
                "rotation_degrees": int(_provider_value(page, "rotation_angle", 0) or 0),
            },
            rotation_degrees=int(_provider_value(page, "rotation_angle", 0) or 0),
            extraction_warnings=warnings,
        )

    def _layout_table_from_mistral_table(
        self,
        table: object,
        *,
        page_number: int,
    ) -> OcrLayoutTable:
        """Convert one provider table into structured OCR cells."""

        table_id = str(_provider_value(table, "id", "") or "")
        content = str(_provider_value(table, "content", "") or "")
        grid = self._html_table_grid(content)
        columns = [
            self._canonical_column_name(cell[0])
            for cell in (grid[0] if grid else [])
        ]
        provider_cells = list(_provider_value(table, "cells", []) or [])
        if provider_cells:
            cells = [
                self._layout_cell_from_provider_cell(
                    cell,
                    columns=columns,
                    page_number=page_number,
                )
                for cell in provider_cells
            ]
        else:
            cells = self._layout_cells_from_html_rows(
                grid,
                columns=columns,
                page_number=page_number,
            )
        return OcrLayoutTable(
            table_id=table_id,
            raw_provider_id=table_id,
            bbox=self._bbox_from_provider(_provider_value(table, "bbox", None)),
            confidence=self._optional_confidence(table),
            confidence_available=_provider_value(table, "confidence", None) is not None,
            columns=columns,
            cells=cells,
            html_content=content,
        )

    def _layout_cell_from_provider_cell(
        self,
        cell: object,
        *,
        columns: list[str],
        page_number: int,
    ) -> OcrTableCell:
        """Convert one provider cell object into an OCR table cell."""

        row_index = self._int_attr(cell, "row_index", "row", "row_idx")
        column_index = self._int_attr(cell, "column_index", "column", "col_index", "col")
        text = str(_provider_value(cell, "text", "") or _provider_value(cell, "content", "") or "")
        column_name = self._column_name_for_index(columns, column_index, text)
        return OcrTableCell(
            row_index=row_index,
            column_index=column_index,
            column_name=column_name,
            text=text,
            bbox=self._bbox_from_provider(_provider_value(cell, "bbox", None)),
            confidence=self._optional_confidence(cell),
            confidence_available=_provider_value(cell, "confidence", None) is not None,
            page_number=page_number,
            row_span=max(1, self._int_attr(cell, "row_span", "rowspan")),
            column_span=max(1, self._int_attr(cell, "column_span", "col_span", "colspan")),
        )

    def _layout_cells_from_html_rows(
        self,
        rows: list[list[tuple[str, int, int]]],
        *,
        columns: list[str],
        page_number: int,
    ) -> list[OcrTableCell]:
        """Build structured table cells from parsed HTML rows."""

        cells: list[OcrTableCell] = []
        for row_index, row in enumerate(rows):
            for column_index, (text, row_span, column_span) in enumerate(row):
                cells.append(
                    OcrTableCell(
                        row_index=row_index,
                        column_index=column_index,
                        column_name=self._column_name_for_index(columns, column_index, text),
                        text=text,
                        confidence=0.0,
                        page_number=page_number,
                        row_span=row_span,
                        column_span=column_span,
                    )
                )
        return cells

    def _layout_blocks_from_provider_page(
        self,
        page: object,
        markdown: str,
    ) -> list[OcrLayoutBlock]:
        """Return layout blocks from provider page objects or markdown lines."""

        provider_blocks = list(_provider_value(page, "blocks", []) or [])
        if provider_blocks:
            return [
                OcrLayoutBlock(
                    block_id=str(_provider_value(block, "id", "") or _provider_value(block, "block_id", "") or f"block-{index}"),
                    kind=str(_provider_value(block, "kind", "") or _provider_value(block, "type", "") or "text"),
                    text=str(_provider_value(block, "content", "") or _provider_value(block, "text", "") or ""),
                    bbox=self._bbox_from_provider(_provider_value(block, "bbox", None) or block),
                    confidence=self._optional_confidence(block),
                    confidence_available=self._measured_confidence(block) is not None,
                )
                for index, block in enumerate(provider_blocks, 1)
            ]

        blocks: list[OcrLayoutBlock] = []
        for index, line in enumerate((line.strip() for line in markdown.splitlines()), 1):
            if line:
                blocks.append(
                    OcrLayoutBlock(
                        block_id=f"line-{index}",
                        kind="line",
                        text=line,
                        confidence=0.0,
                    )
                )
        return blocks

    def _layout_tokens_from_provider_page(self, page: object) -> list[OcrLayoutToken]:
        """Return OCR tokens from provider page objects when available."""

        tokens: list[OcrLayoutToken] = []
        for token in list(_provider_value(page, "tokens", []) or _provider_value(page, "words", []) or []):
            text = str(_provider_value(token, "text", "") or _provider_value(token, "word", "") or "")
            if not text:
                continue
            tokens.append(
                OcrLayoutToken(
                    text=text,
                    bbox=self._bbox_from_provider(_provider_value(token, "bbox", None)),
                    confidence=self._optional_confidence(token),
                )
            )
        return tokens

    @staticmethod
    def _html_table_rows(content: str) -> list[list[str]]:
        """Parse HTML table rows from provider table content."""

        parser = _HtmlTableParser()
        parser.feed(content or "")
        return parser.rows

    @staticmethod
    def _html_table_grid(content: str) -> list[list[tuple[str, int, int]]]:
        """Expand HTML row/column spans into stable canonical grid positions."""

        parser = _HtmlTableParser()
        parser.feed(content or "")
        occupied: dict[tuple[int, int], tuple[str, int, int]] = {}
        for row_index, row in enumerate(parser.spanned_rows):
            column_index = 0
            for text, row_span, column_span in row:
                while (row_index, column_index) in occupied:
                    column_index += 1
                occupied[(row_index, column_index)] = (text, row_span, column_span)
                for row_offset in range(row_span):
                    for column_offset in range(column_span):
                        if row_offset or column_offset:
                            occupied[(row_index + row_offset, column_index + column_offset)] = ("", 1, 1)
                column_index += column_span
        if not occupied:
            return []
        height = max(row for row, _column in occupied) + 1
        width = max(column for _row, column in occupied) + 1
        return [
            [occupied.get((row, column), ("", 1, 1)) for column in range(width)]
            for row in range(height)
        ]

    @staticmethod
    def _markdown_has_table_shape(markdown: str) -> bool:
        """Return whether provider markdown contains table-like text."""

        if not markdown.strip():
            return False
        if re.search(r"<\s*table\b|<\s*t[dh]\b|<\s*tr\b", markdown, re.IGNORECASE):
            return True
        return any(
            line.count("|") >= 3
            for line in markdown.splitlines()
            if line.strip()
        )

    def _canonical_columns_from_html_rows(self, rows: list[list[str]]) -> list[str]:
        """Return canonical column names from parsed table headers."""

        if not rows:
            return []
        return [self._canonical_column_name(cell) for cell in rows[0]]

    @staticmethod
    def _canonical_column_name(text: str) -> str:
        """Normalize table header text to stable column keys."""

        lowered = " ".join(text.casefold().split())
        if lowered in {
            "description",
            "description of goods",
            "goods description",
            "product",
            "item",
            "commodity",
        }:
            return "description"
        if lowered in {"quantity", "qty", "miktar"}:
            return "quantity"
        if lowered in {"unit price", "price", "birim fiyat"}:
            return "unit_price"
        if lowered in {"amount", "total", "total price", "line total", "line value"}:
            return "amount"
        normalized = re.sub(r"[^a-z0-9]+", "_", lowered).strip("_")
        return normalized or "column"

    def _column_name_for_index(
        self,
        columns: list[str],
        column_index: int,
        fallback_text: str,
    ) -> str:
        """Return a column name for one cell."""

        if 0 <= column_index < len(columns):
            return columns[column_index]
        return self._canonical_column_name(fallback_text) if fallback_text else f"column_{column_index + 1}"

    @staticmethod
    def _bbox_from_provider(value: object) -> OcrBoundingBox | None:
        """Normalize provider bounding box values."""

        if value is None:
            return None
        if isinstance(value, dict):
            if {"x0", "y0", "x1", "y1"}.issubset(value):
                return OcrBoundingBox.model_validate(value)
            keys = ("top_left_x", "top_left_y", "bottom_right_x", "bottom_right_y")
            if all(value.get(key) is not None for key in keys):
                return OcrBoundingBox(
                    x0=float(value["top_left_x"]),
                    y0=float(value["top_left_y"]),
                    x1=float(value["bottom_right_x"]),
                    y1=float(value["bottom_right_y"]),
                )
            return None
        coordinates: dict[str, float] = {}
        for key in ("x0", "y0", "x1", "y1"):
            raw = getattr(value, key, None)
            if raw is None:
                raw = getattr(
                    value,
                    {"x0": "top_left_x", "y0": "top_left_y", "x1": "bottom_right_x", "y1": "bottom_right_y"}[key],
                    None,
                )
            if raw is None:
                return None
            try:
                coordinates[key] = float(raw)
            except (TypeError, ValueError):
                return None
        return OcrBoundingBox(**coordinates)

    @staticmethod
    def _optional_confidence(provider: object) -> float:
        """Return measured provider confidence or zero when it was omitted."""

        return DocumentExtractor._measured_confidence(provider) or 0.0

    @staticmethod
    def _measured_confidence(provider: object) -> float | None:
        """Read content confidence from both legacy and current Mistral shapes."""

        value = _provider_value(provider, "confidence", None)
        if value is None:
            scores = _provider_value(provider, "confidence_scores", None)
            value = _provider_value(scores, "average_content_confidence_score", None)
        try:
            return max(0.0, min(1.0, float(value))) if value is not None else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _provider_number(provider: object, key: str) -> float:
        """Read a numeric dimension from a mapping or provider object."""

        value = _provider_value(provider, key, None)
        try:
            return float(value) if value is not None else 0.0
        except (TypeError, ValueError):
            return 0.0

    @staticmethod
    def _number_attr(value: object, name: str) -> float:
        """Return a numeric attribute or zero."""

        raw = getattr(value, name, None)
        try:
            return float(raw)
        except (TypeError, ValueError):
            return 0.0

    @staticmethod
    def _int_attr(value: object, *names: str) -> int:
        """Return the first integer-like attribute from a provider object."""

        for name in names:
            raw = _provider_value(value, name, None)
            try:
                return max(0, int(raw))
            except (TypeError, ValueError):
                continue
        return 0

    @staticmethod
    def _confidence_from_provider(value: object, *, default: float) -> float:
        """Return a normalized confidence value."""

        raw = getattr(value, "confidence", default)
        try:
            confidence = float(raw)
        except (TypeError, ValueError):
            return default
        return max(0.0, min(confidence, 1.0))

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
            log_safe_event(logger, logging.ERROR, "ocr.excel_extraction_failed", error=e)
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
        material_states: dict[str, str] = {}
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
            material_state_match = re.match(
                r"\s*MATERIAL GOODS CANDIDATE (?P<idx>\d+) STATE\s*:\s*(?P<value>.*?)\s*$",
                line,
                flags=re.IGNORECASE,
            )
            if material_state_match:
                material_states[material_state_match.group("idx")] = (
                    material_state_match.group("value").strip().lower()
                )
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
            material_state = material_states.get(idx, "")
            if decision in {"ignore", "reject", "rejected", "no"} or material_state == "unusable":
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
                    "material_review_state": material_state or None,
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
            log_safe_event(
                logger,
                logging.WARNING,
                "ocr.strict_json_parse_failed",
                error=strict_error,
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
            log_safe_event(
                logger,
                logging.WARNING,
                "ocr.strict_json_object_parse_failed",
                error=strict_error,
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

    async def _extract_with_mistral_ocr(self, content: bytes, max_retries: int = 1) -> str:
        """Extract text from PDF using Mistral OCR with retry for transient errors."""
        return (await self._extract_with_mistral_ocr_result(content, max_retries)).text

    async def _extract_with_mistral_ocr_result(
        self,
        content: bytes,
        max_retries: int = 1,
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
        if not api_key or not HAS_MISTRAL:
            logger.warning("Mistral OCR requested but not available (key missing or adapter disabled)")
            return OcrResult(
                source="mistral_ocr",
                provider="mistral",
                success=False,
                error="mistral_unavailable",
                attempts=0,
            )

        import asyncio

        last_exception: Exception | None = None
        document = self._mistral_ocr_document_payload(content, file_type, mime_type)
        for attempt in range(max_retries):
            try:
                client = MistralOcrClient(api_key)
                try:
                    response = await client.process(document=document)
                finally:
                    await client.aclose()

                # Combine pages (include header/footer extracted by Mistral)
                pages = list(response.pages)
                page_texts = [self._page_markdown_with_tables(page) for page in pages]
                text = "\n\n".join(page_texts)
                usage = response.usage_info
                pages_processed = usage.get("pages_processed", len(pages))
                if not isinstance(pages_processed, int) or isinstance(pages_processed, bool):
                    pages_processed = len(pages)
                layout_pages = [
                    self._page_layout_from_mistral_page(
                        page,
                        page_number=self._mistral_physical_page_number(page, index),
                        source_provider="mistral",
                    )
                    for index, page in enumerate(pages, 1)
                ]
                layout_artifact = OcrLayoutArtifact(
                    provider="mistral",
                    source="mistral_ocr",
                    normalized_text=text,
                    pages=layout_pages,
                    provider_metadata={
                        "requested_model": MISTRAL_OCR_MODEL,
                        "returned_model": response.model,
                        "request_profile": MISTRAL_OCR_PROFILE_VERSION,
                        "request_options": {
                            "table_format": "html",
                            "include_blocks": True,
                            "confidence_scores_granularity": "block",
                            "include_image_base64": False,
                            "extract_header": True,
                            "extract_footer": True,
                        },
                        "usage_info": usage,
                        "pages_processed": pages_processed,
                    },
                    raw_provider_payload=self._mistral_raw_payload_summary(
                        response=response,
                        pages=pages,
                    ),
                    confidence=min((page.confidence for page in layout_pages), default=0.0),
                )
                page_results: list[OcrPageResult] = []
                quality_warnings: list[str] = []
                for index, page_text in enumerate(page_texts, 1):
                    lexical_metrics = assess_text_lexical_quality(page_text)
                    base_page_result = OcrPageResult(
                        page_number=index,
                        source="mistral_ocr",
                        text=page_text,
                        quality_score=(
                            min(0.82, lexical_metrics.quality_score)
                            if page_text.strip()
                            else 0.25
                        ),
                        issues=[] if page_text.strip() else [OcrPageQualityIssue.OCR_EMPTY],
                        source_decision="ocr",
                        debug_metadata={
                            "ocr_text_chars": len(page_text),
                            "ocr_text_quality": lexical_metrics.model_dump(
                                exclude={"char_count", "token_count"}
                            ),
                            "selected_source_decision": "ocr",
                        },
                    )
                    layout_page = layout_pages[index - 1] if index <= len(layout_pages) else None
                    quality_report = detect_page_quality_issues(
                        page_result=base_page_result,
                        layout_page=layout_page,
                    )
                    page_results.append(
                        base_page_result.model_copy(
                            update={
                                "issues": quality_report.issues,
                                "quality_score": quality_report.quality_score
                                if quality_report.quality_score is not None
                                else base_page_result.quality_score,
                            }
                        )
                    )
                    for warning in quality_report.warnings:
                        if warning not in quality_warnings:
                            quality_warnings.append(warning)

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
                        quality_warnings=[
                            "Mistral OCR returned no text.",
                            *quality_warnings,
                        ],
                        routing_summary=OcrRoutingSummary(
                            mistral_ocr_pages=pages_processed or len(page_texts),
                        ),
                        layout_artifact=layout_artifact,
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
                    quality_warnings=quality_warnings,
                    routing_summary=OcrRoutingSummary(
                        mistral_ocr_pages=pages_processed or len(page_texts),
                    ),
                    layout_artifact=layout_artifact,
                )

            except Exception as e:
                last_exception = e
                raw_status = getattr(e, "status_code", None)
                if raw_status is None and getattr(e, "response", None) is not None:
                    raw_status = getattr(e.response, "status_code", None)
                http_status = raw_status if type(raw_status) is int and 100 <= raw_status <= 599 else None
                error_str = str(e).lower()
                is_transient = http_status in {408, 429, 500, 502, 503, 504} if http_status else any(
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
                    log_safe_event(
                        logger,
                        logging.ERROR,
                        "ocr.mistral_request_failed",
                        error=e,
                        metrics={
                            "attempt": attempt + 1,
                            "max_attempts": max_retries,
                            "http_status": http_status,
                        },
                    )
                    return OcrResult(
                        source="mistral_ocr",
                        provider="mistral",
                        success=False,
                        error="mistral_rate_limited" if http_status == 429 else f"mistral_ocr_failed: {type(e).__name__}",
                        retryable=is_transient,
                        attempts=attempt + 1,
                    )
                delay = 2**attempt
                log_safe_event(
                    logger,
                    logging.WARNING,
                    "ocr.mistral_transient_error",
                    error=e,
                    metrics={
                        "attempt": attempt + 1,
                        "max_attempts": max_retries,
                        "http_status": http_status,
                        "retry_delay_seconds": delay,
                    },
                )
                await asyncio.sleep(delay)

        log_safe_event(
            logger,
            logging.ERROR,
            "ocr.mistral_retries_exhausted",
            error=last_exception,
            metrics={"max_attempts": max_retries},
        )
        return OcrResult(
            source="mistral_ocr",
            provider="mistral",
            success=False,
            error="mistral_ocr_failed",
            attempts=max_retries,
        )

    def _mistral_raw_payload_summary(
        self,
        *,
        response: object,
        pages: list[object],
    ) -> dict[str, object]:
        """Return a bounded provider payload summary for layout replay.

        Args:
            response: Raw provider response object.
            pages: Provider page objects.

        Returns:
            JSON-safe provider metadata without raw binary payloads.
        """

        usage_summary = dict(_provider_value(response, "usage_info", {}) or {})
        return {
            "usage_info": usage_summary,
            "pages": [
                {
                    "index": _provider_value(page, "index", index - 1),
                    "physical_page_number": self._mistral_physical_page_number(page, index),
                    "markdown_chars": len(str(_provider_value(page, "markdown", "") or "")),
                    "table_ids": [
                        str(_provider_value(table, "id", "") or "")
                        for table in (_provider_value(page, "tables", []) or [])
                        if str(_provider_value(table, "id", "") or "")
                    ],
                    "table_count": len(_provider_value(page, "tables", []) or []),
                }
                for index, page in enumerate(pages, 1)
            ],
        }

    @staticmethod
    def _mistral_physical_page_number(page: object, fallback: int) -> int:
        """Map Mistral's zero-based page index to the one-based source page."""

        index = _provider_value(page, "index", None)
        return int(index) + 1 if isinstance(index, int) and index >= 0 else fallback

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

    def _ocr_page_result_with_embedded_comparison(
        self,
        *,
        page_number: int,
        ocr_text: str,
        embedded_text: str,
        quality_score: float,
        preprocessing_actions: list[str],
        issues: list[OcrPageQualityIssue],
        image_metadata: OcrPageImageMetadata | None = None,
    ) -> OcrPageResult:
        """Return the selected page text after OCR-vs-embedded comparison.

        Args:
            page_number: One-based page number.
            ocr_text: Text returned by rendered/provider OCR.
            embedded_text: Original embedded PDF text, when present.
            quality_score: Provider/preprocessing quality score.
            preprocessing_actions: Routing and preprocessing actions.
            issues: Page quality issues already detected.
            image_metadata: Optional image metadata from preprocessing.

        Returns:
            Page result with canonical source decision and sanitized metadata.
        """

        selected_text = ocr_text
        selected_source = "mistral_ocr"
        selected_decision = "ocr"
        actions = list(preprocessing_actions)
        debug_metadata: dict[str, object] = {}
        ocr_metrics = assess_text_lexical_quality(ocr_text)
        selected_quality = min(quality_score, ocr_metrics.quality_score)
        if embedded_text.strip():
            embedded_metrics = assess_text_lexical_quality(embedded_text)
            embedded_issues = embedded_text_quality_issues(embedded_text)
            ocr_issues = embedded_text_quality_issues(ocr_text)
            selected_decision = "hybrid"
            actions.append("embedded_text_compared")
            debug_metadata.update(
                {
                    "embedded_text_chars": len(embedded_text),
                    "ocr_text_chars": len(ocr_text),
                    "embedded_text_quality": embedded_metrics.model_dump(
                        exclude={"char_count", "token_count"}
                    ),
                    "ocr_text_quality": ocr_metrics.model_dump(
                        exclude={"char_count", "token_count"}
                    ),
                }
            )
            if (
                not embedded_issues
                and ocr_issues
                and embedded_metrics.quality_score >= ocr_metrics.quality_score
            ):
                selected_text = embedded_text
                selected_source = "embedded_text"
                selected_quality = min(0.9, embedded_metrics.quality_score)
                actions.append("ocr_text_rejected:lower_lexical_quality")
            else:
                reason = (
                    embedded_issues[0].value
                    if embedded_issues
                    else "lower_lexical_quality"
                )
                actions.append(f"embedded_text_rejected:{reason}")
                selected_quality = min(
                    max(quality_score, 0.74),
                    ocr_metrics.quality_score,
                    0.86,
                )
        debug_metadata["selected_source_decision"] = selected_decision
        return OcrPageResult(
            page_number=page_number,
            source=selected_source,
            text=selected_text,
            quality_score=selected_quality,
            preprocessing_actions=list(dict.fromkeys(actions)),
            issues=list(dict.fromkeys(issues)),
            image_metadata=image_metadata,
            source_decision=selected_decision,
            debug_metadata=debug_metadata,
        )

    def _combine_preview_page_results(
        self,
        page_results: list[OcrPageResult],
        *,
        layout_artifacts: list[OcrLayoutArtifact],
        source_content: bytes,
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
        layout_artifact = None
        # Preserve pages supplied by embedded PDF text alongside provider pages.
        # Otherwise mixed PDFs appear incomplete after restart and repeat OCR.
        covered_pages = {page.page_number for artifact in layout_artifacts for page in artifact.pages}
        layout_artifacts = list(layout_artifacts)
        for result in ordered_results:
            if result.page_number in covered_pages:
                continue
            fallback = OcrFallbackRouter._layout_artifact_from_result(OcrResult(
                text=result.text, source=result.source, provider="local",
                page_texts=[result.text], page_results=[result.model_copy(update={"page_number": 1})],
            ))
            rebased = self._rebase_preview_layout_artifact(fallback, page_number=result.page_number)
            if rebased is not None:
                layout_artifacts.append(rebased)
        if layout_artifacts:
            layout_artifact = combine_layout_artifacts(
                layout_artifacts,
                source_content=source_content,
                run_id="ocr-preview",
                normalized_text=text,
            )
        return OcrResult(
            text=text,
            source=source,
            success=success,
            error=error,
            retryable=any(
                bool(result.debug_metadata.get("retryable"))
                for result in ordered_results
            ),
            provider=provider,
            attempts=attempts,
            pages=len(ordered_results),
            page_texts=page_texts,
            page_results=ordered_results,
            quality_warnings=warnings,
            routing_summary=plan.routing_summary,
            layout_artifact=layout_artifact,
        )

    @staticmethod
    def _rebase_preview_layout_artifact(
        artifact: OcrLayoutArtifact | None,
        *,
        page_number: int,
    ) -> OcrLayoutArtifact | None:
        """Rebase one single-page provider artifact to its source document page."""

        if artifact is None or not artifact.pages:
            return artifact
        rebased_pages: list[OcrPageLayout] = []
        for offset, source_page in enumerate(artifact.pages):
            target_page_number = page_number + offset
            old_page_id = source_page.page_id
            new_page_id = f"page-{target_page_number}"
            page_changed = (
                source_page.page_number != target_page_number
                or old_page_id != new_page_id
            )
            tables: list[OcrLayoutTable] = []
            for table_index, source_table in enumerate(source_page.tables, 1):
                table_id = source_table.table_id
                raw_provider_id = source_table.raw_provider_id
                if page_changed:
                    provider_id = raw_provider_id or table_id or f"table-{table_index}"
                    raw_provider_id = provider_id
                    table_id = f"{new_page_id}-{provider_id}"
                cells = [
                    cell.model_copy(
                        deep=True,
                        update={
                            "page_number": target_page_number,
                            "cell_id": (
                                f"{table_id}-cell-{cell_index}"
                                if page_changed
                                else cell.cell_id
                            ),
                        },
                    )
                    for cell_index, cell in enumerate(source_table.cells, 1)
                ]
                tables.append(
                    source_table.model_copy(
                        deep=True,
                        update={
                            "table_id": table_id,
                            "raw_provider_id": raw_provider_id,
                            "cells": cells,
                        },
                    )
                )
            blocks = [
                block.model_copy(
                    deep=True,
                    update={
                        "block_id": (
                            f"{new_page_id}-block-{index}"
                            if page_changed
                            else block.block_id
                        )
                    },
                )
                for index, block in enumerate(source_page.blocks, 1)
            ]
            tokens = [
                token.model_copy(
                    deep=True,
                    update={
                        "token_id": (
                            f"{new_page_id}-token-{index}"
                            if page_changed
                            else token.token_id
                        )
                    },
                )
                for index, token in enumerate(source_page.tokens, 1)
            ]
            form_fields = [
                field.model_copy(
                    deep=True,
                    update={"page_number": target_page_number},
                )
                for field in source_page.form_fields
            ]
            rebased_pages.append(
                source_page.model_copy(
                    deep=True,
                    update={
                        "page_number": target_page_number,
                        "page_id": new_page_id,
                        "blocks": blocks,
                        "tokens": tokens,
                        "tables": tables,
                        "form_fields": form_fields,
                        "reading_order": [block.block_id for block in blocks],
                    },
                )
            )
        return artifact.model_copy(
            deep=True,
            update={"pages": rebased_pages},
        )

    async def _mistral_page_preview_result(
        self,
        *,
        page_number: int,
        image_bytes: bytes,
        plan_issues: list[OcrPageQualityIssue],
        plan_actions: list[str],
        plan_quality_score: float,
        embedded_text: str = "",
        max_retries: int = 1,
    ) -> tuple[OcrPageResult, OcrLayoutArtifact | None, int, bool]:
        """Preprocess and OCR one rendered page image with Mistral.

        Args:
            page_number: One-based page number.
            image_bytes: Rendered image bytes.
            plan_issues: Issues from intake planning.
            plan_actions: Actions from intake planning.
            plan_quality_score: Intake quality score.
            embedded_text: Original embedded PDF text to compare against OCR.
            max_retries: Maximum Mistral attempts.

        Returns:
            Tuple of page result, rebased layout artifact, provider attempts,
            and provider failure flag.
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
                None,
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
                    source_decision="ocr",
                    debug_metadata={
                        "selected_source_decision": "ocr",
                        "retryable": mistral_result.retryable,
                    },
                ),
                self._rebase_preview_layout_artifact(
                    mistral_result.layout_artifact,
                    page_number=page_number,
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
            self._ocr_page_result_with_embedded_comparison(
                page_number=page_number,
                ocr_text=page_text,
                embedded_text=embedded_text,
                quality_score=page_quality,
                preprocessing_actions=[*plan_actions, *preprocessed.preprocessing_actions],
                issues=result_issues,
                image_metadata=preprocessed.metadata,
            ),
            self._rebase_preview_layout_artifact(
                mistral_result.layout_artifact,
                page_number=page_number,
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
        embedded_text: str = "",
        max_retries: int = 1,
    ) -> tuple[OcrPageResult, OcrLayoutArtifact | None, int, bool]:
        """OCR one PDF page through Mistral when image rendering fails.

        Args:
            page_number: One-based page number.
            pdf_content: Original multi-page PDF bytes.
            plan_issues: Issues from intake planning.
            plan_actions: Actions from intake planning or failed rendering.
            plan_quality_score: Intake quality score.
            embedded_text: Original embedded PDF text to compare against OCR.
            max_retries: Maximum Mistral attempts.

        Returns:
            Tuple of page result, rebased layout artifact, provider attempts,
            and provider failure flag.
        """

        try:
            single_page_pdf = await asyncio.to_thread(
                extract_single_pdf_page,
                pdf_content,
                page_number,
            )
        except Exception as exc:
            log_safe_event(
                logger,
                logging.WARNING,
                "ocr.pdf_single_page_fallback_failed",
                error=exc,
                metrics={"page_number": page_number},
            )
            return (
                self._manual_page_result(
                    page_number,
                    [*plan_issues, OcrPageQualityIssue.PROVIDER_FAILURE],
                    min(plan_quality_score, 0.2),
                    f"[Page {page_number} requires manual review: PDF page extraction failed.]",
                ),
                None,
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
                    source_decision="ocr",
                    debug_metadata={
                        "selected_source_decision": "ocr",
                        "retryable": mistral_result.retryable,
                    },
                ),
                self._rebase_preview_layout_artifact(
                    mistral_result.layout_artifact,
                    page_number=page_number,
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
            self._ocr_page_result_with_embedded_comparison(
                page_number=page_number,
                ocr_text=page_text,
                embedded_text=embedded_text,
                quality_score=min(0.78, max(plan_quality_score, 0.3)),
                preprocessing_actions=actions,
                issues=list(dict.fromkeys(issues)),
            ),
            self._rebase_preview_layout_artifact(
                mistral_result.layout_artifact,
                page_number=page_number,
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
        layout_artifacts: list[OcrLayoutArtifact] = []
        attempts = 0
        provider_failures = 0
        for page_plan in plan.page_plans:
            if page_plan.selected_source is OcrSelectedSource.EMBEDDED_TEXT:
                lexical_metrics = assess_text_lexical_quality(page_plan.embedded_text)
                page_results.append(
                    OcrPageResult(
                        page_number=page_plan.page_number,
                        source="embedded_text",
                        text=page_plan.embedded_text,
                        quality_score=page_plan.quality_score,
                        preprocessing_actions=list(page_plan.preprocessing_actions),
                        issues=list(page_plan.issues),
                        source_decision="embedded_text",
                        debug_metadata={
                            "lexical_quality": lexical_metrics.model_dump(
                                exclude={"char_count", "token_count"}
                            ),
                            "embedded_text_chars": len(page_plan.embedded_text),
                            "selected_source_decision": "embedded_text",
                        },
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
                log_safe_event(
                    logger,
                    logging.WARNING,
                    "ocr.pdf_page_render_failed",
                    error=exc,
                    metrics={"page_number": page_plan.page_number},
                )
                result, layout_artifact, page_attempts, failed = await self._mistral_single_pdf_page_preview_result(
                    page_number=page_plan.page_number,
                    pdf_content=content,
                    plan_issues=list(page_plan.issues),
                    plan_actions=[
                        *page_plan.preprocessing_actions,
                        "render_pdf_page_failed",
                    ],
                    plan_quality_score=page_plan.quality_score,
                    embedded_text=page_plan.embedded_text,
                )
                attempts += page_attempts
                provider_failures += 1 if failed else 0
                page_results.append(result)
                if layout_artifact is not None:
                    layout_artifacts.append(layout_artifact)
                continue
            result, layout_artifact, page_attempts, failed = await self._mistral_page_preview_result(
                page_number=page_plan.page_number,
                image_bytes=rendered_page,
                plan_issues=list(page_plan.issues),
                plan_actions=list(page_plan.preprocessing_actions),
                plan_quality_score=page_plan.quality_score,
                embedded_text=page_plan.embedded_text,
            )
            attempts += page_attempts
            provider_failures += 1 if failed else 0
            page_results.append(result)
            if layout_artifact is not None:
                layout_artifacts.append(layout_artifact)
        return self._combine_preview_page_results(
            page_results,
            layout_artifacts=layout_artifacts,
            source_content=content,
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
        result, layout_artifact, attempts, failed = await self._mistral_page_preview_result(
            page_number=1,
            image_bytes=content,
            plan_issues=list(first_plan.issues),
            plan_actions=list(first_plan.preprocessing_actions),
            plan_quality_score=first_plan.quality_score,
        )
        return self._combine_preview_page_results(
            [result],
            layout_artifacts=[layout_artifact] if layout_artifact is not None else [],
            source_content=content,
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
                if self._deterministic_goods_are_reliable(deterministic_bundle):
                    if not deterministic_items:
                        deterministic_items = [
                            {
                                "description": candidate.description,
                                "value": candidate.value,
                                "currency": candidate.currency,
                                "incoterm": None,
                                "origin_country": candidate.origin_country,
                                "extraction_confidence": candidate.confidence,
                                "source_provenance": list(candidate.provenance),
                                "missing_information": list(candidate.missing_information),
                                "manual_signoff_required": candidate.requires_confirmation
                                or bool(candidate.missing_information),
                            }
                            for candidate in deterministic_bundle.primary_extraction_candidates()
                            if candidate.value is not None
                        ]
                    date_parse = parse_trade_document_date(text_content)
                    invoice_date = None
                    if date_parse.is_reliable:
                        invoice_date = date_parse.parsed_date
                        logger.info(
                            "Extracted invoice date from deterministic OCR text: %s",
                            invoice_date.isoformat() if invoice_date else None,
                        )
                    elif date_parse.status != TradeDocumentDateStatus.MISSING:
                        log_safe_event(
                            logger,
                            logging.WARNING,
                            "ocr.invoice_date_review_required",
                            content=date_parse.raw_text,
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
                log_safe_event(
                    logger,
                    logging.WARNING,
                    "ocr.invoice_date_review_required",
                    content=date_parse.raw_text,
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
            log_safe_event(
                logger,
                logging.ERROR,
                "ocr.extraction_failed",
                error=e,
            )
            # Fallback/Mock for demo if extraction fails heavily
            raise e
