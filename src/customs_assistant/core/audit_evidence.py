"""Reusable audit evidence pack contracts.

The models in this module provide a shared, immutable evidence packet that can
be produced by chat, batch, product-master, or declaration workflows without
calling external services.  Domain modules populate these contracts with facts,
source excerpts, decision reasoning, reviewer approvals, and lineage IDs.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Literal, Self, TypeAlias

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from customs_assistant.core.approval import ApprovalDecision
    from customs_assistant.core.models import (
        ClassificationResult,
        OriginResult,
        TaricMeasureRisk,
        ValuationResult,
    )

AuditSourceType: TypeAlias = Literal[
    "user_document",
    "ocr",
    "taric",
    "bti",
    "ecj",
    "agreement",
    "ucc",
    "review_note",
    "product_master",
    "model_output",
    "system",
    "other",
]
AuditLineageDomain: TypeAlias = Literal[
    "classification",
    "origin",
    "valuation",
    "taric_measure",
    "review",
    "product",
    "declaration",
    "source",
    "batch",
    "other",
]
AuditLegalWeight: TypeAlias = Literal[
    "binding_law",
    "binding_user_bti",
    "persuasive_precedent",
    "document_evidence",
    "llm_inferred",
    "unknown",
]
AuditFactValue: TypeAlias = str | int | float | Decimal | bool | None
AuditConfidence: TypeAlias = Literal["high", "medium", "low"]
AuditOriginCheckStatus: TypeAlias = Literal[
    "passed",
    "failed",
    "not_applicable",
    "needs_review",
    "missing_evidence",
]
AuditValuationMethodCode: TypeAlias = Literal["A", "B", "C", "D", "E", "F"]

AUDIT_EVIDENCE_PACK_SCHEMA_VERSION = "SPR-035.audit_evidence_pack.v1"


def _utc_now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


class _AuditModel(BaseModel):
    """Base configuration for immutable audit contracts."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class AuditEvidenceProvenance(_AuditModel):
    """Precise location of an evidence source used in an audit pack.

    Args:
        provenance_id: Stable provenance identifier.
        source_type: Source family such as OCR, TARIC, agreement, or review note.
        source_reference: File name, URL, content key, or record reference.
        page_number: One-based page number when available.
        line_number: One-based line number when available.
        table_id: OCR or extraction table identifier when available.
        checksum_sha256: SHA-256 checksum of the source artifact when available.
        captured_at: UTC timestamp when this provenance pointer was captured.

    Returns:
        A validated immutable provenance pointer.

    Raises:
        pydantic.ValidationError: If identifiers are blank or numeric bounds fail.
    """

    provenance_id: str
    source_type: AuditSourceType
    source_reference: str
    page_number: int | None = Field(default=None, ge=1)
    line_number: int | None = Field(default=None, ge=1)
    table_id: str | None = None
    checksum_sha256: str | None = Field(default=None, pattern=r"^[a-fA-F0-9]{64}$")
    captured_at: datetime | None = None

    @field_validator("provenance_id", "source_reference")
    @classmethod
    def _required_text_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("audit provenance identifiers and references must not be blank")
        return stripped


class AuditSourceExcerpt(_AuditModel):
    """Short source excerpt included in a reusable audit pack.

    Args:
        excerpt_id: Stable source excerpt identifier.
        source_type: Source family such as BTI, ECJ, TARIC, agreement, or invoice OCR.
        title: Human-readable source title.
        citation: Article, rule, document reference, or other citation anchor.
        excerpt: Short source text used to support a fact or decision.
        url_or_path: Official URL or immutable storage pointer when available.
        effective_date: Effective date or validity range text when available.
        legal_weight: Authority band for the source excerpt.
        corpus_version: Version of the corpus or source bundle used for retrieval.
        retrieved_at: UTC timestamp when the excerpt was retrieved or captured.
        provenance: Precise source locations for the excerpt.
        supports: Fact, decision, measure, or lineage IDs supported by this excerpt.
        confidence: Retrieval or extraction confidence from 0.0 to 1.0.

    Returns:
        A validated source excerpt.

    Raises:
        pydantic.ValidationError: If identifiers are blank or confidence is out of range.
    """

    excerpt_id: str
    source_type: AuditSourceType
    title: str
    citation: str = ""
    excerpt: str
    url_or_path: str | None = None
    effective_date: str | None = None
    legal_weight: AuditLegalWeight = "unknown"
    corpus_version: str | None = None
    retrieved_at: datetime | None = None
    provenance: tuple[AuditEvidenceProvenance, ...] = Field(default_factory=tuple)
    supports: tuple[str, ...] = Field(default_factory=tuple)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)

    @model_validator(mode="before")
    @classmethod
    def _derive_legal_weight(cls, data: object) -> object:
        """Derive a legal-weight band from source type when omitted."""

        if not isinstance(data, dict):
            return data
        if data.get("legal_weight") not in {None, "", "unknown"}:
            return data
        source_type = data.get("source_type")
        if not isinstance(source_type, str):
            return data
        updated = dict(data)
        updated["legal_weight"] = _legal_weight_for_source_type(source_type)
        return updated

    @field_validator("excerpt_id", "title", "excerpt")
    @classmethod
    def _required_text_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("audit source excerpt fields must not be blank")
        return stripped

    @field_validator("supports")
    @classmethod
    def _normalise_support_ids(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _deduplicate_text(values)


class AuditProductFact(_AuditModel):
    """Material product or declaration fact preserved for audit reuse.

    Args:
        fact_id: Stable fact identifier.
        key: Stable field path, such as goods.description or valuation.incoterm.
        label: Reviewer-facing label.
        value: Scalar fact value.
        unit: Unit of measure or currency when applicable.
        confidence: Extraction or reviewer confidence from 0.0 to 1.0.
        material: Whether the fact affects classification, origin, valuation, or measures.
        source_excerpt_ids: Source excerpts supporting the fact.
        provenance_ids: Provenance pointers supporting the fact.
        notes: Reviewer-facing context.

    Returns:
        A validated product fact.

    Raises:
        pydantic.ValidationError: If identifiers are blank or confidence is invalid.
    """

    fact_id: str
    key: str
    label: str = ""
    value: AuditFactValue
    unit: str | None = None
    confidence: float = Field(default=0.75, ge=0.0, le=1.0)
    material: bool = False
    source_excerpt_ids: tuple[str, ...] = Field(default_factory=tuple)
    provenance_ids: tuple[str, ...] = Field(default_factory=tuple)
    notes: str = ""

    @field_validator("fact_id", "key")
    @classmethod
    def _required_text_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("audit product fact identifiers and keys must not be blank")
        return stripped

    @field_validator("source_excerpt_ids", "provenance_ids")
    @classmethod
    def _normalise_reference_ids(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _deduplicate_text(values)


class AuditAlternativeClassification(_AuditModel):
    """Alternative classification considered and rejected.

    Args:
        code: TARIC, CN, or HS code that was considered.
        description: Candidate code description.
        reason_rejected: Reviewer-facing rejection rationale.

    Returns:
        A validated alternative classification.

    Raises:
        pydantic.ValidationError: If required text fields are blank.
    """

    code: str
    description: str
    reason_rejected: str

    @field_validator("code", "description", "reason_rejected")
    @classmethod
    def _required_text_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("alternative classification fields must not be blank")
        return stripped


class AuditClassificationReasoning(_AuditModel):
    """Classification decision reasoning retained in an audit pack.

    Args:
        decision_id: Stable classification decision ID.
        taric_code: Selected TARIC, CN, or HS code.
        description: Selected code description.
        confidence: Classification confidence.
        reasoning: Step-by-step classification rationale.
        legal_basis: Legal notes, GIRs, BTI, or ECJ references used.
        alternatives: Alternative classifications considered and rejected.
        source_excerpt_ids: Source excerpts supporting the classification.
        unresolved_warnings: Warnings still open when the decision was produced.

    Returns:
        A validated classification reasoning section.

    Raises:
        pydantic.ValidationError: If identifiers are blank or TARIC code format is invalid.
    """

    decision_id: str
    taric_code: str = Field(pattern=r"^\d{4,10}$")
    description: str
    confidence: AuditConfidence
    reasoning: str
    legal_basis: tuple[str, ...] = Field(default_factory=tuple)
    alternatives: tuple[AuditAlternativeClassification, ...] = Field(default_factory=tuple)
    source_excerpt_ids: tuple[str, ...] = Field(default_factory=tuple)
    unresolved_warnings: tuple[str, ...] = Field(default_factory=tuple)

    @classmethod
    def from_result(
        cls,
        result: ClassificationResult,
        *,
        source_excerpt_ids: Sequence[str] = (),
    ) -> Self:
        """Create an audit classification section from a core result model.

        Args:
            result: Existing classification result carrying decision lineage.
            source_excerpt_ids: Source excerpts supporting the classification.

        Returns:
            Classification audit section.

        Raises:
            ValueError: If the result does not carry a decision ID.
            pydantic.ValidationError: If the result values fail audit validation.
        """

        if not result.decision_id.strip():
            raise ValueError("classification decision_id is required for audit evidence packs")
        return cls(
            decision_id=result.decision_id,
            taric_code=result.taric_code,
            description=result.description,
            confidence=result.confidence,
            reasoning=result.reasoning,
            legal_basis=tuple(result.legal_notes_used),
            alternatives=tuple(
                AuditAlternativeClassification(
                    code=alternative.code,
                    description=alternative.description,
                    reason_rejected=alternative.reason_rejected,
                )
                for alternative in result.alternatives
            ),
            source_excerpt_ids=tuple(source_excerpt_ids),
            unresolved_warnings=tuple(_classification_unresolved_warnings(result)),
        )

    @field_validator("decision_id", "description", "reasoning")
    @classmethod
    def _required_text_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("classification audit fields must not be blank")
        return stripped

    @field_validator("legal_basis", "source_excerpt_ids", "unresolved_warnings")
    @classmethod
    def _normalise_text_tuple(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _deduplicate_text(values)


class AuditOriginQualificationCheck(_AuditModel):
    """Single preferential-origin qualification check.

    Args:
        check_id: Stable check identifier.
        label: Reviewer-facing check label.
        status: Result of this origin check.
        criterion: Rule, criterion, or data requirement being checked.
        outcome: Reviewer-facing outcome explanation.
        source_excerpt_ids: Source excerpts supporting the check.
        evidence_fact_ids: Product facts supporting the check.

    Returns:
        A validated origin qualification check.

    Raises:
        pydantic.ValidationError: If required text fields are blank.
    """

    check_id: str
    label: str
    status: AuditOriginCheckStatus = "needs_review"
    criterion: str = ""
    outcome: str = ""
    source_excerpt_ids: tuple[str, ...] = Field(default_factory=tuple)
    evidence_fact_ids: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("check_id", "label")
    @classmethod
    def _required_text_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("origin qualification check identifiers and labels must not be blank")
        return stripped

    @field_validator("source_excerpt_ids", "evidence_fact_ids")
    @classmethod
    def _normalise_reference_ids(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _deduplicate_text(values)


class AuditOriginQualification(_AuditModel):
    """Origin qualification evidence and checks retained in an audit pack.

    Args:
        decision_id: Stable origin decision ID.
        hs_code: HS, CN, or TARIC code assessed.
        agreement: Preferential agreement or origin regime assessed.
        status: Origin assessment status.
        explanation: Reviewer-facing origin conclusion.
        country_of_origin: Claimed or determined country of origin.
        target_market: Import or export market for the determination.
        checks: Structured qualification checks.
        missing_information: Missing data needed before reliance.
        proof_references: Proof-of-origin or supplier declaration references.
        source_excerpt_ids: Source excerpts supporting the conclusion.
        unresolved_warnings: Warnings still open when the decision was produced.

    Returns:
        A validated origin qualification section.

    Raises:
        pydantic.ValidationError: If identifiers are blank or source references are invalid.
    """

    decision_id: str
    hs_code: str = Field(pattern=r"^\d{4,10}$")
    agreement: str
    status: Literal[
        "requires_more_info",
        "likely_qualifies",
        "likely_does_not_qualify",
        "qualifies",
        "does_not_qualify",
        "not_applicable",
        "needs_review",
    ] = "needs_review"
    explanation: str
    country_of_origin: str | None = None
    target_market: str | None = None
    checks: tuple[AuditOriginQualificationCheck, ...] = Field(default_factory=tuple)
    missing_information: tuple[str, ...] = Field(default_factory=tuple)
    proof_references: tuple[str, ...] = Field(default_factory=tuple)
    source_excerpt_ids: tuple[str, ...] = Field(default_factory=tuple)
    unresolved_warnings: tuple[str, ...] = Field(default_factory=tuple)

    @classmethod
    def from_result(
        cls,
        result: OriginResult,
        *,
        country_of_origin: str | None = None,
        target_market: str | None = None,
        proof_references: Sequence[str] = (),
        source_excerpt_ids: Sequence[str] = (),
    ) -> Self:
        """Create an audit origin section from a core origin result.

        Args:
            result: Existing origin result carrying decision lineage.
            country_of_origin: Optional country from product or declaration context.
            target_market: Optional market from product or declaration context.
            proof_references: Proof references supporting the result.
            source_excerpt_ids: Source excerpts supporting the result.

        Returns:
            Origin audit section.

        Raises:
            ValueError: If the result does not carry a decision ID.
            pydantic.ValidationError: If the result values fail audit validation.
        """

        if not result.decision_id.strip():
            raise ValueError("origin decision_id is required for audit evidence packs")
        check_status = _origin_status_to_check_status(result.status)
        checks = tuple(
            AuditOriginQualificationCheck(
                check_id=f"origin:{key}",
                label=key.replace("_", " ").title(),
                status=check_status,
                criterion=key,
                outcome=str(value),
                source_excerpt_ids=tuple(source_excerpt_ids),
            )
            for key, value in result.analysis_steps.items()
            if str(value).strip()
        )
        return cls(
            decision_id=result.decision_id,
            hs_code=result.hs_code,
            agreement=result.agreement,
            status=result.status,
            explanation=result.explanation,
            country_of_origin=country_of_origin,
            target_market=target_market,
            checks=checks,
            missing_information=tuple(result.missing_information),
            proof_references=tuple(proof_references),
            source_excerpt_ids=tuple(source_excerpt_ids),
            unresolved_warnings=tuple(result.warnings),
        )

    @field_validator("decision_id", "agreement", "explanation")
    @classmethod
    def _required_text_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("origin audit fields must not be blank")
        return stripped

    @field_validator("missing_information", "proof_references", "source_excerpt_ids", "unresolved_warnings")
    @classmethod
    def _normalise_text_tuple(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _deduplicate_text(values)


class AuditValuationAdjustment(_AuditModel):
    """Valuation calculation adjustment retained for audit.

    Args:
        adjustment_id: Stable adjustment identifier.
        label: Reviewer-facing adjustment label.
        category: Adjustment category.
        amount: Adjustment amount in ``currency``.
        currency: Currency of ``amount``.
        eur_amount: EUR amount when converted.
        source_excerpt_ids: Source excerpts supporting the adjustment.
        notes: Reviewer-facing explanation.

    Returns:
        A validated valuation adjustment.

    Raises:
        pydantic.ValidationError: If identifiers are blank.
    """

    adjustment_id: str
    label: str
    category: Literal["base", "addition", "deduction", "subtotal", "conversion", "duty"]
    amount: Decimal | None = None
    currency: str | None = None
    eur_amount: Decimal | None = None
    source_excerpt_ids: tuple[str, ...] = Field(default_factory=tuple)
    notes: str = ""

    @field_validator("adjustment_id", "label")
    @classmethod
    def _required_text_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("valuation adjustment identifiers and labels must not be blank")
        return stripped

    @field_validator("source_excerpt_ids")
    @classmethod
    def _normalise_source_ids(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _deduplicate_text(values)


class AuditValuationMethod(_AuditModel):
    """Valuation method and calculation basis retained in an audit pack.

    Args:
        decision_id: Stable valuation decision ID.
        method_code: UCC method code A through F when known.
        method_name: Human-readable valuation method.
        article: UCC legal basis.
        customs_value: Final customs value.
        currency: Currency of the valuation result.
        transaction_value: Transaction value before additions or deductions.
        fallback_reason: Reason earlier methods were unavailable.
        exchange_rate_used: Exchange rate applied when currency conversion occurred.
        duty_rate: Duty rate applied when available.
        duty_amount: Duty amount calculated when available.
        adjustments: Valuation calculation steps and adjustments.
        source_excerpt_ids: Source excerpts supporting the valuation.
        unresolved_warnings: Warnings still open when the decision was produced.

    Returns:
        A validated valuation method section.

    Raises:
        pydantic.ValidationError: If identifiers are blank.
    """

    decision_id: str
    method_code: AuditValuationMethodCode | None = None
    method_name: str
    article: str = "UCC Article 70"
    customs_value: Decimal
    currency: str
    transaction_value: Decimal | None = None
    fallback_reason: str | None = None
    exchange_rate_used: Decimal | None = None
    duty_rate: Decimal | None = None
    duty_amount: Decimal | None = None
    adjustments: tuple[AuditValuationAdjustment, ...] = Field(default_factory=tuple)
    source_excerpt_ids: tuple[str, ...] = Field(default_factory=tuple)
    unresolved_warnings: tuple[str, ...] = Field(default_factory=tuple)

    @classmethod
    def from_result(
        cls,
        result: ValuationResult,
        *,
        source_excerpt_ids: Sequence[str] = (),
    ) -> Self:
        """Create an audit valuation section from a core valuation result.

        Args:
            result: Existing valuation result carrying decision lineage.
            source_excerpt_ids: Source excerpts supporting the valuation.

        Returns:
            Valuation audit section.

        Raises:
            ValueError: If the result does not carry a decision ID.
            pydantic.ValidationError: If the result values fail audit validation.
        """

        if not result.decision_id.strip():
            raise ValueError("valuation decision_id is required for audit evidence packs")
        return cls(
            decision_id=result.decision_id,
            method_code=_valuation_method_code(result.valuation_method),
            method_name=result.valuation_method,
            article=_valuation_article(result.valuation_method),
            customs_value=result.customs_value,
            currency=result.currency,
            transaction_value=result.transaction_value,
            fallback_reason=result.fallback_reason,
            exchange_rate_used=result.exchange_rate_used,
            duty_rate=result.duty_rate,
            duty_amount=result.duty_amount,
            adjustments=_valuation_adjustments_from_result(result, source_excerpt_ids),
            source_excerpt_ids=tuple(source_excerpt_ids),
            unresolved_warnings=tuple(_valuation_unresolved_warnings(result)),
        )

    @field_validator("decision_id", "method_name", "currency", "article")
    @classmethod
    def _required_text_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("valuation audit fields must not be blank")
        return stripped

    @field_validator("source_excerpt_ids", "unresolved_warnings")
    @classmethod
    def _normalise_source_ids(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _deduplicate_text(values)


class AuditTaricMeasureEvidence(_AuditModel):
    """TARIC measure evidence retained for declaration audit.

    Args:
        measure_id: Stable measure evidence identifier.
        label: Human-readable measure label.
        taric_code: TARIC, CN, or HS code covered by the measure.
        measure_type_id: TARIC measure type ID when known.
        risk_category: Risk bucket such as ADD/CVD, quota, restriction, or proof.
        severity: Review severity.
        origin_country: Country/geographical area scope.
        valid_from: First date on which the measure applies.
        valid_to: Last date on which the measure applies.
        duty_expression: Raw TARIC duty expression.
        regulation_id: Regulation identifier.
        regulation_oj_ref: Official Journal reference.
        source_url: Official source URL.
        additional_code: Additional TARIC code when applicable.
        quota_order_number: Quota order number when applicable.
        document_code: TARIC document certificate code when applicable.
        review_fields: Stable fields reviewers should inspect.
        source_excerpt_ids: Source excerpts supporting the measure.

    Returns:
        A validated TARIC measure evidence row.

    Raises:
        pydantic.ValidationError: If identifiers are blank.
    """

    measure_id: str
    label: str
    taric_code: str | None = Field(default=None, pattern=r"^\d{4,10}$")
    measure_type_id: int | None = None
    risk_category: str = "other"
    severity: str = "warning"
    origin_country: str | None = None
    valid_from: date | str | None = None
    valid_to: date | str | None = None
    duty_expression: str | None = None
    regulation_id: str | None = None
    regulation_oj_ref: str | None = None
    source_url: str | None = None
    additional_code: str | None = None
    quota_order_number: str | None = None
    document_code: str | None = None
    review_fields: tuple[str, ...] = Field(default_factory=tuple)
    source_excerpt_ids: tuple[str, ...] = Field(default_factory=tuple)

    @classmethod
    def from_risk(
        cls,
        risk: TaricMeasureRisk,
        *,
        measure_id: str,
        source_excerpt_ids: Sequence[str] = (),
    ) -> Self:
        """Create TARIC measure evidence from a shared risk contract.

        Args:
            risk: Structured TARIC measure risk.
            measure_id: Stable ID to use for the audit evidence row.
            source_excerpt_ids: Source excerpts supporting the measure.

        Returns:
            TARIC measure evidence row.

        Raises:
            pydantic.ValidationError: If the risk values fail audit validation.
        """

        return cls(
            measure_id=measure_id,
            label=risk.label,
            taric_code=risk.code,
            measure_type_id=risk.measure_type_id,
            risk_category=risk.risk_category,
            severity=risk.severity,
            origin_country=risk.origin_country,
            valid_from=risk.valid_from,
            valid_to=risk.valid_to,
            duty_expression=risk.duty_expression,
            regulation_id=risk.regulation_id,
            regulation_oj_ref=risk.regulation_oj_ref,
            source_url=risk.source_url,
            additional_code=risk.additional_code.additional_code
            if risk.additional_code is not None
            else None,
            quota_order_number=risk.quota.order_number if risk.quota is not None else None,
            document_code=risk.licence_or_restriction.document_code
            if risk.licence_or_restriction is not None
            else None,
            review_fields=tuple(str(field) for field in risk.review_fields),
            source_excerpt_ids=tuple(source_excerpt_ids),
        )

    @field_validator("measure_id", "label")
    @classmethod
    def _required_text_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("TARIC measure audit fields must not be blank")
        return stripped

    @field_validator("review_fields", "source_excerpt_ids")
    @classmethod
    def _normalise_text_tuple(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _deduplicate_text(values)


class AuditReviewerDecision(_AuditModel):
    """Reviewer decision included in an audit evidence pack.

    Args:
        decision_id: Stable reviewer decision ID.
        target_id: Identifier of the reviewed object.
        target_type: Reviewed object family.
        state: Reviewer state or outcome.
        actor_id: Opaque reviewer identifier.
        actor_role: Reviewer role used for the decision.
        decided_at: UTC timestamp when the reviewer decided.
        reason: Reviewer-facing reason.
        notes: Reviewer notes.
        blocker_codes: Stable blocker identifiers when the decision blocks reuse.

    Returns:
        A validated reviewer decision summary.

    Raises:
        pydantic.ValidationError: If identifiers are blank.
    """

    decision_id: str
    target_id: str
    target_type: str
    state: str
    actor_id: str
    actor_role: str
    decided_at: datetime
    reason: str = ""
    notes: str = ""
    blocker_codes: tuple[str, ...] = Field(default_factory=tuple)

    @classmethod
    def from_approval_decision(cls, decision: ApprovalDecision) -> Self:
        """Create an audit reviewer decision from a shared approval decision.

        Args:
            decision: Approval decision produced by reviewer controls.

        Returns:
            Reviewer decision summary for audit evidence packs.

        Raises:
            pydantic.ValidationError: If approval decision values fail validation.
        """

        return cls(
            decision_id=decision.decision_id,
            target_id=decision.target_id,
            target_type=decision.target_type.value,
            state=decision.state.value,
            actor_id=decision.actor.actor_id,
            actor_role=decision.actor.role.value,
            decided_at=decision.decided_at,
            reason=decision.reason,
            notes=decision.notes,
            blocker_codes=decision.blocker_codes,
        )

    @field_validator("decision_id", "target_id", "target_type", "state", "actor_id", "actor_role")
    @classmethod
    def _required_text_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("reviewer decision audit fields must not be blank")
        return stripped

    @field_validator("blocker_codes")
    @classmethod
    def _normalise_blocker_codes(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _deduplicate_text(values)


class AuditLineageReference(_AuditModel):
    """Lineage ID and runtime fingerprints for an audit-relevant object.

    Args:
        lineage_id: Stable lineage or decision ID.
        domain: Domain associated with the lineage ID.
        parent_lineage_ids: Parent lineage IDs consumed by this decision.
        model_provider: LLM provider used when relevant.
        model_id: Model identifier used when relevant.
        prompt_sha: Prompt fingerprint used when relevant.
        content_version: TARIC, agreement, or source content version.
        correlation_id: Session, batch, declaration, or workflow correlation ID.
        decided_at: UTC timestamp when the decision or source was captured.
        source_excerpt_ids: Source excerpts tied to this lineage reference.

    Returns:
        A validated lineage reference.

    Raises:
        pydantic.ValidationError: If lineage identifiers are blank.
    """

    lineage_id: str
    domain: AuditLineageDomain
    parent_lineage_ids: tuple[str, ...] = Field(default_factory=tuple)
    model_provider: str = ""
    model_id: str = ""
    prompt_sha: str = ""
    content_version: str = ""
    correlation_id: str = ""
    decided_at: datetime | None = None
    source_excerpt_ids: tuple[str, ...] = Field(default_factory=tuple)

    @classmethod
    def from_classification_result(
        cls,
        result: ClassificationResult,
        *,
        source_excerpt_ids: Sequence[str] = (),
    ) -> Self:
        """Create a classification lineage reference from a result model.

        Args:
            result: Classification result carrying lineage fields.
            source_excerpt_ids: Source excerpts tied to the decision.

        Returns:
            Classification lineage reference.

        Raises:
            ValueError: If ``result.decision_id`` is blank.
        """

        return cls._from_result(
            lineage_id=result.decision_id,
            domain="classification",
            model_provider=result.model_provider,
            model_id=result.model_id,
            prompt_sha=result.prompt_sha,
            content_version=result.taric_version,
            correlation_id=result.correlation_id,
            decided_at=result.decided_at,
            source_excerpt_ids=source_excerpt_ids,
        )

    @classmethod
    def from_origin_result(
        cls,
        result: OriginResult,
        *,
        source_excerpt_ids: Sequence[str] = (),
    ) -> Self:
        """Create an origin lineage reference from a result model.

        Args:
            result: Origin result carrying lineage fields.
            source_excerpt_ids: Source excerpts tied to the decision.

        Returns:
            Origin lineage reference.

        Raises:
            ValueError: If ``result.decision_id`` is blank.
        """

        content_version = result.agreement_version or result.taric_version
        return cls._from_result(
            lineage_id=result.decision_id,
            domain="origin",
            model_provider=result.model_provider,
            model_id=result.model_id,
            prompt_sha=result.prompt_sha,
            content_version=content_version,
            correlation_id=result.correlation_id,
            decided_at=result.decided_at,
            source_excerpt_ids=source_excerpt_ids,
        )

    @classmethod
    def from_valuation_result(
        cls,
        result: ValuationResult,
        *,
        source_excerpt_ids: Sequence[str] = (),
    ) -> Self:
        """Create a valuation lineage reference from a result model.

        Args:
            result: Valuation result carrying lineage fields.
            source_excerpt_ids: Source excerpts tied to the decision.

        Returns:
            Valuation lineage reference.

        Raises:
            ValueError: If ``result.decision_id`` is blank.
        """

        return cls._from_result(
            lineage_id=result.decision_id,
            domain="valuation",
            model_provider=result.model_provider,
            model_id=result.model_id,
            prompt_sha=result.prompt_sha,
            content_version=result.taric_version,
            correlation_id=result.correlation_id,
            decided_at=result.decided_at,
            source_excerpt_ids=source_excerpt_ids,
        )

    @classmethod
    def _from_result(
        cls,
        *,
        lineage_id: str,
        domain: AuditLineageDomain,
        model_provider: str,
        model_id: str,
        prompt_sha: str,
        content_version: str,
        correlation_id: str,
        decided_at: datetime,
        source_excerpt_ids: Sequence[str],
    ) -> Self:
        if not lineage_id.strip():
            raise ValueError(f"{domain} decision_id is required for audit lineage")
        return cls(
            lineage_id=lineage_id,
            domain=domain,
            model_provider=model_provider,
            model_id=model_id,
            prompt_sha=prompt_sha,
            content_version=content_version,
            correlation_id=correlation_id,
            decided_at=decided_at,
            source_excerpt_ids=tuple(source_excerpt_ids),
        )

    @field_validator("lineage_id")
    @classmethod
    def _lineage_id_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("lineage_id must not be blank")
        return stripped

    @field_validator("parent_lineage_ids", "source_excerpt_ids")
    @classmethod
    def _normalise_reference_ids(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _deduplicate_text(values)


class AuditSubject(_AuditModel):
    """Product or declaration line covered by an audit evidence pack.

    Args:
        subject_id: Stable product, declaration line, or batch item identifier.
        subject_type: Object family covered by the pack.
        display_name: Short product or line label.
        description: Product description.
        sku: SKU or internal item code when available.
        declaration_id: Declaration identifier when available.
        line_id: Declaration line identifier when available.
        product_id: Product master identifier when available.
        taric_code: TARIC, CN, or HS code selected for the subject.
        origin_country: Country of origin when available.

    Returns:
        A validated audit subject.

    Raises:
        pydantic.ValidationError: If identifiers are blank or codes are invalid.
    """

    subject_id: str
    subject_type: Literal["product", "declaration_line", "batch_item", "session_item", "other"]
    display_name: str
    description: str = ""
    sku: str | None = None
    declaration_id: str | None = None
    line_id: str | None = None
    product_id: str | None = None
    taric_code: str | None = Field(default=None, pattern=r"^\d{4,10}$")
    origin_country: str | None = None

    @field_validator("subject_id", "display_name")
    @classmethod
    def _required_text_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("audit subject identifiers and display names must not be blank")
        return stripped


class AuditEvidencePack(_AuditModel):
    """Reusable customs audit evidence packet.

    Args:
        pack_id: Stable audit pack identifier.
        schema_version: Schema version for compatibility checks.
        generated_at: UTC timestamp when the pack was generated.
        generated_by: Opaque system or actor identifier that generated the pack.
        subject: Product or declaration line covered by the pack.
        product_facts: Material facts used across decision domains.
        source_excerpts: Source excerpts and provenance supporting facts and decisions.
        classification: Classification reasoning section.
        origin: Origin qualification section.
        valuation: Valuation method section.
        taric_measures: TARIC measures and regulatory evidence.
        reviewer_decisions: Human reviewer decisions.
        lineage: Lineage references for model, content, source, and review decisions.
        notes: Reviewer-facing packet notes.

    Returns:
        A validated immutable audit evidence pack.

    Raises:
        pydantic.ValidationError: If identifiers are duplicated or references are broken.
    """

    pack_id: str
    schema_version: str = AUDIT_EVIDENCE_PACK_SCHEMA_VERSION
    generated_at: datetime = Field(default_factory=_utc_now)
    generated_by: str = "system"
    subject: AuditSubject
    product_facts: tuple[AuditProductFact, ...] = Field(default_factory=tuple)
    source_excerpts: tuple[AuditSourceExcerpt, ...] = Field(default_factory=tuple)
    classification: AuditClassificationReasoning | None = None
    origin: AuditOriginQualification | None = None
    valuation: AuditValuationMethod | None = None
    taric_measures: tuple[AuditTaricMeasureEvidence, ...] = Field(default_factory=tuple)
    reviewer_decisions: tuple[AuditReviewerDecision, ...] = Field(default_factory=tuple)
    lineage: tuple[AuditLineageReference, ...] = Field(default_factory=tuple)
    notes: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("pack_id", "generated_by")
    @classmethod
    def _required_text_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("audit evidence pack identifiers must not be blank")
        return stripped

    @field_validator("notes")
    @classmethod
    def _normalise_notes(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _deduplicate_text(values)

    @model_validator(mode="after")
    def _validate_references(self) -> Self:
        source_ids = _ensure_unique_ids(
            "source excerpt",
            (excerpt.excerpt_id for excerpt in self.source_excerpts),
        )
        fact_ids = _ensure_unique_ids(
            "product fact",
            (fact.fact_id for fact in self.product_facts),
        )
        provenance_ids = _ensure_unique_ids(
            "evidence provenance",
            (
                provenance.provenance_id
                for excerpt in self.source_excerpts
                for provenance in excerpt.provenance
            ),
        )
        measure_ids = _ensure_unique_ids(
            "TARIC measure",
            (measure.measure_id for measure in self.taric_measures),
        )
        reviewer_decision_ids = _ensure_unique_ids(
            "reviewer decision",
            (decision.decision_id for decision in self.reviewer_decisions),
        )
        lineage_ids = _ensure_unique_ids(
            "lineage",
            (lineage.lineage_id for lineage in self.lineage),
        )

        for fact in self.product_facts:
            _ensure_references_exist(
                f"product fact {fact.fact_id}",
                "source excerpt",
                fact.source_excerpt_ids,
                source_ids,
            )
            _ensure_references_exist(
                f"product fact {fact.fact_id}",
                "evidence provenance",
                fact.provenance_ids,
                provenance_ids,
            )

        decision_ids = set(self.decision_ids())
        supported_ids = fact_ids | decision_ids | measure_ids | reviewer_decision_ids | lineage_ids
        for excerpt in self.source_excerpts:
            _ensure_references_exist(
                f"source excerpt {excerpt.excerpt_id}",
                "supported audit object",
                excerpt.supports,
                supported_ids,
            )

        if self.classification is not None:
            _ensure_references_exist(
                "classification section",
                "source excerpt",
                self.classification.source_excerpt_ids,
                source_ids,
            )
            _ensure_lineage_present("classification", self.classification.decision_id, lineage_ids)
        if self.origin is not None:
            _ensure_references_exist(
                "origin section",
                "source excerpt",
                self.origin.source_excerpt_ids,
                source_ids,
            )
            for check in self.origin.checks:
                _ensure_references_exist(
                    f"origin check {check.check_id}",
                    "source excerpt",
                    check.source_excerpt_ids,
                    source_ids,
                )
                _ensure_references_exist(
                    f"origin check {check.check_id}",
                    "product fact",
                    check.evidence_fact_ids,
                    fact_ids,
                )
            _ensure_lineage_present("origin", self.origin.decision_id, lineage_ids)
        if self.valuation is not None:
            _ensure_references_exist(
                "valuation section",
                "source excerpt",
                self.valuation.source_excerpt_ids,
                source_ids,
            )
            for adjustment in self.valuation.adjustments:
                _ensure_references_exist(
                    f"valuation adjustment {adjustment.adjustment_id}",
                    "source excerpt",
                    adjustment.source_excerpt_ids,
                    source_ids,
                )
            _ensure_lineage_present("valuation", self.valuation.decision_id, lineage_ids)

        for measure in self.taric_measures:
            _ensure_references_exist(
                f"TARIC measure {measure.measure_id}",
                "source excerpt",
                measure.source_excerpt_ids,
                source_ids,
            )
        for lineage in self.lineage:
            _ensure_references_exist(
                f"lineage {lineage.lineage_id}",
                "parent lineage",
                lineage.parent_lineage_ids,
                lineage_ids,
            )
            _ensure_references_exist(
                f"lineage {lineage.lineage_id}",
                "source excerpt",
                lineage.source_excerpt_ids,
                source_ids,
            )
        return self

    def decision_ids(self) -> tuple[str, ...]:
        """Return decision IDs represented by the evidence pack.

        Returns:
            Tuple of classification, origin, valuation, and reviewer decision IDs.

        Raises:
            None.
        """

        ids: list[str] = []
        if self.classification is not None:
            ids.append(self.classification.decision_id)
        if self.origin is not None:
            ids.append(self.origin.decision_id)
        if self.valuation is not None:
            ids.append(self.valuation.decision_id)
        ids.extend(decision.decision_id for decision in self.reviewer_decisions)
        return tuple(ids)

    def lineage_ids(self) -> tuple[str, ...]:
        """Return lineage IDs represented by the evidence pack.

        Returns:
            Tuple of lineage IDs in pack order.

        Raises:
            None.
        """

        return tuple(lineage.lineage_id for lineage in self.lineage)

    def content_checksum(self) -> str:
        """Return a stable checksum of reusable pack content.

        Returns:
            SHA-256 checksum excluding ``pack_id`` and ``generated_at``.

        Raises:
            TypeError: If pack content cannot be serialized deterministically.
        """

        return _hash_json(_pack_content_payload(self))


def build_audit_evidence_pack(
    *,
    subject: AuditSubject,
    product_facts: Sequence[AuditProductFact] = (),
    source_excerpts: Sequence[AuditSourceExcerpt] = (),
    classification: AuditClassificationReasoning | None = None,
    origin: AuditOriginQualification | None = None,
    valuation: AuditValuationMethod | None = None,
    taric_measures: Sequence[AuditTaricMeasureEvidence] = (),
    reviewer_decisions: Sequence[AuditReviewerDecision] = (),
    lineage: Sequence[AuditLineageReference] = (),
    notes: Sequence[str] = (),
    pack_id: str | None = None,
    generated_by: str = "system",
    generated_at: datetime | None = None,
) -> AuditEvidencePack:
    """Build a reusable audit evidence pack with a deterministic default ID.

    Args:
        subject: Product or declaration line covered by the pack.
        product_facts: Material facts used across customs decisions.
        source_excerpts: Source excerpts and provenance.
        classification: Classification reasoning section.
        origin: Origin qualification section.
        valuation: Valuation method section.
        taric_measures: TARIC measure evidence rows.
        reviewer_decisions: Human reviewer decision summaries.
        lineage: Lineage references for decisions and sources.
        notes: Reviewer-facing pack notes.
        pack_id: Optional caller-provided pack ID.
        generated_by: Opaque actor or system identifier generating the pack.
        generated_at: UTC timestamp for generation. Defaults to current UTC time.

    Returns:
        Validated audit evidence pack.

    Raises:
        pydantic.ValidationError: If the composed pack violates audit validation.
    """

    generated_timestamp = generated_at or _utc_now()
    placeholder_id = pack_id or "aep-pending"
    pack = AuditEvidencePack(
        pack_id=placeholder_id,
        generated_at=generated_timestamp,
        generated_by=generated_by,
        subject=subject,
        product_facts=tuple(product_facts),
        source_excerpts=tuple(source_excerpts),
        classification=classification,
        origin=origin,
        valuation=valuation,
        taric_measures=tuple(taric_measures),
        reviewer_decisions=tuple(reviewer_decisions),
        lineage=tuple(lineage),
        notes=tuple(notes),
    )
    if pack_id is not None:
        return pack
    return pack.model_copy(update={"pack_id": f"aep-{pack.content_checksum()[:20]}"})


def _deduplicate_text(values: Sequence[str]) -> tuple[str, ...]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for value in values:
        stripped = value.strip()
        if not stripped or stripped in seen:
            continue
        cleaned.append(stripped)
        seen.add(stripped)
    return tuple(cleaned)


def _ensure_unique_ids(label: str, values: Iterable[str]) -> set[str]:
    seen: set[str] = set()
    for value in values:
        if value in seen:
            raise ValueError(f"duplicate {label} id: {value}")
        seen.add(value)
    return seen


def _ensure_references_exist(
    owner: str,
    target_label: str,
    references: Sequence[str],
    allowed: set[str],
) -> None:
    for reference in references:
        if reference not in allowed:
            raise ValueError(f"{owner} references unknown {target_label} id: {reference}")


def _ensure_lineage_present(domain: str, decision_id: str, lineage_ids: set[str]) -> None:
    if decision_id not in lineage_ids:
        raise ValueError(f"{domain} decision {decision_id} is missing lineage reference")


def _legal_weight_for_source_type(source_type: str) -> AuditLegalWeight:
    normalized = source_type.strip().lower().replace("-", "_")
    if normalized in {"ucc", "taric", "agreement", "ecj"}:
        return "binding_law"
    if normalized == "bti":
        return "persuasive_precedent"
    if normalized in {"user_document", "ocr", "review_note", "product_master"}:
        return "document_evidence"
    if normalized in {"model_output", "system"}:
        return "llm_inferred"
    return "unknown"


def _classification_unresolved_warnings(result: ClassificationResult) -> tuple[str, ...]:
    warnings: list[str] = []
    warnings.extend(warning.message for warning in result.classification_warnings)
    warnings.extend(
        f"{warning.severity}: {warning.label}"
        for warning in result.regulatory_warnings
    )
    warnings.extend(
        f"{risk.severity}: {risk.label}"
        for risk in result.measure_risks
        if risk.severity != "info"
    )
    if result.requires_final_confirmation:
        warnings.append(result.final_confirmation_reason or "Final classification confirmation required.")
    return _deduplicate_text(warnings)


def _valuation_unresolved_warnings(result: ValuationResult) -> tuple[str, ...]:
    warnings: list[str] = list(result.notes)
    warnings.extend(
        f"{warning.severity}: {warning.label}"
        for warning in result.regulatory_warnings
    )
    warnings.extend(
        f"{risk.severity}: {risk.label}"
        for risk in result.measure_risks
        if risk.severity != "info"
    )
    if result.fallback_reason:
        warnings.append(result.fallback_reason)
    return _deduplicate_text(warnings)


def _origin_status_to_check_status(status: str) -> AuditOriginCheckStatus:
    if status in {"likely_qualifies", "qualifies"}:
        return "passed"
    if status in {"likely_does_not_qualify", "does_not_qualify"}:
        return "failed"
    if status == "not_applicable":
        return "not_applicable"
    if status == "requires_more_info":
        return "missing_evidence"
    return "needs_review"


def _valuation_method_code(method_name: str) -> AuditValuationMethodCode | None:
    lowered = method_name.lower()
    if "article 70" in lowered or "transaction value" in lowered:
        return "A"
    if "identical" in lowered:
        return "B"
    if "similar" in lowered:
        return "C"
    if "deductive" in lowered:
        return "D"
    if "computed" in lowered:
        return "E"
    if "fallback" in lowered or "article 74" in lowered:
        return "F"
    return None


def _valuation_article(method_name: str) -> str:
    method_code = _valuation_method_code(method_name)
    if method_code == "A":
        return "UCC Article 70"
    if method_code == "B":
        return "UCC Article 74(2)(a)"
    if method_code == "C":
        return "UCC Article 74(2)(b)"
    if method_code == "D":
        return "UCC Article 74(2)(c)"
    if method_code == "E":
        return "UCC Article 74(2)(d)"
    if method_code == "F":
        return "UCC Article 74(3)"
    return "UCC Article 70-74"


def _valuation_adjustments_from_result(
    result: ValuationResult,
    source_excerpt_ids: Sequence[str],
) -> tuple[AuditValuationAdjustment, ...]:
    if result.breakdown is None:
        return ()

    adjustments: list[AuditValuationAdjustment] = []
    for index, step in enumerate(result.breakdown.steps, start=1):
        adjustments.append(
            AuditValuationAdjustment(
                adjustment_id=f"{result.decision_id}:step:{index}",
                label=step.label,
                category=_normalise_valuation_step_category(step.category),
                amount=step.original_amount,
                currency=step.original_currency,
                eur_amount=step.eur_amount,
                source_excerpt_ids=tuple(source_excerpt_ids),
            )
        )
    return tuple(adjustments)


def _normalise_valuation_step_category(
    category: str,
) -> Literal["base", "addition", "deduction", "subtotal", "conversion", "duty"]:
    if category in {"base", "addition", "deduction", "subtotal", "conversion", "duty"}:
        return category
    return "subtotal"


def _pack_content_payload(pack: AuditEvidencePack) -> object:
    return pack.model_dump(
        mode="json",
        exclude={"pack_id", "generated_at"},
    )


def _hash_json(payload: object) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()
