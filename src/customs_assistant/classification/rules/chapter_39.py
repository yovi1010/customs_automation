"""Deterministic Chapter 39 guardrails for polymer primary forms."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from customs_assistant.classification.decision_models import ClassificationCandidate, ClassificationFactSet

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

POLYETHYLENE_PRIMARY_FORM_DESCRIPTION = (
    "Polyethylene having a specific gravity of 0.94 or more, in primary forms"
)
POLYETHYLENE_PRIMARY_FORM_TARIC = "3901209000"

_POLYETHYLENE_TERMS = {
    "polyethylene",
    "hdpe",
    "high density polyethylene",
    "high-density polyethylene",
    "pe",
    "hostalen",
}
_PRIMARY_FORM_TERMS = {
    "bag",
    "bags",
    "pallet",
    "pallets",
    "granule",
    "granules",
    "resin",
    "resins",
    "compound",
    "compounds",
    "pellet",
    "pellets",
    "powder",
    "powders",
    "bulk",
    "primary form",
    "primary forms",
}
_FINISHED_ARTICLE_TERMS = {
    "diameter",
    "wall thickness",
    "length",
    "pieces",
    "coils",
    "bundles",
    "fittings",
    "pipe dimensions",
}
_PIPE_APPLICATION_TERMS = {
    "pipe grade",
    "for pipes",
    "for pipe production",
    "hdpe pipe",
    "pipe application",
}


class Chapter39PolymerProfile(BaseModel):
    """Normalized Chapter 39 evidence used by the primary-form guardrail.

    Args:
        material_terms: Polyethylene/HDPE terms found in the evidence.
        density_value: Density or specific gravity value, when available.
        document_codes: Document-supplied HS/CN/TARIC codes.
        primary_form_evidence: Physical presentation terms indicating primary forms.
        finished_article_evidence: Terms indicating finished pipe/article presentation.
        pipe_application_evidence: Terms where pipe appears as grade or intended use.

    Returns:
        Validated profile.

    Raises:
        pydantic.ValidationError: If supplied fields are invalid.
    """

    material_terms: list[str] = Field(default_factory=list)
    density_value: float | None = None
    document_codes: list[str] = Field(default_factory=list)
    primary_form_evidence: list[str] = Field(default_factory=list)
    finished_article_evidence: list[str] = Field(default_factory=list)
    pipe_application_evidence: list[str] = Field(default_factory=list)

    @property
    def has_polyethylene(self) -> bool:
        """Return whether polyethylene/HDPE material evidence exists."""

        return bool(self.material_terms)

    @property
    def density_supports_390120(self) -> bool | None:
        """Return whether density supports high-density polyethylene classification."""

        if self.density_value is None:
            return None
        return self.density_value >= 0.94

    @property
    def has_primary_form_evidence(self) -> bool:
        """Return whether physical presentation points to primary form material."""

        return bool(self.primary_form_evidence)

    @property
    def has_finished_article_evidence(self) -> bool:
        """Return whether physical presentation points to finished articles."""

        return bool(self.finished_article_evidence)

    @property
    def has_390120_document_code(self) -> bool:
        """Return whether source documents supply a code under 3901.20."""

        return any(code.startswith("390120") for code in self.document_codes)


class Chapter39GuardrailOutcome(BaseModel):
    """Deterministic guardrail result for Chapter 39 candidate selection.

    Args:
        applied: Whether the guardrail made or blocked a selection.
        selected_code: Guardrail-selected code, when applicable.
        generated_candidate: Candidate generated from document/source evidence.
        rejected_codes: Codes rejected by the guardrail.
        blocking_review: Whether conflicting evidence requires reviewer action.
        confidence_cap: Maximum confidence allowed after applying the rule.
        high_confidence_allowed: Whether high confidence may remain.
        reason: Audit-readable rule explanation.
    """

    applied: bool = False
    selected_code: str | None = None
    generated_candidate: ClassificationCandidate | None = None
    rejected_codes: list[str] = Field(default_factory=list)
    blocking_review: bool = False
    confidence_cap: str = "high"
    high_confidence_allowed: bool = True
    reason: str = ""


def infer_chapter39_polymer_profile(
    fact_set: ClassificationFactSet,
    classification_evidence: Mapping[str, object] | None = None,
) -> Chapter39PolymerProfile:
    """Infer Chapter 39 polyethylene evidence from normalized facts.

    Args:
        fact_set: Sanitized deterministic classification facts.
        classification_evidence: Optional structured evidence mapping supplied by callers.

    Returns:
        Normalized Chapter 39 polymer profile.

    Raises:
        None.
    """

    text_parts = [*fact_set.facts.values()]
    if classification_evidence:
        text_parts.extend(str(value) for value in classification_evidence.values() if value is not None)
    text = _normalize_text(" ".join(text_parts))
    material_terms = _matched_terms(text, _POLYETHYLENE_TERMS)
    primary_terms = _matched_terms(text, _PRIMARY_FORM_TERMS)
    finished_terms = _matched_terms(text, _FINISHED_ARTICLE_TERMS)
    application_terms = _matched_terms(text, _PIPE_APPLICATION_TERMS)
    document_codes = _document_codes(fact_set)
    density_value = _density_from_facts(fact_set)

    return Chapter39PolymerProfile(
        material_terms=material_terms,
        density_value=density_value,
        document_codes=document_codes,
        primary_form_evidence=primary_terms,
        finished_article_evidence=finished_terms,
        pipe_application_evidence=application_terms,
    )


def apply_chapter39_primary_form_guardrail(
    candidates: Sequence[ClassificationCandidate],
    selected_code: str | None,
    evidence_profile: Chapter39PolymerProfile,
) -> Chapter39GuardrailOutcome:
    """Apply the Chapter 39 primary-form versus finished-pipe guardrail.

    Args:
        candidates: Candidate codes currently considered by the decision engine.
        selected_code: Current selected TARIC code, if any.
        evidence_profile: Normalized Chapter 39 evidence profile.

    Returns:
        Guardrail outcome with selection, rejection, or review action.

    Raises:
        None.
    """

    if not evidence_profile.has_polyethylene:
        return Chapter39GuardrailOutcome()
    if evidence_profile.has_primary_form_evidence and evidence_profile.has_finished_article_evidence:
        return Chapter39GuardrailOutcome(
            applied=True,
            selected_code=_digits(selected_code or "") or None,
            blocking_review=True,
            confidence_cap="medium",
            high_confidence_allowed=False,
            reason=(
                "Chapter 39 evidence is conflicting: documents show primary-form packaging "
                f"({', '.join(evidence_profile.primary_form_evidence)}) and finished-article "
                f"presentation ({', '.join(evidence_profile.finished_article_evidence)}). "
                "A reviewer must confirm whether the goods are material in primary form or finished pipe articles."
            ),
        )
    if not evidence_profile.has_primary_form_evidence:
        return Chapter39GuardrailOutcome()
    if evidence_profile.density_supports_390120 is False:
        return Chapter39GuardrailOutcome()

    target_code = _candidate_or_document_390120(candidates, evidence_profile)
    if target_code is None:
        selected_digits = _digits(selected_code or "")
        if selected_digits.startswith("3917"):
            return Chapter39GuardrailOutcome(
                applied=True,
                selected_code=selected_digits or None,
                blocking_review=True,
                confidence_cap="medium",
                high_confidence_allowed=False,
                reason=(
                    "Chapter 39 evidence shows polyethylene/HDPE in primary-form "
                    "packing and no finished-article presentation, but no confirmed "
                    "declarable 3901 TARIC candidate is available. A reviewer must "
                    "confirm or expand the document CN before filing."
                ),
            )
        return Chapter39GuardrailOutcome()

    generated_candidate = None
    if all(_digits(candidate.taric_code) != target_code for candidate in candidates):
        generated_candidate = ClassificationCandidate(
            taric_code=target_code,
            description=POLYETHYLENE_PRIMARY_FORM_DESCRIPTION,
            source_prefix="chapter39_guardrail",
        )

    density_text = (
        f" with density about {evidence_profile.density_value:g} g/cm3"
        if evidence_profile.density_value is not None
        else ""
    )
    rejected_codes = [
        _digits(candidate.taric_code)
        for candidate in candidates
        if _digits(candidate.taric_code).startswith("3917")
    ]
    if _digits(selected_code or "").startswith("3917") and _digits(selected_code or "") not in rejected_codes:
        rejected_codes.append(_digits(selected_code or ""))

    confidence_cap = "high" if evidence_profile.density_supports_390120 is True else "medium"
    return Chapter39GuardrailOutcome(
        applied=True,
        selected_code=target_code,
        generated_candidate=generated_candidate,
        rejected_codes=list(dict.fromkeys(code for code in rejected_codes if code)),
        confidence_cap=confidence_cap,
        high_confidence_allowed=confidence_cap == "high",
        reason=(
            "Heading 3917 covers finished tubes, pipes, and hoses. The evidence shows "
            f"HDPE/polyethylene material in {', '.join(evidence_profile.primary_form_evidence)}"
            f"{density_text} and no pipe dimensions or finished-article presentation."
        ),
    )


def _candidate_or_document_390120(
    candidates: Sequence[ClassificationCandidate],
    evidence_profile: Chapter39PolymerProfile,
) -> str | None:
    for candidate in candidates:
        code = _digits(candidate.taric_code)
        if len(code) == 10 and code.startswith("390120"):
            return code
    for code in evidence_profile.document_codes:
        if len(code) == 10 and code.startswith("390120"):
            return code
    return None


def _density_from_facts(fact_set: ClassificationFactSet) -> float | None:
    for key in ("density_value", "density", "specific_gravity"):
        value = fact_set.facts.get(key)
        if not value:
            continue
        match = re.search(r"\d+(?:[.,]\d+)?", value)
        if match is None:
            continue
        try:
            return float(match.group(0).replace(",", "."))
        except ValueError:
            continue
    return None


def _document_codes(fact_set: ClassificationFactSet) -> list[str]:
    codes: list[str] = []
    for key in ("document_hs_codes", "document_hs_code", "hs_code", "source_code"):
        value = fact_set.facts.get(key, "")
        for match in re.finditer(r"\b\d{6,10}\b", value):
            code = match.group(0)
            if code not in codes:
                codes.append(code)
    return codes


def _matched_terms(text: str, terms: set[str]) -> list[str]:
    matches: list[str] = []
    for term in sorted(terms, key=len, reverse=True):
        pattern = rf"(?<![\w'-]){re.escape(term)}(?![\w'-])"
        match = re.search(pattern, text)
        if match and not _negative_before_term(text, match.start()):
            matches.append(term)
    return matches


def _negative_before_term(text: str, start: int) -> bool:
    prefix = text[max(0, start - 24) : start]
    return bool(re.search(r"\b(no|not|without|absent)\s+(?:finished\s+)?$", prefix))


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").casefold().replace("_", " ")).strip()


def _digits(value: str) -> str:
    return "".join(character for character in value if character.isdigit())
