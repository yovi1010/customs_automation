"""Typed contracts for deterministic classification candidate validation."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, computed_field


class ClassificationNumericFact(BaseModel):
    """Normalized numeric classification fact.

    Args:
        value: Numeric value normalized to the unit kind.
        unit_kind: Generic unit bucket, such as ``volume_cm3`` or ``mass_kg``.
        source: Source field that supplied the fact.

    Returns:
        Validated numeric fact.

    Raises:
        pydantic.ValidationError: If the supplied values are invalid.
    """

    value: float
    unit_kind: str = Field(min_length=1)
    source: str = "description"


class ClassificationFactSet(BaseModel):
    """Normalized product facts used for deterministic candidate validation.

    Args:
        facts: Stable fact keys mapped to normalized string values.
        fact_sources: Fact keys mapped to source labels.
        numeric_facts: Numeric facts with normalized units.
        source_hashes: Hashes of source text snippets, never raw user text.

    Returns:
        Validated fact set.

    Raises:
        pydantic.ValidationError: If fields are invalid.
    """

    facts: dict[str, str] = Field(default_factory=dict)
    fact_sources: dict[str, str] = Field(default_factory=dict)
    numeric_facts: list[ClassificationNumericFact] = Field(default_factory=list)
    source_hashes: list[str] = Field(default_factory=list)

    @computed_field  # type: ignore[misc]
    @property
    def fact_count(self) -> int:
        """Return the number of normalized non-numeric facts.

        Returns:
            Count of normalized facts.

        Raises:
            None.
        """

        return len(self.facts)


class ClassificationCandidate(BaseModel):
    """Official TARIC candidate considered by the deterministic layer.

    Args:
        taric_code: Normalized candidate code.
        description: Official candidate description/path.
        source_prefix: TARIC prefix that produced the candidate.
        selected_by_model: Whether this candidate is the current selected code.

    Returns:
        Validated candidate.

    Raises:
        pydantic.ValidationError: If fields are invalid.
    """

    taric_code: str = Field(min_length=1)
    description: str = ""
    source_prefix: str = ""
    selected_by_model: bool = False


class ClassificationNumericEvidence(BaseModel):
    """Numeric evidence check for one candidate.

    Args:
        unit_kind: Normalized numeric unit bucket.
        value: Product numeric value in the normalized unit.
        source: Source field that supplied the product value.
        outcome: Whether the value matched or conflicted with candidate ranges.
        candidate_range: Broker-readable candidate range summary.

    Returns:
        Validated numeric evidence detail.

    Raises:
        pydantic.ValidationError: If required values are invalid.
    """

    unit_kind: str = Field(min_length=1)
    value: float
    source: str = "description"
    outcome: Literal["matched", "conflict"]
    candidate_range: str = ""


class CandidateValidationResult(BaseModel):
    """Validation outcome for one candidate.

    Args:
        taric_code: Candidate code.
        passed: Whether no deterministic blocker was found.
        fact_matches: Number of discriminating explicit facts matched.
        fact_conflicts: Conflicting fact labels.
        numeric_matches: Number of compatible numeric facts.
        numeric_conflicts: Conflicting numeric fact labels.
        attribute_matches: Required schema attributes covered by product facts.
        attribute_conflicts: Attribute-level conflict labels.
        required_attributes_missing: Required schema attributes not covered by facts.
        numeric_evidence: Per-value numeric match/conflict details.
        residual: Whether candidate is description-level residual.
        score: Deterministic ranking score.
        reasons: Human/audit-readable validation reasons.

    Returns:
        Validated candidate validation result.

    Raises:
        pydantic.ValidationError: If fields are invalid.
    """

    taric_code: str
    passed: bool = True
    fact_matches: int = 0
    fact_conflicts: list[str] = Field(default_factory=list)
    numeric_matches: int = 0
    numeric_conflicts: list[str] = Field(default_factory=list)
    attribute_matches: list[str] = Field(default_factory=list)
    attribute_conflicts: list[str] = Field(default_factory=list)
    required_attributes_missing: list[str] = Field(default_factory=list)
    numeric_evidence: list[ClassificationNumericEvidence] = Field(default_factory=list)
    residual: bool = False
    score: float = 0.0
    reasons: list[str] = Field(default_factory=list)


class ClarificationNeed(BaseModel):
    """Targeted clarification needed before reliable classification.

    Args:
        missing_attributes: Attributes that block selection.
        question: User-facing clarification question.
        reason: Audit reason.

    Returns:
        Validated clarification need.

    Raises:
        pydantic.ValidationError: If fields are invalid.
    """

    missing_attributes: list[str] = Field(default_factory=list)
    question: str = ""
    reason: str = ""


class CandidateSelectionDecision(BaseModel):
    """Deterministic decision over official candidates.

    Args:
        selected_code: Selected TARIC code, when classification can continue.
        original_code: Recommendation before deterministic candidate validation.
        proposed_code: Candidate proposed by validation, including rejected replacements.
        needs_clarification: Whether targeted clarification is required.
        clarification_need: Missing facts and prompt, when blocked.
        confidence_cap: Maximum confidence permitted by validation.
        validation_results: Per-candidate validation results.
        decision_source: Stable source label for audit/UI.
        generated_candidates: Deterministic candidates added by guardrail rules.
        rule_notes: Audit-readable deterministic rule notes.
        blocking_rule_reasons: Rule reasons that require reviewer clarification.
        high_confidence_allowed: Whether the result may remain high confidence.

    Returns:
        Validated deterministic decision.

    Raises:
        pydantic.ValidationError: If fields are invalid.
    """

    selected_code: str | None = None
    original_code: str | None = None
    proposed_code: str | None = None
    needs_clarification: bool = False
    clarification_need: ClarificationNeed | None = None
    confidence_cap: str = "high"
    validation_results: list[CandidateValidationResult] = Field(default_factory=list)
    schema_missing_attributes: list[str] = Field(default_factory=list)
    decision_source: str = "deterministic_candidate_pipeline"
    generated_candidates: list[ClassificationCandidate] = Field(default_factory=list)
    rule_notes: list[str] = Field(default_factory=list)
    blocking_rule_reasons: list[str] = Field(default_factory=list)
    high_confidence_allowed: bool = True

    @property
    def clarification_blockers(self) -> list[str]:
        """Return clarification blocker labels.

        Returns:
            Missing attributes if clarification is required.

        Raises:
            None.
        """

        if self.clarification_need is None:
            return []
        return list(self.clarification_need.missing_attributes)
