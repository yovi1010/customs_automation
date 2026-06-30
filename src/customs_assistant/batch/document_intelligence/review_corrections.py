"""Apply reviewer-confirmed field corrections to document bundle facts."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pydantic import AliasChoices, BaseModel, Field

from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactCategory,
    DeclarationSourceAnchor,
    DocumentBundle,
)
from customs_assistant.batch.document_intelligence.validation import (
    DocumentValidationEngine,
    DocumentValidationReport,
)
from customs_assistant.core.models import CustomsMetadataValue


@dataclass(frozen=True)
class _CorrectionTarget:
    """Internal mapping from review field key to canonical fact slot."""

    group_name: str
    attribute_name: str
    category: DeclarationFactCategory
    label: str
    missing_aliases: tuple[str, ...]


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

    updated_bundle = bundle.model_copy(deep=True)
    applied: list[ReviewCorrectionAuditRecord] = []
    rejected: list[ReviewCorrectionRejection] = []

    for raw_correction in corrections:
        correction = _as_correction(raw_correction)
        field_key = correction.field_key.strip()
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

    validation_report = DocumentValidationEngine().validate(updated_bundle)
    return ReviewCorrectionResult(
        updated_bundle=updated_bundle,
        applied_corrections=applied,
        rejected_corrections=rejected,
        validation_report=validation_report,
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
        notes="Reviewer-confirmed field correction.",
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
