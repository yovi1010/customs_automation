"""Apply reviewer-confirmed field corrections to document bundle facts."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Literal

from pydantic import AliasChoices, BaseModel, Field, ValidationError, field_validator

from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactCategory,
    DeclarationSourceAnchor,
    DocumentBundle,
    FieldValueOrigin,
    FieldVerificationVerdict,
)
from customs_assistant.batch.document_intelligence.validation import (
    DocumentValidationEngine,
    DocumentValidationReport,
)
from customs_assistant.core.models import CustomsMetadataValue  # noqa: TC001

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


HumanCorrectionType = Literal[
    "accept",
    "edit",
    "reject",
    "ignore_issue",
    "resolve_issue",
]
MAX_CORRECTION_SOURCE_EXCERPT_CHARS = 500


class HumanCorrectionEvent(BaseModel):
    """Structured reviewer action retained for audit and metrics.

    Args:
        correction_id: Stable event identifier supplied by the caller.
        packet_id: Packet or batch-level identifier when available.
        document_id: Source document identifier when available.
        filename: Source filename when available.
        source_page_number: One-based source page selected by the reviewer, when known.
        field_key: Stable field or issue key acted on by the reviewer.
        old_value: Previous JSON-compatible value, if one existed.
        new_value: Reviewer-confirmed or replacement JSON-compatible value.
        correction_type: Reviewer action type.
        issue_id: Linked validation/review issue identifier, when applicable.
        source_excerpt: Bounded source snippet. Full OCR text is not stored.
        user_id: Reviewer/session identifier when available.
        created_at: Event creation timestamp.
    """

    correction_id: str
    packet_id: str = ""
    document_id: str = ""
    filename: str = ""
    source_page_number: int | None = Field(default=None, ge=1)
    field_key: str
    old_value: CustomsMetadataValue = None
    new_value: CustomsMetadataValue = None
    correction_type: HumanCorrectionType
    issue_id: str | None = None
    source_excerpt: str | None = Field(
        default=None,
        max_length=MAX_CORRECTION_SOURCE_EXCERPT_CHARS,
    )
    user_id: str | None = None
    created_at: datetime = Field(default_factory=datetime.now)

    @field_validator("source_excerpt", mode="before")
    @classmethod
    def bound_source_excerpt(cls, value: object) -> str | None:
        """Return a short excerpt instead of preserving full document text."""

        if value is None:
            return None
        excerpt = str(value).strip()
        if not excerpt:
            return None
        return excerpt[:MAX_CORRECTION_SOURCE_EXCERPT_CHARS].rstrip()


class HumanCorrectionSummary(BaseModel):
    """Deterministic aggregate counts for correction event analytics.

    Args:
        total_events: Total number of events summarized.
        by_field_key: Event counts keyed by review field key.
        by_correction_type: Event counts keyed by correction type.
        by_field_key_and_correction_type: Nested field/type counts.
    """

    total_events: int = 0
    by_field_key: dict[str, int] = Field(default_factory=dict)
    by_correction_type: dict[str, int] = Field(default_factory=dict)
    by_field_key_and_correction_type: dict[str, dict[str, int]] = Field(
        default_factory=dict
    )


def append_human_correction_event(
    events: Sequence[HumanCorrectionEvent | Mapping[str, object]] | None,
    event: HumanCorrectionEvent | Mapping[str, object],
) -> list[HumanCorrectionEvent]:
    """Return correction events with one validated event appended.

    Args:
        events: Existing event models or serialized event mappings.
        event: Event model or serialized mapping to append.

    Returns:
        A new list containing validated event models. The input sequence is not
        mutated.
    """

    validated_events = [_as_human_correction_event(item) for item in events or ()]
    return [*validated_events, _as_human_correction_event(event)]


def summarize_human_correction_events(
    events: Sequence[HumanCorrectionEvent | Mapping[str, object]],
) -> HumanCorrectionSummary:
    """Return deterministic counts by field key and correction type.

    Args:
        events: Correction event models or serialized event mappings.

    Returns:
        Summary counts suitable for metrics, export, or review-state display.
    """

    by_field_key: dict[str, int] = {}
    by_correction_type: dict[str, int] = {}
    by_field_key_and_correction_type: dict[str, dict[str, int]] = {}
    total_events = 0

    for raw_event in events:
        event = _as_human_correction_event(raw_event)
        field_key = event.field_key.strip()
        correction_type = event.correction_type

        total_events += 1
        by_field_key[field_key] = by_field_key.get(field_key, 0) + 1
        by_correction_type[correction_type] = (
            by_correction_type.get(correction_type, 0) + 1
        )
        field_counts = by_field_key_and_correction_type.setdefault(field_key, {})
        field_counts[correction_type] = field_counts.get(correction_type, 0) + 1

    return HumanCorrectionSummary(
        total_events=total_events,
        by_field_key=dict(sorted(by_field_key.items())),
        by_correction_type=dict(sorted(by_correction_type.items())),
        by_field_key_and_correction_type={
            field_key: dict(sorted(type_counts.items()))
            for field_key, type_counts in sorted(
                by_field_key_and_correction_type.items()
            )
        },
    )


def _as_human_correction_event(
    event: HumanCorrectionEvent | Mapping[str, object],
) -> HumanCorrectionEvent:
    """Return a correction event model from typed or mapping input."""

    if isinstance(event, HumanCorrectionEvent):
        return event
    return HumanCorrectionEvent.model_validate(event)


@dataclass(frozen=True)
class _CorrectionTarget:
    """Internal mapping from review field key to canonical fact slot."""

    group_name: str
    attribute_name: str
    category: DeclarationFactCategory
    label: str
    missing_aliases: tuple[str, ...] = ()


class ReviewFieldCorrection(BaseModel):
    """Reviewer-confirmed correction for one supported document field.

    Args:
        field_key: Stable review field key, such as ``invoice.invoice_number``.
        corrected_value: Reviewer-confirmed JSON-compatible field value.
        reviewer_id: Optional reviewer identifier for audit trail context.
        source_document: Source document reviewed for the correction.
        page_range: Source pages reviewed for the correction.
        correction_id: Optional caller-provided correction identifier.
    """

    field_key: str
    corrected_value: CustomsMetadataValue = Field(
        validation_alias=AliasChoices("corrected_value", "value")
    )
    reviewer_id: str = ""
    source_document: str = Field(
        default="",
        validation_alias=AliasChoices("source_document", "document"),
    )
    page_range: list[int] = Field(default_factory=list)
    correction_id: str = ""


class ReviewCorrectionAuditRecord(BaseModel):
    """Audit record for one applied reviewer correction.

    Args:
        field_key: Supported field updated by the correction.
        previous_value: Previous canonical value, if one existed.
        corrected_value: Reviewer-confirmed replacement value.
        reviewer_id: Reviewer identifier supplied with the correction.
        source_document: Source document reviewed for the correction.
        page_range: Source pages reviewed for the correction.
        correction_id: Caller-provided correction identifier, when available.
        removed_missing_information: Missing-info entries resolved by this correction.
    """

    field_key: str
    previous_value: CustomsMetadataValue = None
    corrected_value: CustomsMetadataValue
    reviewer_id: str = ""
    source_document: str = ""
    page_range: list[int] = Field(default_factory=list)
    correction_id: str = ""
    removed_missing_information: list[str] = Field(default_factory=list)


class ReviewCorrectionRejection(BaseModel):
    """Rejected reviewer correction with a reviewer-facing reason.

    Args:
        field_key: Submitted field key.
        corrected_value: Submitted correction value.
        reason: Why the correction was not applied.
        correction_id: Caller-provided correction identifier, when available.
    """

    field_key: str
    corrected_value: CustomsMetadataValue = None
    reason: str
    correction_id: str = ""


class ReviewCorrectionResult(BaseModel):
    """Result of applying reviewer corrections to a copied bundle.

    Args:
        updated_bundle: Bundle copy with supported corrections applied.
        applied_corrections: Audit records for applied corrections.
        rejected_corrections: Corrections rejected with explicit reasons.
        validation_report: Revalidation report for the updated bundle.
    """

    updated_bundle: DocumentBundle
    applied_corrections: list[ReviewCorrectionAuditRecord] = Field(default_factory=list)
    rejected_corrections: list[ReviewCorrectionRejection] = Field(default_factory=list)
    validation_report: DocumentValidationReport


class ReviewCorrectionProjection(BaseModel):
    """Typed outcome of projecting corrections without validation.

    This contract lets callers retain rejected corrections for packet review
    instead of treating an unchanged source bundle as a successful projection.
    """

    updated_bundle: DocumentBundle
    applied_corrections: list[ReviewCorrectionAuditRecord] = Field(default_factory=list)
    rejected_corrections: list[ReviewCorrectionRejection] = Field(default_factory=list)


_SUPPORTED_TARGETS: dict[str, _CorrectionTarget] = {
    "invoice.invoice_number": _CorrectionTarget(
        group_name="invoice",
        attribute_name="invoice_number",
        category=DeclarationFactCategory.INVOICE,
        label="Invoice number",
        missing_aliases=(
            "invoice.invoice_number",
            "invoice_number",
            "invoice number",
            "invoice_no",
            "invoice no",
        ),
    ),
    "invoice.invoice_date": _CorrectionTarget(
        group_name="invoice",
        attribute_name="invoice_date",
        category=DeclarationFactCategory.INVOICE,
        label="Invoice date",
        missing_aliases=(
            "invoice.invoice_date",
            "invoice_date",
            "invoice date",
        ),
    ),
    "party.seller": _CorrectionTarget(
        group_name="parties",
        attribute_name="seller",
        category=DeclarationFactCategory.PARTY,
        label="Seller",
        missing_aliases=(
            "party.seller",
            "seller",
            "seller party",
        ),
    ),
    "party.buyer": _CorrectionTarget(
        group_name="parties",
        attribute_name="buyer",
        category=DeclarationFactCategory.PARTY,
        label="Buyer",
        missing_aliases=(
            "party.buyer",
            "buyer",
            "buyer party",
        ),
    ),
    "country.origin_country": _CorrectionTarget(
        group_name="countries",
        attribute_name="origin_country",
        category=DeclarationFactCategory.COUNTRY,
        label="Origin country",
        missing_aliases=(
            "country.origin_country",
            "origin_country",
            "origin country",
            "country_of_origin",
            "country of origin",
        ),
    ),
    "invoice.goods_value": _CorrectionTarget(
        group_name="invoice",
        attribute_name="goods_value",
        category=DeclarationFactCategory.INVOICE,
        label="Goods value",
        missing_aliases=(
            "invoice.goods_value",
            "goods_value",
            "goods value",
            "invoice_goods_value",
            "commercial_invoice_value",
            "commercial invoice value",
        ),
    ),
    "invoice.total_amount": _CorrectionTarget(
        group_name="invoice",
        attribute_name="total_amount",
        category=DeclarationFactCategory.INVOICE,
        label="Invoice total",
        missing_aliases=(
            "invoice.total_amount",
            "invoice_total",
            "invoice total",
            "invoice_total_amount",
            "total_amount",
            "total amount",
        ),
    ),
    "incoterm.code": _CorrectionTarget(
        group_name="incoterms",
        attribute_name="incoterm",
        category=DeclarationFactCategory.INCOTERM,
        label="Incoterm",
        missing_aliases=(
            "incoterm.code",
            "incoterm",
            "incoterms",
            "delivery_terms",
            "delivery terms",
        ),
    ),
    "incoterm.named_place": _CorrectionTarget(
        group_name="incoterms",
        attribute_name="named_place",
        category=DeclarationFactCategory.INCOTERM,
        label="Incoterm named place",
        missing_aliases=(
            "incoterm.named_place",
            "named_place",
            "named place",
        ),
    ),
    "package.gross_weight": _CorrectionTarget(
        group_name="packages",
        attribute_name="gross_weight",
        category=DeclarationFactCategory.PACKAGE,
        label="Gross weight",
        missing_aliases=(
            "package.gross_weight",
            "gross_weight",
            "gross weight",
            "gross_mass",
            "gross mass",
        ),
    ),
    "package.net_weight": _CorrectionTarget(
        group_name="packages",
        attribute_name="net_weight",
        category=DeclarationFactCategory.PACKAGE,
        label="Net weight",
        missing_aliases=(
            "package.net_weight",
            "net_weight",
            "net weight",
            "net_mass",
            "net mass",
        ),
    ),
    "package.package_count": _CorrectionTarget(
        group_name="packages",
        attribute_name="package_count",
        category=DeclarationFactCategory.PACKAGE,
        label="Package count",
        missing_aliases=(
            "package.package_count",
            "package_count",
            "package count",
            "packages",
        ),
    ),
    "package.package_type": _CorrectionTarget(
        group_name="packages",
        attribute_name="package_type",
        category=DeclarationFactCategory.PACKAGE,
        label="Package type",
        missing_aliases=(
            "package.package_type",
            "package_type",
            "package type",
        ),
    ),
    "transport.mode": _CorrectionTarget(
        group_name="transport",
        attribute_name="mode",
        category=DeclarationFactCategory.TRANSPORT,
        label="Transport mode",
        missing_aliases=(
            "transport.mode",
            "transport_mode",
            "transport mode",
        ),
    ),
    "transport.vessel_or_vehicle": _CorrectionTarget(
        group_name="transport",
        attribute_name="vessel_or_vehicle",
        category=DeclarationFactCategory.TRANSPORT,
        label="Vehicle or vessel",
        missing_aliases=(
            "transport.vessel_or_vehicle",
            "vessel_or_vehicle",
            "vehicle",
            "vessel",
        ),
    ),
    "transport.bl_number": _CorrectionTarget(
        group_name="transport",
        attribute_name="bl_number",
        category=DeclarationFactCategory.TRANSPORT,
        label="B/L number",
        missing_aliases=(
            "transport.bl_number",
            "bl_number",
            "b/l number",
            "bill of lading number",
        ),
    ),
    "transport.voyage": _CorrectionTarget(
        group_name="transport",
        attribute_name="voyage",
        category=DeclarationFactCategory.TRANSPORT,
        label="Voyage",
        missing_aliases=("transport.voyage", "voyage", "voyage number"),
    ),
    "transport.route_from": _CorrectionTarget(
        group_name="transport",
        attribute_name="route_from",
        category=DeclarationFactCategory.TRANSPORT,
        label="Route origin",
        missing_aliases=("transport.route_from", "route_from"),
    ),
    "transport.route_to": _CorrectionTarget(
        group_name="transport",
        attribute_name="route_to",
        category=DeclarationFactCategory.TRANSPORT,
        label="Route destination",
        missing_aliases=("transport.route_to", "route_to"),
    ),
    "transport.port_of_loading": _CorrectionTarget(
        group_name="transport",
        attribute_name="port_of_loading",
        category=DeclarationFactCategory.TRANSPORT,
        label="Port of loading",
        missing_aliases=("transport.port_of_loading", "port_of_loading", "port of loading"),
    ),
    "transport.port_of_discharge": _CorrectionTarget(
        group_name="transport",
        attribute_name="port_of_discharge",
        category=DeclarationFactCategory.TRANSPORT,
        label="Port of discharge",
        missing_aliases=(
            "transport.port_of_discharge",
            "port_of_discharge",
            "port of discharge",
        ),
    ),
    "transport.place_of_receipt": _CorrectionTarget(
        group_name="transport",
        attribute_name="place_of_receipt",
        category=DeclarationFactCategory.TRANSPORT,
        label="Place of receipt",
        missing_aliases=("transport.place_of_receipt", "place_of_receipt", "place of receipt"),
    ),
    "transport.place_of_delivery": _CorrectionTarget(
        group_name="transport",
        attribute_name="place_of_delivery",
        category=DeclarationFactCategory.TRANSPORT,
        label="Place of delivery",
        missing_aliases=(
            "transport.place_of_delivery",
            "place_of_delivery",
            "place of delivery",
        ),
    ),
    "currency.transaction_currency": _CorrectionTarget(
        group_name="currencies",
        attribute_name="transaction_currency",
        category=DeclarationFactCategory.CURRENCY,
        label="Transaction currency",
        missing_aliases=(
            "currency.transaction_currency",
            "transaction_currency",
            "transaction currency",
            "currency",
        ),
    ),
}

_STRUCTURED_ROW_FIELD_RE = re.compile(
    r"^(?P<collection>certificate_goods_rows|technical_analysis_rows)"
    r"\[(?P<index>\d+)\]\.(?P<attribute>[a-z_]+)$"
)
_PACKAGE_ROW_FIELD_RE = re.compile(
    r"^package\.rows\[(?P<row_id>[^\]]+)\]\."
    r"(?P<attribute>package_count|package_type|net_weight|gross_weight|"
    r"weight_unit|container_number|shipping_marks|complete)$"
)
_PACKAGE_ROW_LABELS = {
    "package_count": "Package count",
    "package_type": "Package type",
    "net_weight": "Net weight",
    "gross_weight": "Gross weight",
    "weight_unit": "Weight unit",
    "container_number": "Container number",
    "shipping_marks": "Shipping marks",
}
_STRUCTURED_ROW_FIELDS: dict[str, set[str]] = {
    "certificate_goods_rows": {
        "origin_country",
        "description",
        "quantity",
        "unit",
        "document_hs_code",
        "certificate_reference",
        "issuing_authority",
        "invoice_reference",
        "package_count",
        "package_form",
        "net_weight",
        "gross_weight",
        "weight_unit",
    },
    "technical_analysis_rows": {
        "product_description",
        "analyte",
        "result",
        "unit",
        "method",
        "specification",
        "lot_batch_number",
    },
}


def apply_review_corrections(
    bundle: DocumentBundle,
    corrections: Sequence[ReviewFieldCorrection | Mapping[str, object]],
) -> ReviewCorrectionResult:
    """Apply supported reviewer corrections to a copied document bundle.

    Args:
        bundle: Source document bundle. The input object is not mutated.
        corrections: Reviewer-confirmed field corrections to apply, as
            ``ReviewFieldCorrection`` models or mapping payloads.

    Returns:
        Updated bundle, applied-correction audit records, rejected corrections,
        and a validation report for the updated bundle.
    """

    updated_bundle, applied, rejected = _project_correction_results(bundle, corrections)

    validation_report = DocumentValidationEngine().validate(updated_bundle)
    return ReviewCorrectionResult(
        updated_bundle=updated_bundle,
        applied_corrections=applied,
        rejected_corrections=rejected,
        validation_report=validation_report,
    )


def _apply_structured_row_correction(
    bundle: DocumentBundle,
    correction: ReviewFieldCorrection,
) -> tuple[
    bool,
    ReviewCorrectionAuditRecord | None,
    ReviewCorrectionRejection | None,
]:
    """Apply a correction to a preserved certificate or analysis row."""

    field_key = correction.field_key.strip()
    package_handled, package_audit, package_rejection = _apply_package_row_correction(
        bundle,
        correction,
    )
    if package_handled:
        return package_handled, package_audit, package_rejection
    match = _STRUCTURED_ROW_FIELD_RE.fullmatch(field_key)
    if match is None:
        return False, None, None
    collection_name = match.group("collection")
    attribute_name = match.group("attribute")
    if attribute_name not in _STRUCTURED_ROW_FIELDS[collection_name]:
        return True, None, _row_correction_rejection(
            correction,
            f"Unsupported structured row field: {field_key}",
        )
    if not _has_corrected_value(correction.corrected_value):
        return True, None, _row_correction_rejection(
            correction,
            "Correction value is empty.",
        )

    rows = getattr(bundle.declaration_facts, collection_name)
    row_index = int(match.group("index"))
    if row_index >= len(rows):
        return True, None, _row_correction_rejection(
            correction,
            f"Structured row index is out of range: {row_index}",
        )
    row = rows[row_index]
    previous_raw = getattr(row, attribute_name)
    payload = row.model_dump(mode="python")
    payload[attribute_name] = correction.corrected_value
    try:
        corrected_row = type(row).model_validate(payload)
    except ValidationError as exc:
        return True, None, _row_correction_rejection(
            correction,
            f"Correction value is invalid for {field_key}: {exc.errors()[0]['msg']}",
        )
    rows[row_index] = corrected_row

    first_provenance = corrected_row.source_provenance[0] if corrected_row.source_provenance else None
    source_document = correction.source_document or (
        first_provenance.source_document if first_provenance is not None else ""
    )
    page_range = list(correction.page_range)
    if not page_range and first_provenance is not None and first_provenance.page_number is not None:
        page_range = [first_provenance.page_number]
    previous_value: CustomsMetadataValue = (
        str(previous_raw) if isinstance(previous_raw, Decimal) else previous_raw
    )
    return (
        True,
        ReviewCorrectionAuditRecord(
            field_key=field_key,
            previous_value=previous_value,
            corrected_value=correction.corrected_value,
            reviewer_id=correction.reviewer_id,
            source_document=source_document,
            page_range=page_range,
            correction_id=correction.correction_id,
        ),
        None,
    )


def project_review_corrections(
    bundle: DocumentBundle,
    corrections: Sequence[ReviewFieldCorrection | Mapping[str, object]],
) -> DocumentBundle:
    """Project reviewer corrections without running packet validation.

    This is used when the caller immediately performs one authoritative
    validation pass over a larger reviewed snapshot projection.
    """

    updated_bundle, _, _ = _project_correction_results(bundle, corrections)
    return updated_bundle


def project_review_corrections_with_outcomes(
    bundle: DocumentBundle,
    corrections: Sequence[ReviewFieldCorrection | Mapping[str, object]],
) -> ReviewCorrectionProjection:
    """Project corrections and retain any explicit rejection outcomes.

    Args:
        bundle: Immutable source packet facts to copy before projection.
        corrections: Reviewer correction values to apply to the copied bundle.

    Returns:
        The projected bundle plus deterministic applied and rejected outcomes.
    """

    updated_bundle, applied, rejected = _project_correction_results(bundle, corrections)
    return ReviewCorrectionProjection(
        updated_bundle=updated_bundle,
        applied_corrections=applied,
        rejected_corrections=rejected,
    )


def _project_correction_results(
    bundle: DocumentBundle,
    corrections: Sequence[ReviewFieldCorrection | Mapping[str, object]],
) -> tuple[
    DocumentBundle,
    list[ReviewCorrectionAuditRecord],
    list[ReviewCorrectionRejection],
]:
    """Apply corrections to a copy and return audit outcomes without validation."""

    updated_bundle = bundle.model_copy(deep=True)
    applied: list[ReviewCorrectionAuditRecord] = []
    rejected: list[ReviewCorrectionRejection] = []

    for raw_correction in corrections:
        correction = _as_correction(raw_correction)
        field_key = correction.field_key.strip()
        handled, row_audit, row_rejection = _apply_structured_row_correction(
            updated_bundle,
            correction,
        )
        if handled:
            if row_audit is not None:
                applied.append(row_audit)
            if row_rejection is not None:
                rejected.append(row_rejection)
            continue
        handled, evidence_audit, evidence_rejection = _apply_valuation_evidence_correction(
            updated_bundle,
            correction,
        )
        if handled:
            if evidence_audit is not None:
                applied.append(evidence_audit)
            if evidence_rejection is not None:
                rejected.append(evidence_rejection)
            continue
        target = _SUPPORTED_TARGETS.get(field_key)
        if target is None:
            rejected.append(
                ReviewCorrectionRejection(
                    field_key=correction.field_key,
                    corrected_value=correction.corrected_value,
                    reason=f"Unsupported review correction field key: {correction.field_key}",
                    correction_id=correction.correction_id,
                )
            )
            continue
        if not _has_corrected_value(correction.corrected_value):
            rejected.append(
                ReviewCorrectionRejection(
                    field_key=field_key,
                    corrected_value=correction.corrected_value,
                    reason="Correction value is empty.",
                    correction_id=correction.correction_id,
                )
            )
            continue

        fact_group = getattr(updated_bundle.declaration_facts, target.group_name)
        existing_fact = getattr(fact_group, target.attribute_name)
        previous_value: CustomsMetadataValue = (
            existing_fact.value if isinstance(existing_fact, DeclarationFact) else None
        )
        source_document = correction.source_document or updated_bundle.primary_goods_document or ""

        corrected_fact = _build_corrected_fact(
            field_key=field_key,
            target=target,
            correction=correction,
            source_document=source_document,
        )
        setattr(fact_group, target.attribute_name, corrected_fact)
        _sync_legacy_evidence(updated_bundle, field_key, corrected_fact)
        removed_missing_information = _remove_matching_missing_entries(
            updated_bundle,
            target,
        )
        applied.append(
            ReviewCorrectionAuditRecord(
                field_key=field_key,
                previous_value=previous_value,
                corrected_value=correction.corrected_value,
                reviewer_id=correction.reviewer_id,
                source_document=source_document,
                page_range=list(correction.page_range),
                correction_id=correction.correction_id,
                removed_missing_information=removed_missing_information,
            )
        )
    return updated_bundle, applied, rejected


def _row_correction_rejection(
    correction: ReviewFieldCorrection,
    reason: str,
) -> ReviewCorrectionRejection:
    """Return a consistent rejection for a structured-row correction."""

    return ReviewCorrectionRejection(
        field_key=correction.field_key,
        corrected_value=correction.corrected_value,
        reason=reason,
        correction_id=correction.correction_id,
    )


def _as_correction(
    correction: ReviewFieldCorrection | Mapping[str, object],
) -> ReviewFieldCorrection:
    """Return a correction model from typed or mapping input."""

    if isinstance(correction, ReviewFieldCorrection):
        return correction
    return ReviewFieldCorrection.model_validate(correction)


def _build_corrected_fact(
    *,
    field_key: str,
    target: _CorrectionTarget,
    correction: ReviewFieldCorrection,
    source_document: str,
) -> DeclarationFact:
    """Build a canonical declaration fact from one reviewer correction."""

    return DeclarationFact(
        key=field_key,
        category=target.category,
        value=correction.corrected_value,
        label=target.label,
        confidence=1.0,
        anchors=[
            DeclarationSourceAnchor(
                source_document=source_document,
                source_type="reviewer_correction",
                field_path=field_key,
                excerpt="Reviewer-confirmed correction.",
                page_number=correction.page_range[0] if correction.page_range else None,
                confidence=1.0,
            )
        ],
        material=True,
        requires_confirmation=False,
        value_origin=FieldValueOrigin.REVIEWER,
        verification_status=FieldVerificationVerdict.CONFIRMED,
        notes="Reviewer-confirmed field correction.",
    )


def _apply_package_row_correction(
    bundle: DocumentBundle,
    correction: ReviewFieldCorrection,
) -> tuple[
    bool,
    ReviewCorrectionAuditRecord | None,
    ReviewCorrectionRejection | None,
]:
    """Apply a reviewer value to the exact preserved package row."""

    field_key = correction.field_key.strip()
    match = _PACKAGE_ROW_FIELD_RE.fullmatch(field_key)
    if match is None:
        return False, None, None
    if not _has_corrected_value(correction.corrected_value):
        return True, None, _row_correction_rejection(correction, "Correction value is empty.")

    row_id = match.group("row_id")
    attribute_name = match.group("attribute")
    row_index = next(
        (
            index
            for index, row in enumerate(bundle.declaration_facts.packages.rows)
            if row.row_id == row_id
        ),
        None,
    )
    if row_index is None:
        return True, None, _row_correction_rejection(
            correction,
            f"Package row was not found: {row_id}",
        )

    row = bundle.declaration_facts.packages.rows[row_index]
    previous_raw = getattr(row, attribute_name)
    source_fact = next(iter(row.facts()), None)
    source_document = correction.source_document or (
        source_fact.anchors[0].source_document
        if source_fact is not None and source_fact.anchors
        else bundle.primary_goods_document or ""
    )
    payload = row.model_dump(mode="python")
    if attribute_name == "complete":
        normalized = str(correction.corrected_value).strip().casefold()
        if normalized not in {"true", "false", "1", "0", "yes", "no"}:
            return True, None, _row_correction_rejection(
                correction,
                f"Correction value is invalid for {field_key}: expected true or false",
            )
        payload[attribute_name] = normalized in {"true", "1", "yes"}
    else:
        payload[attribute_name] = _build_corrected_fact(
            field_key=f"package.{attribute_name}",
            target=_CorrectionTarget(
                group_name="packages",
                attribute_name=attribute_name,
                category=DeclarationFactCategory.PACKAGE,
                label=_PACKAGE_ROW_LABELS[attribute_name],
            ),
            correction=correction,
            source_document=source_document,
        ).model_dump(mode="python")
        # Keep this row attached to its own evidence after a reviewer edit.
        # The correction audit records the actor separately from document provenance.
        anchor_fact = previous_raw if isinstance(previous_raw, DeclarationFact) else source_fact
        if anchor_fact is not None and anchor_fact.anchors:
            payload[attribute_name]["anchors"] = [anchor.model_dump(mode="python") for anchor in anchor_fact.anchors]
        payload["complete"] = all(
            payload.get(required) is not None
            for required in (
                "package_count",
                "package_type",
                "net_weight",
                "gross_weight",
            )
        )
    try:
        corrected_row = type(row).model_validate(payload)
    except ValidationError as exc:
        return True, None, _row_correction_rejection(
            correction,
            f"Correction value is invalid for {field_key}: {exc.errors()[0]['msg']}",
        )
    bundle.declaration_facts.packages.rows[row_index] = corrected_row

    previous_value: CustomsMetadataValue = (
        previous_raw.value
        if isinstance(previous_raw, DeclarationFact)
        else previous_raw
    )
    return (
        True,
        ReviewCorrectionAuditRecord(
            field_key=field_key,
            previous_value=previous_value,
            corrected_value=correction.corrected_value,
            reviewer_id=correction.reviewer_id,
            source_document=source_document,
            page_range=list(correction.page_range),
            correction_id=correction.correction_id,
        ),
        None,
    )


_VALUATION_EVIDENCE_FIELDS = {
    "valuation.freight_amount": ("freight_amounts", "Freight amount"),
    "valuation.insurance_amount": ("insurance_amounts", "Insurance amount"),
}


def _apply_valuation_evidence_correction(
    bundle: DocumentBundle,
    correction: ReviewFieldCorrection,
) -> tuple[
    bool,
    ReviewCorrectionAuditRecord | None,
    ReviewCorrectionRejection | None,
]:
    """Apply a reviewer value to freight/insurance valuation evidence."""

    field_key = correction.field_key.strip()
    target = _VALUATION_EVIDENCE_FIELDS.get(field_key)
    if target is None:
        return False, None, None
    if not _has_corrected_value(correction.corrected_value):
        return True, None, _row_correction_rejection(
            correction,
            "Correction value is empty.",
        )
    attribute_name, label = target
    existing = getattr(bundle.valuation_evidence, attribute_name)
    previous_value: CustomsMetadataValue = (
        existing[0].value if existing else None
    )
    source_document = correction.source_document or bundle.primary_goods_document or ""
    fact = _build_corrected_fact(
        field_key=field_key,
        target=_CorrectionTarget(
            group_name="valuation_evidence",
            attribute_name=attribute_name,
            category=DeclarationFactCategory.INVOICE,
            label=label,
        ),
        correction=correction,
        source_document=source_document,
    )
    setattr(bundle.valuation_evidence, attribute_name, [fact.to_evidence_fact()])
    return (
        True,
        ReviewCorrectionAuditRecord(
            field_key=field_key,
            previous_value=previous_value,
            corrected_value=correction.corrected_value,
            reviewer_id=correction.reviewer_id,
            source_document=source_document,
            page_range=list(correction.page_range),
            correction_id=correction.correction_id,
        ),
        None,
    )


def _sync_legacy_evidence(
    bundle: DocumentBundle,
    field_key: str,
    fact: DeclarationFact,
) -> None:
    """Keep legacy evidence containers aligned with corrected canonical facts."""

    if field_key == "invoice.goods_value":
        bundle.valuation_evidence.goods_value = fact.to_evidence_fact()
    elif field_key == "country.origin_country":
        bundle.origin_evidence.claimed_origin = fact.to_evidence_fact()
    elif field_key == "incoterm.code":
        bundle.valuation_evidence.incoterm = fact.to_evidence_fact()
    elif field_key == "incoterm.named_place":
        bundle.valuation_evidence.named_place = fact.to_evidence_fact()


def _remove_matching_missing_entries(
    bundle: DocumentBundle,
    target: _CorrectionTarget,
) -> list[str]:
    """Remove missing-info entries that match a corrected field."""

    removed: list[str] = []
    bundle.missing_information, removed_bundle_entries = _without_aliases(
        bundle.missing_information,
        target.missing_aliases,
    )
    removed.extend(removed_bundle_entries)

    bundle.valuation_evidence.missing_fields, removed_valuation_entries = _without_aliases(
        bundle.valuation_evidence.missing_fields,
        target.missing_aliases,
    )
    removed.extend(removed_valuation_entries)

    bundle.origin_evidence.missing_fields, removed_origin_entries = _without_aliases(
        bundle.origin_evidence.missing_fields,
        target.missing_aliases,
    )
    removed.extend(removed_origin_entries)

    alias_tokens = {_missing_token(alias) for alias in target.missing_aliases}
    retained_warnings = []
    for warning in bundle.declaration_facts.missing_source_warnings:
        if _missing_token(warning.field_key) in alias_tokens:
            removed.append(warning.field_key)
            continue
        retained_warnings.append(warning)
    bundle.declaration_facts.missing_source_warnings = retained_warnings
    return removed


def _without_aliases(
    values: list[str],
    aliases: tuple[str, ...],
) -> tuple[list[str], list[str]]:
    """Split values into retained entries and entries matching aliases."""

    alias_tokens = {_missing_token(alias) for alias in aliases}
    retained: list[str] = []
    removed: list[str] = []
    for value in values:
        if _missing_token(value) in alias_tokens:
            removed.append(value)
            continue
        retained.append(value)
    return retained, removed


def _missing_token(value: str) -> str:
    """Return a punctuation-insensitive missing-field token."""

    return "".join(character for character in value.casefold() if character.isalnum())


def _has_corrected_value(value: CustomsMetadataValue) -> bool:
    """Return whether a correction value can resolve a missing fact."""

    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict)):
        return bool(value)
    return True
