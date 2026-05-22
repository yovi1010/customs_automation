"""Regulatory change impact monitor for stored product decisions."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from customs_assistant.core.content.models import ContentManifest
    from customs_assistant.core.product_master import (
        ProductClassificationDecision,
        ProductEvidenceAttachment,
        ProductMasterRecord,
        ProductOriginDetermination,
        ProductValuationNote,
    )


class RegulatoryChangeFamily(StrEnum):
    """Source family for a changed regulatory-content artifact."""

    TARIC_MEASURE = "taric_measure"
    NOMENCLATURE = "nomenclature"
    CN_NOTE = "cn_note"
    BTI = "bti"
    ECJ = "ecj"
    ORIGIN_TREATY = "origin_treaty"
    VALUATION_GUIDANCE = "valuation_guidance"
    CONTENT_BUNDLE = "content_bundle"


class RegulatoryChangeStatus(StrEnum):
    """How a source artifact changed between two content snapshots."""

    ADDED = "added"
    REMOVED = "removed"
    CHANGED = "changed"


class RegulatoryImpactSeverity(StrEnum):
    """Reviewer-facing severity for a product decision impact."""

    INFO = "info"
    REVIEW_REQUIRED = "review_required"
    BLOCKING = "blocking"


class RegulatoryDecisionDomain(StrEnum):
    """Decision domain affected by a regulatory-content change."""

    CLASSIFICATION = "classification"
    ORIGIN = "origin"
    VALUATION = "valuation"


class _RegulatoryImpactModel(BaseModel):
    """Base model for immutable regulatory impact contracts."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class RegulatoryContentSnapshot(_RegulatoryImpactModel):
    """Versioned content-state snapshot used by the impact monitor.

    Args:
        corpus_version: Human-readable content bundle version.
        build_timestamp: Timestamp when the content bundle was built.
        source_checksums: Mapping of source artifact keys to SHA-256 checksums.
        row_counts: Optional runtime table row counts for dashboard summaries.

    Returns:
        Validated immutable content snapshot.

    Raises:
        pydantic.ValidationError: If required fields are invalid.
    """

    corpus_version: str
    build_timestamp: datetime
    source_checksums: dict[str, str] = Field(default_factory=dict)
    row_counts: dict[str, int] = Field(default_factory=dict)

    @classmethod
    def from_manifest(cls, manifest: ContentManifest) -> Self:
        """Build a snapshot from a content bundle manifest.

        Args:
            manifest: Runtime content manifest.

        Returns:
            Content snapshot carrying version, timestamp, checksums, and row counts.

        Raises:
            pydantic.ValidationError: If manifest values cannot be validated.
        """

        return cls(
            corpus_version=manifest.corpus_version,
            build_timestamp=manifest.build_timestamp,
            source_checksums=dict(manifest.source_checksums),
            row_counts=dict(manifest.row_counts),
        )


class RegulatoryChangeHint(_RegulatoryImpactModel):
    """Optional source-specific hint that narrows product impact.

    Args:
        source_key: Exact source artifact key the hint applies to. Use ``None``
            to apply to every changed source in the same family.
        family: Regulatory source family override.
        affected_taric_codes: TARIC/CN/HS code prefixes touched by the change.
        affected_agreements: Origin agreement slugs touched by the change.
        affected_origin_countries: Origin-country scopes touched by the change.
        reason: Reviewer-facing reason to use for impacted decisions.
        severity: Severity applied to matching decisions.

    Returns:
        Validated immutable hint.

    Raises:
        pydantic.ValidationError: If identifiers are blank or codes are invalid.
    """

    source_key: str | None = None
    family: RegulatoryChangeFamily | None = None
    affected_taric_codes: tuple[str, ...] = Field(default_factory=tuple)
    affected_agreements: tuple[str, ...] = Field(default_factory=tuple)
    affected_origin_countries: tuple[str, ...] = Field(default_factory=tuple)
    reason: str = ""
    severity: RegulatoryImpactSeverity = RegulatoryImpactSeverity.REVIEW_REQUIRED

    @field_validator("source_key")
    @classmethod
    def _source_key_not_blank(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("source_key must not be blank")
        return stripped

    @field_validator("affected_taric_codes")
    @classmethod
    def _normalise_codes(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _deduplicate_text(_normalise_code(value) for value in values)

    @field_validator("affected_agreements", "affected_origin_countries")
    @classmethod
    def _normalise_text_tuple(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _deduplicate_text(value.strip().lower() for value in values)

    @field_validator("reason")
    @classmethod
    def _strip_reason(cls, value: str) -> str:
        return value.strip()


class RegulatoryContentChange(_RegulatoryImpactModel):
    """One changed source artifact between two content snapshots.

    Args:
        source_key: Source artifact key from the manifest checksum mapping.
        family: Regulatory source family.
        status: Whether the source was added, removed, or changed.
        previous_checksum: Prior source checksum, when present.
        current_checksum: Current source checksum, when present.
        affected_taric_codes: TARIC/CN/HS code prefixes touched by the change.
        affected_agreements: Origin agreement slugs touched by the change.
        affected_origin_countries: Origin-country scopes touched by the change.
        reason: Reviewer-facing explanation.
        severity: Severity applied to matching decisions.

    Returns:
        Validated immutable content-change record.

    Raises:
        pydantic.ValidationError: If required fields are invalid.
    """

    source_key: str
    family: RegulatoryChangeFamily
    status: RegulatoryChangeStatus
    previous_checksum: str | None = None
    current_checksum: str | None = None
    affected_taric_codes: tuple[str, ...] = Field(default_factory=tuple)
    affected_agreements: tuple[str, ...] = Field(default_factory=tuple)
    affected_origin_countries: tuple[str, ...] = Field(default_factory=tuple)
    reason: str
    severity: RegulatoryImpactSeverity = RegulatoryImpactSeverity.REVIEW_REQUIRED

    @field_validator("source_key", "reason")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("regulatory change fields must not be blank")
        return stripped

    @field_validator("affected_taric_codes")
    @classmethod
    def _normalise_codes(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _deduplicate_text(_normalise_code(value) for value in values)

    @field_validator("affected_agreements", "affected_origin_countries")
    @classmethod
    def _normalise_text_tuple(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _deduplicate_text(value.strip().lower() for value in values)


class ProductRegulatoryImpact(_RegulatoryImpactModel):
    """Decision-level product impact from a regulatory-content change.

    Args:
        product_id: Product master identifier.
        sku: Optional product SKU.
        display_name: Product display name.
        decision_id: Impacted decision identifier.
        decision_domain: Product decision domain.
        source_key: Changed content source key.
        family: Changed content source family.
        severity: Reviewer-facing severity.
        reason: Why this product decision is impacted.
        review_fields: Field paths that should be checked by reviewers.
        taric_code: Current TARIC/CN code when the impact is classification scoped.
        trade_agreement: Current origin agreement when the impact is origin scoped.
        previous_content_version: Previous content corpus version.
        current_content_version: Current content corpus version.
        evidence_ids: Product evidence IDs related to the impacted decision.

    Returns:
        Validated immutable product impact.

    Raises:
        pydantic.ValidationError: If required identifiers are invalid.
    """

    product_id: str
    sku: str | None = None
    display_name: str
    decision_id: str
    decision_domain: RegulatoryDecisionDomain
    source_key: str
    family: RegulatoryChangeFamily
    severity: RegulatoryImpactSeverity
    reason: str
    review_fields: tuple[str, ...] = Field(default_factory=tuple)
    taric_code: str | None = None
    trade_agreement: str | None = None
    previous_content_version: str
    current_content_version: str
    evidence_ids: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("product_id", "display_name", "decision_id", "source_key", "reason")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("impact identifiers and reason must not be blank")
        return stripped

    @field_validator("review_fields", "evidence_ids")
    @classmethod
    def _normalise_text_tuple(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _deduplicate_text(value.strip() for value in values)


class RegulatoryImpactReport(_RegulatoryImpactModel):
    """Impact report for content changes evaluated against product decisions.

    Args:
        previous_content_version: Prior content corpus version.
        current_content_version: Current content corpus version.
        evaluated_product_count: Number of products evaluated.
        changes: Changed source artifacts considered by the monitor.
        impacts: Decision-level product impacts.
        generated_at: UTC timestamp when the report was generated.
        summary: Reviewer-facing report summary.

    Returns:
        Validated immutable impact report.

    Raises:
        pydantic.ValidationError: If the report is inconsistent.
    """

    previous_content_version: str
    current_content_version: str
    evaluated_product_count: int = Field(ge=0)
    changes: tuple[RegulatoryContentChange, ...] = Field(default_factory=tuple)
    impacts: tuple[ProductRegulatoryImpact, ...] = Field(default_factory=tuple)
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC).replace(microsecond=0))
    summary: str = ""

    @property
    def impacted_product_ids(self) -> tuple[str, ...]:
        """Return impacted product IDs in stable first-seen order.

        Returns:
            Tuple of impacted product identifiers.
        """

        return _deduplicate_text(impact.product_id for impact in self.impacts)

    @property
    def product_count_requiring_review(self) -> int:
        """Return unique impacted products with review-required or blocking severity.

        Returns:
            Count of products requiring reviewer attention.
        """

        return len(
            {
                impact.product_id
                for impact in self.impacts
                if impact.severity is not RegulatoryImpactSeverity.INFO
            }
        )

    @property
    def impacts_by_domain(self) -> dict[RegulatoryDecisionDomain, int]:
        """Return impact counts grouped by decision domain.

        Returns:
            Dictionary of decision domain to impact count.
        """

        counts: dict[RegulatoryDecisionDomain, int] = defaultdict(int)
        for impact in self.impacts:
            counts[impact.decision_domain] += 1
        return dict(counts)

    @model_validator(mode="after")
    def _default_summary(self) -> Self:
        if self.summary:
            return self
        review_count = self.product_count_requiring_review
        object.__setattr__(
            self,
            "summary",
            (
                f"{len(self.changes)} regulatory content change(s) evaluated across "
                f"{self.evaluated_product_count} product(s); {review_count} product(s) "
                "require re-review."
            ),
        )
        return self


def compare_content_snapshots(
    previous: ContentManifest | RegulatoryContentSnapshot,
    current: ContentManifest | RegulatoryContentSnapshot,
    *,
    change_hints: Sequence[RegulatoryChangeHint] | None = None,
) -> tuple[RegulatoryContentChange, ...]:
    """Compare two content snapshots and return changed source artifacts.

    Args:
        previous: Previous content manifest or snapshot.
        current: Current content manifest or snapshot.
        change_hints: Optional affected-code/agreement hints from ingestion diffs.

    Returns:
        Tuple of changed source artifacts ordered by source key.

    Raises:
        pydantic.ValidationError: If generated change records are invalid.
    """

    previous_snapshot = _coerce_snapshot(previous)
    current_snapshot = _coerce_snapshot(current)
    hints = tuple(change_hints or ())
    changes: list[RegulatoryContentChange] = []
    for source_key in sorted(
        {*previous_snapshot.source_checksums.keys(), *current_snapshot.source_checksums.keys()}
    ):
        previous_checksum = previous_snapshot.source_checksums.get(source_key)
        current_checksum = current_snapshot.source_checksums.get(source_key)
        if previous_checksum == current_checksum:
            continue
        family = _family_for_source(source_key)
        matching_hints = _matching_hints(source_key, family, hints)
        resolved_family = _resolved_family(family, matching_hints)
        status = _change_status(previous_checksum, current_checksum)
        changes.append(
            RegulatoryContentChange(
                source_key=source_key,
                family=resolved_family,
                status=status,
                previous_checksum=previous_checksum,
                current_checksum=current_checksum,
                affected_taric_codes=_collect_hint_values(
                    hint.affected_taric_codes for hint in matching_hints
                )
                or _codes_from_text(source_key),
                affected_agreements=_collect_hint_values(
                    hint.affected_agreements for hint in matching_hints
                ),
                affected_origin_countries=_collect_hint_values(
                    hint.affected_origin_countries for hint in matching_hints
                ),
                reason=_change_reason(source_key, resolved_family, status, matching_hints),
                severity=_resolved_severity(matching_hints),
            )
        )
    return tuple(changes)


def build_regulatory_change_impact_report(
    *,
    products: Iterable[ProductMasterRecord],
    previous: ContentManifest | RegulatoryContentSnapshot,
    current: ContentManifest | RegulatoryContentSnapshot,
    change_hints: Sequence[RegulatoryChangeHint] | None = None,
    reference_date: date | None = None,
) -> RegulatoryImpactReport:
    """Compare content changes against product-master decisions.

    Args:
        products: Stored product master records to evaluate.
        previous: Previous content manifest or snapshot.
        current: Current content manifest or snapshot.
        change_hints: Optional diff hints that narrow changed sources to codes
            or agreements.
        reference_date: Optional product decision validity date.

    Returns:
        Impact report with source changes, decision impacts, and summary.

    Raises:
        pydantic.ValidationError: If generated impact records are invalid.
    """

    previous_snapshot = _coerce_snapshot(previous)
    current_snapshot = _coerce_snapshot(current)
    product_list = list(products)
    changes = compare_content_snapshots(
        previous_snapshot,
        current_snapshot,
        change_hints=change_hints,
    )
    impacts = [
        impact
        for product in product_list
        for change in changes
        for impact in _product_impacts(
            product,
            change,
            previous_content_version=previous_snapshot.corpus_version,
            current_content_version=current_snapshot.corpus_version,
            reference_date=reference_date,
        )
    ]
    return RegulatoryImpactReport(
        previous_content_version=previous_snapshot.corpus_version,
        current_content_version=current_snapshot.corpus_version,
        evaluated_product_count=len(product_list),
        changes=changes,
        impacts=tuple(impacts),
    )


def _coerce_snapshot(value: ContentManifest | RegulatoryContentSnapshot) -> RegulatoryContentSnapshot:
    if isinstance(value, RegulatoryContentSnapshot):
        return value
    return RegulatoryContentSnapshot.from_manifest(value)


def _change_status(
    previous_checksum: str | None,
    current_checksum: str | None,
) -> RegulatoryChangeStatus:
    if previous_checksum is None:
        return RegulatoryChangeStatus.ADDED
    if current_checksum is None:
        return RegulatoryChangeStatus.REMOVED
    return RegulatoryChangeStatus.CHANGED


def _family_for_source(source_key: str) -> RegulatoryChangeFamily:
    key = source_key.lower()
    if "bti" in key:
        return RegulatoryChangeFamily.BTI
    if "ecj" in key or "court" in key:
        return RegulatoryChangeFamily.ECJ
    if "cn_note" in key or "cn-note" in key or "explanatory" in key:
        return RegulatoryChangeFamily.CN_NOTE
    if "origin" in key or "treaty" in key or "agreement" in key or "psr" in key:
        return RegulatoryChangeFamily.ORIGIN_TREATY
    if "ucc" in key or "valuation" in key or "incoterm" in key:
        return RegulatoryChangeFamily.VALUATION_GUIDANCE
    if "nomenclature" in key or "goods_tree" in key or "goods-nomenclature" in key:
        return RegulatoryChangeFamily.NOMENCLATURE
    if "taric" in key or "measure" in key or "official_measures" in key:
        return RegulatoryChangeFamily.TARIC_MEASURE
    return RegulatoryChangeFamily.CONTENT_BUNDLE


def _matching_hints(
    source_key: str,
    family: RegulatoryChangeFamily,
    hints: Sequence[RegulatoryChangeHint],
) -> tuple[RegulatoryChangeHint, ...]:
    return tuple(
        hint
        for hint in hints
        if (hint.source_key is None or hint.source_key == source_key)
        and (hint.family is None or hint.family is family)
    )


def _resolved_family(
    default: RegulatoryChangeFamily,
    hints: Sequence[RegulatoryChangeHint],
) -> RegulatoryChangeFamily:
    for hint in hints:
        if hint.family is not None:
            return hint.family
    return default


def _resolved_severity(
    hints: Sequence[RegulatoryChangeHint],
) -> RegulatoryImpactSeverity:
    if any(hint.severity is RegulatoryImpactSeverity.BLOCKING for hint in hints):
        return RegulatoryImpactSeverity.BLOCKING
    if any(hint.severity is RegulatoryImpactSeverity.REVIEW_REQUIRED for hint in hints):
        return RegulatoryImpactSeverity.REVIEW_REQUIRED
    if hints:
        return RegulatoryImpactSeverity.INFO
    return RegulatoryImpactSeverity.REVIEW_REQUIRED


def _change_reason(
    source_key: str,
    family: RegulatoryChangeFamily,
    status: RegulatoryChangeStatus,
    hints: Sequence[RegulatoryChangeHint],
) -> str:
    for hint in hints:
        if hint.reason:
            return hint.reason
    family_label = family.value.replace("_", " ")
    return f"{family_label} source {source_key} was {status.value}."


def _collect_hint_values(values: Iterable[Iterable[str]]) -> tuple[str, ...]:
    return _deduplicate_text(value for group in values for value in group)


def _product_impacts(
    product: ProductMasterRecord,
    change: RegulatoryContentChange,
    *,
    previous_content_version: str,
    current_content_version: str,
    reference_date: date | None,
) -> tuple[ProductRegulatoryImpact, ...]:
    impacts: list[ProductRegulatoryImpact] = []
    classification = product.current_classification(reference_date)
    if classification is not None and _classification_impacted(product, classification, change):
        impacts.append(
            _classification_impact(
                product,
                classification,
                change,
                previous_content_version=previous_content_version,
                current_content_version=current_content_version,
            )
        )

    origin = product.current_origin(reference_date)
    if origin is not None and _origin_impacted(origin, change):
        impacts.append(
            _origin_impact(
                product,
                origin,
                change,
                previous_content_version=previous_content_version,
                current_content_version=current_content_version,
            )
        )

    valuation = product.current_valuation_note(reference_date)
    if valuation is not None and _valuation_impacted(change):
        impacts.append(
            _valuation_impact(
                product,
                valuation,
                change,
                previous_content_version=previous_content_version,
                current_content_version=current_content_version,
            )
        )
    return tuple(impacts)


def _classification_impacted(
    product: ProductMasterRecord,
    decision: ProductClassificationDecision,
    change: RegulatoryContentChange,
) -> bool:
    if change.family not in {
        RegulatoryChangeFamily.TARIC_MEASURE,
        RegulatoryChangeFamily.NOMENCLATURE,
        RegulatoryChangeFamily.CN_NOTE,
        RegulatoryChangeFamily.BTI,
        RegulatoryChangeFamily.ECJ,
        RegulatoryChangeFamily.CONTENT_BUNDLE,
    }:
        return False
    code = _normalise_code(decision.taric_code)
    affected_codes = change.affected_taric_codes or _codes_from_text(change.source_key)
    if affected_codes:
        return any(_code_matches(code, affected_code) for affected_code in affected_codes)
    if change.family in {RegulatoryChangeFamily.BTI, RegulatoryChangeFamily.ECJ}:
        return _has_evidence_family(product, decision.decision_id, change.family)
    return True


def _origin_impacted(
    decision: ProductOriginDetermination,
    change: RegulatoryContentChange,
) -> bool:
    if change.family is not RegulatoryChangeFamily.ORIGIN_TREATY:
        return False
    agreement = (decision.trade_agreement or "").strip().lower()
    country = (decision.country_of_origin or "").strip().lower()
    if change.affected_agreements and agreement not in change.affected_agreements:
        return False
    if change.affected_origin_countries and country not in change.affected_origin_countries:
        return False
    if agreement and agreement in change.source_key.lower():
        return True
    return not change.affected_agreements or bool(agreement)


def _valuation_impacted(change: RegulatoryContentChange) -> bool:
    return change.family is RegulatoryChangeFamily.VALUATION_GUIDANCE


def _classification_impact(
    product: ProductMasterRecord,
    decision: ProductClassificationDecision,
    change: RegulatoryContentChange,
    *,
    previous_content_version: str,
    current_content_version: str,
) -> ProductRegulatoryImpact:
    review_fields = {
        RegulatoryChangeFamily.TARIC_MEASURE: (
            "classification.taric_code",
            "taric.measures",
            "duty.rate",
            "regulatory.review",
        ),
        RegulatoryChangeFamily.NOMENCLATURE: (
            "classification.taric_code",
            "classification.declarability",
            "classification.legal_basis",
        ),
        RegulatoryChangeFamily.CN_NOTE: (
            "classification.legal_notes",
            "classification.reasoning",
        ),
        RegulatoryChangeFamily.BTI: (
            "classification.bti_precedent",
            "classification.reasoning",
        ),
        RegulatoryChangeFamily.ECJ: (
            "classification.ecj_precedent",
            "classification.reasoning",
        ),
        RegulatoryChangeFamily.CONTENT_BUNDLE: (
            "classification.content_version",
            "classification.reasoning",
        ),
    }.get(change.family, ("classification.review",))
    return ProductRegulatoryImpact(
        product_id=product.product_id,
        sku=product.sku,
        display_name=product.display_name,
        decision_id=decision.decision_id,
        decision_domain=RegulatoryDecisionDomain.CLASSIFICATION,
        source_key=change.source_key,
        family=change.family,
        severity=change.severity,
        reason=change.reason,
        review_fields=review_fields,
        taric_code=decision.taric_code,
        previous_content_version=previous_content_version,
        current_content_version=current_content_version,
        evidence_ids=tuple(decision.evidence_ids),
    )


def _origin_impact(
    product: ProductMasterRecord,
    decision: ProductOriginDetermination,
    change: RegulatoryContentChange,
    *,
    previous_content_version: str,
    current_content_version: str,
) -> ProductRegulatoryImpact:
    return ProductRegulatoryImpact(
        product_id=product.product_id,
        sku=product.sku,
        display_name=product.display_name,
        decision_id=decision.decision_id,
        decision_domain=RegulatoryDecisionDomain.ORIGIN,
        source_key=change.source_key,
        family=change.family,
        severity=change.severity,
        reason=change.reason,
        review_fields=(
            "origin.trade_agreement",
            "origin.product_specific_rule",
            "origin.proof",
            "origin.direct_transport",
        ),
        trade_agreement=decision.trade_agreement,
        previous_content_version=previous_content_version,
        current_content_version=current_content_version,
        evidence_ids=tuple(decision.evidence_ids),
    )


def _valuation_impact(
    product: ProductMasterRecord,
    decision: ProductValuationNote,
    change: RegulatoryContentChange,
    *,
    previous_content_version: str,
    current_content_version: str,
) -> ProductRegulatoryImpact:
    return ProductRegulatoryImpact(
        product_id=product.product_id,
        sku=product.sku,
        display_name=product.display_name,
        decision_id=decision.decision_id,
        decision_domain=RegulatoryDecisionDomain.VALUATION,
        source_key=change.source_key,
        family=change.family,
        severity=change.severity,
        reason=change.reason,
        review_fields=(
            "valuation.method",
            "valuation.adjustments",
            "valuation.legal_basis",
        ),
        previous_content_version=previous_content_version,
        current_content_version=current_content_version,
        evidence_ids=tuple(decision.evidence_ids),
    )


def _has_evidence_family(
    product: ProductMasterRecord,
    decision_id: str,
    family: RegulatoryChangeFamily,
) -> bool:
    expected = "bti" if family is RegulatoryChangeFamily.BTI else "ecj"
    return any(_evidence_supports_decision(attachment, expected, decision_id) for attachment in product.evidence_attachments)


def _evidence_supports_decision(
    attachment: ProductEvidenceAttachment,
    evidence_type: str,
    decision_id: str,
) -> bool:
    return attachment.evidence_type == evidence_type and (
        not attachment.linked_decision_ids or decision_id in attachment.linked_decision_ids
    )


def _code_matches(product_code: str, changed_code: str) -> bool:
    if not product_code or not changed_code:
        return False
    return product_code.startswith(changed_code) or changed_code.startswith(product_code)


def _normalise_code(value: str) -> str:
    return "".join(character for character in value if character.isdigit())


def _codes_from_text(value: str) -> tuple[str, ...]:
    return _deduplicate_text(
        match.group(0)
        for match in re.finditer(r"(?<!\d)\d{2,10}(?!\d)", value)
        if len(match.group(0)) in {2, 4, 6, 8, 10}
    )


def _deduplicate_text(values: Iterable[str]) -> tuple[str, ...]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        stripped = value.strip()
        if not stripped or stripped in seen:
            continue
        result.append(stripped)
        seen.add(stripped)
    return tuple(result)
