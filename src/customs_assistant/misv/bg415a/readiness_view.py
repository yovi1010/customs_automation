"""Reviewer-facing BG415A readiness presentation models."""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field

from customs_assistant.misv.bg415a.readiness import (
    Bg415AReadinessStatus,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from customs_assistant.misv.bg415a.export_state import Bg415AFieldSourceRecord
    from customs_assistant.misv.bg415a.readiness import (
        Bg415AReadinessIssue,
        Bg415AReadinessResult,
    )


class Bg415AReadinessViewBaseModel(BaseModel):
    """Base model for BG415A readiness presentation contracts."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class Bg415AFieldRegistryEntry(Bg415AReadinessViewBaseModel):
    """Reviewer-facing registry entry for one BG415A field."""

    field_path: str
    label: str
    section: str
    source_category: Literal[
        "document",
        "profile",
        "procedure_template",
        "generated",
        "reviewer_input",
        "not_checked",
    ]
    explanation: str
    action_label: str
    action_target: str


class Bg415AReadinessIssueView(Bg415AReadinessViewBaseModel):
    """Human-readable view of one BG415A readiness issue."""

    issue_id: str
    severity: str
    status: str
    field_path: str
    label: str
    section: str
    message: str
    why_it_matters: str
    action_label: str
    action_target: str
    source_category: str
    current_value: str | None = None
    source_references: tuple[str, ...] = Field(default_factory=tuple)
    line_id: str | None = None


class Bg415AReadinessSectionView(Bg415AReadinessViewBaseModel):
    """Grouped readiness issues for one setup section."""

    section: str
    title: str
    issues: tuple[Bg415AReadinessIssueView, ...] = Field(default_factory=tuple)


class Bg415AReadinessView(Bg415AReadinessViewBaseModel):
    """Complete UI-ready BG415A readiness view."""

    status: Bg415AReadinessStatus
    title: str
    summary: str
    can_download: bool
    requires_acknowledgement: bool
    blocking_count: int
    review_count: int
    sections: tuple[Bg415AReadinessSectionView, ...] = Field(default_factory=tuple)


def build_bg415a_readiness_view(
    readiness: Bg415AReadinessResult,
    *,
    field_sources: Mapping[str, Bg415AFieldSourceRecord] | None = None,
) -> Bg415AReadinessView:
    """Translate technical readiness JSON into grouped reviewer guidance."""

    source_map = field_sources or {}
    grouped: dict[str, list[Bg415AReadinessIssueView]] = defaultdict(list)
    for issue in readiness.issues:
        entry = registry_entry_for_path(issue.field_path)
        source = source_map.get(issue.field_path)
        section = entry.section
        grouped[section].append(_issue_view(issue, entry, source))

    sections = tuple(
        Bg415AReadinessSectionView(
            section=section,
            title=_SECTION_TITLES.get(section, section.replace("_", " ").title()),
            issues=tuple(issues),
        )
        for section, issues in sorted(grouped.items(), key=lambda item: _SECTION_ORDER.get(item[0], 99))
    )
    return Bg415AReadinessView(
        status=readiness.status,
        title=_status_title(readiness.status),
        summary=readiness.reason,
        can_download=readiness.can_generate_xml,
        requires_acknowledgement=readiness.requires_acknowledgement,
        blocking_count=len(readiness.blocking_issues),
        review_count=len(readiness.review_issues),
        sections=sections,
    )


def registry_entry_for_path(field_path: str) -> Bg415AFieldRegistryEntry:
    """Return registry metadata for a readiness field path."""

    if field_path in _REGISTRY:
        return _REGISTRY[field_path]
    if "GOODITEM" in field_path or field_path.startswith("line."):
        return _entry(
            field_path,
            "Line item field",
            "line_items",
            "document",
            "Each goods item must have complete declaration line data before XML export.",
            "Edit the declaration line",
            "#bg415a-line-items",
        )
    if "Procedure" in field_path or field_path == "line.procedure":
        return _REGISTRY["BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Procedure"]
    if "DECLARANT" in field_path:
        return _REGISTRY["BG415A/CUSDEC/DECLARANT/TIN"]
    if "IMPORTER" in field_path:
        return _REGISTRY["BG415A/CUSDEC/GOODSSHIPMENT/IMPORTER/TIN"]
    if "EXPORTER" in field_path or field_path == "party_metadata.exporter_tin":
        return _REGISTRY["BG415A/CUSDEC/EXPORTER/TIN"]
    return _entry(
        field_path,
        field_path,
        "review_checks",
        "not_checked",
        "This check is part of the BG415A readiness audit.",
        "Review readiness details",
        "#bg415a-readiness",
    )


def _issue_view(
    issue: Bg415AReadinessIssue,
    entry: Bg415AFieldRegistryEntry,
    source: Bg415AFieldSourceRecord | None,
) -> Bg415AReadinessIssueView:
    return Bg415AReadinessIssueView(
        issue_id=issue.issue_id,
        severity=issue.severity.value,
        status=issue.status.value,
        field_path=issue.field_path,
        label=entry.label,
        section=entry.section,
        message=issue.message,
        why_it_matters=entry.explanation,
        action_label=entry.action_label,
        action_target=entry.action_target,
        source_category=source.source_category if source else entry.source_category,
        current_value=source.value if source else None,
        source_references=source.source_references if source else issue.source_provenance,
        line_id=issue.line_id,
    )


def _status_title(status: Bg415AReadinessStatus) -> str:
    if status is Bg415AReadinessStatus.BLOCKED:
        return "Blocked"
    if status is Bg415AReadinessStatus.NEEDS_REVIEW:
        return "Needs review"
    return "Ready to export"


def _entry(
    field_path: str,
    label: str,
    section: str,
    source_category: str,
    explanation: str,
    action_label: str,
    action_target: str,
) -> Bg415AFieldRegistryEntry:
    return Bg415AFieldRegistryEntry(
        field_path=field_path,
        label=label,
        section=section,
        source_category=source_category,  # type: ignore[arg-type]
        explanation=explanation,
        action_label=action_label,
        action_target=action_target,
    )


_SECTION_TITLES = {
    "profile": "Profile and parties",
    "declaration": "Declaration setup",
    "line_items": "Line items",
    "procedure": "Procedure",
    "documents": "Documents",
    "review_checks": "Review-only checks",
}

_SECTION_ORDER = {
    "profile": 1,
    "declaration": 2,
    "procedure": 3,
    "line_items": 4,
    "documents": 5,
    "review_checks": 6,
}

_REGISTRY = {
    "BG415A/Sender": _entry(
        "BG415A/Sender",
        "Message sender",
        "profile",
        "profile",
        "MISV requires the sender configured for the broker or submitting party.",
        "Edit profile sender",
        "#bg415a-profile",
    ),
    "BG415A/SenderCode": _entry(
        "BG415A/SenderCode",
        "Sender code",
        "profile",
        "profile",
        "The sender code identifies the configured MISV sender.",
        "Edit profile sender",
        "#bg415a-profile",
    ),
    "BG415A/Recipient": _entry(
        "BG415A/Recipient",
        "Message recipient",
        "profile",
        "profile",
        "MISV requires the recipient configured for the message exchange.",
        "Edit profile recipient",
        "#bg415a-profile",
    ),
    "BG415A/RecipientCode": _entry(
        "BG415A/RecipientCode",
        "Recipient code",
        "profile",
        "profile",
        "The recipient code identifies the customs message recipient.",
        "Edit profile recipient",
        "#bg415a-profile",
    ),
    "BG415A/DECHEA/Lrn": _entry(
        "BG415A/DECHEA/Lrn",
        "Local reference number",
        "declaration",
        "generated",
        "The LRN identifies this local draft and must be stable before export.",
        "Review declaration setup",
        "#bg415a-declaration",
    ),
    "BG415A/DECHEA/InvoiceCurrency": _entry(
        "BG415A/DECHEA/InvoiceCurrency",
        "Invoice currency",
        "declaration",
        "document",
        "Invoice currency should come from the invoice or be confirmed by a reviewer.",
        "Review declaration setup",
        "#bg415a-declaration",
    ),
    "BG415A/CUSDEC/LODGINGOFFICE/CustOfficeCode": _entry(
        "BG415A/CUSDEC/LODGINGOFFICE/CustOfficeCode",
        "Lodging office code",
        "declaration",
        "profile",
        "The lodging customs office is not normally present in invoices and must be selected.",
        "Enter lodging office",
        "#bg415a-declaration",
    ),
    "BG415A/CUSDEC/DECLARANT/TIN": _entry(
        "BG415A/CUSDEC/DECLARANT/TIN",
        "Declarant TIN/EORI",
        "profile",
        "profile",
        "The declarant is the party responsible for the declaration and must be confirmed.",
        "Edit declarant profile",
        "#bg415a-profile",
    ),
    "BG415A/CUSDEC/GOODSSHIPMENT/IMPORTER/TIN": _entry(
        "BG415A/CUSDEC/GOODSSHIPMENT/IMPORTER/TIN",
        "Importer TIN/EORI",
        "profile",
        "profile",
        "The importer is often present on documents but should be confirmed before XML export.",
        "Edit importer profile",
        "#bg415a-profile",
    ),
    "BG415A/CUSDEC/EXPORTER/TIN": _entry(
        "BG415A/CUSDEC/EXPORTER/TIN",
        "Exporter TIN/EORI",
        "profile",
        "profile",
        "The exporter can be document-derived, but missing identity data blocks party mapping.",
        "Edit exporter profile",
        "#bg415a-profile",
    ),
    "party_metadata.exporter_tin": _entry(
        "party_metadata.exporter_tin",
        "Exporter TIN/EORI",
        "profile",
        "profile",
        "The exporter can be document-derived, but missing identity data blocks party mapping.",
        "Edit exporter profile",
        "#bg415a-profile",
    ),
    "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Procedure": _entry(
        "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Procedure",
        "Goods-item procedure",
        "procedure",
        "procedure_template",
        "Each goods item needs requested, previous, and additional procedure codes.",
        "Select procedure template",
        "#bg415a-procedure",
    ),
    "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Commodity/CommodityCode": _entry(
        "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Commodity/CommodityCode",
        "10-digit TARIC code",
        "line_items",
        "document",
        "The XML requires a full 10-digit commodity code for every goods item.",
        "Fix line commodity code",
        "#bg415a-line-items",
    ),
    "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Commodity/GOODSMEASURE/GrossMassKg": _entry(
        "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Commodity/GOODSMEASURE/GrossMassKg",
        "Gross mass",
        "line_items",
        "document",
        "Gross mass must be available for every goods item.",
        "Fix line mass",
        "#bg415a-line-items",
    ),
    "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/PACKAGING/TypeOfPackages": _entry(
        "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/PACKAGING/TypeOfPackages",
        "Package type",
        "line_items",
        "document",
        "BG415A packaging requires a package type for each goods item.",
        "Fix line package type",
        "#bg415a-line-items",
    ),
}

__all__ = [
    "Bg415AFieldRegistryEntry",
    "Bg415AReadinessIssueView",
    "Bg415AReadinessSectionView",
    "Bg415AReadinessView",
    "build_bg415a_readiness_view",
    "registry_entry_for_path",
]
