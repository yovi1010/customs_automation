"""Page-segment helpers for bundled OCR documents."""

from __future__ import annotations

import hashlib
import re
from html.parser import HTMLParser
from typing import TYPE_CHECKING, Literal

from customs_assistant.batch.document_intelligence.models import (
    DocumentInput,
    DocumentPageSegment,
    DocumentRole,
    DocumentSegmentPageText,
    DocumentSegmentTableMetadata,
    DocumentTriageGroup,
    DocumentTriageResult,
    DocumentType,
    SegmentEvidenceAuthority,
)
from customs_assistant.batch.document_intelligence.segment_authority import (
    segment_evidence_authority,
    segment_hard_negative_reason,
)
from customs_assistant.batch.ocr_quality import ocr_source_decision
from customs_assistant.batch.text_normalization import (
    normalize_ocr_text,
    normalize_unicode_whitespace,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from customs_assistant.batch.ocr_quality import OcrLayoutArtifact, OcrPageLayout, OcrPageResult

_PAGE_TOKEN_RE = re.compile(r"\d+")
_TRUTHY_VALUES = {"1", "true", "yes", "on", "primary", "ignore"}
_MARKDOWN_TABLE_RE = re.compile(r"^\s*\|.+\|\s*$")
_MARKDOWN_SEPARATOR_CELL_RE = re.compile(r"^:?-{3,}:?$")


class _HtmlTableMetadataParser(HTMLParser):
    """Collect bounded table shape metadata from OCR HTML fragments."""

    def __init__(self, *, page_number: int) -> None:
        super().__init__(convert_charrefs=True)
        self.page_number = page_number
        self.tables: list[DocumentSegmentTableMetadata] = []
        self._pending_table_id = ""
        self._current_table_id = ""
        self._current_rows: list[list[str]] | None = None
        self._current_cells: list[str] | None = None
        self._current_cell_parts: list[str] | None = None

    def handle_comment(self, data: str) -> None:
        """Capture Mistral table ids from replacement comments."""

        match = re.match(r"\s*TABLE:\s*(.+?)\s*$", data, flags=re.IGNORECASE)
        if match:
            self._pending_table_id = " ".join(match.group(1).split())

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Track table, row, and cell boundaries."""

        lowered = tag.lower()
        if lowered == "table":
            attr_map = {name.lower(): value for name, value in attrs if value is not None}
            self._current_table_id = (
                attr_map.get("id")
                or attr_map.get("data-table-id")
                or self._pending_table_id
                or ""
            )
            self._pending_table_id = ""
            self._current_rows = []
            return
        if lowered == "tr" and self._current_rows is not None:
            self._current_cells = []
            return
        if lowered in {"td", "th"} and self._current_cells is not None:
            self._current_cell_parts = []

    def handle_data(self, data: str) -> None:
        """Collect normalized cell text fragments."""

        if self._current_cell_parts is not None:
            self._current_cell_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        """Finalize cells, rows, and table metadata."""

        lowered = tag.lower()
        if lowered in {"td", "th"} and self._current_cells is not None:
            text = " ".join(" ".join(self._current_cell_parts or []).split())
            self._current_cells.append(text)
            self._current_cell_parts = None
            return
        if lowered == "tr" and self._current_rows is not None and self._current_cells is not None:
            if any(cell.strip() for cell in self._current_cells):
                self._current_rows.append(list(self._current_cells))
            self._current_cells = None
            return
        if lowered == "table" and self._current_rows is not None:
            metadata = _table_metadata_from_rows(
                self._current_rows,
                page_number=self.page_number,
                table_index=len(self.tables) + 1,
                table_id=self._current_table_id,
                source_format="html",
            )
            if metadata is not None:
                self.tables.append(metadata)
            self._current_rows = None
            self._current_table_id = ""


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
    layout_artifacts: Sequence[OcrLayoutArtifact] | None = None,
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

    raw_pages = list(page_texts or [])
    # Persisted OCR retains form-feed page boundaries even when the transient
    # page cache is absent. Never feed the whole attachment into a page-1 group.
    if (not raw_pages or (len(raw_pages) == 1 and "\f" in raw_pages[0])) and "\f" in full_text:
        raw_pages = full_text.split("\f")
    normalized_pages = [normalize_ocr_text(text).normalized_text for text in raw_pages]
    normalized_full_text = normalize_ocr_text(full_text).normalized_text
    segment_pages = [_segment_source_text(text) for text in raw_pages]
    segment_full_text = _segment_source_text(full_text)
    page_count = max(len(segment_pages), len(page_results or []))
    groups = _split_groups_at_authority_boundaries(
        _base_groups(filename, normalized_pages, normalized_full_text, triage_result),
        normalized_pages,
    )
    fields = dict(review_fields or {})
    # A file-level confirmation covers one logical document only. Never apply
    # the upload's type/role to unrelated siblings in a combined PDF.
    known_types = {dtype.value for dtype in DocumentType if dtype != DocumentType.UNKNOWN}
    if (
        len(groups) == 1
        and str(fields.get("field_document_review_confirmed", "")).casefold() in _TRUTHY_VALUES
        and str(fields.get("field_document_type", "")) in known_types
    ):
        fields.setdefault("field_segment_1_document_type", fields["field_document_type"])
        if fields.get("field_document_role"):
            fields.setdefault("field_segment_1_role", fields["field_document_role"])
        fields.setdefault("field_segment_1_review_confirmed", "true")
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
        material_triage_disagreement = (
            not reviewer_confirmed
            and bool({"family", "role", "legal_use"} & set(group.triage_disagreement_scope))
        )
        is_primary = (
            selected_primary
            and not ignored
            and not material_triage_disagreement
            and document_type == DocumentType.COMMERCIAL_INVOICE
            and role == DocumentRole.PRIMARY_GOODS_INVOICE
        )
        tentative_primary = (
            file_is_primary
            and not is_primary
            and not selected_primary
            and not ignored
        )
        if (
            reviewer_confirmed
            and document_type == DocumentType.ATR_MOVEMENT_CERTIFICATE
            and role != DocumentRole.IGNORE
        ):
            role = DocumentRole.SUPPORTING_ORIGIN
        if (
            reviewer_confirmed
            and document_type == DocumentType.OTHER
            and role != DocumentRole.IGNORE
        ):
            role = DocumentRole.SUPPORTING_GOODS_DETAIL
        segment_id = _segment_id(file_id, page_range or group.page_range or [index])
        segment_filename = _segment_filename(filename, page_range)
        text = _segment_text(page_range, segment_pages, segment_full_text)
        evidence_authority, hard_negative_reason = segment_evidence_authority(
            text,
            document_type=document_type,
            role=role,
            reviewer_confirmed=reviewer_confirmed,
        )
        if evidence_authority == SegmentEvidenceAuthority.HARD_NEGATIVE:
            role = DocumentRole.IGNORE
            is_primary = False
            tentative_primary = False
        source_summary, quality_warnings, quality_score = _segment_quality_metadata(
            page_range,
            page_results or [],
        )
        source_page_texts = _segment_page_texts(
            page_range,
            raw_pages,
            normalized_pages,
            full_text,
            normalized_full_text,
        )
        table_metadata = _segment_table_metadata(source_page_texts)
        needs_review = (
            group.needs_human_review
            or evidence_authority
            in {
                SegmentEvidenceAuthority.HARD_NEGATIVE,
                SegmentEvidenceAuthority.UNKNOWN,
            }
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
                primary_selection_intent=file_is_primary,
                reviewer_confirmed=reviewer_confirmed,
                ignored=ignored,
                page_source_summary=source_summary,
                quality_warnings=quality_warnings,
                quality_score=quality_score,
                triage_disagreement_scope=list(group.triage_disagreement_scope),
                triage_audits=list(group.triage_audits),
                source_page_texts=source_page_texts,
                table_metadata=table_metadata,
                layout_artifacts=_segment_layout_artifacts(page_range, layout_artifacts or []),
                evidence_authority=evidence_authority,
                hard_negative_reason=hard_negative_reason,
                candidates=list(group.candidates),
                candidate_margin=group.candidate_margin,
                abstained=group.abstained,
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
                primary_selection_intent=segment.primary_selection_intent,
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
                source_page_texts=list(segment.source_page_texts),
                table_metadata=list(segment.table_metadata),
                layout_artifacts=list(segment.layout_artifacts),
                segment_authority=segment.evidence_authority,
                segment_hard_negative_reason=segment.hard_negative_reason,
                triage_confidence=segment.confidence,
                triage_candidate_margin=segment.candidate_margin,
                triage_needs_human_review=segment.needs_human_review,
            )
        )
    return inputs


def _segment_layout_artifacts(
    page_range: Sequence[int],
    artifacts: Sequence[OcrLayoutArtifact],
) -> list[OcrLayoutArtifact]:
    """Return artifact projections retaining only a segment's source pages."""

    selected_pages = set(page_range)
    if not selected_pages:
        return []
    projected: list[OcrLayoutArtifact] = []
    for artifact in artifacts:
        pages = [
            page.model_copy(deep=True)
            for page in artifact.pages
            if page.page_number in selected_pages
        ]
        if not pages:
            continue
        projected.append(
            artifact.model_copy(
                deep=True,
                update={
                    "pages": pages,
                    "normalized_text": _normalized_text_from_layout_pages(pages),
                },
            )
        )
    return projected


def _normalized_text_from_layout_pages(pages: Sequence[OcrPageLayout]) -> str:
    """Rebuild artifact text from the remaining layout pages only."""

    page_texts: list[str] = []
    for page in pages:
        blocks = [block.text.strip() for block in page.blocks if block.text.strip()]
        if blocks:
            page_texts.append("\n".join(blocks))
            continue
        table_cells = [
            cell.text.strip()
            for table in page.tables
            for cell in table.cells
            if cell.text.strip()
        ]
        if table_cells:
            page_texts.append("\n".join(table_cells))
    return "\n\n".join(page_texts)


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


def _split_groups_at_authority_boundaries(
    groups: Sequence[DocumentTriageGroup],
    page_texts: Sequence[str],
) -> list[DocumentTriageGroup]:
    """Split aggregate groups where individual pages are hard negatives."""

    split_groups: list[DocumentTriageGroup] = []
    for group in groups:
        pages = list(group.page_range)
        if len(pages) <= 1 or not page_texts:
            split_groups.append(group)
            continue

        runs: list[tuple[str, list[int]]] = []
        prior_certificate_id = ""
        for page_number in pages:
            page_text = page_texts[page_number - 1] if 1 <= page_number <= len(page_texts) else ""
            certificate_id = ""
            if group.document_type in {
                DocumentType.ATR_MOVEMENT_CERTIFICATE, DocumentType.CERTIFICATE_OF_ORIGIN,
                DocumentType.PROOF_OF_ORIGIN, DocumentType.CERTIFICATE_OF_ANALYSIS,
                DocumentType.CERTIFICATE_OF_QUALITY, DocumentType.INSPECTION_CERTIFICATE,
            }:
                match = re.search(
                    r"\b(?:A\.?\s*T\.?\s*R\.?|certificate)\s*(?:No\.?|Nr\.?|number|#)\s*[:.-]?\s*([A-Z]{0,3}\s*[-/]?\s*\d[\w/-]*)",
                    page_text, re.IGNORECASE,
                )
                if match:
                    certificate_id = re.sub(r"\s+", "", match.group(1)).upper()
            new_certificate = bool(certificate_id and prior_certificate_id and certificate_id != prior_certificate_id)
            if certificate_id:
                prior_certificate_id = certificate_id
            reason = segment_hard_negative_reason(
                page_text,
                document_type=group.document_type,
            ) or ""
            if runs and runs[-1][0] == reason and not new_certificate:
                runs[-1][1].append(page_number)
            else:
                runs.append((reason, [page_number]))

        if len(runs) == 1:
            split_groups.append(group)
            continue
        for reason, run_pages in runs:
            rationale = group.rationale
            if reason:
                rationale = f"{rationale} Segment isolated by hard-negative policy: {reason}.".strip()
            split_groups.append(
                group.model_copy(
                    deep=True,
                    update={
                        "page_range": run_pages,
                        "needs_human_review": group.needs_human_review or bool(reason),
                        "rationale": rationale[:500],
                    },
                )
            )
    return split_groups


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

    if _review_flag(fields, index, "review_confirmed"):
        return True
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
    return raw_page_range not in (None, "") and list(page_range) != list(detected_page_range)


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
    return f"{filename.split('#pages=', 1)[0]}#pages={label}"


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


def _segment_page_texts(
    page_range: Sequence[int],
    raw_pages: Sequence[str],
    normalized_pages: Sequence[str],
    full_text: str,
    normalized_full_text: str,
) -> list[DocumentSegmentPageText]:
    """Return selected raw and normalized page text records."""

    if raw_pages:
        records: list[DocumentSegmentPageText] = []
        for page in page_range:
            if 1 <= page <= len(raw_pages):
                records.append(
                    DocumentSegmentPageText(
                        page_number=page,
                        raw_text=raw_pages[page - 1],
                        normalized_text=normalized_pages[page - 1]
                        if page <= len(normalized_pages)
                        else normalize_ocr_text(raw_pages[page - 1]).normalized_text,
                    )
                )
        return records
    if not full_text.strip() and not normalized_full_text.strip():
        return []
    page_number = page_range[0] if page_range else 1
    return [
        DocumentSegmentPageText(
            page_number=page_number,
            raw_text=full_text,
            normalized_text=normalized_full_text,
        )
    ]


def _segment_table_metadata(
    page_texts: Sequence[DocumentSegmentPageText],
) -> list[DocumentSegmentTableMetadata]:
    """Return bounded table metadata for selected segment pages."""

    metadata: list[DocumentSegmentTableMetadata] = []
    for page_text in page_texts:
        page_metadata = _html_table_metadata(
            page_text.raw_text,
            page_number=page_text.page_number,
        )
        if not page_metadata:
            page_metadata = _markdown_table_metadata(
                page_text.raw_text,
                page_number=page_text.page_number,
            )
        metadata.extend(page_metadata)
    return metadata


def _html_table_metadata(
    text: str,
    *,
    page_number: int,
) -> list[DocumentSegmentTableMetadata]:
    """Return HTML table metadata from OCR markup."""

    if "<table" not in text.casefold():
        return []
    parser = _HtmlTableMetadataParser(page_number=page_number)
    parser.feed(text)
    parser.close()
    return parser.tables


def _markdown_table_metadata(
    text: str,
    *,
    page_number: int,
) -> list[DocumentSegmentTableMetadata]:
    """Return simple pipe-table metadata from OCR markdown."""

    tables: list[DocumentSegmentTableMetadata] = []
    current_rows: list[list[str]] = []
    for line in text.splitlines():
        if _MARKDOWN_TABLE_RE.match(line):
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            if any(cell for cell in cells):
                current_rows.append(cells)
            continue
        _append_markdown_table_metadata(
            tables,
            current_rows,
            page_number=page_number,
        )
        current_rows = []
    _append_markdown_table_metadata(
        tables,
        current_rows,
        page_number=page_number,
    )
    return tables


def _append_markdown_table_metadata(
    tables: list[DocumentSegmentTableMetadata],
    rows: Sequence[Sequence[str]],
    *,
    page_number: int,
) -> None:
    """Append markdown table metadata when rows look table-like."""

    data_rows = [
        list(row)
        for row in rows
        if not all(_MARKDOWN_SEPARATOR_CELL_RE.match(cell.strip()) for cell in row)
    ]
    if len(data_rows) < 2:
        return
    metadata = _table_metadata_from_rows(
        data_rows,
        page_number=page_number,
        table_index=len(tables) + 1,
        table_id="",
        source_format="markdown",
    )
    if metadata is not None:
        tables.append(metadata)


def _table_metadata_from_rows(
    rows: Sequence[Sequence[str]],
    *,
    page_number: int,
    table_index: int,
    table_id: str,
    source_format: Literal["html", "markdown"],
) -> DocumentSegmentTableMetadata | None:
    """Return bounded metadata for normalized table rows."""

    normalized_rows = [
        [" ".join(str(cell).split()) for cell in row]
        for row in rows
        if any(str(cell).strip() for cell in row)
    ]
    if not normalized_rows:
        return None
    max_column_count = max(len(row) for row in normalized_rows)
    cell_count = sum(len(row) for row in normalized_rows)
    checksum_input = "\n".join("\t".join(row) for row in normalized_rows)
    return DocumentSegmentTableMetadata(
        page_number=page_number,
        table_index=table_index,
        table_id=table_id,
        source_format=source_format,
        row_count=len(normalized_rows),
        max_column_count=max_column_count,
        cell_count=cell_count,
        checksum_sha256=hashlib.sha256(checksum_input.encode("utf-8")).hexdigest(),
    )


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
