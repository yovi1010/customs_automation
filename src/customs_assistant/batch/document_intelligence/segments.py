"""Page-segment helpers for bundled OCR documents."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from customs_assistant.batch.document_intelligence.models import (
    DocumentInput,
    DocumentPageSegment,
    DocumentRole,
    DocumentTriageGroup,
    DocumentTriageResult,
    DocumentType,
)
from customs_assistant.batch.ocr_quality import ocr_source_decision
from customs_assistant.batch.text_normalization import (
    normalize_ocr_text,
    normalize_unicode_whitespace,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from customs_assistant.batch.ocr_quality import OcrPageResult

_PAGE_TOKEN_RE = re.compile(r"\d+")
_TRUTHY_VALUES = {"1", "true", "yes", "on", "primary", "ignore"}
_PRIMARY_SEGMENT_CONFIDENCE_THRESHOLD = 0.9
_STANDALONE_INVOICE_FILENAME_RE = re.compile(
    r"(?:^|[\W_])(?:commercial[\W_]*)?(?:invoice|inv|faktura|efatura|e[\W_]*faktura)(?:[\W_]|$)",
    flags=re.IGNORECASE,
)


def build_document_page_segments(
    *,
    file_id: int,
    filename: str,
    full_text: str,
    page_texts: Sequence[str] | None = None,
    page_results: Sequence[OcrPageResult] | None = None,
    triage_result: DocumentTriageResult | None = None,
    review_fields: Mapping[str, object] | None = None,
    file_is_primary: bool = False,
    primary_file_selected_elsewhere: bool = False,
) -> list[DocumentPageSegment]:
    """Build reviewer-visible document segments from page OCR and triage.

    Args:
        file_id: Uploaded file identifier.
        filename: Uploaded file name.
        full_text: Full OCR text fallback.
        page_texts: OCR text split by one-based pages.
        page_results: OCR page results with source and quality metadata.
        triage_result: Cached page-triage result for the uploaded file.
        review_fields: Reviewer overrides posted by the OCR verification UI.
        file_is_primary: Whether the uploaded file was selected as the primary
            invoice before OCR segmentation.
        primary_file_selected_elsewhere: Whether another uploaded file was
            explicitly selected as the primary invoice.

    Returns:
        Typed document page segments suitable for review and reconciliation.

    Raises:
        None.
    """

    normalized_pages = [normalize_ocr_text(text).normalized_text for text in (page_texts or [])]
    normalized_full_text = normalize_ocr_text(full_text).normalized_text
    segment_pages = [_segment_source_text(text) for text in (page_texts or [])]
    segment_full_text = _segment_source_text(full_text)
    page_count = max(len(segment_pages), len(page_results or []))
    groups = _base_groups(filename, normalized_pages, normalized_full_text, triage_result)
    fields = review_fields or {}
    segments: list[DocumentPageSegment] = []

    for index, group in enumerate(groups, 1):
        page_range = _review_page_range(fields, index, group.page_range, page_count)
        detected_type = group.document_type
        detected_role = group.role
        document_type = _review_document_type(fields, index, detected_type)
        role = _review_role(fields, index, detected_role)
        ignored = _review_flag(fields, index, "ignore")
        selected_primary = _review_flag(fields, index, "primary")
        if ignored:
            role = DocumentRole.IGNORE
        promotable_file_primary = _file_primary_promotes_segment(
            index=index,
            filename=filename,
            groups=groups,
            fields=fields,
            file_is_primary=file_is_primary,
            primary_file_selected_elsewhere=primary_file_selected_elsewhere,
        )
        is_primary = (
            (selected_primary or promotable_file_primary)
            and not ignored
            and document_type == DocumentType.COMMERCIAL_INVOICE
            and role == DocumentRole.PRIMARY_GOODS_INVOICE
        )
        tentative_primary = (
            file_is_primary
            and not is_primary
            and not selected_primary
            and not ignored
        )
        reviewer_confirmed = _segment_reviewer_confirmed(
            fields,
            index,
            detected_type=detected_type,
            detected_role=detected_role,
            detected_page_range=group.page_range,
            page_range=page_range,
            selected_primary=selected_primary,
            ignored=ignored,
        )
        segment_id = _segment_id(file_id, page_range or group.page_range or [index])
        segment_filename = _segment_filename(filename, page_range)
        text = _segment_text(page_range, segment_pages, segment_full_text)
        source_summary, quality_warnings, quality_score = _segment_quality_metadata(
            page_range,
            page_results or [],
        )
        needs_review = (
            group.needs_human_review
            or bool(quality_warnings)
            or source_summary in {
                "mistral_ocr",
                "ocr",
                "hybrid",
                "review_override",
                "mixed",
                "manual",
                "unsupported",
            }
        )
        segments.append(
            DocumentPageSegment(
                segment_id=segment_id,
                source_file_id=file_id,
                parent_filename=filename,
                filename=segment_filename,
                text=text,
                page_range=page_range,
                document_type=document_type,
                role=role,
                confidence=group.confidence,
                evidence_snippets=list(group.evidence_snippets),
                needs_human_review=needs_review,
                is_primary=is_primary,
                tentative_primary=tentative_primary,
                reviewer_confirmed=reviewer_confirmed,
                ignored=ignored,
                page_source_summary=source_summary,
                quality_warnings=quality_warnings,
                quality_score=quality_score,
                triage_disagreement_scope=list(group.triage_disagreement_scope),
                triage_audits=list(group.triage_audits),
            )
        )

    return segments


def document_inputs_from_page_segments(
    segments: Sequence[DocumentPageSegment],
) -> list[DocumentInput]:
    """Convert page segments into reconciler document inputs.

    Args:
        segments: Reviewer-visible page segments.

    Returns:
        Segment-level `DocumentInput` records for reconciliation.

    Raises:
        None.
    """

    inputs: list[DocumentInput] = []
    for segment in segments:
        if segment.ignored or not segment.text.strip():
            continue
        inputs.append(
            DocumentInput(
                filename=segment.filename,
                text=segment.text,
                file_id=segment.source_file_id,
                is_primary=segment.is_primary,
                tentative_primary=segment.tentative_primary,
                source_type="ocr_segment",
                source_file_id=segment.source_file_id,
                parent_filename=segment.parent_filename,
                segment_id=segment.segment_id,
                page_range=list(segment.page_range),
                confirmed_document_type=segment.document_type,
                confirmed_role=segment.role,
                reviewer_confirmed=segment.reviewer_confirmed,
                page_source_summary=segment.page_source_summary,
                quality_warnings=list(segment.quality_warnings),
                quality_score=segment.quality_score,
                triage_disagreement_scope=list(segment.triage_disagreement_scope),
                triage_audits=list(segment.triage_audits),
            )
        )
    return inputs


def segment_filename_for_pages(filename: str, page_range: Sequence[int]) -> str:
    """Return the deterministic segment filename for a page range.

    Args:
        filename: Parent uploaded filename.
        page_range: One-based page numbers.

    Returns:
        Provenance-friendly segment filename.

    Raises:
        None.
    """

    return _segment_filename(filename, list(page_range))


def _filename_suggests_standalone_invoice(filename: str) -> bool:
    """Return whether a file name is specific enough to promote primary invoice scope."""

    stem = re.sub(r"\.[a-z0-9]{2,5}$", "", filename, flags=re.IGNORECASE)
    return bool(_STANDALONE_INVOICE_FILENAME_RE.search(stem))


def _file_primary_promotes_segment(
    *,
    index: int,
    filename: str,
    groups: Sequence[DocumentTriageGroup],
    fields: Mapping[str, object],
    file_is_primary: bool,
    primary_file_selected_elsewhere: bool,
) -> bool:
    """Return whether a file-level primary hint confirms one segment."""

    if not file_is_primary or primary_file_selected_elsewhere:
        return False
    if any(
        _review_flag(fields, candidate_index, "primary")
        for candidate_index, _ in enumerate(groups, 1)
    ):
        return False

    promotable_indexes = [
        candidate_index
        for candidate_index, group in enumerate(groups, 1)
        if _segment_has_promotable_primary_evidence(
            filename=filename,
            group=group,
            groups=groups,
            fields=fields,
            index=candidate_index,
        )
    ]
    return promotable_indexes == [index]


def _segment_has_promotable_primary_evidence(
    *,
    filename: str,
    group: DocumentTriageGroup,
    groups: Sequence[DocumentTriageGroup],
    fields: Mapping[str, object],
    index: int,
) -> bool:
    """Return whether one detected segment can absorb a file-primary hint."""

    if _review_flag(fields, index, "ignore"):
        return False
    if (
        group.needs_human_review
        or group.confidence < _PRIMARY_SEGMENT_CONFIDENCE_THRESHOLD
    ):
        return False

    document_type = _review_document_type(fields, index, group.document_type)
    role = _review_role(fields, index, group.role)
    if document_type != DocumentType.COMMERCIAL_INVOICE:
        return False
    if role != DocumentRole.PRIMARY_GOODS_INVOICE:
        return False
    if len(groups) == 1 and not _filename_suggests_standalone_invoice(filename):
        return False
    return True


def _base_groups(
    filename: str,
    page_texts: Sequence[str],
    full_text: str,
    triage_result: DocumentTriageResult | None,
) -> list[DocumentTriageGroup]:
    """Return triage groups or a single fallback group."""

    if triage_result and triage_result.groups:
        return list(triage_result.groups)
    if page_texts:
        return [
            DocumentTriageGroup(
                filename=filename,
                document_type=DocumentType.UNKNOWN,
                role=DocumentRole.UNKNOWN,
                confidence=0.45,
                page_range=list(range(1, len(page_texts) + 1)),
                evidence_snippets=[page_texts[0][:160]] if page_texts[0] else [],
                needs_human_review=True,
                rationale="Page OCR was available but no triage groups were cached.",
            )
        ]
    return [
        DocumentTriageGroup(
            filename=filename,
            document_type=DocumentType.UNKNOWN,
            role=DocumentRole.UNKNOWN,
            confidence=0.45,
            page_range=[],
            evidence_snippets=[full_text[:160]] if full_text else [],
            needs_human_review=True,
            rationale="Page OCR was unavailable; reviewer must verify manually.",
        )
    ]


def _review_page_range(
    fields: Mapping[str, object],
    index: int,
    fallback: Sequence[int],
    page_count: int,
) -> list[int]:
    """Return reviewer-edited page range or the detected fallback range."""

    raw_value = _field_value(fields, index, "page_range")
    parsed = _parse_page_range(str(raw_value or ""), page_count=page_count)
    return parsed or list(fallback)


def _review_document_type(
    fields: Mapping[str, object],
    index: int,
    fallback: DocumentType,
) -> DocumentType:
    """Return reviewer-selected document type or detected fallback."""

    raw_value = _field_value(fields, index, "document_type")
    try:
        return DocumentType(str(raw_value or fallback.value))
    except ValueError:
        return fallback


def _review_role(
    fields: Mapping[str, object],
    index: int,
    fallback: DocumentRole,
) -> DocumentRole:
    """Return reviewer-selected document role or detected fallback."""

    raw_value = _field_value(fields, index, "role")
    try:
        return DocumentRole(str(raw_value or fallback.value))
    except ValueError:
        return fallback


def _review_flag(fields: Mapping[str, object], index: int, suffix: str) -> bool:
    """Return a normalized reviewer checkbox flag."""

    raw_value = _field_value(fields, index, suffix)
    return str(raw_value or "").strip().casefold() in _TRUTHY_VALUES


def _segment_reviewer_confirmed(
    fields: Mapping[str, object],
    index: int,
    *,
    detected_type: DocumentType,
    detected_role: DocumentRole,
    detected_page_range: Sequence[int],
    page_range: Sequence[int],
    selected_primary: bool,
    ignored: bool,
) -> bool:
    """Return whether posted segment fields represent an explicit correction."""

    if selected_primary or ignored:
        return True
    raw_type = _field_value(fields, index, "document_type")
    if raw_type not in (None, ""):
        try:
            if DocumentType(str(raw_type)) != detected_type:
                return True
        except ValueError:
            return True
    raw_role = _field_value(fields, index, "role")
    if raw_role not in (None, ""):
        try:
            if DocumentRole(str(raw_role)) != detected_role:
                return True
        except ValueError:
            return True
    raw_page_range = _field_value(fields, index, "page_range")
    if raw_page_range not in (None, "") and list(page_range) != list(detected_page_range):
        return True
    return False


def _field_value(
    fields: Mapping[str, object],
    index: int,
    suffix: str,
) -> object | None:
    """Return one segment review field by stable name."""

    return fields.get(f"field_segment_{index}_{suffix}")


def _parse_page_range(value: str, *, page_count: int) -> list[int]:
    """Parse reviewer page ranges such as `1-3, 5` into page numbers."""

    if not value.strip():
        return []
    pages: list[int] = []
    for part in value.split(","):
        tokens = [int(match.group(0)) for match in _PAGE_TOKEN_RE.finditer(part)]
        if not tokens:
            continue
        if len(tokens) >= 2 and "-" in part:
            start = min(tokens[0], tokens[1])
            end = max(tokens[0], tokens[1])
            pages.extend(range(start, end + 1))
            continue
        pages.append(tokens[0])
    deduped = []
    for page in pages:
        if page < 1:
            continue
        if page_count and page > page_count:
            continue
        if page not in deduped:
            deduped.append(page)
    return deduped


def _segment_id(file_id: int, page_range: Sequence[int]) -> str:
    """Return a stable segment id for one uploaded file page range."""

    label = _page_label(page_range) or "all"
    return f"file-{file_id}-pages-{label}"


def _segment_filename(filename: str, page_range: Sequence[int]) -> str:
    """Return a provenance-friendly segment filename."""

    label = _page_label(page_range) or "all"
    return f"{filename}#pages={label}"


def _page_label(page_range: Sequence[int]) -> str:
    """Return a compact page label from one-based pages."""

    pages = list(page_range)
    if not pages:
        return ""
    if len(pages) == 1:
        return str(pages[0])
    if pages == list(range(pages[0], pages[-1] + 1)):
        return f"{pages[0]}-{pages[-1]}"
    return ",".join(str(page) for page in pages)


def _segment_text(
    page_range: Sequence[int],
    page_texts: Sequence[str],
    full_text: str,
) -> str:
    """Return OCR text for selected segment pages."""

    if not page_texts:
        return full_text
    selected = [
        page_texts[page - 1]
        for page in page_range
        if 1 <= page <= len(page_texts) and page_texts[page - 1].strip()
    ]
    return "\n\n".join(selected)


def _segment_source_text(text: str) -> str:
    """Return segment text while preserving OCR HTML tables for extractors."""

    normalized = normalize_ocr_text(text)
    if normalized.removed_html and normalized.tables_detected:
        return normalize_unicode_whitespace(text).strip()
    return normalized.normalized_text


def _segment_quality_metadata(
    page_range: Sequence[int],
    page_results: Sequence[OcrPageResult],
) -> tuple[str, list[str], float | None]:
    """Return OCR source and quality metadata for selected pages."""

    if not page_results:
        return "", [], None
    selected = [
        result
        for result in page_results
        if result.page_number in set(page_range)
        or (not page_range and result.page_number >= 1)
    ]
    if not selected:
        return "", [], None
    sources = sorted(
        {
            ocr_source_decision(result.source, getattr(result, "source_decision", ""))
            or "unknown"
            for result in selected
        }
    )
    source_summary = sources[0] if len(sources) == 1 else "mixed"
    warnings: list[str] = []
    for result in selected:
        for issue in result.issues:
            warning = f"Page {result.page_number}: {issue.value.replace('_', ' ')}"
            if warning not in warnings:
                warnings.append(warning)
        for action in result.preprocessing_actions:
            if action.startswith("possible_rotation") or action.startswith("deskewed"):
                warning = f"Page {result.page_number}: {action.replace('_', ' ')}"
                if warning not in warnings:
                    warnings.append(warning)
    quality_score = min(result.quality_score for result in selected)
    return source_summary, warnings, quality_score
