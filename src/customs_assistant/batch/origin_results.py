"""Typed batch origin result states for country and treatment separation."""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from customs_assistant.core.models import ConfidenceLevel

CountryOfOriginStatus = Literal["present", "missing", "conflicting"]
DutyTreatmentRoute = Literal[
    "ordinary_duty",
    "preferential_agreement",
    "customs_union",
    "manual_review",
]
DutyTreatmentStatus = Literal["not_selected", "selected", "requires_review"]


class CountryOfOriginResult(BaseModel):
    """Product country-of-origin result independent from preference claims.

    Args:
        line_id: Declaration line identifier.
        country_code: Normalized ISO alpha-2 country code, when determined.
        source_value: Raw country/source value used to determine the country.
        status: Whether country origin is present, missing, or conflicting.
        confidence: Confidence in the product country determination.
        evidence: Reviewer-facing evidence snippets.
        citations: Source document citations.
        conflicts: Conflicting country evidence, when present.
    """

    line_id: str
    country_code: str | None = None
    source_value: str | None = None
    status: CountryOfOriginStatus = "missing"
    confidence: ConfidenceLevel = ConfidenceLevel.LOW
    evidence: list[str] = Field(default_factory=list)
    citations: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)


class DutyTreatmentResult(BaseModel):
    """Minimal duty-treatment routing result separate from product origin.

    Args:
        line_id: Declaration line identifier.
        route: Ordinary, preferential, customs-union, or manual-review route.
        status: Selection or review state for the treatment route.
        treatment_name: Reviewer-facing treatment label.
        agreement_slug: Selected preferential agreement slug, when present.
        agreement_name: Selected preferential agreement name, when present.
        evidence: Evidence supporting the route.
        required_actions: Actions needed before treatment can be finalized.
        notes: Reviewer-facing notes.
        duty_rate: Resolved ad valorem duty rate percentage.
        duty_amount: Resolved duty amount in EUR.
        treatment_basis: Canonical basis for the duty treatment decision.
        measure_source: Tariff measure source/date/version used for the rate.
        evidence_used: Evidence values used by the resolver.
        review_required: Whether a reviewer must resolve treatment before approval.
        why_not_preferential: Reason preferential treatment was not applied.
    """

    line_id: str
    route: DutyTreatmentRoute = "ordinary_duty"
    status: DutyTreatmentStatus = "not_selected"
    treatment_name: str = "Ordinary duty"
    agreement_slug: str | None = None
    agreement_name: str = ""
    evidence: list[str] = Field(default_factory=list)
    required_actions: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    duty_rate: Decimal | None = None
    duty_amount: Decimal | None = None
    treatment_basis: str = ""
    measure_source: str = ""
    evidence_used: list[str] = Field(default_factory=list)
    review_required: bool = False
    why_not_preferential: str | None = None


class PreferenceOriginResult(BaseModel):
    """Preferential-origin/PSR result independent from country determination.

    Args:
        line_id: Declaration line identifier.
        status: Preferential-origin state.
        agreement_slug: Selected preferential agreement slug, when present.
        agreement_name: Selected preferential agreement name, when present.
        preference_eligible: Filing eligibility for preferential treatment.
        missing_evidence: Evidence missing for preference assessment.
        required_evidence: Canonical evidence still required.
        blocking_reasons: Blocking reasons for direct filing.
        summary: Compact reviewer-facing summary.
    """

    line_id: str
    status: str
    agreement_slug: str | None = None
    agreement_name: str = ""
    preference_eligible: bool | None = None
    missing_evidence: list[str] = Field(default_factory=list)
    required_evidence: list[str] = Field(default_factory=list)
    blocking_reasons: list[str] = Field(default_factory=list)
    summary: str = ""
