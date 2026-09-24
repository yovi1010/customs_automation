"""OCR intake planning and scan preprocessing for batch uploads."""

from __future__ import annotations

import io
import math
import re
import unicodedata
from enum import StrEnum
from typing import Literal

import numpy as np
from pydantic import BaseModel, Field, model_validator

try:
    import fitz

    HAS_FITZ = True
except ImportError:
    fitz = None
    HAS_FITZ = False

try:
    import cv2

    HAS_CV2 = True
except ImportError:
    cv2 = None
    HAS_CV2 = False

try:
    from PIL import Image, ImageEnhance, ImageOps

    HAS_PIL = True
except ImportError:
    Image = None
    ImageEnhance = None
    ImageOps = None
    HAS_PIL = False

try:
    import pypdf

    HAS_PYPDF = True
except ImportError:
    pypdf = None
    HAS_PYPDF = False


_WORD_RE = re.compile(r"[\wÀ-ſЀ-ӿͰ-Ͽ]+", re.UNICODE)
_TABLE_PIPE_RE = re.compile(r"^\s*\|.+\|\s*$", re.MULTILINE)
_TABLE_HTML_RE = re.compile(r"<\s*table\b|<\s*t[dh]\b|<\s*tr\b", re.IGNORECASE)
_TABLE_COLUMN_RE = re.compile(
    r"\b(description|goods?|product|quantity|qty|unit\s+price|amount|line\s+total|total)\b",
    re.IGNORECASE,
)
_CURRENCY_TOKEN_RE = re.compile(
    r"^(?:EUR|USD|GBP|BGN|TRY|TL|CHF|JPY|CNY|RMB|€|\$|£|₺)$",
    re.IGNORECASE,
)
_NUMBER_TOKEN_RE = re.compile(r"^\d+(?:[.,]\d+)*(?:/\d+)?$")
_DATE_TOKEN_RE = re.compile(
    r"^(?:(?:19|20)\d{2}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}[-/.]\d{1,2}[-/.](?:19|20)\d{2})$"
)
_MOJIBAKE_PATTERN_RE = re.compile(
    r"(?:Ã.|Â.|â[€€™œ€œ€�™“”\-_]|Ð[^\s]|Ñ[^\s]|þÿ|�|■|□|\\x[0-9a-f]{2})",
    re.IGNORECASE,
)
_SUSPICIOUS_TEXT_CHARS = {"\ufffd", "\u25a0", "\u25a1", "\ufeff"}
_VOWELS = set("aeiouyаеёиоуыэюяъьàáâãäåæèéêëìíîïòóôõöøùúûüýÿıİ")
_KNOWN_INVOICE_TOKENS = {
    "a",
    "amount",
    "article",
    "batch",
    "buyer",
    "carrier",
    "certificate",
    "charges",
    "cif",
    "commercial",
    "consignee",
    "consignor",
    "country",
    "credit",
    "currency",
    "customs",
    "date",
    "delivery",
    "description",
    "dispatch",
    "due",
    "exporter",
    "fatura",
    "freight",
    "goods",
    "gross",
    "hs",
    "importer",
    "incoterm",
    "invoice",
    "item",
    "kg",
    "line",
    "net",
    "no",
    "note",
    "number",
    "origin",
    "packing",
    "payment",
    "price",
    "product",
    "quantity",
    "seller",
    "shipper",
    "subtotal",
    "supplier",
    "taric",
    "tax",
    "terms",
    "total",
    "transport",
    "unit",
    "value",
    "weight",
}
_KNOWN_INVOICE_LABEL_RE = re.compile(
    r"\b(?:commercial\s+invoice|invoice\s+(?:no|number|date|total)|country\s+of\s+origin|"
    r"description\s+of\s+goods|goods\s+description|unit\s+price|line\s+total|"
    r"amount|quantity|currency|incoterm|seller|buyer|exporter|importer|freight|"
    r"credit\s+note|packing\s+list|certificate\s+of\s+origin)\b",
    re.IGNORECASE,
)


class OcrPageKind(StrEnum):
    """Physical/readability kind detected for one OCR page."""

    EMBEDDED_TEXT = "embedded_text"
    SCANNED = "scanned"
    MIXED = "mixed"
    EMPTY = "empty"
    UNSUPPORTED = "unsupported"


class OcrPageQualityIssue(StrEnum):
    """Review-facing OCR quality issue for one page."""

    LOW_TEXT_DENSITY = "low_text_density"
    OCR_EMPTY = "ocr_empty"
    POSSIBLE_ROTATION = "possible_rotation"
    SKEW_DETECTED = "skew_detected"
    LOW_CONTRAST = "low_contrast"
    TABLE_FRAGMENTED = "table_fragmented"
    GARBAGE_TEXT = "garbage_text"
    LOW_CONFIDENCE_EMBEDDED_TEXT = "low_confidence_embedded_text"
    PROVIDER_FAILURE = "provider_failure"


class OcrSelectedSource(StrEnum):
    """Source selected for page text extraction."""

    EMBEDDED_TEXT = "embedded_text"
    MISTRAL_OCR = "mistral_ocr"
    MANUAL = "manual"
    UNSUPPORTED = "unsupported"


class OcrPageImageMetadata(BaseModel):
    """Rendered or preprocessed page image metadata.

    Args:
        width: Image width in pixels.
        height: Image height in pixels.
        rotation_degrees: Rotation applied or suspected.
        skew_angle_degrees: Detected small skew angle.
        contrast_stddev: Grayscale contrast standard deviation.
        contrast_measured: Whether contrast_stddev is a measured value rather
            than an unknown/default placeholder.
        mime_type: Image MIME type.
    """

    width: int = Field(default=0, ge=0)
    height: int = Field(default=0, ge=0)
    rotation_degrees: int = 0
    skew_angle_degrees: float = 0.0
    contrast_stddev: float = Field(default=0.0, ge=0.0)
    contrast_measured: bool = False
    mime_type: str = "image/png"

    @model_validator(mode="before")
    @classmethod
    def _infer_contrast_measured(cls, data: object) -> object:
        """Treat explicitly supplied contrast as measured, including 0.0."""

        if not isinstance(data, dict):
            return data
        values = dict(data)
        if "contrast_measured" not in values:
            values["contrast_measured"] = "contrast_stddev" in values
        return values


class OcrBoundingBox(BaseModel):
    """Provider-neutral rectangular OCR source region.

    Args:
        x0: Left coordinate.
        y0: Top coordinate.
        x1: Right coordinate.
        y1: Bottom coordinate.
        unit: Coordinate unit, such as pixel or point.
    """

    x0: float = 0.0
    y0: float = 0.0
    x1: float = 0.0
    y1: float = 0.0
    unit: str = "pixel"


class OcrLayoutToken(BaseModel):
    """One OCR token or word with page-local provenance.

    Args:
        text: Token text.
        bbox: Token bounding box.
        confidence: Provider or calibrated confidence.
    """

    text: str = ""
    token_id: str = ""
    bbox: OcrBoundingBox | None = None
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


class OcrLayoutBlock(BaseModel):
    """One OCR block, line, paragraph, or title region.

    Args:
        block_id: Stable local block identifier.
        kind: Provider-neutral block kind.
        text: Block text.
        bbox: Block bounding box.
        confidence: Provider or calibrated confidence.
        confidence_available: Whether the provider measured block confidence.
    """

    block_id: str = ""
    kind: str = "text"
    text: str = ""
    bbox: OcrBoundingBox | None = None
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    confidence_available: bool = False


class OcrTableCell(BaseModel):
    """One OCR table cell with structured coordinates.

    Args:
        row_index: Zero-based row index.
        column_index: Zero-based column index.
        column_name: Canonical column name when known.
        text: Cell text.
        bbox: Cell bounding box.
        confidence: Provider or calibrated confidence.
        confidence_available: Whether the provider measured confidence for this cell.
        page_number: One-based source page number.
    """

    row_index: int = Field(default=0, ge=0)
    column_index: int = Field(default=0, ge=0)
    column_name: str = ""
    text: str = ""
    bbox: OcrBoundingBox | None = None
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    confidence_available: bool = False
    page_number: int | None = Field(default=None, ge=1)
    cell_id: str = ""
    row_span: int = Field(default=1, ge=1)
    column_span: int = Field(default=1, ge=1)


class OcrLayoutTable(BaseModel):
    """One provider-neutral OCR table artifact.

    Args:
        table_id: Stable table identifier.
        bbox: Table bounding box.
        confidence: Provider or calibrated confidence.
        columns: Canonical column names in source order.
        cells: Structured OCR table cells.
        raw_provider_id: Provider table identifier when available.
        html_content: Original provider table HTML when available.
        confidence_available: Whether the provider measured table confidence.
    """

    table_id: str = ""
    bbox: OcrBoundingBox | None = None
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    columns: list[str] = Field(default_factory=list)
    cells: list[OcrTableCell] = Field(default_factory=list)
    raw_provider_id: str = ""
    html_content: str = ""
    confidence_available: bool = False


class OcrFormField(BaseModel):
    """One form field or box-level OCR value.

    Args:
        field_key: Canonical field key.
        label: Field label as printed or normalized.
        value: OCR value.
        page_number: One-based source page number.
        box_id: Printed form box or local box identifier.
        bbox: Field bounding box.
        confidence: Provider or calibrated confidence.
    """

    field_key: str = ""
    label: str = ""
    value: str = ""
    page_number: int = Field(default=1, ge=1)
    box_id: str = ""
    bbox: OcrBoundingBox | None = None
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


class OcrPageLayout(BaseModel):
    """Provider-neutral OCR layout for one page.

    Args:
        page_number: One-based page number.
        width: Page or image width.
        height: Page or image height.
        unit: Coordinate unit.
        source_provider: OCR provider or local extractor.
        confidence: Conservative page confidence.
        blocks: OCR blocks and lines.
        tokens: OCR tokens and words.
        tables: Structured OCR tables.
        form_fields: Form fields with page/box provenance.
        provider_metadata: Provider-specific metadata summary for this page.
    """

    page_number: int = Field(ge=1)
    page_id: str = ""
    width: float = Field(default=0.0, ge=0.0)
    height: float = Field(default=0.0, ge=0.0)
    unit: str = "pixel"
    source_provider: str = ""
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    blocks: list[OcrLayoutBlock] = Field(default_factory=list)
    tokens: list[OcrLayoutToken] = Field(default_factory=list)
    tables: list[OcrLayoutTable] = Field(default_factory=list)
    form_fields: list[OcrFormField] = Field(default_factory=list)
    provider_metadata: dict[str, object] = Field(default_factory=dict)
    rotation_degrees: int = 0
    reading_order: list[str] = Field(default_factory=list)
    extraction_warnings: list[str] = Field(default_factory=list)
    raw_provider_reference: str = ""

    @model_validator(mode="after")
    def _populate_local_ids(self) -> OcrPageLayout:
        """Populate deterministic local provenance IDs for legacy payloads."""

        if not self.page_id:
            self.page_id = f"page-{self.page_number}"
        for index, block in enumerate(self.blocks, 1):
            if not block.block_id:
                block.block_id = f"{self.page_id}-block-{index}"
        for index, token in enumerate(self.tokens, 1):
            if not token.token_id:
                token.token_id = f"{self.page_id}-token-{index}"
        for table_index, table in enumerate(self.tables, 1):
            if not table.table_id:
                table.table_id = f"{self.page_id}-table-{table_index}"
            for cell_index, cell in enumerate(table.cells, 1):
                if not cell.cell_id:
                    cell.cell_id = f"{table.table_id}-cell-{cell_index}"
                if cell.page_number is None:
                    cell.page_number = self.page_number
        if not self.reading_order:
            self.reading_order = [block.block_id for block in self.blocks]
        return self


class OcrLayoutArtifact(BaseModel):
    """Canonical layout-aware OCR artifact for one uploaded document.

    Args:
        document_id: Stable local document or upload identifier.
        provider: OCR provider name.
        source: OCR source identifier.
        normalized_text: Normalized OCR text retained for backward-compatible
            extraction paths.
        pages: Page-level layout artifacts.
        provider_metadata: Provider-specific metadata summary.
        raw_provider_payload: Bounded provider payload summary for debugging and
            replay without exposing raw binary data.
        confidence: Conservative document confidence.
    """

    document_id: str = ""
    schema_version: str = "2.0"
    artifact_id: str = ""
    run_id: str = ""
    source_sha256: str = ""
    provider_config_version: str = ""
    created_at: str = ""
    provider: str = ""
    source: str = ""
    normalized_text: str = ""
    pages: list[OcrPageLayout] = Field(default_factory=list)
    provider_metadata: dict[str, object] = Field(default_factory=dict)
    raw_provider_payload: dict[str, object] = Field(default_factory=dict)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    layout_capability: Literal["available", "partial", "missing_geometry"] = "available"
    extraction_warnings: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_page_identity_and_capability(self) -> OcrLayoutArtifact:
        """Reject duplicate pages and expose absent geometry explicitly."""

        page_numbers = [page.page_number for page in self.pages]
        page_ids = [page.page_id for page in self.pages]
        if len(page_numbers) != len(set(page_numbers)) or len(page_ids) != len(set(page_ids)):
            raise ValueError("duplicate page identity in OCR layout artifact")
        page_geometry = [
            any(block.bbox is not None for block in page.blocks)
            or any(token.bbox is not None for token in page.tokens)
            or any(table.bbox is not None for table in page.tables)
            or any(field.bbox is not None for field in page.form_fields)
            for page in self.pages
        ]
        if self.pages and not any(page_geometry):
            self.layout_capability = "missing_geometry"
            if "layout_geometry_unavailable" not in self.extraction_warnings:
                self.extraction_warnings.append("layout_geometry_unavailable")
        elif page_geometry and not all(page_geometry):
            self.layout_capability = "partial"
            if "layout_geometry_partially_unavailable" not in self.extraction_warnings:
                self.extraction_warnings.append("layout_geometry_partially_unavailable")
        return self


class OcrTextLexicalMetrics(BaseModel):
    """Lexical reliability metrics for extracted page text.

    Args:
        char_count: Total text characters.
        token_count: OCR word/number token count.
        printable_unicode_ratio: Ratio of printable or normal whitespace
            characters.
        replacement_or_control_ratio: Ratio of replacement, suspicious, or
            control characters.
        mojibake_pattern_count: Count of common corrupt-decoding sequences.
        mojibake_pattern_ratio: Mojibake pattern count normalized by tokens.
        dictionary_like_token_ratio: Ratio of readable label/word-like tokens.
        numeric_token_ratio: Ratio of numeric tokens.
        currency_token_count: Count of standalone currency tokens.
        date_token_count: Count of date-like tokens.
        invoice_label_count: Count of invoice/customs label phrases.
        table_label_count: Count of invoice table column labels.
        structured_token_ratio: Ratio of numeric/currency/date/label tokens.
        table_token_sanity: Conservative sanity score for invoice tables.
        script_family: Dominant alphabetic script family used for scoring.
        quality_score: Deterministic lexical quality score from 0.0 to 1.0.
    """

    char_count: int = Field(default=0, ge=0)
    token_count: int = Field(default=0, ge=0)
    printable_unicode_ratio: float = Field(default=1.0, ge=0.0, le=1.0)
    replacement_or_control_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    mojibake_pattern_count: int = Field(default=0, ge=0)
    mojibake_pattern_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    dictionary_like_token_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    numeric_token_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    currency_token_count: int = Field(default=0, ge=0)
    date_token_count: int = Field(default=0, ge=0)
    invoice_label_count: int = Field(default=0, ge=0)
    table_label_count: int = Field(default=0, ge=0)
    structured_token_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    table_token_sanity: float = Field(default=0.0, ge=0.0, le=1.0)
    script_family: Literal["latin", "cyrillic", "other"] = "latin"
    quality_score: float = Field(default=0.0, ge=0.0, le=1.0)


class OcrPagePlan(BaseModel):
    """OCR routing plan for one page.

    Args:
        page_number: One-based page number.
        page_kind: Page content kind.
        embedded_text: Extracted embedded text when available.
        embedded_text_chars: Character count for embedded text.
        embedded_word_count: Word/token count for embedded text.
        selected_source: Source selected for OCR text.
        preprocessing_actions: Planned/known preprocessing actions.
        quality_score: Conservative OCR quality score from 0.0 to 1.0.
        issues: Quality issues requiring review.
        page_width_points: PDF page width in points when known.
        page_height_points: PDF page height in points when known.
        rotation_degrees: PDF rotation metadata.
        image_count: Number of image blocks on the page.
    """

    page_number: int = Field(ge=1)
    page_kind: OcrPageKind
    embedded_text: str = ""
    embedded_text_chars: int = Field(default=0, ge=0)
    embedded_word_count: int = Field(default=0, ge=0)
    selected_source: OcrSelectedSource
    preprocessing_actions: list[str] = Field(default_factory=list)
    quality_score: float = Field(default=0.5, ge=0.0, le=1.0)
    issues: list[OcrPageQualityIssue] = Field(default_factory=list)
    page_width_points: float = Field(default=0.0, ge=0.0)
    page_height_points: float = Field(default=0.0, ge=0.0)
    rotation_degrees: int = 0
    image_count: int = Field(default=0, ge=0)


class OcrPageResult(BaseModel):
    """OCR output and quality metadata for one page.

    Args:
        page_number: One-based page number.
        source: Source that produced the text.
        text: Extracted or manual-review text.
        quality_score: Conservative quality score from 0.0 to 1.0.
        preprocessing_actions: Preprocessing actions applied before OCR.
        issues: Quality issues requiring review.
        image_metadata: Rendered/preprocessed image metadata.
        source_decision: Canonical source decision for review surfaces:
            embedded_text, ocr, hybrid, or review_override.
        debug_metadata: Sanitized routing/debug metadata without raw document
            text.
    """

    page_number: int = Field(ge=1)
    source: str = ""
    text: str = ""
    quality_score: float = Field(default=0.5, ge=0.0, le=1.0)
    preprocessing_actions: list[str] = Field(default_factory=list)
    issues: list[OcrPageQualityIssue] = Field(default_factory=list)
    image_metadata: OcrPageImageMetadata | None = None
    source_decision: str = ""
    debug_metadata: dict[str, object] = Field(default_factory=dict)


class OcrPageQualityReport(BaseModel):
    """Review-facing OCR quality findings for one page.

    Args:
        page_number: One-based source page number.
        issues: Normalized quality issues detected for the page.
        warnings: Human-readable page warnings suitable for review surfaces.
        quality_score: Conservative quality score after all issues are applied.
    """

    page_number: int = Field(default=1, ge=1)
    issues: list[OcrPageQualityIssue] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    quality_score: float | None = Field(default=None, ge=0.0, le=1.0)


def assess_text_lexical_quality(text: str) -> OcrTextLexicalMetrics:
    """Return deterministic lexical quality metrics for extracted text.

    Args:
        text: Embedded or OCR-extracted page text.

    Returns:
        Sanitized lexical metrics suitable for routing decisions and snapshots.
    """

    char_count = len(text)
    if char_count == 0:
        return OcrTextLexicalMetrics()

    printable_chars = 0
    replacement_or_control_chars = 0
    for char in text:
        category = unicodedata.category(char)
        if char.isprintable() or char in "\n\r\t\f":
            printable_chars += 1
        if (
            char in _SUSPICIOUS_TEXT_CHARS
            or (category in {"Cc", "Cs"} and char not in "\n\r\t\f")
        ):
            replacement_or_control_chars += 1

    tokens = _WORD_RE.findall(text)
    token_count = len(tokens)
    script_family = _script_family_for_text(text)
    script_covered = script_family in {"latin", "cyrillic"}
    numeric_token_count = sum(1 for token in tokens if _NUMBER_TOKEN_RE.match(token))
    currency_token_count = sum(1 for token in tokens if _CURRENCY_TOKEN_RE.match(token))
    date_token_count = sum(1 for token in tokens if _DATE_TOKEN_RE.match(token))
    dictionary_like_count = sum(
        1
        for token in tokens
        if _is_dictionary_like_token(token, script_covered=script_covered)
    )
    invoice_label_count = len(_KNOWN_INVOICE_LABEL_RE.findall(text))
    table_label_count = len(_TABLE_COLUMN_RE.findall(text))
    structured_token_count = (
        numeric_token_count
        + currency_token_count
        + date_token_count
        + invoice_label_count
        + table_label_count
    )
    mojibake_pattern_count = len(_MOJIBAKE_PATTERN_RE.findall(text))
    token_denominator = max(token_count, 1)
    structured_token_ratio = min(structured_token_count / token_denominator, 1.0)
    table_token_sanity = min(
        (table_label_count + currency_token_count + date_token_count + numeric_token_count)
        / max(token_count, 1),
        1.0,
    )
    metrics = OcrTextLexicalMetrics(
        char_count=char_count,
        token_count=token_count,
        printable_unicode_ratio=printable_chars / char_count,
        replacement_or_control_ratio=replacement_or_control_chars / char_count,
        mojibake_pattern_count=mojibake_pattern_count,
        mojibake_pattern_ratio=min(mojibake_pattern_count / token_denominator, 1.0),
        dictionary_like_token_ratio=dictionary_like_count / token_denominator,
        numeric_token_ratio=numeric_token_count / token_denominator,
        currency_token_count=currency_token_count,
        date_token_count=date_token_count,
        invoice_label_count=invoice_label_count,
        table_label_count=table_label_count,
        structured_token_ratio=structured_token_ratio,
        table_token_sanity=table_token_sanity,
        script_family=script_family,
    )
    return metrics.model_copy(update={"quality_score": _lexical_quality_score(metrics)})


def embedded_text_quality_issues(text: str) -> list[OcrPageQualityIssue]:
    """Return reliability issues for embedded PDF text.

    Args:
        text: Embedded PDF text layer for one page.

    Returns:
        OCR quality issues that should affect routing.
    """

    metrics = assess_text_lexical_quality(text)
    return _issues_from_lexical_metrics(metrics, embedded_text=True)


def detect_page_quality_issues(
    page_result: OcrPageResult | None = None,
    layout_page: OcrPageLayout | None = None,
) -> OcrPageQualityReport:
    """Return deterministic page-level OCR quality issues.

    Args:
        page_result: OCR text and preprocessing metadata for one page.
        layout_page: Provider-neutral OCR layout artifact for the same page.

    Returns:
        Normalized quality report with review-facing warnings.

    Raises:
        None.
    """

    page_number = 1
    if page_result is not None:
        page_number = page_result.page_number
    elif layout_page is not None:
        page_number = layout_page.page_number

    issues: list[OcrPageQualityIssue] = []
    if page_result is not None:
        issues.extend(page_result.issues)
        issues.extend(_issues_from_page_text(page_result))
        issues.extend(
            _issues_from_image_metadata(
                page_result.image_metadata,
                page_result=page_result,
            )
        )
    if layout_page is not None and _layout_page_has_fragmented_table(page_result, layout_page):
        issues.append(OcrPageQualityIssue.TABLE_FRAGMENTED)

    deduped = list(dict.fromkeys(issues))
    quality_score = _quality_score_for_report(page_result, layout_page, deduped)
    return OcrPageQualityReport(
        page_number=page_number,
        issues=deduped,
        warnings=[
            f"Page {page_number}: {issue.value.replace('_', ' ')}"
            for issue in deduped
        ],
        quality_score=quality_score,
    )


def assess_page_quality(
    page_result: OcrPageResult | None = None,
    layout_page: OcrPageLayout | None = None,
) -> OcrPageQualityReport:
    """Compatibility alias for deterministic OCR page quality assessment.

    Args:
        page_result: OCR text and preprocessing metadata for one page.
        layout_page: Provider-neutral OCR layout artifact for the same page.

    Returns:
        Normalized page quality report.
    """

    return detect_page_quality_issues(page_result=page_result, layout_page=layout_page)


def ocr_source_decision(source: str, source_decision: str = "") -> str:
    """Return a canonical OCR source decision label.

    Args:
        source: Provider-specific source label.
        source_decision: Already-canonical decision, when present.

    Returns:
        One of the known canonical labels where possible.
    """

    decision = str(source_decision or "").strip().casefold()
    if decision in {"embedded_text", "ocr", "hybrid", "review_override"}:
        return decision
    source_token = str(source or "").strip().casefold()
    if source_token in {"embedded_text", "hybrid", "review_override"}:
        return source_token
    if source_token.endswith("_ocr") or source_token in {"ocr", "image", "pdf"}:
        return "ocr"
    return source_token


def _issues_from_page_text(page_result: OcrPageResult) -> list[OcrPageQualityIssue]:
    """Return lexical issues implied by one page result."""

    if not page_result.text:
        return []
    embedded = (
        ocr_source_decision(page_result.source, page_result.source_decision)
        == OcrSelectedSource.EMBEDDED_TEXT.value
    )
    metrics = assess_text_lexical_quality(page_result.text)
    return _issues_from_lexical_metrics(metrics, embedded_text=embedded)


def _issues_from_lexical_metrics(
    metrics: OcrTextLexicalMetrics,
    *,
    embedded_text: bool,
) -> list[OcrPageQualityIssue]:
    """Classify lexical metrics into review-facing quality issues."""

    if metrics.char_count == 0:
        return []

    high_volume = metrics.char_count >= 80 or metrics.token_count >= 12
    strong_mojibake = (
        metrics.mojibake_pattern_count >= 3
        and metrics.mojibake_pattern_ratio >= 0.08
    )
    replacement_heavy = metrics.replacement_or_control_ratio >= 0.015
    mostly_unprintable = metrics.printable_unicode_ratio < 0.92
    unreadable_tokens = (
        high_volume
        and metrics.script_family in {"latin", "cyrillic"}
        and metrics.dictionary_like_token_ratio < 0.30
        and metrics.structured_token_ratio < 0.18
    )
    sparse_suspicious_embedded = (
        embedded_text
        and 80 <= metrics.char_count < 220
        and (
            metrics.replacement_or_control_ratio >= 0.004
            or metrics.mojibake_pattern_count > 0
        )
        and metrics.invoice_label_count == 0
        and metrics.table_label_count == 0
        and metrics.currency_token_count == 0
        and metrics.date_token_count == 0
    )

    if strong_mojibake or replacement_heavy or mostly_unprintable:
        return [OcrPageQualityIssue.GARBAGE_TEXT]
    if sparse_suspicious_embedded:
        return [OcrPageQualityIssue.LOW_CONFIDENCE_EMBEDDED_TEXT]
    if embedded_text and unreadable_tokens:
        return [OcrPageQualityIssue.LOW_CONFIDENCE_EMBEDDED_TEXT]
    return []


def _lexical_quality_score(metrics: OcrTextLexicalMetrics) -> float:
    """Return a conservative lexical quality score."""

    if metrics.char_count == 0:
        return 0.0
    score = 0.98
    if metrics.printable_unicode_ratio < 0.98:
        score = min(score, max(metrics.printable_unicode_ratio, 0.25))
    if metrics.replacement_or_control_ratio >= 0.015:
        score = min(score, 0.25)
    if metrics.mojibake_pattern_count >= 3 and metrics.mojibake_pattern_ratio >= 0.08:
        score = min(score, 0.28)
    if (
        metrics.token_count >= 12
        and metrics.script_family in {"latin", "cyrillic"}
        and metrics.dictionary_like_token_ratio < 0.30
    ):
        score = min(score, 0.50)
    if (
        metrics.token_count >= 12
        and metrics.script_family in {"latin", "cyrillic"}
        and metrics.structured_token_ratio < 0.18
        and metrics.invoice_label_count == 0
    ):
        score = min(score, 0.55)
    return max(min(score, 1.0), 0.0)


def _script_family_for_text(text: str) -> Literal["latin", "cyrillic", "other"]:
    """Return the dominant alphabetic script family for lexical scoring."""

    latin = 0
    cyrillic = 0
    other = 0
    for char in text:
        if not char.isalpha():
            continue
        code = ord(char)
        if (
            0x0041 <= code <= 0x024F
            or 0x1E00 <= code <= 0x1EFF
            or 0x2C60 <= code <= 0x2C7F
        ):
            latin += 1
        elif 0x0400 <= code <= 0x052F or 0x2DE0 <= code <= 0x2DFF or 0xA640 <= code <= 0xA69F:
            cyrillic += 1
        else:
            other += 1
    total = latin + cyrillic + other
    if total == 0:
        return "latin"
    if other > latin and other > cyrillic:
        return "other"
    return "latin" if latin >= cyrillic else "cyrillic"


def _is_dictionary_like_token(token: str, *, script_covered: bool = True) -> bool:
    """Return whether a token resembles readable invoice/customs text."""

    normalized = token.strip().casefold()
    if not normalized:
        return False
    if _NUMBER_TOKEN_RE.match(normalized):
        return True
    if _CURRENCY_TOKEN_RE.match(normalized):
        return True
    if _DATE_TOKEN_RE.match(normalized):
        return True
    letters = [char for char in normalized if char.isalpha()]
    if len(letters) < 2:
        return False
    suspicious = sum(1 for char in letters if char in _SUSPICIOUS_TEXT_CHARS)
    if suspicious / max(len(letters), 1) > 0.15:
        return False
    if not script_covered:
        return 2 <= len(letters) <= 32
    if normalized in _KNOWN_INVOICE_TOKENS:
        return True
    if any(char in _VOWELS for char in letters):
        return True
    return len(letters) <= 4 and token.strip().isupper()


def _issues_from_image_metadata(
    metadata: OcrPageImageMetadata | None,
    *,
    page_result: OcrPageResult | None = None,
) -> list[OcrPageQualityIssue]:
    """Return quality issues implied by image metadata."""

    if metadata is None:
        return []
    issues: list[OcrPageQualityIssue] = []
    if metadata.contrast_measured and metadata.contrast_stddev < 35.0:
        issues.append(OcrPageQualityIssue.LOW_CONTRAST)
    if metadata.rotation_degrees % 360 and not _is_pdf_metadata_rotation(
        metadata,
        page_result=page_result,
    ):
        issues.append(OcrPageQualityIssue.POSSIBLE_ROTATION)
    if 0.8 <= abs(metadata.skew_angle_degrees) <= 15.0:
        issues.append(OcrPageQualityIssue.SKEW_DETECTED)
    return issues


def _is_pdf_metadata_rotation(
    metadata: OcrPageImageMetadata,
    *,
    page_result: OcrPageResult | None,
) -> bool:
    """Return whether page rotation is benign PDF metadata, not scan skew."""

    if metadata.rotation_degrees % 180 == 0:
        return False
    if page_result is None:
        return False
    actions = {action.casefold() for action in page_result.preprocessing_actions}
    if any(action.startswith("pdf_metadata_rotation") for action in actions):
        return True
    return page_result.source == OcrSelectedSource.EMBEDDED_TEXT.value


def _layout_page_has_fragmented_table(
    page_result: OcrPageResult | None,
    layout_page: OcrPageLayout,
) -> bool:
    """Return whether table-like text lacks structured table cells."""

    if _layout_page_has_structured_table(layout_page):
        return False

    metadata = layout_page.provider_metadata
    for key in ("markdown_table_detected", "table_like_text_detected", "table_fragmented"):
        if bool(metadata.get(key)):
            return True

    text_parts = [block.text for block in layout_page.blocks if block.text]
    if page_result is not None and page_result.text:
        text_parts.append(page_result.text)
    text = "\n".join(text_parts)
    return _text_looks_like_fragmented_table(text)


def _layout_page_has_structured_table(layout_page: OcrPageLayout) -> bool:
    """Return whether a layout page carries usable structured table cells."""

    return any(table.cells or table.columns for table in layout_page.tables)


def _text_looks_like_fragmented_table(text: str) -> bool:
    """Return whether OCR text resembles a table flattened into text."""

    if not text.strip():
        return False
    if _TABLE_HTML_RE.search(text):
        return True
    if _TABLE_PIPE_RE.search(text):
        return True
    column_terms = _TABLE_COLUMN_RE.findall(text)
    if len({term.casefold() for term in column_terms}) < 3:
        return False
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return any(len(_WORD_RE.findall(line)) >= 5 for line in lines)


def _quality_score_for_report(
    page_result: OcrPageResult | None,
    layout_page: OcrPageLayout | None,
    issues: list[OcrPageQualityIssue],
) -> float | None:
    """Return a conservative quality score for the combined report."""

    scores: list[float] = []
    if page_result is not None:
        scores.append(page_result.quality_score)
    if layout_page is not None and layout_page.confidence:
        scores.append(layout_page.confidence)
    if not scores:
        return None
    score = min(scores)
    if OcrPageQualityIssue.TABLE_FRAGMENTED in issues:
        score = min(score, 0.55)
    if OcrPageQualityIssue.LOW_CONFIDENCE_EMBEDDED_TEXT in issues:
        score = min(score, 0.5)
    if OcrPageQualityIssue.GARBAGE_TEXT in issues:
        score = min(score, 0.35)
    if OcrPageQualityIssue.LOW_CONTRAST in issues:
        score = min(score, 0.6)
    if OcrPageQualityIssue.OCR_EMPTY in issues:
        score = min(score, 0.1)
    return score


class OcrRoutingSummary(BaseModel):
    """Aggregate OCR routing counts for a file."""

    embedded_text_pages: int = Field(default=0, ge=0)
    mistral_ocr_pages: int = Field(default=0, ge=0)
    manual_review_pages: int = Field(default=0, ge=0)
    unsupported_pages: int = Field(default=0, ge=0)
    mixed_sources: bool = False


class OcrIntakePlan(BaseModel):
    """Full OCR intake plan for one uploaded file.

    Args:
        file_type: Normalized file type.
        page_plans: Per-page routing plans.
        routing_summary: Aggregate routing counts.
        requires_human_review: Whether conservative policy requires review.
        warnings: File-level review warnings.
    """

    file_type: str = ""
    page_plans: list[OcrPagePlan] = Field(default_factory=list)
    routing_summary: OcrRoutingSummary = Field(default_factory=OcrRoutingSummary)
    requires_human_review: bool = False
    warnings: list[str] = Field(default_factory=list)


class PreprocessedImageResult(BaseModel):
    """Preprocessed image bytes and metadata.

    Args:
        image_bytes: PNG bytes ready for OCR.
        mime_type: MIME type for `image_bytes`.
        preprocessing_actions: Actions applied to the image.
        issues: Quality issues detected during preprocessing.
        metadata: Image metadata after preprocessing.
    """

    image_bytes: bytes
    mime_type: Literal["image/png"] = "image/png"
    preprocessing_actions: list[str] = Field(default_factory=list)
    issues: list[OcrPageQualityIssue] = Field(default_factory=list)
    metadata: OcrPageImageMetadata = Field(default_factory=OcrPageImageMetadata)


class OcrIntakePlanner:
    """Build per-page OCR routing plans for batch uploads."""

    reliable_text_chars: int = 80
    reliable_word_count: int = 12

    def plan_document(
        self,
        content: bytes,
        file_type: str,
        mime_type: str | None = None,
    ) -> OcrIntakePlan:
        """Create a deterministic OCR intake plan.

        Args:
            content: Uploaded file bytes.
            file_type: Normalized file extension.
            mime_type: Stored upload MIME type when available.

        Returns:
            Per-page intake plan with routing summary.

        Raises:
            None. Unsupported or unreadable files produce an unsupported plan.
        """

        normalized_type = file_type.lower().lstrip(".")
        if normalized_type == "pdf":
            return self._plan_pdf(content)
        if normalized_type in {"png", "jpg", "jpeg"} or (mime_type or "").startswith("image/"):
            return self._plan_image(normalized_type or "image")
        plan = OcrIntakePlan(file_type=normalized_type)
        plan.page_plans.append(
            OcrPagePlan(
                page_number=1,
                page_kind=OcrPageKind.UNSUPPORTED,
                selected_source=OcrSelectedSource.UNSUPPORTED,
                quality_score=0.0,
                issues=[OcrPageQualityIssue.OCR_EMPTY],
            )
        )
        plan.routing_summary.unsupported_pages = 1
        plan.requires_human_review = True
        plan.warnings.append(f"Unsupported OCR file type: {normalized_type or 'unknown'}")
        return plan

    def _plan_pdf(self, content: bytes) -> OcrIntakePlan:
        """Plan PDF pages using pypdf text and PyMuPDF page metadata."""

        embedded_texts = self._extract_pypdf_page_texts(content)
        if not HAS_FITZ:
            return self._plan_pdf_without_fitz(embedded_texts)

        page_plans: list[OcrPagePlan] = []
        try:
            assert fitz is not None
            with fitz.open(stream=content, filetype="pdf") as document:
                for index, page in enumerate(document, 1):
                    embedded_text = embedded_texts[index - 1] if index <= len(embedded_texts) else ""
                    page_plans.append(self._plan_pdf_page(index, page, embedded_text))
        except Exception:
            return self._plan_pdf_without_fitz(embedded_texts)

        return self._finalize_plan("pdf", page_plans)

    def _plan_pdf_without_fitz(self, embedded_texts: list[str]) -> OcrIntakePlan:
        """Fallback PDF planning when rendered page metadata is unavailable."""

        page_plans = []
        for index, text in enumerate(embedded_texts or [""], 1):
            text_chars = len(text.strip())
            word_count = len(_WORD_RE.findall(text))
            metrics = assess_text_lexical_quality(text)
            lexical_issues = embedded_text_quality_issues(text)
            reliable = self._is_reliable_text(
                text,
                text_chars,
                word_count,
                lexical_metrics=metrics,
                lexical_issues=lexical_issues,
            )
            issues = (
                []
                if reliable
                else ([] if lexical_issues else [OcrPageQualityIssue.LOW_TEXT_DENSITY])
            )
            if lexical_issues:
                issues = list(dict.fromkeys([*lexical_issues, *issues]))
            page_plans.append(
                OcrPagePlan(
                    page_number=index,
                    page_kind=OcrPageKind.EMBEDDED_TEXT if reliable else OcrPageKind.SCANNED,
                    embedded_text=text,
                    embedded_text_chars=text_chars,
                    embedded_word_count=word_count,
                    selected_source=OcrSelectedSource.EMBEDDED_TEXT
                    if reliable
                    else OcrSelectedSource.MISTRAL_OCR,
                    quality_score=0.9 if reliable else min(0.45, metrics.quality_score),
                    issues=issues,
                )
            )
        return self._finalize_plan("pdf", page_plans)

    def _plan_pdf_page(self, page_number: int, page: object, embedded_text: str) -> OcrPagePlan:
        """Plan one PyMuPDF page."""

        text = embedded_text.strip()
        text_chars = len(text)
        word_count = len(_WORD_RE.findall(text))
        metrics = assess_text_lexical_quality(text)
        lexical_issues = embedded_text_quality_issues(text)
        reliable = self._is_reliable_text(
            text,
            text_chars,
            word_count,
            lexical_metrics=metrics,
            lexical_issues=lexical_issues,
        )
        rotation = int(getattr(page, "rotation", 0) or 0)
        rect = getattr(page, "rect", None)
        width = float(getattr(rect, "width", 0.0) or 0.0)
        height = float(getattr(rect, "height", 0.0) or 0.0)
        image_count = self._page_image_count(page)
        has_rendered_content = bool(text_chars or image_count or self._page_drawings_count(page))
        issues: list[OcrPageQualityIssue] = []
        preprocessing_actions: list[str] = []
        if rotation % 360:
            preprocessing_actions.append(f"pdf_metadata_rotation:{rotation % 360}")
        if lexical_issues:
            issues.extend(lexical_issues)
        if text_chars and not reliable and not lexical_issues:
            issues.append(OcrPageQualityIssue.LOW_TEXT_DENSITY)

        if reliable and image_count:
            page_kind = OcrPageKind.MIXED
            selected_source = OcrSelectedSource.EMBEDDED_TEXT
            quality_score = 0.82
        elif reliable:
            page_kind = OcrPageKind.EMBEDDED_TEXT
            selected_source = OcrSelectedSource.EMBEDDED_TEXT
            quality_score = 0.93
        elif has_rendered_content:
            page_kind = OcrPageKind.SCANNED
            selected_source = OcrSelectedSource.MISTRAL_OCR
            quality_score = min(0.48, metrics.quality_score if text_chars else 0.48)
            if (
                not lexical_issues
                and OcrPageQualityIssue.LOW_TEXT_DENSITY not in issues
            ):
                issues.append(OcrPageQualityIssue.LOW_TEXT_DENSITY)
        else:
            page_kind = OcrPageKind.EMPTY
            selected_source = OcrSelectedSource.MANUAL
            quality_score = 0.0
            issues.append(OcrPageQualityIssue.OCR_EMPTY)

        return OcrPagePlan(
            page_number=page_number,
            page_kind=page_kind,
            embedded_text=embedded_text,
            embedded_text_chars=text_chars,
            embedded_word_count=word_count,
            selected_source=selected_source,
            preprocessing_actions=[
                *preprocessing_actions,
                *(["render_pdf_page"] if selected_source is OcrSelectedSource.MISTRAL_OCR else []),
            ],
            quality_score=quality_score,
            issues=issues,
            page_width_points=width,
            page_height_points=height,
            rotation_degrees=rotation,
            image_count=image_count,
        )

    def _plan_image(self, file_type: str) -> OcrIntakePlan:
        """Plan an uploaded image as one scanned page."""

        return self._finalize_plan(
            file_type,
            [
                OcrPagePlan(
                    page_number=1,
                    page_kind=OcrPageKind.SCANNED,
                    selected_source=OcrSelectedSource.MISTRAL_OCR,
                    preprocessing_actions=["normalize_orientation", "preprocess_image"],
                    quality_score=0.55,
                    issues=[OcrPageQualityIssue.LOW_TEXT_DENSITY],
                )
            ],
        )

    def _extract_pypdf_page_texts(self, content: bytes) -> list[str]:
        """Extract embedded page text using pypdf when available."""

        if not HAS_PYPDF:
            return []
        try:
            assert pypdf is not None
            reader = pypdf.PdfReader(io.BytesIO(content))
            return [page.extract_text() or "" for page in reader.pages]
        except Exception:
            return []

    def _is_reliable_text(
        self,
        text: str,
        text_chars: int,
        word_count: int,
        *,
        lexical_metrics: OcrTextLexicalMetrics | None = None,
        lexical_issues: list[OcrPageQualityIssue] | None = None,
    ) -> bool:
        """Return whether embedded text is strong enough to avoid OCR."""

        if text_chars < self.reliable_text_chars or word_count < self.reliable_word_count:
            return False
        if lexical_issues is None:
            lexical_issues = embedded_text_quality_issues(text)
        if lexical_issues:
            return False
        metrics = lexical_metrics or assess_text_lexical_quality(text)
        return metrics.quality_score >= 0.65

    def _page_image_count(self, page: object) -> int:
        """Return image count for a PyMuPDF page."""

        try:
            return len(page.get_images(full=True))
        except Exception:
            return 0

    def _page_drawings_count(self, page: object) -> int:
        """Return drawing count for a PyMuPDF page."""

        try:
            return len(page.get_drawings())
        except Exception:
            return 0

    def _finalize_plan(self, file_type: str, page_plans: list[OcrPagePlan]) -> OcrIntakePlan:
        """Build file-level summary and conservative review warnings."""

        summary = OcrRoutingSummary(
            embedded_text_pages=sum(
                1 for plan in page_plans if plan.selected_source is OcrSelectedSource.EMBEDDED_TEXT
            ),
            mistral_ocr_pages=sum(
                1 for plan in page_plans if plan.selected_source is OcrSelectedSource.MISTRAL_OCR
            ),
            manual_review_pages=sum(
                1 for plan in page_plans if plan.selected_source is OcrSelectedSource.MANUAL
            ),
            unsupported_pages=sum(
                1 for plan in page_plans if plan.selected_source is OcrSelectedSource.UNSUPPORTED
            ),
        )
        used_sources = {
            plan.selected_source
            for plan in page_plans
            if plan.selected_source not in {OcrSelectedSource.MANUAL, OcrSelectedSource.UNSUPPORTED}
        }
        summary.mixed_sources = len(used_sources) > 1
        warnings: list[str] = []
        if len(page_plans) > 1:
            warnings.append("Multi-page upload requires document-boundary review.")
        if summary.mistral_ocr_pages:
            warnings.append("Scanned or weak-text pages were routed to Mistral OCR.")
        if summary.mixed_sources:
            warnings.append("File uses mixed embedded-text and OCR routing.")
        if summary.manual_review_pages or summary.unsupported_pages:
            warnings.append("One or more pages require manual review.")
        if any(plan.issues for plan in page_plans):
            warnings.append("Page quality issues were detected.")
        return OcrIntakePlan(
            file_type=file_type,
            page_plans=page_plans,
            routing_summary=summary,
            requires_human_review=bool(warnings),
            warnings=warnings,
        )


class ImagePreprocessor:
    """Normalize and enhance scanned page images for OCR."""

    def preprocess_image(
        self,
        content: bytes,
        mime_type: str | None = None,
    ) -> PreprocessedImageResult:
        """Preprocess image bytes for Mistral OCR.

        Args:
            content: Source image bytes.
            mime_type: Source MIME type.

        Returns:
            PNG image and deterministic quality metadata.

        Raises:
            ValueError: If Pillow cannot read the image.
        """

        if not HAS_PIL:
            return PreprocessedImageResult(
                image_bytes=content,
                preprocessing_actions=["preprocessing_unavailable"],
                issues=[OcrPageQualityIssue.PROVIDER_FAILURE],
                metadata=OcrPageImageMetadata(mime_type=mime_type or "application/octet-stream"),
            )

        assert Image is not None and ImageOps is not None and ImageEnhance is not None
        with Image.open(io.BytesIO(content)) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")

        actions = ["normalize_orientation"]
        issues: list[OcrPageQualityIssue] = []
        metadata = OcrPageImageMetadata(width=image.width, height=image.height)

        if image.width > image.height * 1.2:
            issues.append(OcrPageQualityIssue.POSSIBLE_ROTATION)
            actions.append("possible_rotation_detected")
            metadata.rotation_degrees = 90

        if HAS_CV2:
            image, cv_actions, cv_issues, metadata = self._opencv_enhance(image, metadata)
            actions.extend(cv_actions)
            issues.extend(issue for issue in cv_issues if issue not in issues)
        else:
            grayscale = ImageOps.grayscale(image)
            contrast = float(np.asarray(grayscale).std())
            metadata.contrast_stddev = contrast
            metadata.contrast_measured = True
            if contrast < 35.0:
                image = ImageEnhance.Contrast(image).enhance(1.8)
                actions.append("contrast_normalized")
                issues.append(OcrPageQualityIssue.LOW_CONTRAST)

        output = io.BytesIO()
        image.save(output, format="PNG", optimize=True)
        return PreprocessedImageResult(
            image_bytes=output.getvalue(),
            preprocessing_actions=actions,
            issues=issues,
            metadata=metadata,
        )

    def _opencv_enhance(
        self,
        image: object,
        metadata: OcrPageImageMetadata,
    ) -> tuple[object, list[str], list[OcrPageQualityIssue], OcrPageImageMetadata]:
        """Apply OpenCV grayscale, denoise, contrast, and deskew heuristics."""

        assert cv2 is not None and Image is not None
        actions: list[str] = []
        issues: list[OcrPageQualityIssue] = []
        rgb = np.asarray(image)
        grayscale = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        contrast = float(grayscale.std())
        metadata.contrast_stddev = contrast
        metadata.contrast_measured = True

        if contrast < 35.0:
            clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
            grayscale = clahe.apply(grayscale)
            actions.append("contrast_normalized")
            issues.append(OcrPageQualityIssue.LOW_CONTRAST)

        if grayscale.size > 50_000:
            grayscale = cv2.fastNlMeansDenoising(grayscale, None, 8, 7, 21)
            actions.append("denoised")

        angle = self._detect_skew_angle(grayscale)
        metadata.skew_angle_degrees = angle
        if 0.8 <= abs(angle) <= 15.0:
            grayscale = self._rotate_grayscale(grayscale, angle)
            actions.append(f"deskewed:{round(angle, 2)}")
            issues.append(OcrPageQualityIssue.SKEW_DETECTED)

        enhanced_rgb = cv2.cvtColor(grayscale, cv2.COLOR_GRAY2RGB)
        enhanced = Image.fromarray(enhanced_rgb)
        metadata.width = int(enhanced.width)
        metadata.height = int(enhanced.height)
        return enhanced, actions, issues, metadata

    def _detect_skew_angle(self, grayscale: np.ndarray) -> float:
        """Estimate small text skew angle from dark pixels."""

        if cv2 is None:
            return 0.0
        try:
            blurred = cv2.GaussianBlur(grayscale, (3, 3), 0)
            threshold = cv2.threshold(
                blurred,
                0,
                255,
                cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU,
            )[1]
            coords = np.column_stack(np.where(threshold > 0))
            if len(coords) < 50:
                return 0.0
            angle = float(cv2.minAreaRect(coords)[-1])
            if angle < -45:
                angle = 90 + angle
            elif angle > 45:
                angle = angle - 90
            if math.isnan(angle):
                return 0.0
            return angle
        except Exception:
            return 0.0

    def _rotate_grayscale(self, grayscale: np.ndarray, angle: float) -> np.ndarray:
        """Rotate grayscale image to compensate detected skew."""

        if cv2 is None:
            return grayscale
        height, width = grayscale.shape[:2]
        matrix = cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1.0)
        return cv2.warpAffine(
            grayscale,
            matrix,
            (width, height),
            flags=cv2.INTER_CUBIC,
            borderMode=cv2.BORDER_REPLICATE,
        )


def render_pdf_page_to_png(
    content: bytes,
    page_number: int,
    *,
    dpi: int = 200,
) -> bytes:
    """Render one one-based PDF page to PNG bytes.

    Args:
        content: PDF bytes.
        page_number: One-based page number to render.
        dpi: Rendering resolution.

    Returns:
        PNG bytes for the requested page.

    Raises:
        RuntimeError: If PyMuPDF is unavailable.
        ValueError: If `page_number` is outside the PDF.
    """

    if not HAS_FITZ:
        raise RuntimeError("pymupdf_not_available")
    assert fitz is not None
    with fitz.open(stream=content, filetype="pdf") as document:
        if page_number < 1 or page_number > len(document):
            raise ValueError(f"PDF page out of range: {page_number}")
        page = document[page_number - 1]
        pixmap = page.get_pixmap(dpi=dpi, alpha=False)
        return bytes(pixmap.tobytes("png"))


def extract_single_pdf_page(content: bytes, page_number: int) -> bytes:
    """Extract one one-based PDF page as a standalone PDF.

    Args:
        content: Source PDF bytes.
        page_number: One-based page number to extract.

    Returns:
        Standalone single-page PDF bytes.

    Raises:
        RuntimeError: If pypdf is unavailable.
        ValueError: If `page_number` is outside the PDF.
    """

    if not HAS_PYPDF:
        raise RuntimeError("pypdf_not_available")
    assert pypdf is not None
    reader = pypdf.PdfReader(io.BytesIO(content))
    if page_number < 1 or page_number > len(reader.pages):
        raise ValueError(f"PDF page out of range: {page_number}")

    writer = pypdf.PdfWriter()
    writer.add_page(reader.pages[page_number - 1])
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()
