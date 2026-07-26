"""Review queue filtering helpers for batch declaration lines."""

from __future__ import annotations

import re
from collections.abc import Mapping
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from customs_assistant.batch.models import ProcessedLineItem
from customs_assistant.core.models import TaricMeasureRisk, ValuationCascadeReview


class ReviewQueueIssue(StrEnum):
    """Filter keys for batch review queue issue lanes."""

    ALL = "all"
    LOW_CONFIDENCE = "low_confidence"
    BLOCKED_REGULATORY_RISK = "blocked_regulatory_risk"
    MISSING_ORIGIN_PROOF = "missing_origin_proof"
    MISSING_VALUATION_DATA = "missing_valuation_data"
    DUTY_RATE_PENDING = "duty_rate_pending"
    VALUATION_ASSUMPTION_REVIEW = "valuation_assumption_review"
    DUPLICATE_PRODUCT = "duplicate_product"


class ReviewQueueApprovalStatus(StrEnum):
    """Derived approval states used by batch queue filters."""

    BLOCKED = "blocked"
    NEEDS_REVIEW = "needs_review"
    READY = "ready"
    APPROVED = "approved"


class BatchReviewQueueFilters(BaseModel):
    """Filter state for the batch review queue.

    Args:
        issue: Issue lane to display, or ``all`` for every line.
        assigned_owner: Owner value to match. ``__unassigned__`` filters rows
            without an owner; ``None`` or an empty string disables the owner
            filter.
        approval_status: Approval state to match, or ``all`` for every state.

    Returns:
        Validated review queue filter state.

    Raises:
        pydantic.ValidationError: If enum values are invalid.
    """

    issue: ReviewQueueIssue = ReviewQueueIssue.ALL
    assigned_owner: str | None = None
    approval_status: ReviewQueueApprovalStatus | Literal["all"] = "all"


class BatchReviewQueueRow(BaseModel):
    """Derived queue metadata for a single batch review row.

    Args:
        idx: Zero-based item index in the batch job.
        line_number: Source invoice or declaration line number.
        description: Product description shown to reviewers.
        assigned_owner: Optional owner consumed from local or future approval
            assignment fields.
        approval_status: Derived approval state.
        issue_keys: Issue lanes this row belongs to.
        issue_labels: Reviewer-facing issue labels.
        duplicate_key: Normalized key used for duplicate-product detection.

    Returns:
        Queue metadata ready for server or client-side filtering.

    Raises:
        pydantic.ValidationError: If field values are invalid.
    """

    idx: int
    line_number: int | None = None
    description: str = ""
    assigned_owner: str | None = None
    approval_status: ReviewQueueApprovalStatus = ReviewQueueApprovalStatus.READY
    issue_keys: list[ReviewQueueIssue] = Field(default_factory=list)
    issue_labels: list[str] = Field(default_factory=list)
    duplicate_key: str | None = None


_ISSUE_LABELS: dict[ReviewQueueIssue, str] = {
    ReviewQueueIssue.LOW_CONFIDENCE: "Low confidence",
    ReviewQueueIssue.BLOCKED_REGULATORY_RISK: "Regulatory blocked",
    ReviewQueueIssue.MISSING_ORIGIN_PROOF: "Missing origin proof",
    ReviewQueueIssue.MISSING_VALUATION_DATA: "Missing valuation data",
    ReviewQueueIssue.DUTY_RATE_PENDING: "Duty rate/treatment pending",
    ReviewQueueIssue.VALUATION_ASSUMPTION_REVIEW: "Valuation assumption review",
    ReviewQueueIssue.DUPLICATE_PRODUCT: "Duplicate product",
}
_UNASSIGNED_OWNER = "__unassigned__"
_ORIGIN_PROOF_MARKERS = {
    "proof",
    "certificate",
    "origin evidence",
    "eur.1",
    "eur-med",
    "rex",
    "statement on origin",
    "supplier declaration",
    "long-term supplier declaration",
    "ltsd",
}
_VALUATION_DATA_MARKERS = {
    "valuation",
    "commercial invoice value",
    "currency",
    "invoice amount",
    "invoice value",
    "customs value",
    "incoterm",
    "freight",
    "insurance",
    "related party",
    "method d",
    "method e",
    "method f",
    "deductive value",
    "computed value",
}
_BLOCKING_REVIEW_STATUSES = {"awaiting_data", "blocked", "missing"}
_DUTY_RATE_REVIEW_MARKERS = {
    "ad valorem",
    "duty amount",
    "duty rate",
    "duty treatment",
    "landed cost",
    "manual duty",
    "tariff rate",
}


class _QueueItemView(BaseModel):
    """Internal normalized view over a batch item or mapping."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    item: ProcessedLineItem | None = None
    data: Mapping[str, object]

    def text(self, field: str) -> str:
        """Return a stripped string field.

        Args:
            field: Field name to read.

        Returns:
            Stripped string, or an empty string when absent.

        Raises:
            None.
        """

        value = self.value(field)
        if value is None:
            return ""
        return str(value).strip()

    def value(self, field: str) -> object:
        """Return a field from the normalized item view.

        Args:
            field: Field name to read.

        Returns:
            Raw field value, or ``None`` when absent.

        Raises:
            None.
        """

        if field in self.data:
            return self.data[field]
        if self.item is not None and hasattr(self.item, field):
            return getattr(self.item, field)
        return None

    def bool_value(self, field: str) -> bool:
        """Return a permissive boolean field value.

        Args:
            field: Field name to read.

        Returns:
            True only for recognized truthy boolean or string values.

        Raises:
            None.
        """

        value = self.value(field)
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in {"1", "true", "yes", "on", "approved"}


def build_review_queue_rows(items: list[ProcessedLineItem | Mapping[str, object]]) -> list[BatchReviewQueueRow]:
    """Build review queue metadata for a batch job.

    Args:
        items: Batch items or serialized item mappings in display order.

    Returns:
        One derived queue row per item.

    Raises:
        None.
    """

    views = [_view_for_item(item) for item in items]
    duplicate_keys = _duplicate_keys(views)
    rows: list[BatchReviewQueueRow] = []
    for idx, view in enumerate(views):
        issues = _issue_keys_for_view(view, duplicate_keys)
        rows.append(
            BatchReviewQueueRow(
                idx=idx,
                line_number=_line_number(view),
                description=view.text("description"),
                assigned_owner=_assigned_owner(view),
                approval_status=_approval_status(view, issues),
                issue_keys=issues,
                issue_labels=[_ISSUE_LABELS[issue] for issue in issues],
                duplicate_key=_duplicate_key(view),
            )
        )
    return rows


def filter_review_queue_rows(
    rows: list[BatchReviewQueueRow],
    filters: BatchReviewQueueFilters,
) -> list[BatchReviewQueueRow]:
    """Return queue rows that match the requested filter state.

    Args:
        rows: Derived review queue rows.
        filters: Filter state to apply.

    Returns:
        Matching queue rows in their original order.

    Raises:
        None.
    """

    return [row for row in rows if review_queue_row_matches(row, filters)]


def review_queue_row_matches(
    row: BatchReviewQueueRow,
    filters: BatchReviewQueueFilters,
) -> bool:
    """Return whether a queue row matches all active filters.

    Args:
        row: Derived review queue row.
        filters: Filter state to apply.

    Returns:
        True when the row should be visible.

    Raises:
        None.
    """

    if filters.issue != ReviewQueueIssue.ALL and filters.issue not in row.issue_keys:
        return False
    if filters.approval_status != "all" and row.approval_status != filters.approval_status:
        return False
    owner_filter = (filters.assigned_owner or "").strip()
    if not owner_filter or owner_filter == "all":
        return True
    if owner_filter == _UNASSIGNED_OWNER:
        return row.assigned_owner is None
    return (row.assigned_owner or "").casefold() == owner_filter.casefold()


def available_review_queue_owners(rows: list[BatchReviewQueueRow]) -> list[str]:
    """Return assigned owners present in queue rows.

    Args:
        rows: Derived review queue rows.

    Returns:
        Sorted unique owner labels.

    Raises:
        None.
    """

    return sorted({row.assigned_owner for row in rows if row.assigned_owner}, key=str.casefold)


def review_queue_issue_label(issue: ReviewQueueIssue) -> str:
    """Return the reviewer-facing label for an issue filter.

    Args:
        issue: Queue issue filter key.

    Returns:
        Human-readable issue label.

    Raises:
        None.
    """

    return "All review issues" if issue == ReviewQueueIssue.ALL else _ISSUE_LABELS[issue]


def unassigned_owner_filter_value() -> str:
    """Return the sentinel value used to filter unassigned rows.

    Returns:
        Stable owner-filter sentinel for rows without an assigned owner.

    Raises:
        None.
    """

    return _UNASSIGNED_OWNER


def _view_for_item(item: ProcessedLineItem | Mapping[str, object]) -> _QueueItemView:
    if isinstance(item, ProcessedLineItem):
        return _QueueItemView(item=item, data=item.model_dump(mode="python"))
    return _QueueItemView(item=None, data=item)


def _line_number(view: _QueueItemView) -> int | None:
    raw = view.value("line_number")
    try:
        return int(str(raw))
    except (TypeError, ValueError):
        return None


def _issue_keys_for_view(view: _QueueItemView, duplicate_keys: set[str]) -> list[ReviewQueueIssue]:
    issues: list[ReviewQueueIssue] = []
    if _is_low_confidence(view):
        issues.append(ReviewQueueIssue.LOW_CONFIDENCE)
    if _has_blocked_regulatory_risk(view):
        issues.append(ReviewQueueIssue.BLOCKED_REGULATORY_RISK)
    if _is_missing_origin_proof(view):
        issues.append(ReviewQueueIssue.MISSING_ORIGIN_PROOF)
    if _is_missing_valuation_data(view):
        issues.append(ReviewQueueIssue.MISSING_VALUATION_DATA)
    if _is_duty_rate_pending(view):
        issues.append(ReviewQueueIssue.DUTY_RATE_PENDING)
    if _is_valuation_assumption_review(view):
        issues.append(ReviewQueueIssue.VALUATION_ASSUMPTION_REVIEW)
    key = _duplicate_key(view)
    if _explicit_duplicate_flag(view) or (key is not None and key in duplicate_keys):
        issues.append(ReviewQueueIssue.DUPLICATE_PRODUCT)
    return issues


def _is_low_confidence(view: _QueueItemView) -> bool:
    confidence = view.value("classification_confidence")
    if hasattr(confidence, "value"):
        confidence = confidence.value
    return str(confidence or "").strip().lower() == "low"


def _has_blocked_regulatory_risk(view: _QueueItemView) -> bool:
    if view.text("classification_failure_code"):
        return True
    if view.item is not None and view.item.missing_regulatory_review_fields():
        return True
    if view.bool_value("approval_blocked"):
        return True

    for risk in _measure_risks(view):
        if risk.severity == "blocked":
            return True
        if risk.licence_or_restriction is not None and risk.licence_or_restriction.blocking:
            return True

    warning_text = " ".join(_string_list(view.value("regulatory_warnings"))).lower()
    return "prohibition" in warning_text or "blocked" in warning_text


def _is_missing_origin_proof(view: _QueueItemView) -> bool:
    if _origin_physical_acknowledged(view):
        return False
    if view.bool_value("requires_proof_review"):
        return True
    missing_text = " ".join(_string_list(view.value("missing_information"))).lower()
    if any(marker in missing_text for marker in _ORIGIN_PROOF_MARKERS):
        return True

    required_documents = _string_list(view.value("required_documents"))
    has_evidence = _has_origin_proof_material(view)
    if required_documents and not has_evidence:
        return True
    return view.bool_value("origin_review_required") and not has_evidence


def _origin_physical_acknowledged(view: _QueueItemView) -> bool:
    """Return whether physical proof acknowledgement clears filing blockers."""

    acknowledgement = _mapping_value(view.value("origin_proof_acknowledgement"))
    if acknowledgement is not None and str(
        acknowledgement.get("filing_ready_override")
    ).strip().lower() in {"1", "true", "yes", "on"}:
        return True
    return view.bool_value("origin_proof_risk_acknowledged")


def _has_origin_proof_material(view: _QueueItemView) -> bool:
    """Return whether proof state contains usable evidence material."""

    if _origin_physical_acknowledged(view):
        return True
    attachment_filenames: set[str] = set()
    for raw_attachment in _list_value(view.value("origin_evidence_attachments")):
        attachment = _mapping_value(raw_attachment)
        if attachment is None:
            continue
        filename = _filename_text(str(attachment.get("filename") or ""))
        if filename:
            attachment_filenames.add(filename)
        if str(attachment.get("extraction_status") or "").strip().lower() == "extracted":
            return True

    for line in _string_list(view.value("origin_evidence")):
        key = line.lower()
        if key.startswith("digital origin evidence attached:") and any(
            marker in key
            for marker in ("status=failed", "status=no_structured_facts", "status=conflict")
        ):
            continue
        if key.startswith("no structured origin facts"):
            continue
        return True
    for citation in _string_list(view.value("origin_citations")):
        if _filename_text(citation) not in attachment_filenames:
            return True
    return False


def _is_missing_valuation_data(view: _QueueItemView) -> bool:
    method = view.text("valuation_method_used").lower()
    missing_text = _normalized_missing_text(view.value("missing_information"))
    valuation_finality = _normalized_status_text(view.value("valuation_finality"))

    if _missing_core_valuation_value(view, method, valuation_finality, missing_text):
        return True

    if any(marker in method for marker in ("awaiting", "missing", "manual input")):
        return True

    if any(marker in missing_text for marker in _VALUATION_DATA_MARKERS):
        return True

    if valuation_finality in {"requires_input", "blocked"} and (
        "valuation" in missing_text or "method" in method or "requires more information" in method
    ):
        return True

    review = _valuation_review(view.value("valuation_cascade_review"))
    if review is None:
        return False
    if review.blocking_reasons:
        return any(not _is_duty_rate_review_text(reason) for reason in review.blocking_reasons)
    for method_review in review.methods:
        if method_review.status in {"awaiting_data", "blocked"}:
            return True
        if _has_missing_requirements(method_review.required_data):
            return True
    for manual_input in review.manual_inputs:
        if not manual_input.provided and _has_missing_requirements(manual_input.required_fields):
            return True
    return (
        _requirement_missing(review.currency_rate)
        or review.related_party.status in _BLOCKING_REVIEW_STATUSES
        or review.incoterm.review_required
        or any(adjustment.status in _BLOCKING_REVIEW_STATUSES for adjustment in review.additions + review.deductions)
    )


def _is_duty_rate_pending(view: _QueueItemView) -> bool:
    if _value_missing(view.value("customs_value")):
        return False
    duty_rate_missing = _value_missing(view.value("duty_rate"))
    duty_amount_missing = _value_missing(view.value("duty_amount"))
    if not duty_rate_missing and not duty_amount_missing:
        return False

    missing_text = _normalized_missing_text(view.value("missing_information"))
    if view.bool_value("duty_treatment_review_required"):
        return True
    if any(marker in missing_text for marker in _DUTY_RATE_REVIEW_MARKERS):
        return True

    treatment = _mapping_value(view.value("duty_treatment_result"))
    if treatment is not None and str(treatment.get("review_required") or "").lower() == "true":
        return True

    review = _valuation_review(view.value("valuation_cascade_review"))
    if review is None:
        return False
    return any(_is_duty_rate_review_text(reason) for reason in review.blocking_reasons)


def _is_valuation_assumption_review(view: _QueueItemView) -> bool:
    if _string_list(view.value("valuation_review_required_assumptions")):
        return True
    review = _valuation_review(view.value("valuation_cascade_review"))
    return bool(
        review is not None
        and getattr(review, "review_required", False)
        and not _is_missing_valuation_data(view)
    )


def _missing_core_valuation_value(
    view: _QueueItemView,
    method: str,
    valuation_finality: str,
    missing_text: str,
) -> bool:
    has_valuation_context = bool(
        method
        or valuation_finality
        or view.value("valuation_cascade_review") is not None
        or any(marker in missing_text for marker in _VALUATION_DATA_MARKERS)
    )
    if not has_valuation_context:
        return False
    if _value_missing(view.value("invoice_value")):
        return True
    if _value_missing(view.value("customs_value")):
        return True
    if _value_missing(view.value("currency")) and not _value_missing(view.value("invoice_value")):
        return True
    return False


def _value_missing(value: object) -> bool:
    if value is None:
        return True
    text = str(value).strip()
    return text == "" or text.lower() in {"none", "null", "n/a", "na", "-", "—"}


def _normalized_missing_text(value: object) -> str:
    return " ".join(_string_list(value)).lower().replace("_", " ").replace("-", " ")


def _normalized_status_text(value: object) -> str:
    if hasattr(value, "value"):
        value = getattr(value, "value")
    return str(value or "").strip().lower().replace("-", "_").replace(" ", "_")


def _is_duty_rate_review_text(value: object) -> bool:
    text = _normalized_missing_text(value)
    return any(marker in text for marker in _DUTY_RATE_REVIEW_MARKERS)


def _approval_status(
    view: _QueueItemView,
    issues: list[ReviewQueueIssue],
) -> ReviewQueueApprovalStatus:
    explicit = _explicit_approval_status(view)
    if explicit is not None:
        return explicit
    if view.bool_value("approved"):
        return ReviewQueueApprovalStatus.APPROVED
    if (
        ReviewQueueIssue.BLOCKED_REGULATORY_RISK in issues
        or ReviewQueueIssue.MISSING_ORIGIN_PROOF in issues
        or ReviewQueueIssue.MISSING_VALUATION_DATA in issues
        or ReviewQueueIssue.DUTY_RATE_PENDING in issues
    ):
        return ReviewQueueApprovalStatus.BLOCKED
    if issues:
        return ReviewQueueApprovalStatus.NEEDS_REVIEW
    return ReviewQueueApprovalStatus.READY


def _explicit_approval_status(view: _QueueItemView) -> ReviewQueueApprovalStatus | None:
    for field in ("approval_status", "review_status"):
        status = _approval_status_from_text(view.text(field))
        if status is not None:
            return status
    nested = _mapping_value(view.value("approval"))
    if nested is None:
        return None
    return _approval_status_from_text(_text_from_mapping(nested, "status"))


def _approval_status_from_text(value: str) -> ReviewQueueApprovalStatus | None:
    normalized = value.strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "needs_info": ReviewQueueApprovalStatus.BLOCKED,
        "needs_information": ReviewQueueApprovalStatus.BLOCKED,
        "blocked": ReviewQueueApprovalStatus.BLOCKED,
        "needs_review": ReviewQueueApprovalStatus.NEEDS_REVIEW,
        "review_required": ReviewQueueApprovalStatus.NEEDS_REVIEW,
        "prepared": ReviewQueueApprovalStatus.READY,
        "pending": ReviewQueueApprovalStatus.READY,
        "ready": ReviewQueueApprovalStatus.READY,
        "reviewed": ReviewQueueApprovalStatus.READY,
        "approved": ReviewQueueApprovalStatus.APPROVED,
    }
    return aliases.get(normalized)


def _assigned_owner(view: _QueueItemView) -> str | None:
    for field in ("assigned_owner", "assigned_to", "review_owner", "owner"):
        owner = view.text(field)
        if owner:
            return owner
    for nested_field in ("assignment", "approval"):
        nested = _mapping_value(view.value(nested_field))
        if nested is None:
            continue
        for owner_field in ("assigned_owner", "assigned_to", "owner", "reviewer"):
            owner = _text_from_mapping(nested, owner_field)
            if owner:
                return owner
    return None


def _duplicate_keys(views: list[_QueueItemView]) -> set[str]:
    counts: dict[str, int] = {}
    for view in views:
        key = _duplicate_key(view)
        if key is None:
            continue
        counts[key] = counts.get(key, 0) + 1
    return {key for key, count in counts.items() if count > 1}


def _duplicate_key(view: _QueueItemView) -> str | None:
    explicit = view.text("duplicate_group_id") or view.text("duplicate_key")
    if explicit:
        return explicit.casefold()
    description = re.sub(r"\s+", " ", view.text("description").casefold()).strip()
    if len(description) < 4:
        return None
    taric_code = re.sub(r"\D+", "", view.text("taric_code"))
    return f"{taric_code}|{description}" if taric_code else description


def _explicit_duplicate_flag(view: _QueueItemView) -> bool:
    if view.bool_value("duplicate_product") or view.bool_value("is_duplicate"):
        return True
    return bool(view.text("duplicate_of_line_id") or view.text("duplicate_group_id"))


def _measure_risks(view: _QueueItemView) -> list[TaricMeasureRisk]:
    risks = view.value("measure_risks")
    if not isinstance(risks, list):
        return []
    parsed: list[TaricMeasureRisk] = []
    for risk in risks:
        if isinstance(risk, TaricMeasureRisk):
            parsed.append(risk)
        elif isinstance(risk, Mapping):
            try:
                parsed.append(TaricMeasureRisk.model_validate(risk))
            except ValueError:
                continue
    return parsed


def _valuation_review(value: object) -> ValuationCascadeReview | None:
    if isinstance(value, ValuationCascadeReview):
        return value
    if isinstance(value, Mapping):
        try:
            return ValuationCascadeReview.model_validate(value)
        except ValueError:
            return None
    return None


def _has_missing_requirements(requirements: list[object]) -> bool:
    return any(_requirement_missing(requirement) for requirement in requirements)


def _requirement_missing(requirement: object) -> bool:
    if requirement is None:
        return False
    status = getattr(requirement, "status", None)
    if status is None and isinstance(requirement, Mapping):
        status = requirement.get("status")
    return str(status or "").lower() in _BLOCKING_REVIEW_STATUSES


def _string_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, list | tuple | set):
        return [str(item) for item in value if item]
    return [str(value)]


def _list_value(value: object) -> list[object]:
    if isinstance(value, list | tuple | set):
        return [item for item in value if item is not None]
    return []


def _filename_text(value: str) -> str:
    return value.replace("\\", "/").rsplit("/", 1)[-1].strip()


def _mapping_value(value: object) -> Mapping[str, object] | None:
    if isinstance(value, Mapping):
        return value
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        dumped = model_dump(mode="python")
        return dumped if isinstance(dumped, Mapping) else None
    return None


def _text_from_mapping(mapping: Mapping[str, object], field: str) -> str:
    value = mapping.get(field)
    return "" if value is None else str(value).strip()
