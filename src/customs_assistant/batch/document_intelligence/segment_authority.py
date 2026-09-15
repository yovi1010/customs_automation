"""Fail-closed authority rules for page segments in mixed-content files."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from customs_assistant.batch.document_intelligence.legal_evidence_policy import (
    legal_evidence_hard_negative_reason,
)
from customs_assistant.batch.document_intelligence.models import (
    DocumentFileRoleSummary,
    DocumentPageSegment,
    DocumentRole,
    DocumentType,
    SegmentEvidenceAuthority,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

_CARGO_IMAGE_RE = re.compile(
    r"\b(?:cargo|container|loading|loaded|seal)\s+(?:image|images|photo|photos|photograph|photographs)\b|"
    r"\b(?:image|photo|photograph)\s+(?:of\s+)?(?:cargo|container|loading|loaded|seal)\b|"
    r"\[(?:cargo|container)\s+(?:image|photo|photograph)[^\]]*\]",
    re.IGNORECASE,
)
_BILL_OF_LADING_TERMS_RE = re.compile(
    r"\b(?:terms\s+and\s+conditions|conditions\s+of\s+carriage|carrier\s+liability|"
    r"reverse\s+(?:side|page)|standard\s+terms|definitions\s+and\s+clauses)\b",
    re.IGNORECASE,
)
_BILL_OF_LADING_TITLE_RE = re.compile(
    r"\b(?:ocean\s+|sea\s+)?bill\s+of\s+la(?:d|nd)ing\b|\b(?:non[-\s]?negotiable\s+(?:sea\s+)?|sea\s+)waybill\b",
    re.IGNORECASE,
)
_BILL_OF_LADING_STRUCTURE_RE = re.compile(
    r"(?:^|[|>])\s*(?:vessel|voyage|port\s+of\s+loading|port\s+of\s+discharge|place\s+of\s+receipt|"
    r"place\s+of\s+delivery|shipper|consignee|container\s+no)\s*(?=[:|<]|$)",
    re.IGNORECASE | re.MULTILINE,
)
_MSDS_RE = re.compile(
    r"\b(?:material\s+safety\s+data\s+sheet|safety\s+data\s+sheet|MSDS|SDS)\b",
    re.IGNORECASE,
)
_AIR_WAYBILL_TITLE_RE = re.compile(
    r"\b(?:air\s+waybill|air\s+consignment\s+note|master\s+air\s+waybill|house\s+air\s+waybill)\b",
    re.IGNORECASE,
)
_AIR_WAYBILL_STRUCTURE_RE = re.compile(
    r"\b(?:issuing\s+carrier|shipper|consignee|airport\s+of\s+departure|airport\s+of\s+destination|"
    r"flight(?:/date|\s+number)?|handling\s+information|chargeable\s+weight)\b",
    re.IGNORECASE,
)


def has_positive_air_waybill_structure(text: str) -> bool:
    """Return whether text has an AWB title and multiple form anchors."""

    if _AIR_WAYBILL_TITLE_RE.search(text) is None:
        return False
    anchors = {match.group(0).casefold() for match in _AIR_WAYBILL_STRUCTURE_RE.finditer(text)}
    return len(anchors) >= 2


def has_positive_bill_of_lading_structure(text: str) -> bool:
    """Return whether text has a B/L title and multiple shipment anchors."""

    lines = text.splitlines()
    heading_match = _BILL_OF_LADING_TITLE_RE.search("\n".join(lines[:10]))
    # PDF reading order may place the title after the address columns. Accept
    # a standalone title/number label, not a reference buried in contract prose.
    numbered_title = any(re.fullmatch(
        r"\s*#*\s*(?:BILL OF LADING|SEA WAYBILL|NON[- ]NEGOTIABLE WAYBILL)\s+(?:No\.?|Number)\s*:?.*",
        line, re.IGNORECASE,
    ) for line in lines[:60])
    if heading_match is None and not numbered_title:
        return False
    anchors = {match.group(0).casefold() for match in _BILL_OF_LADING_STRUCTURE_RE.finditer(text)}
    return len(anchors) >= 2


def segment_hard_negative_reason(
    text: str,
    *,
    document_type: DocumentType,
) -> str | None:
    """Return a deterministic reason a page segment cannot create legal facts."""

    legal_reason = legal_evidence_hard_negative_reason(text)
    if legal_reason is not None:
        return legal_reason
    if _CARGO_IMAGE_RE.search(text) is not None:
        return "cargo_image_or_photograph"
    if (
        document_type in {DocumentType.BILL_OF_LADING, DocumentType.SEA_WAYBILL}
        and _BILL_OF_LADING_TERMS_RE.search(text) is not None
        and not has_positive_bill_of_lading_structure(text)
    ):
        return "bill_of_lading_terms_or_reverse_page"
    if (
        document_type == DocumentType.AIR_WAYBILL
        and _MSDS_RE.search(text) is not None
        and not has_positive_air_waybill_structure(text)
    ):
        return "msds_without_air_waybill_structure"
    return None


def segment_evidence_authority(
    text: str,
    *,
    document_type: DocumentType,
    role: DocumentRole,
    reviewer_confirmed: bool = False,
) -> tuple[SegmentEvidenceAuthority, str]:
    """Return fail-closed authority and any immutable hard-negative reason."""

    hard_negative_reason = segment_hard_negative_reason(
        text,
        document_type=document_type,
    )
    if hard_negative_reason is not None:
        return SegmentEvidenceAuthority.HARD_NEGATIVE, hard_negative_reason
    if role == DocumentRole.IGNORE:
        return SegmentEvidenceAuthority.REVIEW_ONLY, ""
    if document_type == DocumentType.UNKNOWN or role == DocumentRole.UNKNOWN:
        return SegmentEvidenceAuthority.UNKNOWN, ""
    if document_type == DocumentType.OTHER:
        if reviewer_confirmed and role == DocumentRole.SUPPORTING_GOODS_DETAIL:
            return SegmentEvidenceAuthority.SUPPORTING_SOURCE, ""
        return SegmentEvidenceAuthority.UNKNOWN, ""
    if document_type == DocumentType.COMMERCIAL_INVOICE and role == DocumentRole.PRIMARY_GOODS_INVOICE:
        return SegmentEvidenceAuthority.DECLARATION_SOURCE, ""
    return SegmentEvidenceAuthority.SUPPORTING_SOURCE, ""


def summarize_file_role(segments: Sequence[DocumentPageSegment]) -> DocumentFileRoleSummary:
    """Summarize reviewed segment roles without changing segment authority."""

    active_roles: list[DocumentRole] = []
    summary = DocumentFileRoleSummary(
        segment_roles={segment.segment_id: segment.role for segment in segments},
    )
    for segment in segments:
        authority = segment.evidence_authority
        if authority == SegmentEvidenceAuthority.DECLARATION_SOURCE:
            summary.declaration_segment_ids.append(segment.segment_id)
            active_roles.append(segment.role)
        elif authority == SegmentEvidenceAuthority.SUPPORTING_SOURCE:
            summary.supporting_segment_ids.append(segment.segment_id)
            active_roles.append(segment.role)
        elif authority == SegmentEvidenceAuthority.HARD_NEGATIVE:
            summary.hard_negative_segment_ids.append(segment.segment_id)
        elif authority == SegmentEvidenceAuthority.UNKNOWN:
            summary.unknown_segment_ids.append(segment.segment_id)
        else:
            summary.review_only_segment_ids.append(segment.segment_id)

    declaration_roles = {
        summary.segment_roles[segment_id]
        for segment_id in summary.declaration_segment_ids
    }
    unique_active_roles = set(active_roles)
    if len(declaration_roles) == 1:
        summary.summary_role = next(iter(declaration_roles))
    elif len(unique_active_roles) == 1:
        summary.summary_role = next(iter(unique_active_roles))
    return summary
