"""Deterministic candidate validation for customs classification."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from customs_assistant.classification.attribute_schema import (
    AttributeRequirement,
    AttributeSchemaRegistry,
)
from customs_assistant.classification.decision_models import (
    CandidateSelectionDecision,
    CandidateValidationResult,
    ClarificationNeed,
    ClassificationCandidate,
    ClassificationFactSet,
    ClassificationNumericEvidence,
    ClassificationNumericFact,
)
from customs_assistant.classification.rules.chapter_39 import (
    Chapter39GuardrailOutcome,
    apply_chapter39_primary_form_guardrail,
    infer_chapter39_polymer_profile,
)

if TYPE_CHECKING:
    from customs_assistant.core.models import Item

NUMBER_PATTERN = r"\d+(?:[\s\u00a0.,]\d+)*"
UNIT_PATTERN = (
    r"cm\^?3|cm³|cc|cubic centimetres?|cubic centimeters?|"
    r"см\^?3|см³|куб\.\s*см|кубически\s+сантиметр(?:а|и)?|кубика|кубик|кобика|кобик|"
    r"kgs?|kilograms?|grams?|g|metres?|meters?|mm|cm|m|%|percent"
)

UNIT_ALIASES: dict[str, tuple[str, float]] = {
    "cm3": ("volume_cm3", 1.0),
    "cm³": ("volume_cm3", 1.0),
    "cc": ("volume_cm3", 1.0),
    "cubic centimetre": ("volume_cm3", 1.0),
    "cubic centimetres": ("volume_cm3", 1.0),
    "cubic centimeter": ("volume_cm3", 1.0),
    "cubic centimeters": ("volume_cm3", 1.0),
    "кубика": ("volume_cm3", 1.0),
    "кубик": ("volume_cm3", 1.0),
    "кобика": ("volume_cm3", 1.0),
    "кобик": ("volume_cm3", 1.0),
    "куб. см": ("volume_cm3", 1.0),
    "кубически сантиметър": ("volume_cm3", 1.0),
    "кубически сантиметра": ("volume_cm3", 1.0),
    "кубически сантиметри": ("volume_cm3", 1.0),
    "см3": ("volume_cm3", 1.0),
    "см³": ("volume_cm3", 1.0),
    "kg": ("mass_kg", 1.0),
    "kgs": ("mass_kg", 1.0),
    "kilogram": ("mass_kg", 1.0),
    "kilograms": ("mass_kg", 1.0),
    "g": ("mass_kg", 0.001),
    "gram": ("mass_kg", 0.001),
    "grams": ("mass_kg", 0.001),
    "m": ("length_m", 1.0),
    "metre": ("length_m", 1.0),
    "metres": ("length_m", 1.0),
    "meter": ("length_m", 1.0),
    "meters": ("length_m", 1.0),
    "cm": ("length_m", 0.01),
    "mm": ("length_m", 0.001),
    "%": ("percentage", 1.0),
    "percent": ("percentage", 1.0),
}

RESIDUAL_TERMS = {
    "other",
    "others",
    "not elsewhere",
    "residual",
    "nes",
    "n.e.s.",
    "други",
}
GENERIC_RESIDUAL_TOKENS = {
    "article",
    "articles",
    "goods",
    "product",
    "products",
    "item",
    "items",
    "material",
    "materials",
    "plastic",
    "plastics",
    "part",
    "parts",
    "accessory",
    "accessories",
    "apparatus",
    "machine",
    "machines",
    "preparation",
    "preparations",
    "vehicle",
    "vehicles",
}

STOPWORDS = {
    "and",
    "the",
    "for",
    "with",
    "without",
    "from",
    "into",
    "other",
    "goods",
    "articles",
    "article",
    "apparatus",
    "product",
    "set",
    "sets",
    "of",
    "or",
    "not",
    "more",
    "than",
    "exceeding",
    "holding",
}

TOKEN_ALIASES: dict[str, str] = {
    "used": "used",
    "second": "used",
    "hand": "used",
    "употребяван": "used",
    "употребявана": "used",
    "употребявано": "used",
    "употребявани": "used",
    "new": "new",
    "unused": "new",
    "fresh": "fresh",
    "chilled": "fresh",
    "frozen": "frozen",
    "diesel": "diesel",
    "compression": "diesel",
    "petrol": "petrol",
    "gasoline": "petrol",
    "spark": "petrol",
    "electric": "electric",
    "cotton": "cotton",
    "polyester": "synthetic",
    "synthetic": "synthetic",
    "man": "synthetic",
    "made": "synthetic",
    "steel": "steel",
    "iron": "steel",
    "copper": "copper",
    "aluminium": "aluminium",
    "aluminum": "aluminium",
    "plastic": "plastic",
    "plastics": "plastic",
    "leather": "leather",
    "wood": "wood",
    "wooden": "wood",
    "metal": "metal",
    "ceramic": "ceramic",
    "concrete": "concrete",
    "complete": "complete",
    "standalone": "complete",
    "part": "part",
    "parts": "part",
    "component": "part",
    "components": "part",
    "accessory": "part",
    "accessories": "part",
    "recorded": "recorded",
    "unrecorded": "blank",
    "blank": "blank",
    "non": "nonalcoholic",
    "nonalcoholic": "nonalcoholic",
    "alcoholic": "alcoholic",
    "cocoa": "cocoa",
    "sugar": "sugar",
    "toy": "toy",
    "toys": "toy",
    "display": "display",
    "medical": "medical",
    "camera": "camera",
    "ferrule": "ferrule",
    "ferrules": "ferrule",
    "plug": "plug",
    "plugs": "plug",
    "connector": "connector",
    "connectors": "connector",
    "pressure": "pressure",
    "dress": "dress",
    "dresses": "dress",
    "shirt": "shirt",
    "tshirt": "tshirt",
    "t-shirt": "tshirt",
    "knitted": "knitted",
    "crocheted": "knitted",
    "woven": "woven",
    "tomatoes": "tomato",
    "tomato": "tomato",
    "beef": "beef",
    "boneless": "boneless",
    "beer": "beer",
    "acetone": "acetone",
    "preparation": "preparation",
    "preparations": "preparation",
    "medicament": "medicament",
    "medicaments": "medicament",
    "tablet": "tablet",
    "tablets": "tablet",
    "chair": "chair",
    "phone": "phone",
    "smartphones": "phone",
    "smartphone": "phone",
    "router": "router",
    "routing": "router",
    "data": "data",
    "portable": "complete",
    "laptop": "laptop",
    "lighting": "lighting_fitting",
    "fittings": "lighting_fitting",
    "lamp": "lamp",
    "lamps": "lamp",
    "source": "light_source",
    "sources": "light_source",
    "measured": "measured",
    "dose": "dose",
    "doses": "dose",
    "paracetamol": "paracetamol",
    "amide": "amide",
    "amides": "amide",
}

CONFLICT_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"new", "used"}),
    frozenset({"fresh", "frozen"}),
    frozenset({"petrol", "diesel", "electric"}),
    frozenset({"cotton", "synthetic"}),
    frozenset({"steel", "copper", "aluminium", "wood", "metal", "ceramic", "concrete", "leather", "plastic"}),
    frozenset({"part", "complete"}),
    frozenset({"recorded", "blank"}),
    frozenset({"alcoholic", "nonalcoholic"}),
    frozenset({"cocoa", "sugar"}),
    frozenset({"toy", "display"}),
    frozenset({"medical", "camera"}),
)

DISTINCTION_GROUPS: tuple[tuple[str, frozenset[str], tuple[str, ...], bool], ...] = (
    ("fuel type", frozenset({"petrol", "diesel", "electric"}), ("fuel_type",), False),
    ("engine capacity", frozenset({"volume_cm3"}), ("engine_capacity", "power_rating"), True),
    ("fiber composition", frozenset({"cotton", "synthetic"}), ("fiber_composition", "material"), False),
    ("material", frozenset({"steel", "copper", "aluminium", "wood", "metal", "ceramic", "concrete", "leather", "plastic"}), ("material", "primary_material", "metal_composition"), False),
    ("condition", frozenset({"fresh", "frozen"}), ("condition", "condition_or_processing"), False),
    ("standalone or part", frozenset({"part", "complete"}), ("standalone_or_part",), False),
    ("recording state", frozenset({"recorded", "blank"}), ("recording_state",), False),
    ("alcohol strength", frozenset({"alcoholic", "nonalcoholic"}), ("alcohol_strength",), False),
    ("chemical identity", frozenset({"acetone", "preparation", "medicament", "amide"}), ("chemical_identity", "intended_use"), False),
    ("article form", frozenset({"lamp", "light_source", "lighting_fitting"}), ("article_form",), False),
)


class ClassificationDecisionEngine:
    """Deterministic validator and selector for official classification candidates."""

    def __init__(self, schema_registry: AttributeSchemaRegistry | None = None) -> None:
        """Initialize deterministic classification decision engine.

        Args:
            schema_registry: Optional chapter attribute schema registry.

        Returns:
            None.

        Raises:
            None.
        """

        self.schema_registry = schema_registry or AttributeSchemaRegistry()

    def build_fact_set(self, item: Item) -> ClassificationFactSet:
        """Build normalized facts from an item without storing raw messages.

        Args:
            item: Product item being classified.

        Returns:
            Sanitized fact set.

        Raises:
            None.
        """

        sources: list[tuple[str, str]] = [("description", item.description)]
        if item.material:
            sources.append(("material", item.material))
        if item.intended_use:
            sources.append(("intended_use", item.intended_use))
        if item.additional_context:
            sources.append(("additional_context", item.additional_context))
        if item.classification_fact_delta:
            sources.extend(
                ("fact_delta", phrase)
                for phrase in item.classification_fact_delta.extracted_fact_phrases
            )

        facts: dict[str, str] = {}
        fact_sources: dict[str, str] = {}
        numeric_facts: list[ClassificationNumericFact] = []
        source_hashes: list[str] = []
        for source, text in sources:
            if not text:
                continue
            source_hashes.append(hashlib.sha256(text.encode("utf-8")).hexdigest()[:12])
            for key, value in _facts_from_text(text).items():
                facts.setdefault(key, value)
                fact_sources.setdefault(key, source)
            for numeric_fact in _numeric_facts(text, source=source):
                numeric_facts.append(numeric_fact)

        for fact in item.product_profile.facts:
            if fact.admissibility != "included":
                continue
            facts.setdefault(fact.field, fact.value.casefold())
            fact_sources.setdefault(fact.field, fact.reference)
            for key, value in _facts_from_text(fact.value).items():
                facts.setdefault(key, value)
                fact_sources.setdefault(key, fact.reference)
            numeric_facts.extend(_numeric_facts(fact.value, source=fact.reference))

        if item.material:
            facts.setdefault("material", item.material.casefold())
            fact_sources.setdefault("material", "material")
        if item.intended_use:
            facts.setdefault("intended_use", item.intended_use.casefold())
            fact_sources.setdefault("intended_use", "intended_use")

        return ClassificationFactSet(
            facts=facts,
            fact_sources=fact_sources,
            numeric_facts=numeric_facts,
            source_hashes=source_hashes,
        )

    def evaluate(
        self,
        fact_set: ClassificationFactSet,
        candidates: Sequence[ClassificationCandidate],
        *,
        selected_code: str | None = None,
    ) -> CandidateSelectionDecision:
        """Evaluate official candidates against normalized facts.

        Args:
            fact_set: Normalized facts.
            candidates: Official candidates to compare.
            selected_code: Current selected code, if any.

        Returns:
            Candidate selection or clarification decision.

        Raises:
            None.
        """

        if not candidates:
            return CandidateSelectionDecision(
                selected_code=selected_code,
                high_confidence_allowed=True,
                confidence_cap="high",
            )

        effective_candidates = list(candidates)
        chapter39_profile = infer_chapter39_polymer_profile(fact_set)
        chapter39_outcome = apply_chapter39_primary_form_guardrail(
            effective_candidates,
            selected_code,
            chapter39_profile,
        )
        generated_candidates: list[ClassificationCandidate] = []
        if chapter39_outcome.generated_candidate is not None:
            generated_candidates.append(chapter39_outcome.generated_candidate)
            _append_unique_candidate(effective_candidates, chapter39_outcome.generated_candidate)

        validation_results = _validate_candidates(
            fact_set,
            effective_candidates,
            schema_registry=self.schema_registry,
        )
        if chapter39_outcome.applied:
            _apply_chapter39_validation_outcome(validation_results, chapter39_outcome)

        if chapter39_outcome.blocking_review:
            return CandidateSelectionDecision(
                selected_code=chapter39_outcome.selected_code or selected_code,
                needs_clarification=True,
                clarification_need=ClarificationNeed(
                    missing_attributes=["primary-form versus finished-article presentation"],
                    question=(
                        "Please confirm whether the goods are polyethylene material in primary form "
                        "or finished plastic pipe articles."
                    ),
                    reason=chapter39_outcome.reason,
                ),
                confidence_cap="medium",
                validation_results=validation_results,
                generated_candidates=generated_candidates,
                rule_notes=[chapter39_outcome.reason],
                blocking_rule_reasons=[chapter39_outcome.reason],
                high_confidence_allowed=False,
            )

        if chapter39_outcome.selected_code:
            return CandidateSelectionDecision(
                selected_code=chapter39_outcome.selected_code,
                confidence_cap=chapter39_outcome.confidence_cap,
                validation_results=validation_results,
                decision_source="chapter39_primary_form_guardrail",
                generated_candidates=generated_candidates,
                rule_notes=[chapter39_outcome.reason],
                high_confidence_allowed=chapter39_outcome.high_confidence_allowed,
            )

        if fact_set.facts.get("soap_presentation") == "noodles" and _digits(selected_code or "").startswith("34011"):
            reason = (
                "The selected 34011 branch requires its parent presentation conditions. "
                "A noodles description does not establish bars, cakes, moulded pieces or impregnated supports."
            )
            return CandidateSelectionDecision(
                selected_code=selected_code,
                needs_clarification=True,
                clarification_need=ClarificationNeed(
                    missing_attributes=["physical presentation of soap"],
                    question=("Please confirm the physical form: flakes, wafers, granules, powder or another form, "
                              "and provide a specification or photograph to compare the 340120 subheadings."),
                    reason=reason,
                ),
                confidence_cap="medium",
                validation_results=validation_results,
                blocking_rule_reasons=[reason],
                rule_notes=[reason],
                high_confidence_allowed=False,
            )

        schema_missing = self._schema_missing_attributes(fact_set, effective_candidates) if len(effective_candidates) > 1 else []
        blockers = _missing_decisive_attributes(fact_set, effective_candidates)
        if blockers:
            return CandidateSelectionDecision(
                selected_code=selected_code,
                needs_clarification=True,
                clarification_need=ClarificationNeed(
                    missing_attributes=blockers,
                    question=_clarification_question(blockers),
                    reason="Official sibling candidates require additional decisive product facts.",
                ),
                confidence_cap="medium",
                validation_results=validation_results,
                schema_missing_attributes=schema_missing,
                high_confidence_allowed=False,
            )

        if validation_results and all(result.fact_matches == 0 and result.numeric_matches == 0 for result in validation_results):
            missing = schema_missing or ["decisive product characteristics"]
            return CandidateSelectionDecision(
                selected_code=selected_code,
                needs_clarification=True,
                clarification_need=ClarificationNeed(
                    missing_attributes=missing,
                    question=_clarification_question(missing),
                    reason="No candidate has supporting product facts; an Other code is not evidence of fit.",
                ),
                confidence_cap="medium",
                validation_results=validation_results,
                schema_missing_attributes=schema_missing,
                high_confidence_allowed=False,
            )

        selected_digits = _digits(selected_code or "")
        by_code = {result.taric_code: result for result in validation_results}
        selected_validation = by_code.get(selected_digits)
        if selected_validation and selected_validation.passed:
            best_direct = _best_supported_result(validation_results)
            if (
                best_direct is None
                or best_direct.taric_code == selected_digits
                or best_direct.fact_matches <= selected_validation.fact_matches
            ):
                high_confidence_allowed = (
                    _high_confidence_allowed(selected_validation, validation_results)
                    and not schema_missing
                )
                return CandidateSelectionDecision(
                    selected_code=selected_digits,
                    confidence_cap="high" if high_confidence_allowed else "medium",
                    validation_results=validation_results,
                    schema_missing_attributes=schema_missing,
                    high_confidence_allowed=high_confidence_allowed,
                )

        selected = _best_supported_result(validation_results)
        if selected is None:
            selected = _residual_fallback(validation_results)
        if selected is None:
            return CandidateSelectionDecision(
                selected_code=selected_digits or None,
                needs_clarification=True,
                clarification_need=ClarificationNeed(
                    missing_attributes=["product characteristics"],
                    question=_clarification_question(["product characteristics"]),
                    reason="No candidate satisfied the available product facts.",
                ),
                confidence_cap="medium",
                validation_results=validation_results,
                schema_missing_attributes=schema_missing,
                high_confidence_allowed=False,
            )

        return CandidateSelectionDecision(
            selected_code=selected.taric_code,
            confidence_cap=(
                "high"
                if _high_confidence_allowed(selected, validation_results) and not schema_missing
                else "medium"
            ),
            validation_results=validation_results,
            schema_missing_attributes=schema_missing,
            high_confidence_allowed=_high_confidence_allowed(selected, validation_results) and not schema_missing,
        )

    def _schema_missing_attributes(
        self,
        fact_set: ClassificationFactSet,
        candidates: Sequence[ClassificationCandidate],
    ) -> list[str]:
        """Return required chapter-schema attributes missing from the fact set."""

        missing: list[str] = []
        seen_chapters: set[str] = set()
        for candidate in candidates:
            code = _digits(candidate.taric_code)
            if len(code) < 2 or code[:2] in seen_chapters:
                continue
            seen_chapters.add(code[:2])
            try:
                schema = self.schema_registry.get_schema_for_chapter(code).attribute_schema
            except ValueError:
                continue
            for attribute in schema.attributes:
                if attribute.requirement is not AttributeRequirement.REQUIRED:
                    continue
                if _fact_set_covers_attribute(fact_set, attribute.key):
                    continue
                if attribute.label not in missing:
                    missing.append(attribute.label)
        return missing


def evaluate_golden_candidate_case(case: Mapping[str, Any]) -> CandidateSelectionDecision:
    """Evaluate one fixture-backed golden classification case.

    Args:
        case: Golden case mapping with facts, candidates, and expected outcome.

    Returns:
        Deterministic candidate selection decision.

    Raises:
        pydantic.ValidationError: If fixture candidate data is invalid.
    """

    raw_facts = case.get("facts", {})
    facts = {
        str(key): str(value).casefold()
        for key, value in raw_facts.items()
        if value is not None and str(value).strip()
    } if isinstance(raw_facts, Mapping) else {}
    fact_text = " ".join(facts.values())
    for key, value in _facts_from_text(fact_text).items():
        facts.setdefault(key, value)
    fact_set = ClassificationFactSet(
        facts=facts,
        fact_sources={key: "fixture" for key in facts},
        numeric_facts=_numeric_facts(
            " ".join([str(case.get("description", "")), fact_text]),
            source="fixture",
        ),
        source_hashes=[
            hashlib.sha256(str(case.get("description", "")).encode("utf-8")).hexdigest()[:12]
        ],
    )
    raw_candidates = case.get("candidates", [])
    candidates = [
        ClassificationCandidate(
            taric_code=_digits(str(candidate.get("taric_code", ""))),
            description=str(candidate.get("description", "")),
            source_prefix="fixture",
        )
        for candidate in raw_candidates
        if isinstance(candidate, Mapping)
    ]
    return ClassificationDecisionEngine().evaluate(fact_set, candidates)


def fact_set_summary(fact_set: ClassificationFactSet) -> dict[str, object]:
    """Return JSON-safe fact-set audit summary."""

    return {
        "fact_count": fact_set.fact_count,
        "fact_keys": sorted(fact_set.facts),
        "numeric_fact_count": len(fact_set.numeric_facts),
        "source_hashes": list(fact_set.source_hashes),
    }


def candidate_validation_summary(
    decision: CandidateSelectionDecision,
) -> dict[str, object]:
    """Return JSON-safe candidate validation summary."""

    return {
        "selected_code": decision.selected_code,
        "original_code": decision.original_code,
        "proposed_code": decision.proposed_code,
        "decision": "clarification_required" if decision.needs_clarification else "selected",
        "confidence_cap": decision.confidence_cap,
        "high_confidence_allowed": decision.high_confidence_allowed,
        "schema_missing_attributes": list(decision.schema_missing_attributes),
        "rule_notes": list(decision.rule_notes),
        "blocking_rule_reasons": list(decision.blocking_rule_reasons),
        "candidates": [
            validation.model_dump(mode="json")
            for validation in decision.validation_results
        ],
    }


def _append_unique_candidate(
    candidates: list[ClassificationCandidate],
    candidate: ClassificationCandidate,
) -> None:
    code = _digits(candidate.taric_code)
    if not code:
        return
    if any(_digits(existing.taric_code) == code for existing in candidates):
        return
    candidates.append(candidate)


def _apply_chapter39_validation_outcome(
    validation_results: list[CandidateValidationResult],
    outcome: Chapter39GuardrailOutcome,
) -> None:
    selected_code = _digits(outcome.selected_code or "")
    rejected_codes = {
        _digits(code)
        for code in outcome.rejected_codes
        if _digits(code)
    }
    reason = outcome.reason
    for result in validation_results:
        code = _digits(result.taric_code)
        if code == selected_code and reason:
            if reason not in result.reasons:
                result.reasons.append(reason)
            result.fact_matches = max(result.fact_matches, 1)
            result.score = max(result.score, 100.0)
        if code in rejected_codes:
            result.passed = False
            if "primary-form versus finished-pipe evidence" not in result.fact_conflicts:
                result.fact_conflicts.append("primary-form versus finished-pipe evidence")
            if reason not in result.reasons:
                result.reasons.append(reason)
            result.score = min(result.score, -100.0)


def _facts_from_text(text: str) -> dict[str, str]:
    normalized = _normalize_text(text)
    tokens = _canonical_tokens(normalized)
    facts: dict[str, str] = {}

    if re.search(r"\bsoap\s+noodles?\b", normalized):
        facts["soap_presentation"] = "noodles"

    if "used" in tokens:
        facts["condition"] = "used"
    elif "new" in tokens:
        facts["condition"] = "new"
    if "fresh" in tokens:
        facts["condition"] = "fresh"
    if "frozen" in tokens:
        facts["condition"] = "frozen"
    if "petrol" in tokens:
        facts["fuel_type"] = "petrol"
    elif "diesel" in tokens:
        facts["fuel_type"] = "diesel"
    elif "electric" in tokens:
        facts["fuel_type"] = "electric"
    if "recorded" in tokens:
        facts["recording_state"] = "recorded"
    elif "blank" in tokens:
        facts["recording_state"] = "blank"
    if "part" in tokens:
        facts["standalone_or_part"] = "part"
    elif "complete" in tokens:
        facts["standalone_or_part"] = "complete"
    if "nonalcoholic" in tokens:
        facts["alcohol_strength"] = "0"
    elif "alcoholic" in tokens:
        facts["alcohol_strength"] = "alcoholic"
    if "cotton" in tokens or "synthetic" in tokens:
        majority_material = _majority_material(normalized)
        if majority_material:
            facts["fiber_composition"] = normalized
            facts["material"] = majority_material
        elif "%" in normalized and ("cotton" in tokens or "synthetic" in tokens):
            facts["fiber_composition"] = normalized
        elif "cotton" in tokens and "synthetic" not in tokens:
            facts.setdefault("material", "cotton")
        elif "synthetic" in tokens and "cotton" not in tokens:
            facts.setdefault("material", "synthetic")
    for material in ("steel", "copper", "aluminium", "wood", "metal", "ceramic", "concrete", "leather", "plastic"):
        if material in tokens:
            facts.setdefault("material", material)
            break
    for garment in ("dress", "shirt", "tshirt"):
        if garment in tokens:
            facts["garment_type"] = garment
    if "knitted" in tokens:
        facts["construction"] = "knitted"
    elif "woven" in tokens:
        facts["construction"] = "woven"
    if "tomato" in tokens:
        facts["species"] = "tomatoes"
    if "beef" in tokens:
        facts["species"] = "beef"
    if "boneless" in tokens:
        facts["cut_or_form"] = "boneless"
    if "acetone" in tokens:
        facts["chemical_identity"] = "acetone"
    if "preparation" in tokens:
        facts["preparation_method"] = "preparation"
    if "toy" in tokens:
        facts["function"] = "toy"
    elif "display" in tokens:
        facts["function"] = "display"
    elif "medical" in tokens:
        facts["function"] = "medical"
    elif "camera" in tokens:
        facts["function"] = "camera"
    if "ferrule" in tokens or "plug" in tokens:
        facts["article_form"] = "ferrule plug"
    if "laptop" in tokens:
        facts.setdefault("article_form", "laptop")
    if _numeric_facts(text, source="description"):
        facts["dimensions"] = normalized
    facts.update(_chapter39_facts_from_text(normalized))
    return facts


def _chapter39_facts_from_text(text: str) -> dict[str, str]:
    facts: dict[str, str] = {}
    material_terms = _term_matches(
        text,
        (
            "high-density polyethylene",
            "high density polyethylene",
            "polyethylene",
            "hostalen",
            "hdpe",
            "pe",
        ),
    )
    if material_terms:
        facts["material_family"] = "polyethylene"
        facts["material"] = "polyethylene"
        if any(term in material_terms for term in ("hdpe", "hostalen", "high-density polyethylene", "high density polyethylene")):
            facts["polymer_type"] = "hdpe"

    primary_terms = _term_matches(
        text,
        (
            "primary forms",
            "primary form",
            "granules",
            "granule",
            "resins",
            "resin",
            "compounds",
            "compound",
            "pellets",
            "pellet",
            "powders",
            "powder",
            "pallets",
            "pallet",
            "bags",
            "bag",
            "bulk",
        ),
    )
    if primary_terms:
        facts["primary_form_evidence"] = ", ".join(primary_terms)
        facts["packaging"] = ", ".join(
            term for term in primary_terms if term in {"bags", "bag", "pallets", "pallet", "bulk"}
        ) or ", ".join(primary_terms)

    finished_terms = _term_matches(
        text,
        (
            "wall thickness",
            "pipe dimensions",
            "diameter",
            "length",
            "pieces",
            "coils",
            "bundles",
            "fittings",
        ),
    )
    if finished_terms:
        facts["finished_article_evidence"] = ", ".join(finished_terms)
        facts["article_form"] = "finished pipe"

    application_terms = _term_matches(
        text,
        (
            "for pipe production",
            "pipe application",
            "pipe grade",
            "for pipes",
            "hdpe pipe",
        ),
    )
    if application_terms:
        facts["intended_use"] = ", ".join(application_terms)

    density = _density_from_text(text)
    if density is not None:
        facts["density_value"] = density
        facts["density"] = density
    document_codes = _document_hs_codes_from_text(text)
    if document_codes:
        facts["document_hs_codes"] = ", ".join(document_codes)
    return facts


def _density_from_text(text: str) -> str | None:
    density_match = re.search(
        r"(?:density|specific\s+gravity)[^0-9]{0,24}(?P<value>\d+(?:[.,]\d+)?)",
        text,
    )
    if density_match is not None:
        return density_match.group("value").replace(",", ".")
    unit_match = re.search(r"(?P<value>\d+(?:[.,]\d+)?)\s*g\s*/\s*cm(?:3|³)", text)
    if unit_match is not None:
        return unit_match.group("value").replace(",", ".")
    return None


def _document_hs_codes_from_text(text: str) -> list[str]:
    codes: list[str] = []
    for match in re.finditer(
        r"(?:document|source|hs|cn|taric)[^;,.]{0,36}\b(?P<code>\d{6,10})\b",
        text,
    ):
        code = match.group("code")
        if code not in codes:
            codes.append(code)
    return codes


def _term_matches(text: str, terms: Sequence[str]) -> list[str]:
    matches: list[str] = []
    for term in terms:
        pattern = rf"(?<![\w'-]){re.escape(term)}(?![\w'-])"
        match = re.search(pattern, text)
        if match and not _negative_before_term(text, match.start()) and term not in matches:
            matches.append(term)
    return matches


def _negative_before_term(text: str, start: int) -> bool:
    prefix = text[max(0, start - 24) : start]
    return bool(re.search(r"\b(no|not|without|absent)\s+(?:finished\s+)?$", prefix))


def _validate_candidates(
    fact_set: ClassificationFactSet,
    candidates: Sequence[ClassificationCandidate],
    *,
    schema_registry: AttributeSchemaRegistry | None = None,
) -> list[CandidateValidationResult]:
    registry = schema_registry or AttributeSchemaRegistry()
    fact_tokens = _fact_tokens(fact_set)
    candidate_token_sets = [_canonical_tokens(candidate.description) for candidate in candidates]
    common_tokens = set.intersection(*candidate_token_sets) if candidate_token_sets else set()
    results: list[CandidateValidationResult] = []
    for candidate, candidate_tokens in zip(candidates, candidate_token_sets, strict=False):
        discriminating_tokens = candidate_tokens - common_tokens
        fact_matches = len(fact_tokens & discriminating_tokens)
        fact_matches += _priority_match_bonus(fact_tokens, discriminating_tokens)
        fact_conflicts = _fact_conflicts(fact_tokens, candidate_tokens)
        attribute_conflicts = _attribute_conflicts(fact_tokens, candidate_tokens)
        attribute_matches, required_attributes_missing = _candidate_required_attribute_coverage(
            fact_set,
            candidate,
            registry,
        )
        numeric_matches, numeric_conflicts, numeric_evidence = _numeric_validation(
            fact_set,
            candidate.description,
        )
        residual = _is_residual(candidate.description)
        score = (
            fact_matches * 10
            + numeric_matches * 5
            - len(fact_conflicts) * 60
            - len(numeric_conflicts) * 60
            - (4 if residual and fact_matches == 0 else 0)
        )
        reasons: list[str] = []
        if fact_matches:
            reasons.append(f"Matched {fact_matches} discriminating fact(s).")
        if fact_conflicts:
            reasons.append("Conflicts with: " + ", ".join(fact_conflicts))
        if numeric_matches:
            reasons.append("Numeric product facts fit this candidate.")
        if numeric_conflicts:
            reasons.append("Numeric product facts do not fit this candidate.")
        if required_attributes_missing:
            reasons.append(
                "Required product attributes still need confirmation: "
                + ", ".join(required_attributes_missing[:4])
                + ("." if len(required_attributes_missing) <= 4 else ", ...")
            )
        if residual:
            reasons.append("Residual/Other candidate.")
        results.append(
            CandidateValidationResult(
                taric_code=candidate.taric_code,
                passed=not fact_conflicts and not numeric_conflicts,
                fact_matches=fact_matches,
                fact_conflicts=fact_conflicts,
                numeric_matches=numeric_matches,
                numeric_conflicts=numeric_conflicts,
                attribute_matches=attribute_matches,
                attribute_conflicts=attribute_conflicts,
                required_attributes_missing=required_attributes_missing,
                numeric_evidence=numeric_evidence,
                residual=residual,
                score=score,
                reasons=reasons,
            )
        )
    return results


def _missing_decisive_attributes(
    fact_set: ClassificationFactSet,
    candidates: Sequence[ClassificationCandidate],
) -> list[str]:
    candidate_token_sets = [_canonical_tokens(candidate.description) for candidate in candidates]
    has_residual = any(_is_residual(candidate.description) for candidate in candidates)
    blockers: list[str] = []
    for label, group, fact_keys, is_numeric in DISTINCTION_GROUPS:
        if is_numeric:
            if any(fact.unit_kind in group for fact in fact_set.numeric_facts):
                continue
            if _candidate_numeric_group_varies(candidates, group):
                blockers.append(label)
            continue
        if any(key in fact_set.facts for key in fact_keys):
            continue
        candidate_values = {
            token
            for tokens in candidate_token_sets
            for token in (tokens & group)
        }
        if len(candidate_values) < 2:
            continue
        if has_residual and label in {"article form", "material", "fiber composition"}:
            continue
        blockers.append(label)
    return blockers


def _candidate_required_attribute_coverage(
    fact_set: ClassificationFactSet,
    candidate: ClassificationCandidate,
    schema_registry: AttributeSchemaRegistry,
) -> tuple[list[str], list[str]]:
    """Return covered and missing required schema attributes for one candidate."""

    code = _digits(candidate.taric_code)
    if len(code) < 2:
        return [], []
    try:
        schema = schema_registry.get_schema_for_chapter(code).attribute_schema
    except ValueError:
        return [], []

    matches: list[str] = []
    missing: list[str] = []
    for attribute in schema.attributes:
        if attribute.requirement is not AttributeRequirement.REQUIRED:
            continue
        if _fact_set_covers_attribute(fact_set, attribute.key):
            matches.append(attribute.label)
        else:
            missing.append(attribute.label)
    return matches, missing


def _attribute_conflicts(fact_tokens: set[str], candidate_tokens: set[str]) -> list[str]:
    """Return attribute labels whose fact values conflict with a candidate."""

    conflicts: list[str] = []
    for label, group, _fact_keys, _is_numeric in DISTINCTION_GROUPS:
        fact_group = fact_tokens & group
        candidate_group = candidate_tokens & group
        if fact_group and candidate_group and fact_group.isdisjoint(candidate_group):
            conflicts.append(label)
    if "cocoa" in fact_tokens and "no_cocoa" in candidate_tokens:
        conflicts.append("ingredient composition")
    return conflicts


def _fact_set_covers_attribute(
    fact_set: ClassificationFactSet,
    attribute_key: str,
) -> bool:
    aliases = {
        "primary_material": ("material", "fiber_composition", "metal_composition"),
        "material": ("material", "primary_material", "fiber_composition"),
        "materials": ("material", "fiber_composition"),
        "fiber_composition": ("fiber_composition", "material"),
        "composition": ("composition", "fiber_composition", "ingredient_composition"),
        "ingredient_composition": ("ingredient_composition", "composition", "fiber_composition"),
        "function": ("function", "intended_use", "article_form", "garment_type"),
        "intended_use": ("intended_use", "function"),
        "condition": ("condition", "condition_or_processing"),
        "condition_or_processing": ("condition", "condition_or_processing"),
        "processing": ("processing", "condition", "preparation_method"),
        "preparation_method": ("preparation_method", "processing"),
        "article_form": ("article_form", "garment_type", "cut_or_form"),
        "garment_type": ("garment_type", "article_form"),
        "construction": ("construction",),
        "standalone_or_part": ("standalone_or_part", "article_form"),
        "technical_specs": ("technical_specs", "dimensions", "power_rating", "engine_capacity"),
        "power_rating": ("power_rating", "engine_capacity", "dimensions"),
        "metal_composition": ("metal_composition", "material"),
        "chemical_identity": ("chemical_identity",),
        "purity": ("purity",),
        "form": ("form", "article_form"),
        "species": ("species",),
        "cut_or_form": ("cut_or_form", "article_form"),
        "alcohol_strength": ("alcohol_strength",),
        "packaging": ("packaging",),
    }
    keys = aliases.get(attribute_key, (attribute_key,))
    if any(key in fact_set.facts for key in keys):
        return True
    if attribute_key in {"dimensions", "power_rating", "technical_specs"} and fact_set.numeric_facts:
        return True
    return False


def _best_supported_result(
    results: Sequence[CandidateValidationResult],
) -> CandidateValidationResult | None:
    passed = [result for result in results if result.passed]
    if not passed:
        return None
    if all(result.fact_matches == 0 and result.numeric_matches == 0 for result in passed):
        return _residual_fallback(passed)
    return sorted(passed, key=lambda result: (result.score, result.fact_matches, result.numeric_matches), reverse=True)[0]


def _residual_fallback(
    results: Sequence[CandidateValidationResult],
) -> CandidateValidationResult | None:
    residuals = [result for result in results if result.passed and result.residual]
    if residuals:
        return sorted(residuals, key=lambda result: result.score, reverse=True)[0]
    passed = [result for result in results if result.passed]
    return passed[0] if len(passed) == 1 else None


def _high_confidence_allowed(
    selected: CandidateValidationResult,
    results: Sequence[CandidateValidationResult],
) -> bool:
    if not selected.passed:
        return False
    if selected.residual and selected.fact_matches == 0 and selected.numeric_matches == 0:
        return False
    competing = [
        result
        for result in results
        if result.taric_code != selected.taric_code and result.passed
    ]
    if competing and selected.required_attributes_missing:
        return False
    if competing and selected.fact_matches == 0 and selected.numeric_matches == 0:
        return False
    return True


def _fact_tokens(fact_set: ClassificationFactSet) -> set[str]:
    text = " ".join(fact_set.facts.values()).replace("_", " ")
    tokens = _canonical_tokens(text)
    if fact_set.facts.get("retail_or_measured_dose") in {"true", "yes", "1"}:
        tokens.update({"measured", "dose", "medicament"})
    material = fact_set.facts.get("material")
    if material == "cotton":
        tokens.discard("synthetic")
    elif material == "synthetic":
        tokens.discard("cotton")
    for fact in fact_set.numeric_facts:
        if fact.unit_kind == "percentage" and fact.value == 0:
            tokens.add("nonalcoholic")
        elif fact.unit_kind == "percentage" and fact.value > 0:
            tokens.add("alcoholic")
    return tokens


def _priority_match_bonus(fact_tokens: set[str], candidate_tokens: set[str]) -> int:
    priority_tokens = {
        "toy",
        "display",
        "medical",
        "camera",
        "preparation",
        "medicament",
        "tablet",
        "dose",
        "part",
        "complete",
        "phone",
        "router",
        "ferrule",
        "plug",
    }
    return len((fact_tokens & candidate_tokens) & priority_tokens) * 2


def _fact_conflicts(fact_tokens: set[str], candidate_tokens: set[str]) -> list[str]:
    conflicts: list[str] = []
    for group in CONFLICT_GROUPS:
        fact_group = fact_tokens & group
        candidate_group = candidate_tokens & group
        if fact_group and candidate_group and fact_group.isdisjoint(candidate_group):
            conflicts.append("/".join(sorted(fact_group)) + " vs " + "/".join(sorted(candidate_group)))
    if "cocoa" in fact_tokens and "no_cocoa" in candidate_tokens:
        conflicts.append("cocoa vs not containing cocoa")
    return conflicts


def _numeric_validation(
    fact_set: ClassificationFactSet,
    description: str,
) -> tuple[int, list[str], list[ClassificationNumericEvidence]]:
    ranges = _numeric_ranges(description)
    matches = 0
    conflicts: list[str] = []
    evidence: list[ClassificationNumericEvidence] = []
    for fact in fact_set.numeric_facts:
        compatible = [candidate_range for candidate_range in ranges if candidate_range[0] == fact.unit_kind]
        if not compatible:
            continue
        matching_range = next(
            (candidate_range for candidate_range in compatible if _range_contains(candidate_range, fact.value)),
            None,
        )
        if matching_range is not None:
            matches += 1
            evidence.append(
                ClassificationNumericEvidence(
                    unit_kind=fact.unit_kind,
                    value=fact.value,
                    source=fact.source,
                    outcome="matched",
                    candidate_range=_format_numeric_range(matching_range),
                )
            )
        else:
            conflicts.append(f"{fact.value:g} {fact.unit_kind}")
            evidence.append(
                ClassificationNumericEvidence(
                    unit_kind=fact.unit_kind,
                    value=fact.value,
                    source=fact.source,
                    outcome="conflict",
                    candidate_range=", ".join(_format_numeric_range(candidate_range) for candidate_range in compatible),
                )
            )
    return matches, conflicts, evidence


def _format_numeric_range(
    candidate_range: tuple[str, float | None, bool, float | None, bool],
) -> str:
    """Return a compact range summary for numeric evidence metadata."""

    unit_kind, lower, lower_inclusive, upper, upper_inclusive = candidate_range
    unit_label = {
        "volume_cm3": "cm3",
        "mass_kg": "kg",
        "length_m": "m",
        "percentage": "%",
    }.get(unit_kind, unit_kind)
    if lower is not None and upper is not None:
        lower_op = ">=" if lower_inclusive else ">"
        upper_op = "<=" if upper_inclusive else "<"
        return f"{lower_op} {lower:g} and {upper_op} {upper:g} {unit_label}"
    if lower is not None:
        lower_op = "at least" if lower_inclusive else "more than"
        return f"{lower_op} {lower:g} {unit_label}"
    if upper is not None:
        upper_op = "not exceeding" if upper_inclusive else "less than"
        return f"{upper_op} {upper:g} {unit_label}"
    return unit_label


def _candidate_numeric_group_varies(
    candidates: Sequence[ClassificationCandidate],
    group: frozenset[str],
) -> bool:
    range_buckets = set()
    for candidate in candidates:
        for candidate_range in _numeric_ranges(candidate.description):
            if candidate_range[0] in group:
                range_buckets.add((candidate_range[0], candidate_range[1], candidate_range[3]))
    return len(range_buckets) > 1


def _numeric_facts(text: str, *, source: str) -> list[ClassificationNumericFact]:
    facts: list[ClassificationNumericFact] = []
    pattern = re.compile(
        rf"(?P<value>{NUMBER_PATTERN})\s*(?P<unit>{UNIT_PATTERN})\b",
        flags=re.IGNORECASE | re.UNICODE,
    )
    for match in pattern.finditer(_plain_text(text)):
        unit = _normalize_unit(match.group("unit"))
        value = _normalize_number(match.group("value"))
        if unit is None or value is None:
            continue
        unit_kind, multiplier = unit
        facts.append(
            ClassificationNumericFact(
                value=value * multiplier,
                unit_kind=unit_kind,
                source=source,
            )
        )
    return facts


def _numeric_ranges(text: str) -> list[tuple[str, float | None, bool, float | None, bool]]:
    cleaned = _plain_text(text)
    ranges: list[tuple[str, float | None, bool, float | None, bool]] = []
    for match in re.finditer(
        rf"(?P<lower>{NUMBER_PATTERN})\s*[-–]\s*(?P<upper>{NUMBER_PATTERN})\s*(?P<unit>{UNIT_PATTERN})\b",
        cleaned,
        flags=re.IGNORECASE | re.UNICODE,
    ):
        unit = _normalize_unit(match.group("unit"))
        lower = _normalize_number(match.group("lower"))
        upper = _normalize_number(match.group("upper"))
        if unit is None or lower is None or upper is None:
            continue
        unit_kind, multiplier = unit
        ranges.append((unit_kind, lower * multiplier, True, upper * multiplier, True))

    constraints: dict[str, dict[str, tuple[float, bool]]] = {}
    qualifier_pattern = re.compile(
        rf"(?P<qualifier>not\s+exceeding|not\s+more\s+than|no\s+more\s+than|up\s+to|"
        rf"less\s+than|below|under|exceeding|more\s+than|over|above|<=|<|>=|>)\s*"
        rf"(?P<value>{NUMBER_PATTERN})\s*(?P<unit>{UNIT_PATTERN})\b",
        flags=re.IGNORECASE | re.UNICODE,
    )
    for match in qualifier_pattern.finditer(cleaned):
        unit = _normalize_unit(match.group("unit"))
        value = _normalize_number(match.group("value"))
        if unit is None or value is None:
            continue
        unit_kind, multiplier = unit
        numeric_value = value * multiplier
        unit_constraints = constraints.setdefault(unit_kind, {})
        qualifier = re.sub(r"\s+", " ", match.group("qualifier").casefold())
        if qualifier in {"not exceeding", "not more than", "no more than", "up to", "<="}:
            unit_constraints["upper"] = (numeric_value, True)
        elif qualifier in {"less than", "below", "under", "<"}:
            unit_constraints["upper"] = (numeric_value, False)
        elif qualifier in {"exceeding", "more than", "over", "above", ">"}:
            unit_constraints["lower"] = (numeric_value, False)
        elif qualifier == ">=":
            unit_constraints["lower"] = (numeric_value, True)
    for unit_kind, bounds in constraints.items():
        lower = bounds.get("lower")
        upper = bounds.get("upper")
        ranges.append(
            (
                unit_kind,
                lower[0] if lower else None,
                lower[1] if lower else False,
                upper[0] if upper else None,
                upper[1] if upper else True,
            )
        )
    return ranges


def _range_contains(
    candidate_range: tuple[str, float | None, bool, float | None, bool],
    value: float,
) -> bool:
    _, lower, lower_inclusive, upper, upper_inclusive = candidate_range
    if lower is not None:
        if lower_inclusive and value < lower:
            return False
        if not lower_inclusive and value <= lower:
            return False
    if upper is not None:
        if upper_inclusive and value > upper:
            return False
        if not upper_inclusive and value >= upper:
            return False
    return True


def _canonical_tokens(text: str) -> set[str]:
    normalized = _normalize_text(text)
    tokens: set[str] = set()
    if "second hand" in normalized or "second-hand" in normalized or "втора употреба" in normalized:
        tokens.add("used")
    if "spark-ignition" in normalized or "spark ignition" in normalized:
        tokens.add("petrol")
    if "compression-ignition" in normalized or "compression ignition" in normalized:
        tokens.add("diesel")
    if "parts and accessories" in normalized:
        tokens.add("part")
    elif "automatic data-processing machines" in normalized or "automatic data processing machines" in normalized:
        tokens.add("complete")
    if "man-made" in normalized or "man made" in normalized or "synthetic fibres" in normalized:
        tokens.add("synthetic")
    if "non-alcoholic" in normalized or "non alcoholic" in normalized or "0.0%" in normalized:
        tokens.add("nonalcoholic")
    elif "beer" in normalized:
        tokens.add("alcoholic")
    if "not containing cocoa" in normalized:
        tokens.add("no_cocoa")
    if "measured doses" in normalized:
        tokens.update({"measured", "dose", "medicament"})
    if "light sources" in normalized:
        tokens.add("light_source")
    if "lighting fittings" in normalized:
        tokens.add("lighting_fitting")
    if "light-emitting diode lamps" in normalized:
        tokens.add("lamp")
    for raw_token in re.findall(r"[\w'-]+", normalized, flags=re.UNICODE):
        token = raw_token.strip("-'")
        if len(token) <= 2 or token in STOPWORDS:
            continue
        canonical = TOKEN_ALIASES.get(token)
        if canonical:
            tokens.add(canonical)
        else:
            tokens.add(token[:-1] if token.endswith("s") and len(token) > 4 else token)
    return tokens


def _is_residual(description: str) -> bool:
    leaf = _leaf_text(description)
    normalized_leaf = _normalize_text(leaf)
    if any(
        re.search(rf"(?<![\w'-]){re.escape(term)}(?![\w'-])", normalized_leaf)
        for term in RESIDUAL_TERMS - {"other", "others", "други"}
    ):
        return True
    if not re.match(r"^(other|others|други)(?:\b|$)", normalized_leaf):
        return False
    remainder = re.sub(r"^(other|others|други)\b", "", normalized_leaf).strip()
    if not remainder:
        return True
    remainder_tokens = _canonical_tokens(remainder)
    return not bool(remainder_tokens - GENERIC_RESIDUAL_TOKENS)


def _majority_material(text: str) -> str | None:
    matches = re.findall(
        rf"(?P<value>{NUMBER_PATTERN})\s*(?:%|percent)\s*(?P<material>cotton|polyester|synthetic|man-made)",
        text,
        flags=re.IGNORECASE | re.UNICODE,
    )
    best: tuple[float, str] | None = None
    for raw_value, raw_material in matches:
        value = _normalize_number(raw_value)
        if value is None:
            continue
        material = "synthetic" if raw_material.casefold() in {"polyester", "synthetic", "man-made"} else "cotton"
        if best is None or value > best[0]:
            best = (value, material)
    return best[1] if best else None


def _leaf_text(description: str) -> str:
    text = _normalize_text(description)
    if ":" in text:
        text = text.rsplit(":", 1)[-1]
    return text.strip()


def _plain_text(text: str) -> str:
    cleaned = re.sub(r"<\s*sup\s*>\s*3\s*<\s*/\s*>", "3", text or "", flags=re.IGNORECASE)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = cleaned.replace("\xa0", " ")
    return re.sub(r"\s+", " ", cleaned).strip()


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", _plain_text(text).casefold()).strip()


def _normalize_number(value: str) -> float | None:
    compact = re.sub(r"[\s\u00a0]", "", value or "")
    if not compact:
        return None
    if "," in compact and "." not in compact:
        groups = compact.split(",")
        compact = "".join(groups) if len(groups[-1]) == 3 else compact.replace(",", ".")
    else:
        compact = compact.replace(",", "")
    try:
        return float(compact)
    except ValueError:
        return None


def _normalize_unit(unit: str) -> tuple[str, float] | None:
    normalized = re.sub(r"\s+", " ", (unit or "").casefold().replace("\xa0", " ")).strip()
    return UNIT_ALIASES.get(normalized)


def _digits(value: str) -> str:
    return "".join(character for character in value if character.isdigit())


def _clarification_question(blockers: Sequence[str]) -> str:
    if not blockers:
        return "Please provide the missing product characteristics needed for classification."
    if len(blockers) == 1:
        return f"Please provide the {blockers[0]} needed to distinguish the possible TARIC candidates."
    return (
        "Please provide the following product characteristics needed to distinguish "
        f"the possible TARIC candidates: {', '.join(blockers)}."
    )
