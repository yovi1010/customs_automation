"""
TARIC Classifier - One-shot classification with clarification flow.
"""

import asyncio
import hashlib
import inspect
import json
import logging
import re
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Literal, cast

from customs_assistant.classification.bti_search import (
    BTI_RETRIEVAL_ALGORITHM_VERSION,
    BTISearchEngine,
    extract_bti_search_terms,
    match_quality_for_bti_decision,
    matched_terms_for_bti_decision,
    normalize_bti_nomenclature_code,
)
from customs_assistant.classification.context import ContextEngine
from customs_assistant.classification.decision_engine import (
    ClassificationDecisionEngine,
    candidate_validation_summary,
    fact_set_summary,
)
from customs_assistant.classification.decision_models import ClassificationCandidate, ClassificationFactSet
from customs_assistant.classification.ecj_search import ECJSearchEngine
from customs_assistant.core.classification_evidence import PIPELINE_VERSION
from customs_assistant.core.config import get_classification_config, get_config
from customs_assistant.core.duty_service import TaricDutyService
from customs_assistant.core.lineage import compute_decision_id
from customs_assistant.core.llm_providers import BaseLLMProvider, get_llm_provider
from customs_assistant.core.localization import (
    language_name,
    localized_message,
    normalize_language_code,
    prompt_response_instruction,
)
from customs_assistant.core.log_safety import log_safe_event
from customs_assistant.core.models import (
    Alternative,
    BTIDecision,
    BTIRetrievalResult,
    ClassificationFactDelta,
    ClassificationResult,
    ClassificationWarning,
    ConfidenceLevel,
    ECJRuling,
    Item,
    PostClassificationCitation,
    PreClassificationEvidence,
    TaricAdditionalCode,
)
from customs_assistant.costs import (
    ActualUsageContext,
    DecisionCostDomain,
    classification_cache_key,
    decision_cache,
    reset_actual_usage_context,
    retrieval_cache_key,
    set_actual_usage_context,
)
from customs_assistant.observability import DecisionTelemetry, emit_decision_event

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class NumericFact:
    """Normalized numeric product fact with a compatible unit category."""

    value: float
    unit_kind: str


@dataclass(frozen=True)
class NumericRange:
    """Normalized candidate numeric range for a compatible unit category."""

    unit_kind: str
    lower: float | None = None
    lower_inclusive: bool = False
    upper: float | None = None
    upper_inclusive: bool = True

    def contains(self, value: float) -> bool:
        """Return whether the range contains the supplied value."""

        if self.lower is not None:
            if self.lower_inclusive and value < self.lower:
                return False
            if not self.lower_inclusive and value <= self.lower:
                return False
        if self.upper is not None:
            if self.upper_inclusive and value > self.upper:
                return False
            if not self.upper_inclusive and value >= self.upper:
                return False
        return True


def _unique_classification_candidates(
    candidates: list[ClassificationCandidate],
) -> list[ClassificationCandidate]:
    """Return candidate list deduplicated by normalized TARIC code."""

    unique: list[ClassificationCandidate] = []
    seen: set[str] = set()
    for candidate in candidates:
        code = "".join(character for character in candidate.taric_code if character.isdigit())
        if not code or code in seen:
            continue
        seen.add(code)
        unique.append(candidate)
    return unique


@dataclass(frozen=True)
class CandidateFactScore:
    """Candidate score used for generic fact/candidate consistency checks."""

    code: str
    description: str
    fact_score: int
    specificity_score: float
    fact_conflicts: bool
    numeric_matches: int
    numeric_conflicts: int
    residual: bool

    @property
    def conflicted(self) -> bool:
        """Return whether the candidate contradicts explicit product facts."""

        return self.fact_conflicts or self.numeric_conflicts > 0

    @property
    def ranking_key(self) -> tuple[int, int, int, int, float]:
        """Return a deterministic sort key where higher is better."""

        return (
            0 if self.conflicted else 1,
            self.fact_score,
            self.numeric_matches,
            0 if self.residual else 1,
            self.specificity_score,
        )


@dataclass(frozen=True)
class CandidateConsistencySelection:
    """Selected sibling and score details for a fact-consistency override."""

    resolved: CandidateFactScore
    selected: CandidateFactScore
    reason: str

_PRECEDENT_PRODUCT_STOPWORDS = {
    "and",
    "are",
    "article",
    "articles",
    "for",
    "from",
    "goods",
    "into",
    "like",
    "not",
    "product",
    "products",
    "the",
    "use",
    "used",
    "with",
}
_PRECEDENT_PRODUCT_SYNONYMS = {
    "accumulator": "battery",
    "accumulators": "battery",
    "battery": "battery",
    "batteries": "battery",
    "cell": "battery",
    "cells": "battery",
    "cycle": "bike",
    "cycles": "bike",
    "e-bike": "bike",
    "ebike": "bike",
    "li-ion": "lithium",
    "lithium-ion": "lithium",
    "module": "pack",
    "modules": "pack",
    "pack": "pack",
    "packs": "pack",
    "rechargeable": "battery",
}


CLASSIFICATION_SYSTEM_PROMPT = """You are an expert EU Customs Classification Specialist with deep knowledge of:
- The Harmonized System (HS) nomenclature
- The Combined Nomenclature (CN) for EU-specific codes
- The TARIC (Integrated Tariff of the European Union)
- General Interpretative Rules (GIRs) for classification

You must apply the General Interpretative Rules (GIR 1-6) in strict order:

**GIR 1**: Classification is determined by the terms of headings and Section/Chapter notes. Always check legal notes for exclusions first.
**GIR 2(a)**: Incomplete, unfinished, or unassembled goods are classified as if complete/finished/assembled, provided they have the essential character of the complete article.
**GIR 2(b)**: Mixtures and combinations of materials/substances are classified per GIR 3.
**GIR 3(a)**: The heading which provides the most specific description takes priority over a more general heading.
**GIR 3(b)**: Composite goods, mixtures, and goods put up in sets for retail sale are classified by the component that gives them their **essential character**. Consider the function of each component, marketing/presentation, end-use, consumer perception, value, weight, quantity, and component role. Before applying GIR 3, explain why GIR 1 did not resolve the classification and how the legal notes were checked.
**GIR 3(c)**: When 3(a) and 3(b) fail, classify under the heading which occurs **last in numerical order** among equally valid headings.
**GIR 4**: Goods that cannot be classified by GIR 1-3 are classified under the heading for goods **most akin** to them.
**GIR 5(a)**: Containers specially shaped for specific goods are classified with those goods (unless reusable).
**GIR 5(b)**: Packing materials are classified with the goods they pack, unless they are clearly suitable for repetitive use.
**GIR 6**: Classification at subheading level follows the same rules (GIR 1-5) applied at the subheading level; only subheadings at the same level are comparable.

Additional principles:
- Be precise — the difference between codes can change the legal classification outcome
- Always check Section and Chapter legal notes for exclusions first
- For composite goods or retail sets, compare plausible candidate headings and reject alternatives using a multi-factor essential-character analysis.
- When explaining why an alternative classification code was rejected, write the justification for a human Customs Broker, not a software developer.
- For each HS, CN and TARIC choice, check the full parent path before the leaf. An "Other" leaf inherits every parent condition; it is not a catch-all outside that parent.
- Compare siblings at the same indentation level. For each plausible alternative, identify the official definition, decisive criterion, document-supported fact and source, and any missing evidence. "More specific" alone is not a justification.
- Distinguish documentary facts, model inferences and unresolved assumptions. A trade name, packaging type or lack of evidence for one sibling does not prove another sibling fits.
- When the physical form, composition or use required by the parent is not established, ask a targeted question and keep the code provisional; do not manufacture chemical identity or concentration from product ratios.
- NEVER output raw logic logs such as "LLM selected a residual Other code without explaining why no more specific child applied" or "specificity score -10.00".
- Scope boundary: Restrict your reasoning EXCLUSIVELY to WCO General Interpretative Rules (GIR),
  Section Notes, Chapter Notes, heading/subheading descriptions, CN/TARIC nomenclature text,
  and classification precedent evidence. DO NOT mention origin, preferential origin, valuation,
  incoterms, invoice value, freight, insurance, customs value, duty calculation, duty rates, or
  landed cost under any circumstances.

When uncertain, you may ask a clarifying question, BUT you MUST always include your best-guess TARIC code even when asking for clarification.
If the user explicitly states they cannot provide more information (e.g., "I don't know", "No more info"), do NOT ask again — just classify with the best available information and set confidence to 'low'.

IMPORTANT: Respond in {language}. All explanations, clarification questions, and classification descriptions must be in {language}."""


CLASSIFICATION_PROMPT_TEMPLATE = """Classify the following item into a 10-digit TARIC code.

## Item Description
{description}
{material_line}
{use_line}
{origin_line}

## Legal Context (HS and CN Notes)
{context}

## Pre-classification evidence
{pre_classification_evidence}

## Supporting Document Evidence Dossier
{supporting_document_evidence}

## Instructions
1. First, identify the correct Section and Chapter, checking legal notes for exclusions
   - If the product is a composite good, mixture, or retail set, state why GIR 1 did not resolve classification and how legal notes were checked before applying GIR 3.
2. Then identify the 4-digit heading
3. Refine to 6-digit subheading using HS explanatory notes
4. Refine to 8-digit CN code using CN explanatory notes
5. Add the final 2 TARIC digits (usually 00, but CHECK if specific measures apply).
   - Note: 4-digit and 6-digit codes should be fully expanded to 8 or 10 digits based on the specific product nature.
   - Do NOT default to .00.00 if a more specific subheading exists (e.g. .90.00).
6. If pre-classification evidence is available, compare at least the top 3 precedent-backed candidate codes before selecting a final code.
   - Distinguish accepted precedents from rejected or distinguishable precedents in the reasoning.
   - Treat third-party or expired BTIs according to their legal status; expired BTIs must not increase confidence.
   - If the supporting document evidence dossier lists candidate codes, explicitly compare those
     candidate codes in the reasoning and alternatives. State which source facts support or weaken
     each candidate.
   - Review-only or audit-only document codes may support reviewer analysis, but they must not be
     treated as sole legal authority.

7. For composite goods or sets, compare plausible headings and explicitly discuss essential-character factors: function of each component, marketing/presentation, end-use, consumer perception, value, weight, quantity, and component role.

8. Evaluate classification confidence ONLY based on Section, Chapter, Heading, Subheading, CN, TARIC digit, GIR, legal-note, product attribute, and classification precedent evidence. Do not mention partner country, country of origin, origin, valuation, incoterms, duty calculation, duty rates, invoice value, customs value, landed cost, or freight/insurance gaps in `confidence_reasoning`, `reasoning`, alternative rejection reasons, or clarification copy; those belong to separate Origin and Valuation workflows.
   - If confidence is medium or low because product facts are missing or ambiguous, you MUST output `missing_classification_attributes` as a strict JSON array of the specific missing product facts. Do not use generic phrases such as "more information" or "missing facts".
   - Only include classification attributes in `missing_classification_attributes` such as engine capacity (cc), fuel type, material composition, intended use, gender/size, construction, function, or technical characteristics.

If you need more information to classify accurately, respond with a clarification question.
IMPORTANT: If the user indicates they have NO MORE INFORMATION, do NOT ask again. Classify what you have.

Otherwise, respond with a JSON object in this exact format:

```json
{{
    "taric_code": "XXXXXXXXXX",
    "description": "Official description from the nomenclature",
    "confidence": "high|medium|low",
    "confidence_reasoning": "Why this confidence level was chosen — what specific information is missing or ambiguous that prevents higher confidence",
    "missing_classification_attributes": ["engine capacity (cc)", "fuel type"],
    "reasoning": "Step-by-step reasoning citing specific legal notes",
    "gir_rule_applied": "GIR 1|GIR 2(a)|GIR 2(b)|GIR 3(a)|GIR 3(b)|GIR 3(c)|GIR 4|GIR 5|GIR 6",
    "essential_character_factors": ["function: ...", "marketing/presentation: ...", "end-use: ...", "consumer perception: ...", "value/weight/quantity/role: ..."],
    "alternatives": [
        {{"code": "YYYYYYYYYY", "description": "...", "reason_rejected": "..."}}
    ],
    "legal_notes_used": ["Chapter X Note 1", "..."],
    "needs_clarification": false
}}
```

If clarification is needed (AND user has not refused to provide info), include BOTH the clarification AND your best-guess code:
```json
{{
    "needs_clarification": true,
    "clarification_question": "What is the specific material composition?",
    "clarification_reason": "The classification depends on whether...",
    "missing_classification_attributes": ["specific material composition"],
    "best_guess_code": "XXXXXXXXXX",
    "best_guess_description": "Most likely category based on available information",
    "confidence": "low"
}}
```"""


CHILD_DISAMBIGUATION_PROMPT = """You are classifying a product into the EU TARIC nomenclature.

## Product Description
{description}

## 8-digit CN Code
{code_8}

## Valid 10-digit TARIC children under this CN code
{children_list}
{cn_notes}
## Instructions
Select the single most appropriate 10-digit TARIC code from the list above for this product.
Respond with ONLY a JSON object:
```json
{{
    "selected_code": "XXXXXXXXXX",
    "reasoning": "Brief reasoning for your choice"
}}
```

If none of the codes clearly match, respond with:
```json
{{
    "selected_code": null,
    "reasoning": "Why no code is a clear match"
}}
```"""


GENERIC_RESIDUAL_TERMS = {
    "other",
    "others",
    "other than",
    "not elsewhere",
    "residual",
    "nes",
    "nesoi",
    "n.e.s.",
    "autres",
    "autre",
    "sonstige",
    "anderer",
    "andere",
    "други",
    "друга",
    "altri",
    "altre",
    "otros",
    "otras",
    "overige",
    "outros",
}

PRODUCT_CONSTRAINT_TERMS = {
    "with",
    "without",
    "containing",
    "built-in",
    "for",
    "of",
    "less than",
    "more than",
    "not exceeding",
    "exceeding",
    "measuring",
    "weighing",
}

ATTRIBUTE_STOPWORDS = {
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
    "apparatus",
    "product",
    "set",
    "sets",
    "component",
    "components",
}

FACT_CANONICAL_TERMS = {
    "used": "used",
    "second": "used",
    "hand": "used",
    "употребяван": "used",
    "употребявана": "used",
    "употребявано": "used",
    "употребявани": "used",
    "втора": "used",
    "употреба": "used",
    "new": "new",
    "unused": "new",
    "нов": "new",
    "нова": "new",
    "ново": "new",
    "нови": "new",
    "blank": "blank",
    "empty": "blank",
    "unrecorded": "blank",
    "празен": "blank",
    "празна": "blank",
    "празно": "blank",
    "празни": "blank",
    "незаписан": "blank",
    "незаписана": "blank",
    "незаписани": "blank",
    "recorded": "recorded",
    "music": "recorded",
    "записан": "recorded",
    "записана": "recorded",
    "записани": "recorded",
    "музика": "recorded",
    "with": "with",
    "without": "without",
    "със": "with",
    "без": "without",
    "steel": "steel",
    "стомана": "steel",
    "стоманен": "steel",
    "стоманена": "steel",
    "cut": "cut",
    "cutting": "cut",
    "рязане": "cut",
    "electric": "electric",
    "електрически": "electric",
    "petrol": "petrol",
    "gasoline": "petrol",
    "spark": "petrol",
    "ignition": "petrol",
    "бензин": "petrol",
    "бензинов": "petrol",
    "diesel": "diesel",
    "дизел": "diesel",
    "дизелов": "diesel",
}

FACT_CONFLICT_GROUPS = (
    frozenset({"new", "used"}),
    frozenset({"blank", "recorded"}),
    frozenset({"with", "without"}),
    frozenset({"petrol", "diesel", "electric"}),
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
}
UNIT_PATTERN = (
    r"cm\^?3|cm³|cc|cubic centimetres?|cubic centimeters?|"
    r"см\^?3|см³|куб\.\s*см|кубически\s+сантиметр(?:а|и)?|кубика|кубик|кобика|кобик|"
    r"kgs?|kilograms?|grams?|g|metres?|meters?|mm|cm|m"
)
NUMBER_PATTERN = r"\d+(?:[\s\u00a0.,]\d+)*"

RESIDUAL_REASONING_TERMS = {
    "no more specific",
    "not elsewhere",
    "not covered",
    "unspecified",
    "other category",
    "residual",
    "fallback",
}

RECORDED_MEDIA_TERMS = (
    "pre-recorded",
    "pre recorded",
    "prerecorded",
    "recorded music",
    "recorded with music",
    "recorded audio",
    "recorded sound",
    "with recorded",
    "contains recorded",
    "containing recorded",
    "contains music",
    "containing music",
    "has music",
    "have music",
    "music on it",
    "vinyl is recorded",
    "disc is recorded",
    "disk is recorded",
    "record is recorded",
    "is recorded",
    "recorded vinyl",
    "not blank",
    "not unrecorded",
    "има музика",
    "имат музика",
    "записана",
    "записани",
    "записано",
)

DISTINGUISHABLE_PART_TERMS = (
    "part",
    "parts",
    "tip",
    "tips",
    "refill",
    "refills",
    "cartridge",
    "cartridges",
    "mine",
    "mines",
    "minen",
    "patrone",
    "patronen",
    "spitze",
    "spitzen",
    "hrot",
    "hroty",
)

UNRECORDED_MEDIA_TERMS = (
    "unrecorded",
    "not recorded",
    "blank",
    "empty",
    "without music",
    "no music",
    "no recorded",
    "for recording",
    "recordable",
    "празна",
    "празни",
    "незаписана",
    "незаписани",
)

RecordingState = Literal["recorded", "unrecorded"]


class TARICClassifier:
    """
    One-shot TARIC classifier with clarification support.

    Uses hierarchical context retrieval (only loads relevant chapters)
    but performs classification in a single LLM call.
    """

    def __init__(
        self,
        data_path: str | None = None,
        llm_provider: BaseLLMProvider | None = None,
    ):
        """
        Initialize the classifier.

        Args:
            data_path: Path to HS/CN data files
            llm_provider: LLM provider instance (default: from config.py)
        """
        config = get_classification_config()
        self.llm = llm_provider or get_llm_provider(config=config)
        self.context_engine = ContextEngine(
            data_path=data_path,
            llm_provider=self.llm,
        )
        self.bti_search = BTISearchEngine()
        self.ecj_search = ECJSearchEngine()
        self.duty_service = TaricDutyService()
        self.decision_engine = ClassificationDecisionEngine()
        self._children_cache: dict[str, list[tuple[str, str]]] = {}
        self._model_provider = config.provider.value
        self._model_id = config.model
        llm_impl = getattr(self.llm, "_inner", self.llm)
        if llm_impl.__class__.__name__ == "MockLLMProvider":
            self._model_provider = "mock"
            self._model_id = str(getattr(llm_impl, "model", "mock") or "mock")
        self._taric_version = get_config().taric_version
        self._classification_cache_version = f"{self._taric_version}|{BTI_RETRIEVAL_ALGORITHM_VERSION}|{PIPELINE_VERSION}"
        self._closed = False
        self._prompt_sha = hashlib.sha256(CLASSIFICATION_SYSTEM_PROMPT.encode("utf-8")).hexdigest()[:12]
        logger.info(f"Initialized classifier with {config.provider.value}/{config.model}")

    async def classify(self, item: Item) -> ClassificationResult:
        """
        Classify an item into a TARIC code.

        Args:
            item: Item to classify with description and optional details

        Returns:
            ClassificationResult with code, reasoning, and confidence
        """
        chapter_hints = self.context_engine.identify_likely_chapters(item.description)
        chapter_hint = chapter_hints[0] if chapter_hints else ""
        fact_delta_context = self._fact_delta_context(item.classification_fact_delta)
        additional_context_parts = [
            part
            for part in (item.additional_context, fact_delta_context)
            if part
        ]
        combined_additional_context = "\n".join([*additional_context_parts, item.product_profile.model_dump_json(), PIPELINE_VERSION,
                                                str(item.regulatory_effective_date or date.today())])
        cache_key = classification_cache_key(
            description=item.description,
            material=item.material,
            intended_use=item.intended_use,
            chapter_hint=chapter_hint,
            taric_version=self._classification_cache_version,
            country_of_origin=item.country_of_origin,
            additional_context=combined_additional_context,
            image_fingerprint=self._image_fingerprint(item.image_base64),
            importer_eori=item.importer_eori,
            language=item.language,
        )
        cached_result = decision_cache.get_classification(cache_key)
        if isinstance(cached_result, ClassificationResult):
            cached_copy = cached_result.model_copy(deep=True)
            self._filter_display_precedents(cached_copy)
            emit_decision_event(
                "classification.decision.cache_hit",
                telemetry=DecisionTelemetry(
                    decision_id=cached_copy.decision_id,
                    session_id=cached_copy.correlation_id or None,
                    domain="classification",
                    model_provider=cached_copy.model_provider or self._model_provider,
                    model_id=cached_copy.model_id or self._model_id,
                    prompt_sha=cached_copy.prompt_sha or self._prompt_sha,
                    taric_version=cached_copy.taric_version or self._taric_version,
                    confidence=cached_copy.confidence.value,
                    requires_review=cached_copy.needs_clarification or cached_copy.requires_final_confirmation,
                    extra={"cache_hit": True},
                ),
                metric_tags={
                    "classification.confidence_level": cached_copy.confidence.value,
                    "classification.refinement_triggered": False,
                },
            )
            return cached_copy

        # Get relevant context based on item description (async — uses LLM pre-pass)
        context = await self.context_engine.get_classification_context(
            item.description, item.material, item.intended_use
        )
        # Heading-level CN notes for codes the packet already names (printed HS on
        # invoice, dossier candidates). Targeted and capped; no extra LLM call.
        cn_notes_block = self._candidate_heading_cn_notes(item)
        prompt_context = f"{context}\n\n---\n\n{cn_notes_block}" if cn_notes_block else str(context)
        retrieval_response = await self._retrieve_pre_classification_evidence(item, context)
        (
            pre_classification_evidence,
            retrieval_query_hash,
            retrieval_corpus_version,
        ) = retrieval_response[:3]
        retrieval_diagnostics = retrieval_response[3] if len(retrieval_response) > 3 else []
        retrieval_failures = list(retrieval_response[4]) if len(retrieval_response) > 4 else []
        evidence_block = self._format_pre_classification_evidence_block(
            pre_classification_evidence,
            retrieval_failures=retrieval_failures,
        )

        # Build prompt
        supporting_document_evidence = (
            combined_additional_context
            if combined_additional_context
            else "No supporting document evidence dossier supplied."
        )
        prompt = (
            CLASSIFICATION_PROMPT_TEMPLATE.format(
                description=item.description,
                material_line=f"Material: {item.material}" if item.material else "",
                use_line=f"Intended use: {item.intended_use}" if item.intended_use else "",
                origin_line=f"Country of origin: {item.country_of_origin}" if item.country_of_origin else "",
                context=prompt_context,
                pre_classification_evidence=evidence_block,
                supporting_document_evidence=supporting_document_evidence,
            )
        )

        # Format system prompt with language
        output_language = language_name(item.language)
        system_prompt = CLASSIFICATION_SYSTEM_PROMPT.format(language=output_language)
        context_sha = hashlib.sha256(f"{system_prompt}\n{prompt}".encode("utf-8")).hexdigest()[:12]

        logger.debug(
            f"Classifier input: desc='{item.description[:100]}', "
            f"material='{item.material}', use='{item.intended_use}', "
            f"additional_context='{(item.additional_context or '')[:200]}', "
            f"prompt_length={len(prompt)}"
        )

        # Call LLM
        usage_token = set_actual_usage_context(
            ActualUsageContext(
                decision_id=f"classification:{cache_key.input_hash}",
                domain=DecisionCostDomain.CLASSIFICATION,
            )
        )
        try:
            if item.image_base64:
                response = await self.llm.generate_with_image(
                    prompt=prompt,
                    image_base64=item.image_base64,
                    system=system_prompt,
                    temperature=0.1,
                    json_mode=True,
                )
            else:
                response = await self.llm.generate(
                    prompt=prompt,
                    system=system_prompt,
                    temperature=0.1,
                    json_mode=True,
                )
        finally:
            reset_actual_usage_context(usage_token)

        logger.debug(f"Classifier raw LLM response: {response[:500]}")

        # Parse response
        result = self._parse_response(response, language=item.language)
        refinement_triggered = False
        result.pre_classification_evidence = pre_classification_evidence
        result.pre_classification_retrieval_query_hash = retrieval_query_hash
        result.pre_classification_retrieval_corpus_version = retrieval_corpus_version
        if retrieval_diagnostics:
            result.debug_metadata["bti_retrieval_diagnostics"] = retrieval_diagnostics
        if retrieval_failures:
            result.debug_metadata["precedent_retrieval_failures"] = list(retrieval_failures)
            self._apply_precedent_not_checked_warnings(result, retrieval_failures)
        fact_delta_metadata = self._fact_delta_debug_metadata(item.classification_fact_delta)
        if fact_delta_metadata:
            result.debug_metadata["classification_fact_delta"] = fact_delta_metadata
        result.context_sha = context_sha
        self._record_context_diagnostics(result, context, cn_notes_block)
        self._apply_precedent_conflict_warnings(result, language=item.language)
        if result.needs_clarification:
            self._apply_fact_aware_clarification_cleanup(item, result)

        # The initial model result is provisional until official siblings are compared.
        if result.taric_code:
            from customs_assistant.classification.evidence_comparison import compare_candidates
            result = await compare_candidates(
                item, result, retrieve=lambda prefix, language: self._get_verified_children(
                    prefix, language, reference_date=item.regulatory_effective_date or date.today()),
                generate=self.llm.generate, legal_notes=self._candidate_heading_cn_notes(
                    item.model_copy(update={"candidate_codes": list(dict.fromkeys([*item.candidate_codes, result.taric_code, *[a.code for a in result.alternatives]]))})
                ),
                limit=get_config().classification_max_candidate_children,
            )
            if result.evidence_comparison is not None and result.evidence_comparison.status == "ready":
                try:
                    if self._uses_structured_declarability():
                        status = await self.duty_service.check_declarable_status(
                            result.taric_code, reference_date=item.regulatory_effective_date or date.today())
                        exact_valid = status.is_declarable is True and not self._is_declarability_degraded(status)
                    else:
                        exact_valid = await self.duty_service.check_declarable(result.taric_code) is True
                except Exception:
                    exact_valid = False
                if not exact_valid:
                    result.evidence_comparison.status = "needs_review"
                    result.evidence_comparison.failures.append("selected_code_not_verified_leaf")
                    result.needs_clarification = True
                    result.requires_final_confirmation = True
                    result.confidence = ConfidenceLevel.MEDIUM
                    result.final_confirmation_reason = "Exact TARIC declarability could not be confirmed."
                    for candidate in result.evidence_comparison.official_candidates:
                        if candidate.code == result.taric_code:
                            candidate.declarable = False
                    result.taric_code = ""
                    result.taric_code_formatted = ""
            # Deterministic contradictions remain binding even on review-required output.
            result = await self._apply_deterministic_candidate_pipeline(item, result)

        self._apply_precedent_selection_warning(result, language=item.language)
        result.context_sha = context_sha
        self._apply_chapter_identification_cap(result, context)

        # Search for relevant BTI/ECJ references after decision only for display enrichment.
        if result.taric_code and not result.needs_clarification:
            bti_cache_key = retrieval_cache_key(
                retrieval_type="bti",
                code=result.taric_code,
                description=item.description,
                taric_version=self._taric_version,
                importer_eori=item.importer_eori,
                language=item.language,
            )
            cached_bti = decision_cache.get_retrieval(bti_cache_key)
            if isinstance(cached_bti, list):
                bti_decisions = cached_bti
            else:
                bti_decisions = await asyncio.to_thread(
                    self.bti_search.search_by_code,
                    result.taric_code,
                    limit=5,
                    importer_eori=item.importer_eori,
                )
                decision_cache.set_retrieval(bti_cache_key, bti_decisions)
            bti_decisions = self.bti_search.filter_active_decisions(bti_decisions)
            bti_decisions = self.bti_search.filter_code_compatible_decisions(
                bti_decisions,
                result.taric_code,
                min_match_digits=8,
            )
            result.bti_references = bti_decisions
            bti_corpus_version = self._safe_corpus_version(self.bti_search)
            result.post_classification_citations.extend(
                self._post_bti_citations(
                    result.taric_code,
                    bti_decisions,
                    corpus_version=bti_corpus_version,
                    language=item.language,
                )
            )
            logger.info(f"Attached {len(bti_decisions)} BTI references for code {result.taric_code}")

            # Search for relevant ECJ rulings
            ecj_cache_key = retrieval_cache_key(
                retrieval_type="ecj",
                code=result.taric_code,
                description=item.description,
                taric_version=self._taric_version,
                language=item.language,
            )
            cached_ecj = decision_cache.get_retrieval(ecj_cache_key)
            if isinstance(cached_ecj, list):
                ecj_rulings = cached_ecj
            else:
                competing_headings = [
                    "".join(character for character in alternative.code if character.isdigit())[:4]
                    for alternative in result.alternatives
                    if "".join(character for character in alternative.code if character.isdigit())[:4]
                ]
                ecj_rulings = await self.ecj_search.search(
                    taric_code=result.taric_code,
                    product_description=item.description,
                    max_results=3,
                    language=item.language,
                    competing_headings=competing_headings,
                )
                decision_cache.set_retrieval(ecj_cache_key, ecj_rulings)
            ecj_rulings = self.ecj_search.filter_display_rulings(ecj_rulings)
            result.ecj_rulings = ecj_rulings
            ecj_corpus_version = self._safe_corpus_version(self.ecj_search)
            result.post_classification_citations.extend(
                self._post_ecj_citations(
                    result.taric_code,
                    ecj_rulings,
                    corpus_version=ecj_corpus_version,
                )
            )
            logger.info(f"Attached {len(ecj_rulings)} ECJ rulings for code {result.taric_code}")

            try:
                warnings_result = self.duty_service.get_regulatory_warnings(
                    result.taric_code,
                    item.country_of_origin or "",
                    language=item.language,
                )
                if inspect.isawaitable(warnings_result):
                    result.regulatory_warnings = await warnings_result
                else:
                    result.regulatory_warnings = list(warnings_result or [])
                result.measure_risks = [warning.to_measure_risk() for warning in result.regulatory_warnings]
                for risk in result.measure_risks:
                    if risk.code is None:
                        risk.code = result.taric_code
                result.additional_codes = self._merge_additional_codes(
                    result.additional_codes,
                    [additional_code for risk in result.measure_risks for additional_code in risk.additional_codes],
                )
                if result.regulatory_warnings:
                    logger.info(
                        "Attached %s TARIC regulatory warnings for code %s",
                        len(result.regulatory_warnings),
                        result.taric_code,
                    )
            except Exception as exc:
                log_safe_event(
                    logger,
                    logging.WARNING,
                    "classification.regulatory_warning_attachment_failed",
                    content=result.taric_code,
                    error=exc,
                )

        self._stamp_result(result, item)
        emit_decision_event(
            "classification.decision.completed",
            telemetry=DecisionTelemetry(
                decision_id=result.decision_id,
                session_id=result.correlation_id or None,
                domain="classification",
                model_provider=result.model_provider or self._model_provider,
                model_id=result.model_id or self._model_id,
                prompt_sha=result.prompt_sha or self._prompt_sha,
                taric_version=result.taric_version or self._taric_version,
                confidence=result.confidence.value,
                requires_review=result.needs_clarification or result.requires_final_confirmation,
                extra={
                    "taric_code_length": len(self._digits(result.taric_code)),
                    "needs_clarification": result.needs_clarification,
                    "regulatory_warning_count": len(result.regulatory_warnings),
                    "candidate_consistency_rerank": bool(
                        result.debug_metadata.get("candidate_consistency_rerank")
                    ),
                    "candidate_consistency_checked": bool(
                        result.debug_metadata.get("candidate_consistency_checked")
                    ),
                    "description_mismatch_resolved": bool(
                        result.debug_metadata.get("description_mismatch_resolved")
                    ),
                    "fact_validation_note_count": len(result.fact_validation_notes),
                    "deterministic_candidate_pipeline": bool(
                        result.debug_metadata.get("deterministic_candidate_pipeline")
                    ),
                    "deterministic_clarification_blocker_count": len(result.clarification_blockers),
                    "selection_decision_source": result.selection_decision_source or "",
                },
            ),
            metric_tags={
                "classification.confidence_level": result.confidence.value,
                "classification.refinement_triggered": refinement_triggered,
            },
        )
        decision_cache.set_classification(cache_key, result.model_copy(deep=True))
        return result

    def _candidate_heading_cn_notes(self, item: Item) -> str:
        """Return capped heading-level CN notes for codes the packet already names.

        Args:
            item: Item carrying ``taric_code`` and/or dossier ``candidate_codes``.

        Returns:
            Rendered CN-notes block, or ``""`` when no candidate heading is known
            or no notes exist. Never triggers an LLM call.
        """

        headings: list[str] = []
        for raw in [item.taric_code or "", *item.candidate_codes]:
            digits = self._digits(str(raw))
            if len(digits) >= 4 and digits[:4] not in headings:
                headings.append(digits[:4])
        if not headings:
            return ""
        try:
            return self.context_engine.get_cn_notes_for_headings(headings)
        except Exception as exc:  # pragma: no cover - defensive; notes are optional
            log_safe_event(
                logger,
                logging.WARNING,
                "classification.cn_notes_lookup_failed",
                error=exc,
            )
            return ""

    def _heading_cn_notes_for_code(self, code: str) -> str:
        """Return heading-level CN notes for one code (post-LLM refinement prompts)."""

        digits = self._digits(code or "")
        if len(digits) < 4:
            return ""
        try:
            return self.context_engine.get_cn_notes_for_headings([digits[:4]], max_headings=1)
        except Exception:  # pragma: no cover - defensive; notes are optional
            return ""

    @staticmethod
    def _record_context_diagnostics(
        result: ClassificationResult,
        context: str,
        cn_notes_block: str,
    ) -> None:
        """Record how the legal context was assembled in ``debug_metadata``.

        Args:
            result: Result being annotated.
            context: Legal context text (may carry chapter diagnostics).
            cn_notes_block: Rendered CN-notes block, if any.
        """

        chapter_source = getattr(context, "chapter_source", None)
        diagnostics: dict[str, object] = {
            "chapter_identification": (
                "not_checked" if chapter_source == "none" else (chapter_source or "unknown")
            ),
            "chapters_requested": list(getattr(context, "chapters", []) or []),
            "chapters_included": list(getattr(context, "included_chapters", []) or []),
            "cn_notes_included": bool(cn_notes_block),
        }
        omitted = list(getattr(context, "omitted_chapters", []) or [])
        if omitted:
            diagnostics["chapter_context_truncated"] = omitted
        result.debug_metadata["legal_context"] = diagnostics

    @staticmethod
    def _apply_chapter_identification_cap(result: ClassificationResult, context: str) -> None:
        """Cap HIGH confidence to MEDIUM when no chapter could be identified pre-LLM.

        Args:
            result: Final classification result.
            context: Legal context text (may carry chapter diagnostics).
        """

        if getattr(context, "chapter_source", None) != "none":
            return
        if result.confidence is ConfidenceLevel.HIGH:
            result.confidence = ConfidenceLevel.MEDIUM
        result.fact_validation_notes.append(
            "Confidence capped at medium: no HS chapter could be identified before classification, "
            "so chapter legal notes were not checked."
        )
        result.debug_metadata.setdefault(
            "classification_confidence_cap",
            {"reason": "chapter_identification_not_checked", "confidence_cap": "medium"},
        )

    @staticmethod
    def _image_fingerprint(image_base64: str | None) -> str | None:
        """Return a hash-only image fingerprint for cache isolation.

        Args:
            image_base64: Optional base64 product image.

        Returns:
            SHA-256 prefix when an image is present.
        """

        if not image_base64:
            return None
        return hashlib.sha256(image_base64.encode("utf-8")).hexdigest()[:24]

    @staticmethod
    def _fact_delta_context(delta: ClassificationFactDelta | None) -> str:
        """Return fact-delta context for the classification prompt/cache.

        Args:
            delta: Optional typed classification fact delta.

        Returns:
            Prompt-safe fact-delta context without raw user message text.
        """

        if delta is None or not delta.extracted_fact_phrases:
            return ""
        facts = "; ".join(delta.extracted_fact_phrases)
        return (
            "Latest classification fact update "
            f"({delta.change_type}, confidence {delta.confidence:.2f}): {facts}"
        )

    @staticmethod
    def _fact_delta_debug_metadata(delta: ClassificationFactDelta | None) -> dict[str, object]:
        """Return JSON-safe fact-delta metadata for debug diagnostics.

        Args:
            delta: Optional typed classification fact delta.

        Returns:
            Metadata dictionary, or an empty dictionary when no delta exists.
        """

        if delta is None:
            return {}
        return delta.model_dump(mode="json")

    @classmethod
    def _fact_phrases_for_item(cls, item: Item) -> list[str]:
        """Return latest explicit product fact phrases for consistency checks.

        Args:
            item: Product being classified.

        Returns:
            Fact phrases from the typed delta, falling back to item fields.
        """

        if item.classification_fact_delta and item.classification_fact_delta.extracted_fact_phrases:
            return list(item.classification_fact_delta.extracted_fact_phrases)
        phrases = [item.description]
        if item.material:
            phrases.append(item.material)
        if item.intended_use:
            phrases.append(item.intended_use)
        if item.additional_context:
            phrases.append(item.additional_context)
        return [phrase for phrase in phrases if phrase.strip()]

    @staticmethod
    def _fact_tokens(text: str) -> set[str]:
        """Return canonical fact tokens used for generic candidate consistency.

        Args:
            text: Product or candidate description.

        Returns:
            Canonical tokens with lightweight multilingual normalization.
        """

        normalized = re.sub(r"\s+", " ", (text or "").casefold())
        tokens: set[str] = set()
        if "second hand" in normalized or "second-hand" in normalized:
            tokens.add("used")
        if "втора употреба" in normalized:
            tokens.add("used")
        for token in re.findall(r"[\w']+", normalized, flags=re.UNICODE):
            canonical = FACT_CANONICAL_TERMS.get(token)
            if canonical:
                tokens.add(canonical)
            elif len(token) > 3 and token not in ATTRIBUTE_STOPWORDS:
                tokens.add(token[:-1] if token.endswith("s") and len(token) > 4 else token)
        return tokens

    @staticmethod
    def _plain_candidate_text(text: str) -> str:
        """Return plain text suitable for candidate fact parsing."""

        cleaned = re.sub(r"<\s*sup\s*>\s*3\s*<\s*/\s*sup\s*>", "3", text or "", flags=re.IGNORECASE)
        cleaned = re.sub(r"<[^>]+>", " ", cleaned)
        cleaned = cleaned.replace("\xa0", " ")
        return re.sub(r"\s+", " ", cleaned).strip()

    @staticmethod
    def _normalize_number(value: str) -> float | None:
        """Return a numeric value from customs text with grouped digits."""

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

    @staticmethod
    def _normalize_unit(unit: str) -> tuple[str, float] | None:
        """Return unit kind and multiplier for supported numeric units."""

        normalized = re.sub(r"\s+", " ", (unit or "").casefold().replace("\xa0", " ")).strip()
        return UNIT_ALIASES.get(normalized)

    @classmethod
    def _numeric_facts(cls, text: str) -> list[NumericFact]:
        """Extract numeric facts with units from product or context text."""

        facts: list[NumericFact] = []
        pattern = re.compile(
            rf"(?P<value>{NUMBER_PATTERN})\s*(?P<unit>{UNIT_PATTERN})\b",
            flags=re.IGNORECASE | re.UNICODE,
        )
        for match in pattern.finditer(cls._plain_candidate_text(text)):
            unit = cls._normalize_unit(match.group("unit"))
            value = cls._normalize_number(match.group("value"))
            if unit is None or value is None:
                continue
            unit_kind, multiplier = unit
            facts.append(NumericFact(value=value * multiplier, unit_kind=unit_kind))
        return facts

    @classmethod
    def _numeric_ranges(cls, text: str) -> list[NumericRange]:
        """Extract numeric candidate ranges from official nomenclature text."""

        cleaned = cls._plain_candidate_text(text)
        ranges: list[NumericRange] = []
        for match in re.finditer(
            rf"(?P<lower>{NUMBER_PATTERN})\s*[-–]\s*(?P<upper>{NUMBER_PATTERN})\s*(?P<unit>{UNIT_PATTERN})\b",
            cleaned,
            flags=re.IGNORECASE | re.UNICODE,
        ):
            unit = cls._normalize_unit(match.group("unit"))
            lower = cls._normalize_number(match.group("lower"))
            upper = cls._normalize_number(match.group("upper"))
            if unit is None or lower is None or upper is None:
                continue
            unit_kind, multiplier = unit
            ranges.append(
                NumericRange(
                    unit_kind=unit_kind,
                    lower=lower * multiplier,
                    lower_inclusive=True,
                    upper=upper * multiplier,
                    upper_inclusive=True,
                )
            )

        constraints: dict[str, dict[str, tuple[float, bool]]] = {}
        qualifier_pattern = re.compile(
            rf"(?P<qualifier>not\s+exceeding|not\s+more\s+than|no\s+more\s+than|up\s+to|"
            rf"less\s+than|below|under|exceeding|more\s+than|over|above|<=|<|>=|>)\s*"
            rf"(?P<value>{NUMBER_PATTERN})\s*(?P<unit>{UNIT_PATTERN})\b",
            flags=re.IGNORECASE | re.UNICODE,
        )
        for match in qualifier_pattern.finditer(cleaned):
            unit = cls._normalize_unit(match.group("unit"))
            value = cls._normalize_number(match.group("value"))
            if unit is None or value is None:
                continue
            unit_kind, multiplier = unit
            numeric_value = value * multiplier
            qualifier = re.sub(r"\s+", " ", match.group("qualifier").casefold())
            unit_constraints = constraints.setdefault(unit_kind, {})
            if qualifier in {"not exceeding", "not more than", "no more than", "up to", "<="}:
                unit_constraints["upper"] = (numeric_value, True)
            elif qualifier in {"less than", "below", "under", "<"}:
                unit_constraints["upper"] = (numeric_value, False)
            elif qualifier in {"exceeding", "more than", "over", "above", ">"}:
                unit_constraints["lower"] = (numeric_value, False)
            elif qualifier == ">=":
                unit_constraints["lower"] = (numeric_value, True)

        for unit_kind, unit_constraints in constraints.items():
            lower = unit_constraints.get("lower")
            upper = unit_constraints.get("upper")
            if lower is None and upper is None:
                continue
            ranges.append(
                NumericRange(
                    unit_kind=unit_kind,
                    lower=lower[0] if lower else None,
                    lower_inclusive=lower[1] if lower else False,
                    upper=upper[0] if upper else None,
                    upper_inclusive=upper[1] if upper else True,
                )
            )
        return ranges

    @classmethod
    def _candidate_numeric_score(
        cls,
        numeric_facts: list[NumericFact],
        candidate_description: str,
    ) -> tuple[int, int]:
        """Return matching and conflicting numeric fact counts for a candidate."""

        ranges = cls._numeric_ranges(candidate_description)
        matches = 0
        conflicts = 0
        for fact in numeric_facts:
            compatible_ranges = [candidate_range for candidate_range in ranges if candidate_range.unit_kind == fact.unit_kind]
            if not compatible_ranges:
                continue
            if any(candidate_range.contains(fact.value) for candidate_range in compatible_ranges):
                matches += 1
            else:
                conflicts += 1
        return matches, conflicts

    @classmethod
    def _candidate_fact_score(
        cls,
        fact_tokens: set[str],
        candidate_description: str,
        common_candidate_tokens: set[str] | None = None,
    ) -> int:
        """Score candidate wording against canonical fact tokens.

        Args:
            fact_tokens: Canonical fact tokens from user-supplied facts.
            candidate_description: Official candidate description.
            common_candidate_tokens: Fact tokens shared by all sibling
                candidates. These inherited/common tokens do not distinguish
                the selected child.

        Returns:
            Count of matching canonical fact tokens.
        """

        candidate_tokens = cls._fact_tokens(candidate_description)
        if common_candidate_tokens:
            candidate_tokens -= common_candidate_tokens
        return len(fact_tokens & candidate_tokens)

    @classmethod
    def _candidate_fact_conflicts(
        cls,
        fact_tokens: set[str],
        candidate_description: str,
    ) -> bool:
        """Return whether candidate wording contradicts explicit fact tokens.

        Args:
            fact_tokens: Canonical fact tokens from user-supplied facts.
            candidate_description: Official candidate description.

        Returns:
            True when a generic conflict group is contradicted.
        """

        candidate_tokens = cls._fact_tokens(candidate_description)
        for group in FACT_CONFLICT_GROUPS:
            fact_group_tokens = fact_tokens & group
            candidate_group_tokens = candidate_tokens & group
            if fact_group_tokens and candidate_group_tokens and fact_group_tokens.isdisjoint(candidate_group_tokens):
                return True
        return False

    async def _get_cached_children(
        self,
        prefix: str,
        language: str | None,
    ) -> list[tuple[str, str]]:
        """Return declarable child candidates with the classifier child cache.

        Args:
            prefix: HS/CN/TARIC prefix to enumerate.
            language: Optional UI language for official descriptions.

        Returns:
            Candidate ``(code, description)`` tuples.
        """

        cache_key = f"{prefix}:{normalize_language_code(language)}"
        if cache_key in self._children_cache:
            return self._children_cache[cache_key]
        try:
            children = await self.duty_service.get_valid_children(
                prefix,
                max_results=get_config().classification_max_candidate_children + 1,
                language=language,
                include_ancestor_descriptions=True,
            )
        except TypeError:
            children = await self.duty_service.get_valid_children(
                prefix,
                max_results=get_config().classification_max_candidate_children + 1,
                language=language,
            )
        self._children_cache[cache_key] = children
        return children

    async def _get_verified_children(
        self, prefix: str, language: str | None, *, reference_date: date,
    ) -> list[tuple[str, str]]:
        """Enumerate only officially declarable leaves for the declaration date.

        Do not cache empty/degraded responses as successful nomenclature.
        """
        return await self.duty_service.get_valid_children(
            prefix, max_results=get_config().classification_max_candidate_children + 1,
            language=language, include_ancestor_descriptions=True,
            validate_declarability=True, reference_date=reference_date,
        )

    @classmethod
    def _candidate_sibling_prefixes(cls, selected_code: str) -> list[str]:
        """Return generic sibling prefixes to check from nearest to broader.

        Args:
            selected_code: Selected TARIC code digits.

        Returns:
            Prefixes that may expose sibling child descriptions.
        """

        code = cls._digits(selected_code)
        prefixes: list[str] = []
        if len(code) >= 8:
            prefixes.append(code[:8])
            broader_code_8 = f"{code[:6]}00"
            if broader_code_8 not in prefixes:
                prefixes.append(broader_code_8)
        if len(code) >= 6 and code[:6] not in prefixes:
            prefixes.append(code[:6])
        if len(code) >= 5 and code[:5] not in prefixes:
            prefixes.append(code[:5])
        if len(code) >= 4 and code[:4] not in prefixes:
            prefixes.append(code[:4])
        return prefixes

    @classmethod
    def _select_fact_consistent_child(
        cls,
        *,
        fact_tokens: set[str],
        selected_code: str,
        selected_description: str,
        children: list[tuple[str, str]],
        product_description: str,
    ) -> CandidateConsistencySelection | None:
        """Select a sibling that better reflects explicit user facts.

        Args:
            fact_tokens: Canonical fact tokens from user-supplied facts.
            selected_code: Current selected TARIC code.
            selected_description: Current selected description.
            children: Sibling candidates to compare.
            product_description: Product description for specificity tie-breaks.

        Returns:
            Candidate selection details, or ``None``.
        """

        selected_digits = cls._digits(selected_code)
        if len(children) < 2 or not fact_tokens:
            return None
        numeric_facts = cls._numeric_facts(product_description)
        candidate_token_sets = [cls._fact_tokens(description) for _, description in children]
        common_candidate_tokens = set.intersection(*candidate_token_sets) if candidate_token_sets else set()
        candidate_rows = [
            CandidateFactScore(
                code=code,
                description=description,
                fact_score=cls._candidate_fact_score(
                    fact_tokens,
                    description,
                    common_candidate_tokens,
                ),
                specificity_score=cls._score_candidate_specificity(code, description, product_description),
                fact_conflicts=cls._candidate_fact_conflicts(fact_tokens, description),
                numeric_matches=cls._candidate_numeric_score(numeric_facts, description)[0],
                numeric_conflicts=cls._candidate_numeric_score(numeric_facts, description)[1],
                residual=cls._is_residual_code(code, description),
            )
            for code, description in children
        ]
        selected_row = next(
            (
                row for row in candidate_rows
                if cls._digits(row.code) == selected_digits
            ),
            CandidateFactScore(
                code=selected_code,
                description=selected_description,
                fact_score=cls._candidate_fact_score(
                    fact_tokens,
                    selected_description,
                    common_candidate_tokens,
                ),
                specificity_score=cls._score_candidate_specificity(selected_code, selected_description, product_description),
                fact_conflicts=cls._candidate_fact_conflicts(fact_tokens, selected_description),
                numeric_matches=cls._candidate_numeric_score(numeric_facts, selected_description)[0],
                numeric_conflicts=cls._candidate_numeric_score(numeric_facts, selected_description)[1],
                residual=cls._is_residual_code(selected_code, selected_description),
            ),
        )
        best_row = sorted(candidate_rows, key=lambda row: row.ranking_key, reverse=True)[0]
        if cls._digits(best_row.code) == selected_digits:
            return None
        if best_row.conflicted:
            return None
        if selected_row.conflicted:
            return CandidateConsistencySelection(
                resolved=best_row,
                selected=selected_row,
                reason="selected_candidate_conflicts_with_product_facts",
            )
        if best_row.ranking_key <= selected_row.ranking_key:
            return None
        if best_row.fact_score > selected_row.fact_score:
            return CandidateConsistencySelection(
                resolved=best_row,
                selected=selected_row,
                reason="sibling_matches_more_explicit_product_facts",
            )
        if best_row.numeric_matches > selected_row.numeric_matches:
            return CandidateConsistencySelection(
                resolved=best_row,
                selected=selected_row,
                reason="sibling_matches_numeric_product_facts",
            )
        if (
            selected_row.residual
            and not best_row.residual
            and (
                best_row.fact_score > selected_row.fact_score
                or best_row.numeric_matches > selected_row.numeric_matches
            )
        ):
            return CandidateConsistencySelection(
                resolved=best_row,
                selected=selected_row,
                reason="residual_child_deprioritized_for_explicit_fact_match",
            )
        return None

    async def _rerank_candidate_for_fact_consistency(
        self,
        item: Item,
        result: ClassificationResult,
    ) -> ClassificationResult:
        """Rerank selected child code when explicit facts fit a sibling better.

        Args:
            item: Product item with latest typed fact delta.
            result: Current classification result.

        Returns:
            The original or reranked classification result.
        """

        selected_code = self._digits(result.taric_code)
        if not selected_code or result.needs_clarification:
            return result
        fact_tokens: set[str] = set()
        fact_phrases = self._fact_phrases_for_item(item)
        for phrase in fact_phrases:
            fact_tokens.update(self._fact_tokens(phrase))
        if item.classification_fact_delta is None:
            result.debug_metadata["initial_fact_extraction"] = {
                "source": "item_fields",
                "phrase_count": len(fact_phrases),
                "token_count": len(fact_tokens),
                "has_additional_context": bool(item.additional_context),
            }
        if not fact_tokens:
            return result
        result.debug_metadata["candidate_consistency_checked"] = True
        candidate_counts: dict[str, int] = {}
        for prefix in self._candidate_sibling_prefixes(selected_code):
            try:
                children = await self._get_cached_children(prefix, item.language)
            except Exception as exc:
                log_safe_event(
                    logger,
                    logging.WARNING,
                    "classification.sibling_candidates_fetch_failed",
                    content=prefix,
                    error=exc,
                )
                continue
            candidate_counts[prefix] = len(children)
            selected_child = next(
                (child for child in children if self._digits(child[0]) == selected_code),
                None,
            )
            if selected_child is not None:
                self._apply_official_description(
                    result,
                    selected_child[1],
                    item.language,
                    source=f"candidate_consistency_prefix_{prefix}",
                )
            reranked = self._select_fact_consistent_child(
                fact_tokens=fact_tokens,
                selected_code=selected_code,
                selected_description=result.description,
                children=children,
                product_description=item.description,
            )
            if reranked is None:
                continue
            logger.info(
                "Classification candidate consistency reranked selected child",
                extra={
                    "selected_code_hash": hashlib.sha256(selected_code.encode("utf-8")).hexdigest()[:12],
                    "resolved_code_hash": hashlib.sha256(reranked.resolved.code.encode("utf-8")).hexdigest()[:12],
                    "prefix_length": len(prefix),
                    "selected_fact_score": reranked.selected.fact_score,
                    "resolved_fact_score": reranked.resolved.fact_score,
                    "selected_numeric_conflicts": reranked.selected.numeric_conflicts,
                    "resolved_numeric_matches": reranked.resolved.numeric_matches,
                    "resolution_reason": reranked.reason,
                },
            )
            self._apply_child_resolution(
                result,
                item,
                reranked.resolved.code,
                reranked.resolved.description,
                children,
                fallback_reason="candidate_fact_consistency_rerank",
                rejected_reason=(
                    "Rejected because the latest product facts match a sibling "
                    "description better than this candidate."
                ),
            )
            result.debug_metadata.update(
                {
                    "candidate_consistency_rerank": True,
                    "candidate_consistency_prefix": prefix,
                    "candidate_consistency_selected_score": reranked.selected.fact_score,
                    "candidate_consistency_resolved_score": reranked.resolved.fact_score,
                    "candidate_consistency_selected_conflicted": reranked.selected.conflicted,
                    "candidate_consistency_resolution": reranked.reason,
                    "numeric_range_validation": {
                        "selected_conflicted": reranked.selected.numeric_conflicts > 0,
                        "selected_matches": reranked.selected.numeric_matches,
                        "selected_conflicts": reranked.selected.numeric_conflicts,
                        "resolved_matches": reranked.resolved.numeric_matches,
                        "resolved_conflicts": reranked.resolved.numeric_conflicts,
                    },
                    "candidate_consistency_candidates": candidate_counts,
                }
            )
            return result
        result.debug_metadata.setdefault("candidate_consistency_rerank", False)
        result.debug_metadata["candidate_consistency_candidates"] = candidate_counts
        result.debug_metadata.setdefault(
            "numeric_range_validation",
            {"selected_conflicted": False},
        )
        return result

    async def _apply_deterministic_candidate_pipeline(
        self,
        item: Item,
        result: ClassificationResult,
    ) -> ClassificationResult:
        """Apply deterministic official-candidate validation after LLM selection.

        Args:
            item: Product item with user/OCR facts.
            result: Current classification result after child resolution.

        Returns:
            Classification result with clarification/confidence/audit gates applied.

        Raises:
            None.
        """

        config = get_config()
        if not config.classification_deterministic_candidate_pipeline_enabled:
            return result

        fact_set = self.decision_engine.build_fact_set(item)
        candidates = await self._enumerate_deterministic_candidates(
            result,
            item,
            fact_set,
            max_candidates=config.classification_max_candidate_children,
        )
        decision = self.decision_engine.evaluate(
            fact_set,
            candidates,
            selected_code=result.taric_code,
        )
        comparison = result.evidence_comparison
        if (comparison is not None and comparison.status == "ready"
                and decision.clarification_need is not None
                and decision.clarification_need.reason.startswith("No candidate has supporting product facts")
                and not decision.schema_missing_attributes
                and all(v.passed for v in decision.validation_results)):
            # Valid referenced evidence can support a distinction the legacy token
            # parser does not recognize. This never overrides a contradiction.
            decision = decision.model_copy(update={"needs_clarification": False, "clarification_need": None, "selected_code": result.taric_code, "confidence_cap": "medium"}, deep=True)
        decision_selected_code = self._digits(decision.selected_code or "")
        current_selected_code = self._digits(result.taric_code)
        if result.evidence_comparison is not None and decision_selected_code != current_selected_code:
            decision = decision.model_copy(update={
                "selected_code": current_selected_code, "needs_clarification": True,
                "confidence_cap": "medium", "high_confidence_allowed": False,
                "rule_notes": [*decision.rule_notes, "Deterministic safeguard disagrees with the compared candidate; reviewer resolution required."],
            }, deep=True)
            decision_selected_code = current_selected_code
            result.evidence_comparison.status = "needs_review"
            result.evidence_comparison.failures.append("deterministic_selection_conflict")
        decision.original_code = current_selected_code
        decision.proposed_code = decision_selected_code or None
        rejected_codes = {
            self._digits(alternative.code)
            for alternative in result.alternatives
            if alternative.reason_rejected
        }
        # Only the explicit primary-form guardrail supplies a cross-heading
        # correction rule. Token scores and rejected alternatives are not rules.
        explicit_rule = decision.decision_source == "chapter39_primary_form_guardrail"
        validation = next((entry for entry in decision.validation_results if entry.taric_code == decision_selected_code), None)
        supported_sibling = bool(
            validation and validation.passed
            and (validation.numeric_matches > 0 or (validation.fact_matches > 0 and validation.attribute_matches))
            and decision_selected_code[:4] == current_selected_code[:4]
        )
        same_branch = bool(
            decision_selected_code and current_selected_code
            and (decision_selected_code.startswith(current_selected_code) or current_selected_code.startswith(decision_selected_code))
        )
        if (
            decision_selected_code
            and decision_selected_code != current_selected_code
            and not explicit_rule
            and (
                decision_selected_code[:4] != current_selected_code[:4]
                or decision_selected_code in rejected_codes
                or (not same_branch and not supported_sibling)
            )
        ):
            note = (
                "Candidate validation proposed an unsupported classification replacement; "
                "the original recommendation is retained provisionally pending evidence review."
            )
            decision = decision.model_copy(update={
                "selected_code": current_selected_code,
                "needs_clarification": True,
                "confidence_cap": "medium",
                "high_confidence_allowed": False,
                "decision_source": "classification_replacement_requires_review",
                "rule_notes": [*decision.rule_notes, note],
            }, deep=True)
        if (
            len(current_selected_code) == 10
            and decision_selected_code
            and len(decision_selected_code) < 10
            and current_selected_code.startswith(decision_selected_code)
        ):
            preserve_note = (
                "Preserved the resolved 10-digit TARIC child because deterministic "
                "validation cannot downgrade a filing candidate to an intermediate "
                "document-supplied code."
            )
            decision = decision.model_copy(
                update={
                    "selected_code": current_selected_code,
                    "decision_source": (
                        "deterministic_candidate_pipeline_preserved_specific_child"
                    ),
                    "rule_notes": [
                        *decision.rule_notes,
                        preserve_note,
                    ],
                },
                deep=True,
            )
        result.fact_set_summary = fact_set_summary(fact_set)
        result.candidate_validation_summary = candidate_validation_summary(decision)
        result.selection_decision_source = decision.decision_source
        result.clarification_blockers = decision.clarification_blockers
        if decision.decision_source == "classification_replacement_requires_review":
            result.clarification_blockers = ["classification evidence disagreement"]
        result.debug_metadata["deterministic_candidate_pipeline"] = {
            "decision": "clarification_required" if decision.needs_clarification else "selected",
            "candidate_count": len(candidates),
            "generated_candidate_count": len(decision.generated_candidates),
            "fact_count": fact_set.fact_count,
            "numeric_fact_count": len(fact_set.numeric_facts),
            "selected_code": decision.selected_code,
            "clarification_blockers": decision.clarification_blockers,
            "schema_missing_attributes": list(decision.schema_missing_attributes),
            "confidence_cap": decision.confidence_cap,
            "high_confidence_allowed": decision.high_confidence_allowed,
            "rule_notes": list(decision.rule_notes),
        }
        logger.info(
            "classification deterministic candidate pipeline completed",
            extra={
                "selected_code_hash": (
                    hashlib.sha256(str(decision.selected_code or "").encode("utf-8")).hexdigest()[:12]
                    if decision.selected_code
                    else ""
                ),
                "candidate_count": len(candidates),
                "fact_count": fact_set.fact_count,
                "numeric_fact_count": len(fact_set.numeric_facts),
                "clarification_blocker_count": len(decision.clarification_blockers),
                "confidence_cap": decision.confidence_cap,
            },
        )

        if decision.needs_clarification:
            if result.evidence_comparison is not None:
                result.evidence_comparison.status = "needs_review"
                result.evidence_comparison.failures.append("deterministic_review_required")
            result.needs_clarification = True
            result.confidence = ConfidenceLevel.MEDIUM
            result.missing_classification_attributes = self._unique_strings(
                [
                    *result.missing_classification_attributes,
                    *decision.clarification_blockers,
                    *decision.schema_missing_attributes,
                ]
            )
            deterministic_question = self._deterministic_clarification_question(
                result.clarification_blockers, item.language,
            )
            result.clarification_question = " ".join(dict.fromkeys(
                question for question in (result.clarification_question, deterministic_question) if question
            ))
            result.requires_final_confirmation = True
            result.final_confirmation_reason = (
                "Deterministic candidate validation requires additional product facts."
            )
            result.fact_validation_notes.append(
                "Deterministic candidate validation requested clarification before final classification."
            )
            result.fact_validation_notes.extend(decision.rule_notes)
            return result

        resolved_code = self._digits(decision.selected_code or "")
        selected_code = self._digits(result.taric_code)
        if resolved_code and resolved_code != selected_code:
            effective_candidates = _unique_classification_candidates(
                [*candidates, *decision.generated_candidates]
            )
            selected_candidate = next(
                (
                    candidate
                    for candidate in effective_candidates
                    if self._digits(candidate.taric_code) == resolved_code
                ),
                None,
            )
            if selected_candidate is not None:
                original_reasoning = result.reasoning
                self._apply_child_resolution(
                    result,
                    item,
                    selected_candidate.taric_code,
                    selected_candidate.description,
                    [(candidate.taric_code, candidate.description) for candidate in effective_candidates],
                    fallback_reason="deterministic_candidate_pipeline",
                    rejected_reason=(
                        decision.rule_notes[0]
                        if decision.rule_notes
                        else "Rejected by deterministic official-candidate validation."
                    ),
                )
                result.fact_validation_notes.append(
                    "Deterministic candidate validation changed the selected official child."
                )
                if selected_code[:4] != resolved_code[:4]:
                    result.debug_metadata["original_classification_reasoning"] = original_reasoning
                    result.reasoning = "\n".join(decision.rule_notes)
                if decision.decision_source == "chapter39_primary_form_guardrail" and decision.rule_notes:
                    for alternative in result.alternatives:
                        if self._digits(alternative.code).startswith("3917"):
                            alternative.reason_rejected = decision.rule_notes[0]
        result.fact_validation_notes.extend(
            note for note in decision.rule_notes if note not in result.fact_validation_notes
        )

        if (
            config.classification_confidence_gate_enabled
            and result.confidence is ConfidenceLevel.HIGH
            and not decision.high_confidence_allowed
            and not self._precedent_supports_selected_code(result)
        ):
            result.confidence = ConfidenceLevel.MEDIUM
            result.missing_classification_attributes = self._unique_strings(
                [
                    *result.missing_classification_attributes,
                    *decision.schema_missing_attributes,
                ]
            )
            result.fact_validation_notes.append(
                "Confidence capped at medium by deterministic candidate validation."
            )
            cap_reason = (
                "schema_missing_attributes"
                if decision.schema_missing_attributes
                else "uncovered_sibling_distinction"
            )
            result.debug_metadata["classification_confidence_cap"] = {
                "reason": cap_reason,
                "confidence_cap": decision.confidence_cap,
                "schema_missing_attributes": list(decision.schema_missing_attributes),
                "candidate_count": len(candidates),
            }
        elif (
            config.classification_confidence_gate_enabled
            and result.confidence is ConfidenceLevel.HIGH
            and not decision.high_confidence_allowed
            and self._precedent_supports_selected_code(result)
        ):
            result.debug_metadata["classification_confidence_cap"] = {
                "reason": "selected_code_supported_by_precedent",
                "confidence_cap": "high",
                "schema_missing_attributes": list(decision.schema_missing_attributes),
                "candidate_count": len(candidates),
            }
        return result

    def _apply_fact_aware_clarification_cleanup(
        self,
        item: Item,
        result: ClassificationResult,
    ) -> None:
        """Remove already-known facts from an LLM clarification request.

        Args:
            item: Product item with explicit user/OCR facts.
            result: Clarification result returned by the model.

        Returns:
            None.

        Raises:
            None.
        """

        if not result.needs_clarification:
            return

        fact_set = self.decision_engine.build_fact_set(item)
        result.fact_set_summary = fact_set_summary(fact_set)
        blockers = self._clarification_blockers_from_result(result)
        if not blockers:
            return

        remaining = [
            blocker
            for blocker in blockers
            if not self._fact_set_satisfies_clarification_blocker(fact_set, blocker)
        ]
        if remaining == blockers:
            return

        result.debug_metadata["clarification_fact_cleanup"] = {
            "original_blockers": blockers,
            "remaining_blockers": remaining,
            "known_fact_keys": sorted(fact_set.facts),
            "numeric_fact_count": len(fact_set.numeric_facts),
        }
        result.fact_validation_notes.append(
            "Clarification question was narrowed using already supplied product facts."
        )

        if remaining:
            result.missing_classification_attributes = self._unique_strings(remaining)
            result.clarification_blockers = self._unique_strings(remaining)
            result.clarification_question = self._deterministic_clarification_question(
                remaining,
                item.language,
            )
            result.confidence_reasoning = result.clarification_question
            return

        result.missing_classification_attributes = []
        result.clarification_blockers = []
        if result.taric_code:
            result.needs_clarification = False
            result.confidence_reasoning = (
                "The model requested clarification for facts already present in the product description."
            )
            return

        result.clarification_question = self._deterministic_clarification_question(
            ["product characteristics"],
            item.language,
        )

    @classmethod
    def _clarification_blockers_from_result(cls, result: ClassificationResult) -> list[str]:
        """Infer structured blocker labels from model fields and question text."""

        blockers: list[str] = []
        for attribute in result.missing_classification_attributes:
            normalized = cls._normalize_clarification_blocker(attribute)
            if normalized:
                blockers.append(normalized)

        question = result.clarification_question or ""
        blockers.extend(cls._infer_clarification_blockers_from_text(question))
        return cls._unique_strings(blockers)

    @classmethod
    def _infer_clarification_blockers_from_text(cls, text: str) -> list[str]:
        """Return canonical blocker labels mentioned in a clarification question."""

        normalized = cls._plain_candidate_text(text).casefold()
        blockers: list[str] = []
        if re.search(r"\b(?:fuel|petrol|gasoline|diesel|engine\s+type)\b", normalized) or any(
            term in normalized
            for term in ("вид на двигателя", "бензинов", "дизелов", "гориво")
        ):
            blockers.append("fuel type")
        if re.search(r"\b(?:engine\s+capacity|cylinder\s+capacity|cc|cm\^?3|cm³)\b", normalized) or any(
            term in normalized
            for term in ("работен обем", "обем на двигателя", "кубик", "кубика", "кобик", "кобика", "см3", "см³")
        ):
            blockers.append("engine capacity")
        if re.search(r"\b(?:new|used|unused|second-hand|second hand|condition)\b", normalized) or any(
            term in normalized
            for term in ("употребяван", "употребявана", "употребявано", "употребявани", "нов", "нова", "ново")
        ):
            blockers.append("condition")
        if re.search(r"\b(?:material|composition|made\s+of)\b", normalized) or any(
            term in normalized
            for term in ("материал", "състав")
        ):
            blockers.append("material")
        if re.search(r"\b(?:function|intended\s+use|use)\b", normalized) or any(
            term in normalized
            for term in ("функция", "употреба", "предназначение")
        ):
            blockers.append("function")
        return blockers

    @staticmethod
    def _normalize_clarification_blocker(value: str) -> str:
        """Normalize model-supplied missing-attribute labels."""

        text = (value or "").casefold()
        if any(term in text for term in ("fuel", "petrol", "gasoline", "diesel", "гориво", "двигател")):
            return "fuel type"
        if any(term in text for term in ("capacity", "cc", "cm3", "cm³", "куб", "коб", "обем")):
            return "engine capacity"
        if any(term in text for term in ("condition", "new", "used", "употреб", "нов")):
            return "condition"
        if any(term in text for term in ("material", "composition", "материал", "състав")):
            return "material"
        if any(term in text for term in ("function", "intended use", "предназнач", "употреба")):
            return "function"
        return value.strip()

    @staticmethod
    def _fact_set_satisfies_clarification_blocker(
        fact_set: ClassificationFactSet,
        blocker: str,
    ) -> bool:
        """Return whether normalized facts already answer a blocker."""

        if blocker == "condition":
            return "condition" in fact_set.facts
        if blocker == "fuel type":
            return "fuel_type" in fact_set.facts
        if blocker == "engine capacity":
            return any(fact.unit_kind == "volume_cm3" for fact in fact_set.numeric_facts) or any(
                key in fact_set.facts
                for key in ("engine_capacity", "power_rating", "dimensions")
            )
        if blocker == "material":
            return any(key in fact_set.facts for key in ("material", "fiber_composition", "composition"))
        if blocker == "function":
            return any(key in fact_set.facts for key in ("function", "intended_use", "article_form"))
        if blocker == "standalone or part":
            return "standalone_or_part" in fact_set.facts
        return blocker in fact_set.facts

    async def _enumerate_deterministic_candidates(
        self,
        result: ClassificationResult,
        item: Item,
        fact_set: ClassificationFactSet,
        *,
        max_candidates: int,
    ) -> list[ClassificationCandidate]:
        """Enumerate official sibling candidates for deterministic validation."""

        selected_code = self._digits(result.taric_code)
        language = item.language
        candidates: list[ClassificationCandidate] = []
        seen: set[str] = set()

        def append_candidate(code: str, description: str, source_prefix: str) -> None:
            digits = self._digits(code)
            if not digits or digits in seen or len(candidates) >= max_candidates:
                return
            seen.add(digits)
            candidates.append(
                ClassificationCandidate(
                    taric_code=digits,
                    description=description,
                    source_prefix=source_prefix,
                    selected_by_model=digits == selected_code,
                )
            )

        for document_candidate in await self._document_supplied_candidates(
            item,
            fact_set,
            language=language,
            max_candidates=max_candidates,
        ):
            append_candidate(
                document_candidate.taric_code,
                document_candidate.description,
                document_candidate.source_prefix,
            )

        for alternative in result.alternatives:
            append_candidate(alternative.code, alternative.description, "model_alternative")

        for prefix in self._candidate_sibling_prefixes(selected_code):
            try:
                children = await self._get_cached_children(prefix, language)
            except Exception as exc:
                log_safe_event(
                    logger,
                    logging.WARNING,
                    "classification.deterministic_candidates_fetch_failed",
                    content=prefix,
                    error=exc,
                )
                continue
            if not any(self._digits(code) == selected_code for code, _description in children):
                continue
            for code, description in children:
                append_candidate(code, description, prefix)

        append_candidate(selected_code, result.description, "selected_result")
        return candidates

    async def _document_supplied_candidates(
        self,
        item: Item,
        fact_set: ClassificationFactSet,
        *,
        language: str | None,
        max_candidates: int,
    ) -> list[ClassificationCandidate]:
        """Return original and expanded document-supplied classification codes.

        Args:
            item: Product item containing source-document code context.
            fact_set: Normalized fact set extracted from item context.
            language: Optional UI language for official descriptions.
            max_candidates: Maximum number of document candidates to return.

        Returns:
            Candidate records from document-supplied HS/CN/TARIC evidence.

        Raises:
            None.
        """

        candidates: list[ClassificationCandidate] = []
        seen: set[str] = set()
        for code in self._document_supplied_codes(item, fact_set):
            digits = self._digits(code)
            if not digits or digits in seen or len(candidates) >= max_candidates:
                continue
            seen.add(digits)
            candidates.append(
                ClassificationCandidate(
                    taric_code=digits,
                    description="Document-supplied HS/CN/TARIC code",
                    source_prefix="document_supplied",
                )
            )
            if len(digits) != 8:
                continue
            for expanded_code, description in await self._expand_document_supplied_cn_code(digits, language):
                expanded_digits = self._digits(expanded_code)
                if not expanded_digits or expanded_digits in seen or len(candidates) >= max_candidates:
                    continue
                seen.add(expanded_digits)
                candidates.append(
                    ClassificationCandidate(
                        taric_code=expanded_digits,
                        description=description or "Document-supplied CN expanded to TARIC candidate",
                        source_prefix="document_supplied_expanded",
                    )
                )
        return candidates

    async def _expand_document_supplied_cn_code(
        self,
        code: str,
        language: str | None,
    ) -> list[tuple[str, str]]:
        """Expand an 8-digit document CN code to valid 10-digit TARIC children."""

        digits = self._digits(code)
        if len(digits) != 8:
            return []
        try:
            return [
                (child_code, description)
                for child_code, description in await self._get_cached_children(digits, language)
                if self._digits(child_code).startswith(digits)
            ]
        except Exception as exc:
            log_safe_event(
                logger,
                logging.WARNING,
                "classification.document_cn_expansion_failed",
                content=digits,
                error=exc,
            )
            return []

    @classmethod
    def _document_supplied_codes(
        cls,
        item: Item,
        fact_set: ClassificationFactSet,
    ) -> list[str]:
        """Return normalized source-document codes preserving code length."""

        codes: list[str] = []
        if item.taric_code:
            codes.append(item.taric_code)
        for key in ("document_hs_codes", "document_hs_code", "hs_code", "source_code"):
            value = fact_set.facts.get(key)
            if value:
                codes.extend(re.findall(r"\d{4,10}", value))
        normalized: list[str] = []
        seen: set[str] = set()
        for code in codes:
            digits = cls._digits(code)
            if len(digits) not in {4, 6, 8, 10} or digits in seen:
                continue
            seen.add(digits)
            normalized.append(digits)
        return normalized

    @staticmethod
    def _unique_strings(values: list[str]) -> list[str]:
        """Return non-empty unique strings preserving order."""

        unique: list[str] = []
        seen: set[str] = set()
        for value in values:
            cleaned = str(value).strip()
            if not cleaned or cleaned in seen:
                continue
            seen.add(cleaned)
            unique.append(cleaned)
        return unique

    @staticmethod
    def _deterministic_clarification_question(
        blockers: list[str],
        language: str | None,
    ) -> str:
        """Build a targeted clarification question for deterministic blockers."""

        if normalize_language_code(language) == "bg":
            blockers_text = ", ".join(
                TARICClassifier._localized_blocker_label(blocker, language)
                for blocker in (blockers or ["product characteristics"])
            )
            return (
                "За да избера надеждно правилния TARIC код, моля уточнете: "
                f"{blockers_text}."
            )
        blockers_text = ", ".join(blockers) if blockers else "product characteristics"
        return (
            "To reliably select the correct TARIC code, please provide: "
            f"{blockers_text}."
        )

    @staticmethod
    def _localized_blocker_label(blocker: str, language: str | None) -> str:
        """Return a localized display label for a clarification blocker."""

        if normalize_language_code(language) != "bg":
            return blocker
        return {
            "fuel type": "вид на двигателя/гориво (например бензинов, дизелов или електрически)",
            "engine capacity": "работен обем на двигателя (cm3)",
            "condition": "състояние на стоката",
            "material": "материал/състав",
            "function": "функция или предназначение",
            "standalone or part": "дали артикулът е самостоятелна стока или част",
            "product characteristics": "допълнителни характеристики на стоката",
        }.get(blocker, blocker)

    @staticmethod
    def _should_use_candidate_description(
        candidate_description: str | None,
        current_description: str | None,
        language: str | None,
    ) -> bool:
        """Return whether an official child description should replace current text.

        Args:
            candidate_description: Description from TARIC child lookup.
            current_description: Existing LLM-produced result description.
            language: Requested UI language.

        Returns:
            True when replacing the current description preserves the requested
            language or is the only usable description available.

        Raises:
            None.
        """

        candidate = (candidate_description or "").strip()
        if not candidate or "description extraction failed" in candidate.casefold():
            return False
        if normalize_language_code(language) != "bg":
            return True

        current = (current_description or "").strip()
        candidate_has_cyrillic = bool(re.search(r"[\u0400-\u04FF]", candidate))
        current_has_cyrillic = bool(re.search(r"[\u0400-\u04FF]", current))
        if candidate_has_cyrillic:
            return True
        return not current_has_cyrillic

    @classmethod
    def _apply_official_description(
        cls,
        result: ClassificationResult,
        candidate_description: str | None,
        language: str | None,
        *,
        source: str,
    ) -> None:
        """Apply a validated official description while retaining model wording."""

        if result.llm_description is None:
            result.llm_description = result.description
        if cls._should_use_candidate_description(candidate_description, result.description, language):
            candidate = (candidate_description or "").strip()
            if candidate and candidate != result.description:
                result.debug_metadata["description_mismatch_resolved"] = True
                result.fact_validation_notes.append(
                    "Official TARIC child description replaced model-supplied wording."
                )
            if candidate:
                result.description = candidate
                result.official_description_source = source
        else:
            result.official_description_source = result.official_description_source or "llm_unvalidated"

    async def _retrieve_pre_classification_evidence(
        self,
        item: Item,
        context: str,
    ) -> tuple[list[PreClassificationEvidence], str, str, list[dict[str, str]]]:
        """Retrieve BTI and ECJ evidence before the classification LLM call.

        Args:
            item: Product input being classified.
            context: Legal context returned by the context engine.

        Returns:
            Tuple of evidence items, retrieval query hash, corpus version, and
            structured retrieval diagnostics.

        Raises:
            None. Retrieval failures are logged and returned as not-checked sources.
        """

        chapter_hints = self._extract_chapter_hints(context)
        if not chapter_hints:
            chapter_hints = self.context_engine.identify_likely_chapters(item.description)

        query_payload = {
            "description": item.description,
            "material": item.material,
            "intended_use": item.intended_use,
            "country": item.country_of_origin,
            "language": item.language,
            "chapter_hints": chapter_hints,
            "retrieval_algorithm_version": BTI_RETRIEVAL_ALGORITHM_VERSION,
        }
        retrieval_query_hash = hashlib.sha256(
            json.dumps(query_payload, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()[:12]

        bti_candidates: list[BTIRetrievalResult] = []
        bti_decisions: list[BTIDecision] = []
        failed_sources: list[str] = []
        try:
            async_candidate_method = getattr(
                self.bti_search,
                "search_by_product_candidates_async",
                None,
            )
            candidate_method = getattr(
                self.bti_search,
                "search_by_product_candidates",
                None,
            )
            async_candidate_available = (
                callable(async_candidate_method)
                and inspect.iscoroutinefunction(async_candidate_method)
                and type(async_candidate_method).__module__ != "unittest.mock"
            )
            candidate_method_available = (
                callable(candidate_method)
                and type(candidate_method).__module__ != "unittest.mock"
            )
            used_candidate_method = False
            if async_candidate_available:
                raw_candidates = await async_candidate_method(
                    item.description,
                    material=item.material,
                    intended_use=item.intended_use,
                    chapter_hints=chapter_hints,
                    country=item.country_of_origin,
                    language=item.language,
                    importer_eori=item.importer_eori,
                    limit=8,
                )
            elif candidate_method_available:
                raw_candidates = await asyncio.to_thread(
                    candidate_method,
                    item.description,
                    material=item.material,
                    intended_use=item.intended_use,
                    chapter_hints=chapter_hints,
                    country=item.country_of_origin,
                    language=item.language,
                    importer_eori=item.importer_eori,
                    limit=8,
                )
            else:
                raw_candidates = None
            if isinstance(raw_candidates, list):
                used_candidate_method = True
                if all(isinstance(candidate, BTIRetrievalResult) for candidate in raw_candidates):
                    bti_candidates = raw_candidates
                elif all(isinstance(candidate, BTIDecision) for candidate in raw_candidates):
                    bti_decisions = raw_candidates
            if not used_candidate_method:
                bti_decisions = await asyncio.to_thread(
                    self.bti_search.search_by_product,
                    item.description,
                    material=item.material,
                    intended_use=item.intended_use,
                    chapter_hints=chapter_hints,
                    country=item.country_of_origin,
                    language=item.language,
                    importer_eori=item.importer_eori,
                    limit=8,
                )
        except Exception as exc:
            log_safe_event(
                logger,
                logging.WARNING,
                "classification.preclassification_bti_failed",
                error=exc,
            )
            failed_sources.append("bti")

        if bti_candidates:
            bti_decisions = [candidate.decision for candidate in bti_candidates]
        candidate_headings = self._candidate_headings(bti_decisions, chapter_hints)
        ecj_rulings: list[ECJRuling] = []
        try:
            ecj_rulings = await self.ecj_search.search_pre_classification(
                product_description=item.description,
                candidate_headings=candidate_headings,
                max_results=5,
                language=item.language,
            )
        except Exception as exc:
            log_safe_event(
                logger,
                logging.WARNING,
                "classification.preclassification_ecj_failed",
                error=exc,
            )
            failed_sources.append("ecj")
        else:
            if getattr(self.ecj_search, "embedding_not_checked", False):
                failed_sources.append("ecj")

        if bti_candidates:
            evidence = [
                self._bti_candidate_to_pre_evidence(
                    candidate,
                    item,
                    chapter_hints=chapter_hints,
                )
                for candidate in bti_candidates
            ]
        else:
            evidence = [
                self._bti_to_pre_evidence(
                    decision,
                    item,
                    chapter_hints=chapter_hints,
                )
                for decision in bti_decisions
            ]
        evidence.extend(self._ecj_to_pre_evidence(ruling, item) for ruling in ecj_rulings)
        corpus_version = "|".join(
            version
            for version in (
                BTI_RETRIEVAL_ALGORITHM_VERSION,
                self._safe_corpus_version(self.bti_search),
                self._safe_corpus_version(self.ecj_search),
            )
            if version
        )
        diagnostics = list(getattr(self.bti_search, "vector_diagnostics", []) or [])
        if failed_sources:
            diagnostics.append(
                {
                    "status": "not_checked",
                    "sources": list(failed_sources),
                }
            )
        return evidence, retrieval_query_hash, corpus_version, diagnostics, failed_sources

    def _format_pre_classification_evidence_block(
        self,
        evidence: list[PreClassificationEvidence],
        *,
        retrieval_failures: list[str] | None = None,
    ) -> str:
        """Format precedent evidence for injection into the classification prompt.

        Args:
            evidence: Pre-classification evidence records.

        Returns:
            Prompt-ready evidence block.

        Raises:
            None.
        """

        if not evidence:
            if retrieval_failures:
                failed = ", ".join(retrieval_failures)
                return (
                    f"BTI/ECJ precedent retrieval was not checked ({failed}). "
                    "Do not treat missing precedent as evidence that none exists."
                )
            return "No BTI or ECJ precedent evidence found before code selection."

        lines = [
            "Pre-classification evidence was retrieved before selecting the TARIC code.",
            "Use it as selection evidence when comparing candidate codes.",
        ]
        for index, record in enumerate(evidence[:8], start=1):
            candidate_code = self._evidence_code(record)
            lines.extend(
                [
                    f"\nEvidence {index}",
                    f"- Candidate code: {candidate_code}",
                    f"- Source type: {record.source_type.upper()}",
                    f"- Source reference: {record.source_reference}",
                    f"- Match quality: {record.match_quality}",
                    f"- Matched terms: {', '.join(record.matched_terms) if record.matched_terms else 'N/A'}",
                    f"- Jurisdiction/member state/date: "
                    f"{record.jurisdiction or 'N/A'} / {record.member_state or 'N/A'} / "
                    f"{record.evidence_date or 'N/A'}",
                    f"- Product similarity summary: {record.product_similarity_summary}",
                    f"- Legal status: {record.legal_status}",
                    f"- Reason it may apply: {record.reason_may_apply}",
                    f"- Reason it may not apply: {record.reason_may_not_apply}",
                ]
            )
        candidate_count = len({self._evidence_code(record) for record in evidence if self._evidence_code(record)})
        if candidate_count >= 3:
            lines.append(
                "\nAt least three precedent-backed candidate codes are available; compare the top 3 explicitly."
            )
        return "\n".join(lines)

    @staticmethod
    def _bulgarian_requested(language: str | None) -> bool:
        """Return whether Bulgarian output was requested.

        Args:
            language: User-facing language code from the input item.

        Returns:
            True when the normalized language is Bulgarian.

        Raises:
            None.
        """

        return normalize_language_code(language) == "bg"

    @classmethod
    def _conflicting_bti_message(cls, affected_codes: list[str], language: str | None) -> str:
        """Return a localized conflicting-BTI review message.

        Args:
            affected_codes: TARIC/CN codes involved in the conflict.
            language: Requested user-facing language.

        Returns:
            Localized reviewer-facing message.

        Raises:
            None.
        """

        codes = ", ".join(affected_codes)
        if cls._bulgarian_requested(language):
            return (
                "Подобни BTI прецеденти сочат към различни кандидат-кодове "
                f"({codes}). Препоръчва се ръчен преглед или собствено BTI заявление."
            )
        return (
            "Similar BTI precedents point to different candidate codes "
            f"({codes}). Manual review or an own BTI application is recommended."
        )

    @classmethod
    def _conflicting_bti_confidence_note(cls, language: str | None) -> str:
        """Return a localized confidence note for conflicting BTI evidence.

        Args:
            language: Requested user-facing language.

        Returns:
            Localized confidence note.

        Raises:
            None.
        """

        if cls._bulgarian_requested(language):
            return "Увереността е понижена, защото преди класификацията бяха намерени противоречиви BTI прецеденти."
        return "Confidence downgraded because conflicting BTI precedents were retrieved before classification."

    @classmethod
    def _precedent_mismatch_message(cls, strongest_code: str, language: str | None) -> str:
        """Return a localized precedent-mismatch review message.

        Args:
            strongest_code: Strongest precedent-backed TARIC/CN code.
            language: Requested user-facing language.

        Returns:
            Localized reviewer-facing message.

        Raises:
            None.
        """

        if cls._bulgarian_requested(language):
            return (
                "Избраният ТАРИК код не съвпада с най-силния кандидат, подкрепен "
                "от релевантни прецеденти преди класификацията. "
                "Необходим е ръчен преглед, преди да се разчита на класификацията."
            )
        return (
            "The selected TARIC code does not align with the strongest "
            "relevant pre-classification precedent-backed candidate. "
            "Manual review is required before relying on the classification."
        )

    @classmethod
    def _precedent_mismatch_confidence_note(cls, language: str | None) -> str:
        """Return a localized confidence note for precedent mismatch.

        Args:
            language: Requested user-facing language.

        Returns:
            Localized confidence note.

        Raises:
            None.
        """

        if cls._bulgarian_requested(language):
            return (
                "Увереността е понижена, защото крайният код не съвпадна с "
                "най-силното прецедентно доказателство преди класификацията."
            )
        return (
            "Confidence downgraded because the final code did not match the strongest "
            "pre-classification precedent evidence."
        )

    @classmethod
    def _additional_digit_ambiguity_note(
        cls,
        code_8: str,
        children_codes: list[str],
        language: str | None,
    ) -> str:
        """Return a localized additional-digit ambiguity note.

        Args:
            code_8: Eight-digit CN code with multiple TARIC children.
            children_codes: Available 10-digit TARIC child codes.
            language: Requested user-facing language.

        Returns:
            Localized confidence note.

        Raises:
            None.
        """

        codes = ", ".join(children_codes)
        if cls._bulgarian_requested(language):
            return (
                f"Под {code_8} има няколко 10-цифрени ТАРИК кода: "
                f"{codes}. Моля, изберете правилния код."
            )
        return (
            f"Multiple 10-digit TARIC codes exist under {code_8}: "
            f"{codes}. "
            "Please select the correct one."
        )

    @staticmethod
    def _apply_precedent_not_checked_warnings(
        result: ClassificationResult,
        failed_sources: list[str],
    ) -> None:
        """Mark retrieval failures as review-required, not as empty precedent.

        Args:
            result: Classification result to mutate.
            failed_sources: Retrieval sources that raised instead of returning.

        Returns:
            None.
        """

        if not failed_sources:
            return
        failed = ", ".join(failed_sources)
        if not any(
            warning.warning_type == "precedent_evidence_not_checked"
            for warning in result.classification_warnings
        ):
            result.classification_warnings.append(
                ClassificationWarning(
                    warning_type="precedent_evidence_not_checked",
                    severity="review_required",
                    message=(
                        f"Precedent retrieval failed for {failed}; BTI/ECJ evidence was not checked."
                    ),
                )
            )
        result.requires_final_confirmation = True

    def _apply_precedent_conflict_warnings(self, result: ClassificationResult, *, language: str | None = None) -> None:
        """Downgrade confidence and require review for conflicting BTI precedents.

        Args:
            result: Classification result to mutate.
            language: Requested user-facing language.

        Returns:
            None.

        Raises:
            None.
        """

        selected_code = self._digits(result.taric_code)
        bti_evidence = [
            evidence
            for evidence in result.pre_classification_evidence
            if evidence.source_type == "bti"
            and evidence.bti_decision is not None
            and evidence.bti_decision.legal_weight != "expired"
            and self._is_conflict_relevant_bti_evidence(evidence, selected_code)
            and self._bti_evidence_is_warning_grade(evidence)
        ]
        if not bti_evidence:
            return

        codes = [
            self._evidence_code(evidence) for evidence in bti_evidence if self._evidence_code(evidence)
        ]
        conflicting = (
            len({code[:6] for code in codes if len(code) >= 6}) > 1
            or len({code[:8] for code in codes if len(code) >= 8}) > 1
            or len({code[:10] for code in codes if len(code) >= 10}) > 1
        )
        if not conflicting:
            return

        affected_codes = sorted({code for code in codes if code})
        source_refs = [evidence.source_reference for evidence in bti_evidence if evidence.source_reference]
        message = self._conflicting_bti_message(affected_codes, language)
        if not any(warning.warning_type == "conflicting_bti" for warning in result.classification_warnings):
            result.classification_warnings.append(
                ClassificationWarning(
                    warning_type="conflicting_bti",
                    severity="review_required",
                    message=message,
                    affected_codes=affected_codes,
                    source_references=source_refs,
                )
            )
        result.requires_final_confirmation = True
        result.final_confirmation_reason = message
        if result.confidence == ConfidenceLevel.HIGH:
            result.confidence = ConfidenceLevel.MEDIUM
        elif result.confidence == ConfidenceLevel.MEDIUM:
            result.confidence = ConfidenceLevel.LOW
        conflict_note = self._conflicting_bti_confidence_note(language)
        result.confidence_reasoning = (
            f"{result.confidence_reasoning} {conflict_note}" if result.confidence_reasoning else conflict_note
        )

    def _apply_precedent_selection_warning(self, result: ClassificationResult, *, language: str | None = None) -> None:
        """Require review when the selected code ignores stronger precedent evidence.

        Args:
            result: Classification result to mutate.
            language: Requested user-facing language.

        Returns:
            None.

        Raises:
            None.
        """

        self._apply_semantic_bti_review_warning(result, language=language)

        if (
            result.needs_clarification
            or not result.taric_code
            or any(warning.warning_type == "conflicting_bti" for warning in result.classification_warnings)
        ):
            return

        selected_code = self._digits(result.taric_code)
        relevant_evidence = [
            evidence
            for evidence in result.pre_classification_evidence
            if self._precedent_selection_warning_relevant(evidence, selected_code)
        ]
        strongest_codes = self._strongest_precedent_codes(relevant_evidence)
        if len(strongest_codes) != 1:
            return

        strongest_code = strongest_codes[0]
        if self._codes_compatible(selected_code, strongest_code):
            return

        message = self._precedent_mismatch_message(strongest_code, language)
        if not any(warning.warning_type == "precedent_mismatch" for warning in result.classification_warnings):
            result.classification_warnings.append(
                ClassificationWarning(
                    warning_type="precedent_mismatch",
                    severity="review_required",
                    message=message,
                    affected_codes=[selected_code, strongest_code],
                    source_references=[
                        evidence.source_reference
                        for evidence in relevant_evidence
                        if self._codes_compatible(strongest_code, self._evidence_code(evidence))
                    ],
                )
            )
        result.requires_final_confirmation = True
        result.final_confirmation_reason = message
        if result.confidence == ConfidenceLevel.HIGH:
            result.confidence = ConfidenceLevel.MEDIUM
        elif result.confidence == ConfidenceLevel.MEDIUM:
            result.confidence = ConfidenceLevel.LOW
        mismatch_note = self._precedent_mismatch_confidence_note(language)
        result.confidence_reasoning = (
            f"{result.confidence_reasoning} {mismatch_note}" if result.confidence_reasoning else mismatch_note
        )

    def _apply_semantic_bti_review_warning(
        self,
        result: ClassificationResult,
        *,
        language: str | None = None,
    ) -> None:
        """Require review when classification relies on semantic-only BTI evidence.

        Args:
            result: Classification result to mutate.
            language: Requested user-facing language.

        Returns:
            None.

        Raises:
            None.
        """

        selected_code = self._digits(result.taric_code)
        if not selected_code:
            return

        semantic_evidence = [
            evidence
            for evidence in result.pre_classification_evidence
            if self._semantic_only_bti_evidence(evidence)
            and self._codes_compatible(selected_code, self._evidence_code(evidence))
        ]
        if not semantic_evidence:
            return
        lexical_support = any(
            self._lexical_bti_supports_selected_code(evidence, selected_code)
            for evidence in result.pre_classification_evidence
        )
        if lexical_support:
            return

        message = self._semantic_bti_review_message(language)
        if not any(warning.warning_type == "semantic_bti_review" for warning in result.classification_warnings):
            result.classification_warnings.append(
                ClassificationWarning(
                    warning_type="semantic_bti_review",
                    severity="review_required",
                    message=message,
                    affected_codes=sorted(
                        {
                            self._evidence_code(evidence)
                            for evidence in semantic_evidence
                            if self._evidence_code(evidence)
                        }
                    ),
                    source_references=[
                        evidence.source_reference
                        for evidence in semantic_evidence
                        if evidence.source_reference
                    ],
                )
            )
        result.requires_final_confirmation = True
        result.final_confirmation_reason = result.final_confirmation_reason or message
        if result.confidence == ConfidenceLevel.HIGH:
            result.confidence = ConfidenceLevel.MEDIUM
        semantic_note = self._semantic_bti_confidence_note(language)
        if semantic_note not in (result.confidence_reasoning or ""):
            result.confidence_reasoning = (
                f"{result.confidence_reasoning} {semantic_note}"
                if result.confidence_reasoning
                else semantic_note
            )

    @classmethod
    def _precedent_selection_warning_relevant(
        cls,
        evidence: PreClassificationEvidence,
        selected_code: str,
    ) -> bool:
        """Return whether pre-classification evidence can drive a mismatch warning."""

        candidate_code = cls._evidence_code(evidence)
        if len(candidate_code) < 4:
            return False
        if cls._codes_compatible(selected_code, candidate_code):
            return True

        selected_digits = cls._digits(selected_code)
        if evidence.source_type == "bti":
            if not cls._bti_evidence_is_warning_grade(evidence):
                return False
            if evidence.match_quality == "weak":
                return False
            if len(selected_digits) >= 4 and selected_digits[:4] == candidate_code[:4]:
                return True
            return len(cls._meaningful_precedent_overlap_terms(evidence)) >= 2

        if evidence.source_type == "ecj":
            return len(selected_digits) >= 4 and selected_digits[:4] == candidate_code[:4]
        return False

    @classmethod
    def _strongest_precedent_codes(
        cls,
        evidence_items: list[PreClassificationEvidence],
    ) -> list[str]:
        scores: dict[str, int] = {}
        for evidence in evidence_items:
            code = cls._evidence_code(evidence)
            if len(code) < 4:
                continue
            weight = cls._precedent_weight(evidence)
            if weight <= 0:
                continue
            scores[code] = scores.get(code, 0) + weight

        if not scores:
            return []
        top_score = max(scores.values())
        return sorted(code for code, score in scores.items() if score == top_score)

    @classmethod
    def _evidence_code(cls, evidence: PreClassificationEvidence) -> str:
        """Return the normalized candidate code for a precedent evidence item.

        Args:
            evidence: Pre-classification evidence record.

        Returns:
            Normalized HS/CN/TARIC code.

        Raises:
            None.
        """

        return evidence.normalized_candidate_code or normalize_bti_nomenclature_code(evidence.candidate_code)

    @classmethod
    def _is_conflict_relevant_bti_evidence(
        cls,
        evidence: PreClassificationEvidence,
        selected_code: str,
    ) -> bool:
        """Return whether BTI evidence should participate in conflict warnings.

        Args:
            evidence: Pre-classification BTI evidence.
            selected_code: Final selected TARIC code digits.

        Returns:
            True when the evidence is comparable enough to drive a warning.

        Raises:
            None.
        """

        if evidence.match_quality == "weak":
            return False
        if not selected_code:
            return True
        candidate_code = cls._evidence_code(evidence)
        if not cls._bti_code_related_to_selected(
            selected_code,
            candidate_code,
            min_match_digits=8,
        ):
            return False
        if cls._codes_compatible(selected_code, candidate_code):
            return True
        return not cls._is_distinguishable_same_heading_part(
            selected_code,
            candidate_code,
            evidence,
        )

    @classmethod
    def _bti_code_related_to_selected(
        cls,
        selected_code: str,
        candidate_code: str,
        *,
        min_match_digits: int = 8,
    ) -> bool:
        """Return whether BTI evidence is related to the selected final code.

        Args:
            selected_code: Final selected HS/CN/TARIC code digits.
            candidate_code: BTI evidence code digits.
            min_match_digits: Minimum comparable specificity required.

        Returns:
            True when the evidence matches the selected code at CN/TARIC
            specificity and can therefore drive a conflict warning.

        Raises:
            None.
        """

        selected_digits = cls._digits(selected_code)
        candidate_digits = cls._digits(candidate_code)
        if len(selected_digits) < min_match_digits or len(candidate_digits) < min_match_digits:
            return False
        return selected_digits[:min_match_digits] == candidate_digits[:min_match_digits]

    @classmethod
    def _is_distinguishable_same_heading_part(
        cls,
        selected_code: str,
        candidate_code: str,
        evidence: PreClassificationEvidence,
    ) -> bool:
        """Return whether a same-heading precedent is a distinguishable part.

        Args:
            selected_code: Final selected TARIC code digits.
            candidate_code: Candidate evidence code digits.
            evidence: Pre-classification evidence record.

        Returns:
            True for same-heading parts, tips, refills, or cartridges.

        Raises:
            None.
        """

        selected_digits = cls._digits(selected_code)
        candidate_digits = cls._digits(candidate_code)
        if len(selected_digits) < 4 or len(candidate_digits) < 4:
            return False
        if selected_digits[:4] != candidate_digits[:4]:
            return False
        if cls._codes_compatible(selected_digits, candidate_digits):
            return False

        decision = evidence.bti_decision
        source_text = " ".join(
            part
            for part in (
                evidence.product_similarity_summary,
                evidence.reason_may_apply,
                decision.description_of_goods if decision else "",
                decision.keywords if decision and decision.keywords else "",
                decision.classification_justification if decision else "",
            )
            if part
        ).lower()
        return any(term in source_text for term in DISTINGUISHABLE_PART_TERMS)

    @staticmethod
    def _precedent_weight(evidence: PreClassificationEvidence) -> int:
        if evidence.match_quality == "weak":
            return 0
        if evidence.source_type == "bti":
            if not TARICClassifier._bti_evidence_is_warning_grade(evidence):
                return 0
            if evidence.bti_decision is not None:
                if evidence.bti_decision.legal_weight == "binding":
                    return 6
                if evidence.bti_decision.legal_weight == "persuasive":
                    return 3
                if evidence.bti_decision.legal_weight == "expired":
                    return 0
            if evidence.legal_status == "binding_on_user":
                return 6
            if evidence.legal_status == "persuasive_only":
                return 3
            if evidence.legal_status == "expired":
                return 0
            return 1
        if evidence.source_type == "ecj":
            return 2
        return 0

    @staticmethod
    def _bti_evidence_is_warning_grade(evidence: PreClassificationEvidence) -> bool:
        """Return whether BTI evidence is strong enough to drive warnings.

        Args:
            evidence: Pre-classification evidence candidate.

        Returns:
            True for active BTI evidence with meaningful product overlap.

        Raises:
            None.
        """

        code = TARICClassifier._digits(evidence.candidate_code)
        if len(code) < 6:
            return False
        if evidence.bti_decision is not None and evidence.bti_decision.legal_weight == "expired":
            return False
        if evidence.legal_status == "expired":
            return False
        if TARICClassifier._semantic_bti_tier(evidence) in {"strong_semantic", "warning_semantic"}:
            return True
        overlap_terms = evidence.product_overlap_terms or TARICClassifier._overlap_terms_from_summary(
            evidence.product_similarity_summary
        )
        return len(overlap_terms) >= 2 or evidence.product_overlap_score >= 0.5

    @staticmethod
    def _semantic_bti_tier(evidence: PreClassificationEvidence) -> str | None:
        """Return semantic BTI evidence tier from typed field or metadata."""

        if evidence.source_type != "bti":
            return None
        if evidence.evidence_tier in {"strong_semantic", "warning_semantic"}:
            return evidence.evidence_tier
        metadata_tier = evidence.retrieval_metadata.get("semantic_evidence_tier")
        if str(metadata_tier) in {"strong_semantic", "warning_semantic"}:
            return str(metadata_tier)
        metadata_tier = evidence.retrieval_metadata.get("evidence_tier")
        if str(metadata_tier) in {"strong_semantic", "warning_semantic"}:
            return str(metadata_tier)
        if evidence.retrieval_metadata.get("gate_outcome") == "warning_grade_semantic":
            return "warning_semantic"
        return None

    @classmethod
    def _semantic_only_bti_evidence(cls, evidence: PreClassificationEvidence) -> bool:
        """Return whether BTI evidence needs semantic-only reviewer confirmation."""

        tier = cls._semantic_bti_tier(evidence)
        if tier not in {"strong_semantic", "warning_semantic"}:
            return False
        overlap_terms = evidence.product_overlap_terms or cls._overlap_terms_from_summary(
            evidence.product_similarity_summary
        )
        return len(overlap_terms) < 2 and evidence.product_overlap_score < 0.5

    @classmethod
    def _lexical_bti_supports_selected_code(
        cls,
        evidence: PreClassificationEvidence,
        selected_code: str,
    ) -> bool:
        """Return whether lexical BTI evidence supports the selected code."""

        if evidence.source_type != "bti":
            return False
        if cls._semantic_bti_tier(evidence) in {"strong_semantic", "warning_semantic"}:
            return False
        if not cls._codes_compatible(selected_code, cls._evidence_code(evidence)):
            return False
        overlap_terms = evidence.product_overlap_terms or cls._overlap_terms_from_summary(
            evidence.product_similarity_summary
        )
        return len(overlap_terms) >= 2 or evidence.product_overlap_score >= 0.5

    @classmethod
    def _precedent_supports_selected_code(cls, result: ClassificationResult) -> bool:
        """Return whether selected code has lexical precedent support.

        Args:
            result: Classification result with pre-classification evidence.

        Returns:
            True when a warning-grade lexical BTI supports the selected code.
        """

        selected_code = cls._digits(result.taric_code)
        if not selected_code:
            return False
        return any(
            cls._lexical_bti_supports_selected_code(evidence, selected_code)
            for evidence in result.pre_classification_evidence
        )

    @classmethod
    def _semantic_bti_review_message(cls, language: str | None) -> str:
        """Return localized semantic-BTI review warning text."""

        if cls._bulgarian_requested(language):
            return (
                "Семантично откритата ОТИ подкрепя прегледа, но не е достатъчна "
                "за високодоверително или декларационно използване без потвърждение."
            )
        return (
            "Semantic BTI evidence supports reviewer analysis but requires confirmation "
            "before high-confidence or declaration use."
        )

    @classmethod
    def _semantic_bti_confidence_note(cls, language: str | None) -> str:
        """Return localized confidence note for semantic-only BTI evidence."""

        if cls._bulgarian_requested(language):
            return (
                "Семантичната ОТИ подкрепа изисква потвърждение от рецензент и "
                "не може самостоятелно да поддържа висока увереност."
            )
        return (
            "Semantic BTI support requires reviewer confirmation and cannot alone "
            "support high classification confidence."
        )

    @staticmethod
    def _meaningful_precedent_overlap_terms(evidence: PreClassificationEvidence) -> list[str]:
        """Return non-generic product terms shared by the item and precedent."""

        overlap_terms = evidence.product_overlap_terms or TARICClassifier._overlap_terms_from_summary(
            evidence.product_similarity_summary
        )
        meaningful: list[str] = []
        for term in overlap_terms:
            normalized = str(term).strip().casefold()
            if not normalized or normalized.isdigit():
                continue
            if normalized in _PRECEDENT_PRODUCT_STOPWORDS:
                continue
            if len(normalized) <= 2:
                continue
            meaningful.append(normalized)
        return meaningful

    @staticmethod
    def _overlap_terms_from_summary(summary: str) -> list[str]:
        match = re.search(r"matched product terms:\s*([^.]+)", summary or "", re.IGNORECASE)
        if not match:
            return []
        return [
            term.strip().lower()
            for term in match.group(1).split(",")
            if term.strip()
        ]

    @classmethod
    def _codes_compatible(cls, left: str, right: str) -> bool:
        left_digits = cls._digits(left)
        right_digits = cls._digits(right)
        if len(left_digits) < 4 or len(right_digits) < 4:
            return False
        comparison_length = min(len(left_digits), len(right_digits), 10)
        return left_digits[:comparison_length] == right_digits[:comparison_length]

    @staticmethod
    def _extract_chapter_hints(context: str) -> list[str]:
        chapters: list[str] = []
        for match in re.finditer(r"\bChapter\s+(\d{1,2})\b", context, re.IGNORECASE):
            chapter = match.group(1).zfill(2)
            if chapter not in chapters:
                chapters.append(chapter)
        return chapters[:5]

    @staticmethod
    def _candidate_headings(
        bti_decisions: list[BTIDecision],
        chapter_hints: list[str],
    ) -> list[str]:
        headings: list[str] = []
        for decision in bti_decisions:
            code = normalize_bti_nomenclature_code(decision.nomenclature_code)
            if len(code) >= 4 and code[:4] not in headings:
                headings.append(code[:4])
        for chapter in chapter_hints:
            clean_chapter = TARICClassifier._digits(chapter).zfill(2)
            if clean_chapter and clean_chapter not in headings:
                headings.append(clean_chapter)
        return headings[:6]

    @staticmethod
    def _bti_candidate_to_pre_evidence(
        candidate: BTIRetrievalResult,
        item: Item,
        *,
        chapter_hints: list[str] | None = None,
    ) -> PreClassificationEvidence:
        """Convert a gated BTI retrieval candidate into precedent evidence."""

        evidence = TARICClassifier._bti_to_pre_evidence(
            candidate.decision,
            item,
            chapter_hints=chapter_hints,
        )
        evidence_tier = candidate.evidence_tier
        if evidence_tier == "rejected":
            if candidate.gate_outcome == "warning_grade_semantic":
                evidence_tier = "warning_semantic"
            elif candidate.gate_outcome == "warning_grade":
                evidence_tier = "warning_lexical"
        retrieval_metadata = dict(candidate.retrieval_metadata)
        retrieval_metadata.setdefault("retrieval_channels", list(candidate.retrieval_channels))
        retrieval_metadata.setdefault("gate_outcome", candidate.gate_outcome)
        retrieval_metadata.setdefault("evidence_tier", evidence_tier)
        retrieval_metadata.setdefault("semantic_evidence_tier", evidence_tier)
        if candidate.semantic_score is not None:
            retrieval_metadata.setdefault("semantic_score", candidate.semantic_score)
        if candidate.keyword_score is not None:
            retrieval_metadata.setdefault("keyword_score", candidate.keyword_score)
        if evidence_tier in {"strong_semantic", "warning_semantic"}:
            evidence.match_quality = "chapter_hint"
            evidence.product_similarity_summary = (
                f"{evidence.product_similarity_summary} Semantic vector retrieval found "
                "comparable same-chapter evidence; lexical overlap is weak."
            )
            evidence.reason_may_not_apply = (
                "This BTI is comparable-evidence only because it was retained by strong "
                "semantic retrieval with weak lexical overlap. Confirm objective product "
                "characteristics before relying on it."
            )
        evidence.evidence_tier = evidence_tier
        evidence.retrieval_metadata = retrieval_metadata
        return evidence

    @staticmethod
    def _bti_to_pre_evidence(
        decision: BTIDecision,
        item: Item,
        *,
        chapter_hints: list[str] | None = None,
    ) -> PreClassificationEvidence:
        code = normalize_bti_nomenclature_code(decision.nomenclature_code)
        query_terms = extract_bti_search_terms(
            item.description,
            item.material,
            item.intended_use,
        )
        matched_terms = matched_terms_for_bti_decision(decision, query_terms)
        match_quality = match_quality_for_bti_decision(
            decision,
            terms=query_terms,
            chapter_hints=chapter_hints or [],
        )
        overlap_terms, overlap_score = TARICClassifier._product_overlap(
            item,
            decision.description_of_goods,
            decision.keywords,
        )
        similarity = TARICClassifier._similarity_summary(
            item,
            decision.description_of_goods,
            decision.keywords,
        )
        return PreClassificationEvidence(
            candidate_code=code,
            source_type="bti",
            source_reference=decision.bti_reference,
            jurisdiction="EU Binding Tariff Information",
            member_state=decision.issuing_country or None,
            evidence_date=decision.date_of_issue or decision.valid_from,
            product_similarity_summary=similarity,
            product_overlap_terms=overlap_terms,
            product_overlap_score=overlap_score,
            legal_status=decision.binding_status,
            reason_may_apply=localized_message(
                "bti.reason_may_apply",
                item.language,
                code=code,
            ),
            reason_may_not_apply=decision.legal_disclaimer(item.language),
            matched_terms=matched_terms,
            match_quality=match_quality,
            normalized_candidate_code=code,
            bti_decision=decision,
        )

    @staticmethod
    def _ecj_to_pre_evidence(
        ruling: ECJRuling,
        item: Item,
    ) -> PreClassificationEvidence:
        candidate_code = ""
        for code in ruling.taric_codes_discussed:
            digits = TARICClassifier._digits(code)
            if digits:
                candidate_code = digits
                break
        if not candidate_code:
            candidate_code = "principle"
        return PreClassificationEvidence(
            candidate_code=candidate_code,
            source_type="ecj",
            source_reference=ruling.case_number,
            jurisdiction="Court of Justice of the European Union",
            evidence_date=ruling.date,
            product_similarity_summary=TARICClassifier._similarity_summary(
                item,
                ruling.summary,
                ruling.relevance,
            ),
            legal_status="case_law",
            reason_may_apply=ruling.relevance or "The ruling discusses a relevant classification principle.",
            reason_may_not_apply=(
                "The ruling must be distinguished if the product's objective characteristics "
                "or candidate headings differ from the goods in the case."
            ),
            ecj_ruling=ruling,
        )

    @staticmethod
    def _post_bti_citations(
        taric_code: str,
        decisions: list[BTIDecision],
        *,
        corpus_version: str | None = None,
        language: str | None = None,
    ) -> list[PostClassificationCitation]:
        retrieved_at = datetime.now(UTC)
        return [
            PostClassificationCitation(
                source_type="bti",
                reference=decision.bti_reference,
                candidate_code=taric_code,
                title=(
                    f"ОТИ решение {decision.bti_reference}"
                    if normalize_language_code(language) == "bg"
                    else f"BTI decision {decision.bti_reference}"
                ),
                legal_status=f"display_enrichment:{decision.binding_status}",
                legal_weight=(
                    "binding_user_bti" if decision.binding_status == "binding_on_user" else "persuasive_precedent"
                ),
                corpus_version=corpus_version,
                retrieved_at=retrieved_at,
                valid_from=decision.valid_from,
                valid_to=decision.valid_to,
                summary=decision.description_of_goods,
            )
            for decision in decisions
        ]

    @staticmethod
    def _post_ecj_citations(
        taric_code: str,
        rulings: list[ECJRuling],
        *,
        corpus_version: str | None = None,
    ) -> list[PostClassificationCitation]:
        retrieved_at = datetime.now(UTC)
        return [
            PostClassificationCitation(
                source_type="ecj",
                reference=ruling.case_number,
                candidate_code=taric_code,
                title=ruling.title,
                legal_status="display_enrichment:case_law",
                legal_weight="binding_law",
                corpus_version=corpus_version,
                retrieved_at=retrieved_at,
                summary=ruling.summary,
            )
            for ruling in rulings
        ]

    @staticmethod
    def _safe_corpus_version(search_engine: object) -> str:
        corpus_version = getattr(search_engine, "corpus_version", None)
        if not callable(corpus_version):
            return ""
        try:
            version = corpus_version()
        except Exception as exc:
            log_safe_event(
                logger,
                logging.WARNING,
                "classification.precedent_corpus_version_failed",
                error=exc,
            )
            return ""
        return str(version) if version else ""

    def _filter_display_precedents(self, result: ClassificationResult) -> None:
        """Remove non-display BTI and ECJ precedents from a cached result.

        Args:
            result: Classification result being prepared for UI display.

        Returns:
            None.

        Raises:
            None.
        """

        result.bti_references = self.bti_search.filter_active_decisions(result.bti_references)
        result.ecj_rulings = self.ecj_search.filter_display_rulings(result.ecj_rulings)

        active_bti_refs = {
            decision.bti_reference
            for decision in result.bti_references
            if decision.bti_reference
        }
        active_ecj_refs = {
            ruling.case_number
            for ruling in result.ecj_rulings
            if ruling.case_number
        }
        filtered_citations: list[PostClassificationCitation] = []
        for citation in result.post_classification_citations:
            if citation.source_type == "bti" and citation.reference not in active_bti_refs:
                continue
            if citation.source_type == "ecj" and citation.reference not in active_ecj_refs:
                continue
            filtered_citations.append(citation)
        result.post_classification_citations = filtered_citations

        filtered_evidence: list[PreClassificationEvidence] = []
        for evidence in result.pre_classification_evidence:
            if evidence.source_type == "bti" and evidence.bti_decision is not None:
                if not self.bti_search.is_active_decision(evidence.bti_decision):
                    continue
            if evidence.source_type == "ecj" and evidence.ecj_ruling is not None:
                if not self.ecj_search.filter_display_rulings([evidence.ecj_ruling]):
                    continue
            filtered_evidence.append(evidence)
        result.pre_classification_evidence = filtered_evidence

    @staticmethod
    def _similarity_summary(
        item: Item,
        text: str,
        keywords: str | None = None,
    ) -> str:
        matched_terms, _score = TARICClassifier._product_overlap(item, text, keywords)
        if matched_terms:
            return f"Matched product terms: {', '.join(matched_terms[:6])}."
        return "Retrieved as a product-description or candidate-heading precedent; verify product comparability."

    @staticmethod
    def _product_overlap(
        item: Item,
        text: str,
        keywords: str | None = None,
    ) -> tuple[list[str], float]:
        """Return deterministic product-term overlap between item and precedent.

        Args:
            item: User product input.
            text: Precedent goods description.
            keywords: Optional precedent keywords.

        Returns:
            Matched terms and a bounded overlap score.

        Raises:
            None.
        """

        query_terms = TARICClassifier._product_terms(
            " ".join(
                part
                for part in (
                    item.description,
                    item.material or "",
                    item.intended_use or "",
                )
                if part
            )
        )
        if not query_terms:
            return [], 0.0
        source_terms = TARICClassifier._product_terms(f"{text} {keywords or ''}")
        matched_terms = sorted(query_terms & source_terms)
        denominator = max(1, min(len(query_terms), 4))
        return matched_terms, min(1.0, len(matched_terms) / denominator)

    @staticmethod
    def _product_terms(text: str) -> set[str]:
        terms: set[str] = set()
        for raw in re.findall(r"[A-Za-z0-9][A-Za-z0-9\-]{2,}", text.lower()):
            parts = [raw]
            if "-" in raw:
                parts.extend(part for part in raw.split("-") if len(part) >= 3)
            for token in parts:
                normalized = token.strip("-")
                if normalized.endswith("s") and len(normalized) > 4:
                    normalized = normalized[:-1]
                normalized = _PRECEDENT_PRODUCT_SYNONYMS.get(normalized, normalized)
                if normalized in _PRECEDENT_PRODUCT_STOPWORDS:
                    continue
                terms.add(normalized)
        return terms

    @staticmethod
    def _digits(value: str) -> str:
        return "".join(character for character in str(value) if character.isdigit())

    @staticmethod
    def _metadata_text(value: object, default: str = "") -> str:
        """Return enum/string metadata as plain text for debug fields."""

        if value in (None, ""):
            return default
        raw_value = getattr(value, "value", value)
        return str(raw_value)

    def _uses_structured_declarability(self) -> bool:
        """Return whether the duty service exposes structured declarability status."""

        return (
            hasattr(type(self.duty_service), "check_declarable_status")
            or "check_declarable_status" in getattr(self.duty_service, "__dict__", {})
        )

    @classmethod
    def _is_declarability_degraded(cls, result: object | None) -> bool:
        """Return whether a declarability result needs degraded-mode review."""

        if result is None:
            return False
        if getattr(result, "degraded", False):
            return True
        status = cls._metadata_text(getattr(result, "status", None)).lower()
        return status in {"degraded", "parse_error", "taric_degraded"}

    def _stamp_declarability_degraded_review(
        self,
        result: ClassificationResult,
        *,
        candidate_code: str,
        declarability_result: object | None,
    ) -> None:
        """Keep a TARIC candidate and mark it for review after a TARIC outage."""

        status_value = self._metadata_text(
            getattr(declarability_result, "status", None),
            default="degraded",
        )
        warning_code = self._metadata_text(
            getattr(declarability_result, "warning_code", None),
            default="taric_degraded",
        )
        result.taric_code = candidate_code
        result.taric_code_formatted = self._format_code(candidate_code)
        result.requires_final_confirmation = True
        result.final_confirmation_reason = (
            "TARIC declarability could not be confirmed because the "
            "official service is temporarily unavailable."
        )
        result.debug_metadata.update(
            {
                "fallback_reason": "taric_declarability_degraded",
                "candidate_code": candidate_code,
                "declarability_status": status_value,
                "declarability_warning_code": warning_code,
            }
        )

    async def _confirm_or_refine_initial_declarable_code(
        self,
        item: Item,
        result: ClassificationResult,
        context: str,
    ) -> tuple[ClassificationResult, bool]:
        """Keep a leaf code when TARIC is down; refine only when it is not a leaf.

        Args:
            item: Item being classified.
            result: Current classification candidate.
            context: Classification context passed to refinement.

        Returns:
            The possibly refined result, and whether refinement ran.
        """

        if not result.taric_code or result.needs_clarification:
            return result, False

        declarability_result: object | None = None
        if self._uses_structured_declarability():
            status_checker = cast(
                Callable[[str], Awaitable[object]],
                getattr(self.duty_service, "check_declarable_status"),
            )
            declarability_result = await status_checker(result.taric_code)
            if self._is_declarability_degraded(declarability_result):
                logger.warning(
                    "TARIC declarability check degraded for initial code %s; "
                    "retaining code for final review",
                    result.taric_code,
                )
                self._stamp_declarability_degraded_review(
                    result,
                    candidate_code=result.taric_code,
                    declarability_result=declarability_result,
                )
                return result, False
            is_valid = getattr(declarability_result, "is_declarable", None) is True
        else:
            is_valid = await self.duty_service.check_declarable(result.taric_code)

        if is_valid:
            return result, False

        log_safe_event(
            logger,
            logging.WARNING,
            "classification.initial_code_not_declarable",
            content=result.taric_code,
        )
        refined = await self._validate_and_refine(item, result, context)
        return refined, True

    def _stamp_result(self, result: ClassificationResult, item: Item) -> None:
        """Stamp classification lineage fields on a completed result.

        Args:
            result: Classification result to mutate.
            item: Input item used for the classification.

        Returns:
            None.

        Raises:
            TypeError: If lineage fields cannot be serialised deterministically.
        """
        result.model_provider = self._model_provider
        result.model_id = self._model_id
        result.prompt_sha = self._prompt_sha
        result.taric_version = self._taric_version
        result.decided_at = datetime.now(UTC)
        result.decision_id = compute_decision_id(
            domain="classification",
            input_fields={
                "description": item.description,
                "material": item.material,
                "intended_use": item.intended_use,
                "country_of_origin": item.country_of_origin,
                "additional_context": item.additional_context,
            },
            result_fields={
                "taric_code": result.taric_code,
                "description": result.description,
                "confidence": result.confidence,
                "needs_clarification": result.needs_clarification,
                "pre_classification_evidence": [
                    evidence.model_dump(
                        mode="json",
                        exclude={"bti_decision", "ecj_ruling"},
                    )
                    for evidence in result.pre_classification_evidence
                ],
                "pre_classification_retrieval_query_hash": (result.pre_classification_retrieval_query_hash),
                "pre_classification_retrieval_corpus_version": (result.pre_classification_retrieval_corpus_version),
            },
            model_id=result.model_id,
            prompt_sha=result.prompt_sha,
            content_version="|".join(
                part
                for part in (
                    result.taric_version,
                    result.pre_classification_retrieval_corpus_version,
                    f"ctx:{result.context_sha}" if result.context_sha else "",
                )
                if part
            ),
            decided_at=result.decided_at,
        )

    async def classify_with_cn_refinement(self, item: Item) -> ClassificationResult:
        """
        Two-step classification: first to 6-digit, then refine with CN notes.
        Use this if one-shot accuracy is insufficient.
        """
        # Step 1: Classify to 6-digit
        result = await self.classify(item)

        if result.needs_clarification:
            return result

        # Step 2: Get CN context and refine if needed
        hs_code_6 = result.taric_code[:6]
        cn_context = self.context_engine.get_cn_refinement_context(hs_code_6)

        if not cn_context:
            return result  # No CN refinement available

        # Refine with CN notes
        refine_prompt = f"""Refine this 6-digit HS code to an 8-digit CN code and 10-digit TARIC code.

## Item
{item.description}

## Current Classification
HS 6-digit: {hs_code_6}
Description: {result.description}

## CN Explanatory Notes
{cn_context}

## Instructions
Determine the correct 8-digit CN code, then add TARIC suffix (usually 00).
Respond with JSON:
```json
{{
    "taric_code": "XXXXXXXXXX",
    "description": "Updated description",
    "confidence": "{result.confidence.value}",
    "reasoning": "{result.reasoning}\\n\\nCN Refinement: [your reasoning]",
    "alternatives": [],
    "legal_notes_used": {json.dumps(result.legal_notes_used)},
    "needs_clarification": false
}}
```"""

        # Format system prompt with language
        output_language = language_name(item.language)
        system_prompt = CLASSIFICATION_SYSTEM_PROMPT.format(language=output_language)

        response = await self.llm.generate(
            prompt=refine_prompt,
            system=system_prompt,
            temperature=0.1,
            json_mode=True,
        )

        result = self._parse_response(response, language=item.language)
        self._stamp_result(result, item)
        return result

    async def _validate_and_refine(
        self, item: Item, initial_result: ClassificationResult, context: str
    ) -> ClassificationResult:
        """
        Recursively validate code and refine if invalid using generative candidates.
        """
        code = self._digits(initial_result.taric_code)
        valid_prefix = ""
        initial_result.debug_metadata["code_before_refinement"] = code

        # 1. Identify valid prefix
        # Try stripping digits (10 -> 8 -> 6 -> 4)
        for length in [10, 8, 6, 4]:
            if length > len(code):
                continue
            sub_code = code[:length]
            # Use local cache to verify if this prefix has any valid children
            # This is more reliable than check_exists for intermediate nodes,
            # because existence checks now require an exact 10-digit code.
            valid_children = await self.duty_service.get_valid_children(
                sub_code,
                max_results=1,
                language=item.language,
            )
            if valid_children:
                valid_prefix = sub_code
                logger.info(f"Found valid prefix: {valid_prefix} (len {length})")
                break

        if not valid_prefix:
            logger.warning("No valid prefix found even at 4 digits.")
            initial_result.confidence = ConfidenceLevel.LOW
            initial_result.reasoning += (
                "\n\n[WARNING] The generated TARIC code could not be validated against the official database."
            )
            return initial_result

        # 2. Generative Refinement Loop
        logger.info(f"Attempting generative refinement for prefix {valid_prefix}...")

        # Ask LLM for candidates
        candidates, llm_fallback_used = await self._generate_candidates(
            item.description,
            valid_prefix,
            context,
            language=item.language,
        )

        final_code = None
        final_desc = None
        for candidate, desc in candidates:
            # Validate each candidate directly. MUST be declarable.
            if await self.duty_service.check_exists(candidate) and await self.duty_service.check_declarable(candidate):
                final_code = candidate
                final_desc = desc
                break

        # 3. Handle Result
        if final_code:
            logger.info(f"Refinement successful: Found valid code {final_code}")
            # Clone result and update
            # Note: We need to update the instance, not just return a dict
            initial_result.taric_code = final_code
            formatted = f"{final_code[:4]}.{final_code[4:6]}.{final_code[6:8]}.{final_code[8:10]}"
            initial_result.taric_code_formatted = formatted
            self._apply_official_description(
                initial_result,
                final_desc,
                item.language,
                source="refined_from_invalid_or_incomplete_code",
            )

            if llm_fallback_used:
                # LLM-generated codes without cache validation are less reliable
                initial_result.confidence = ConfidenceLevel.MEDIUM
                initial_result.confidence_reasoning = (
                    "Code was generated by LLM without TARIC cache validation "
                    "\u2014 verify against official nomenclature."
                )
            else:
                initial_result.confidence = ConfidenceLevel.MEDIUM  # Refined is usually trustworthy but not perfect
            selected_score = self._score_candidate_specificity(
                final_code,
                final_desc or "",
                item.description,
            )
            initial_result.debug_metadata.update(
                {
                    "fallback_reason": "refined_from_invalid_or_incomplete_code",
                    "specificity_score": selected_score,
                    "candidate_specificity_scores": self._candidate_score_metadata(
                        candidates,
                        item.description,
                    ),
                }
            )
            self._append_rejected_candidate_alternatives(
                initial_result,
                candidates,
                selected_code=final_code,
                product_description=item.description,
                reason_prefix="Rejected during TARIC refinement",
            )
            # Log refinement details (not shown to user)
            logger.info(
                f"[Refinement] Initial code {code} -> {final_code} (prefix: {valid_prefix}), llm_fallback={llm_fallback_used}"
            )
            return initial_result
        else:
            # Last resort: try to get ANY valid child from cache, bypassing LLM ranking
            logger.warning("LLM candidate validation failed. Trying direct cache fallback...")
            for prefix_len in [8, 6, 4]:
                short_prefix = code[:prefix_len]
                fallback_codes = await self.duty_service.get_valid_children(
                    short_prefix,
                    max_results=3,
                    language=item.language,
                )
                if fallback_codes:
                    fallback_code, fallback_desc, fallback_score = self._select_best_child(
                        item.description,
                        fallback_codes,
                        explicit_code=code,
                        reasoning=initial_result.reasoning,
                    )
                    logger.info(f"Cache fallback successful: {fallback_code}")
                    initial_result.taric_code = fallback_code
                    formatted = f"{fallback_code[:4]}.{fallback_code[4:6]}.{fallback_code[6:8]}.{fallback_code[8:10]}"
                    initial_result.taric_code_formatted = formatted
                    self._apply_official_description(
                        initial_result,
                        fallback_desc,
                        item.language,
                        source="cache_child_specificity_fallback",
                    )
                    initial_result.confidence = ConfidenceLevel.LOW
                    initial_result.debug_metadata.update(
                        {
                            "fallback_reason": "cache_child_specificity_fallback",
                            "specificity_score": fallback_score,
                            "candidate_specificity_scores": self._candidate_score_metadata(
                                fallback_codes,
                                item.description,
                            ),
                        }
                    )
                    self._append_rejected_candidate_alternatives(
                        initial_result,
                        fallback_codes,
                        selected_code=fallback_code,
                        product_description=item.description,
                        reason_prefix="Rejected by specificity fallback",
                    )
                    # Log fallback details (not shown to user)
                    logger.info(f"[Fallback] Initial code {code} -> {fallback_code} (prefix: {short_prefix})")
                    return initial_result

            logger.warning(
                f"Generative refinement failed. No valid candidates found for code {code} (prefix: {valid_prefix})."
            )
            initial_result.confidence = ConfidenceLevel.LOW
            # Don't append technical message to user-visible reasoning
            return initial_result

    async def _resolve_additional_digits(
        self,
        item: Item,
        result: ClassificationResult,
    ) -> ClassificationResult:
        """
        After LLM produces an 8-digit code (padded to 10 with '00'),
        resolve the last 2 digits by enumerating declarable 10-digit children
        via SOAP. Handles three scenarios:

        - 0 children → code is already a leaf at 8 digits; append '00'.
        - 1 child → use the single child code directly.
        - Multiple children → ask LLM to disambiguate. If LLM cannot,
          return all candidates with MEDIUM confidence for user selection.

        Results are cached per 8-digit code for the session.

        Args:
            item: The original Item (for product description in disambiguation).
            result: The ClassificationResult parsed from the LLM response.

        Returns:
            Updated ClassificationResult with resolved 10-digit code.
        """
        code = self._digits(result.taric_code)
        if not code or len(code) < 8:
            return result

        code_8 = code[:8]

        # Check session cache first
        children_cache_key = f"{code_8}:{normalize_language_code(item.language)}"
        if children_cache_key in self._children_cache:
            children = self._children_cache[children_cache_key]
            logger.info(f"Cache hit for 8-digit prefix {code_8}: {len(children)} children")
        else:
            children = await self.duty_service.get_valid_children(
                code_8,
                max_results=30,
                language=item.language,
            )
            self._children_cache[children_cache_key] = children
            logger.info(f"SOAP lookup for 8-digit prefix {code_8}: {len(children)} children found")

        outside_branch = [child for child in children if not self._digits(child[0]).startswith(code_8)]
        if outside_branch:
            result.needs_clarification = True
            result.requires_final_confirmation = True
            result.confidence = ConfidenceLevel.MEDIUM
            result.fact_validation_notes.append("Additional-digit lookup returned a code outside the selected branch; review the disagreement.")
            result.debug_metadata["additional_digit_disagreement"] = {
                "original_code": code, "proposed_codes": [child[0] for child in outside_branch],
                "reason": "Lookup candidates are not descendants of the selected CN code.",
            }
            result.selection_decision_source = "classification_replacement_requires_review"
            result.candidate_validation_summary = {
                "original_code": code, "proposed_code": outside_branch[0][0],
                "rule_notes": [result.fact_validation_notes[-1]],
            }
            return result

        if len(children) == 0:
            # No children: only keep the conventional 00 suffix if the exact
            # 10-digit candidate is declarable.
            candidate_code = code if len(code) == 10 else f"{code_8}00"
            use_structured_declarability = self._uses_structured_declarability()
            declarability_result: object | None = None
            if use_structured_declarability:
                status_checker = cast(
                    Callable[[str], Awaitable[object]],
                    getattr(self.duty_service, "check_declarable_status"),
                )
                declarability_result = await status_checker(candidate_code)
                candidate_is_declarable = (
                    getattr(declarability_result, "is_declarable", None) is True
                )
            else:
                candidate_is_declarable = await self.duty_service.check_declarable(candidate_code)

            if candidate_is_declarable:
                logger.info(f"No 10-digit children for {code_8}; validated {candidate_code}")
                result.taric_code = candidate_code
                result.taric_code_formatted = self._format_code(candidate_code)
                result.debug_metadata.update(
                    {
                        "fallback_reason": "validated_exact_code_without_children",
                        "specificity_score": self._score_candidate_specificity(
                            candidate_code,
                            result.description,
                            item.description,
                        ),
                    }
                )
            elif self._is_declarability_degraded(declarability_result):
                logger.warning(
                    "TARIC declarability check degraded for candidate %s; "
                    "retaining code for final review",
                    candidate_code,
                )
                self._stamp_declarability_degraded_review(
                    result,
                    candidate_code=candidate_code,
                    declarability_result=declarability_result,
                )
            else:
                logger.warning(
                    "No children for %s and candidate %s is not declarable",
                    code_8,
                    candidate_code,
                )
                result.confidence = ConfidenceLevel.LOW
                result.confidence_reasoning = (
                    "The classifier returned an incomplete/default TARIC code, "
                    "but no declarable child could be validated automatically."
                )
                result.debug_metadata.update(
                    {
                        "fallback_reason": "no_declarable_child_for_short_code",
                        "candidate_code": candidate_code,
                    }
                )
            return result

        if len(children) == 1:
            # Single child → use it
            resolved_code, resolved_desc = children[0]
            broader_children = await self._broader_recording_state_children(
                item.description,
                code_8,
                resolved_code,
                resolved_desc,
                item.language,
            )
            if broader_children:
                recording_match = self._select_recording_state_child(
                    item.description,
                    broader_children,
                )
                if recording_match and recording_match[0] != resolved_code:
                    resolved_code, resolved_desc = recording_match
                    self._apply_child_resolution(
                        result,
                        item,
                        resolved_code,
                        resolved_desc,
                        broader_children,
                        fallback_reason="recording_state_candidate_override",
                        rejected_reason=(
                            "Rejected because the product's recorded/unrecorded state "
                            "conflicts with this child description"
                        ),
                    )
                    return result
            logger.info(f"Single child for {code_8}: using {resolved_code}")
            result.taric_code = resolved_code
            result.taric_code_formatted = (
                f"{resolved_code[:4]}.{resolved_code[4:6]}.{resolved_code[6:8]}.{resolved_code[8:10]}"
            )
            self._apply_official_description(
                result,
                resolved_desc,
                item.language,
                source="single_child_resolution",
            )
            return result

        recording_match = self._select_recording_state_child(item.description, children)
        if recording_match:
            resolved_code, resolved_desc = recording_match
            logger.info(
                "Deterministically disambiguated %s → %s from recorded/unrecorded product state",
                code_8,
                resolved_code,
            )
            self._apply_child_resolution(
                result,
                item,
                resolved_code,
                resolved_desc,
                children,
                fallback_reason="recording_state_candidate_override",
                rejected_reason=(
                    "Rejected because the product's recorded/unrecorded state "
                    "conflicts with this child description"
                ),
            )
            return result

        # Multiple children → disambiguate with LLM
        children_list = "\n".join(f"- {code_10}: {desc}" for code_10, desc in children)
        heading_cn_notes = self._heading_cn_notes_for_code(code_8)
        prompt = CHILD_DISAMBIGUATION_PROMPT.format(
            description=item.description,
            code_8=code_8,
            children_list=children_list,
            cn_notes=f"\n{heading_cn_notes}\n" if heading_cn_notes else "",
        )
        try:
            response = await self.llm.generate(
                prompt=prompt,
                system=(
                    "You are a TARIC code disambiguator. Output only valid JSON.\n"
                    f"{prompt_response_instruction(item.language)}"
                ),
                temperature=0.0,
                json_mode=True,
            )
            parsed = self._parse_disambiguation_response(response, children)
            if parsed:
                resolved_code, resolved_desc, disambiguation_reasoning = parsed
                if self._is_residual_code(resolved_code, resolved_desc) and not self._reasoning_supports_residual(
                    disambiguation_reasoning
                ):
                    best_code, best_desc, best_score = self._select_best_child(
                        item.description,
                        children,
                        explicit_code=resolved_code,
                        reasoning=disambiguation_reasoning,
                    )
                    if best_code != resolved_code:
                        result.alternatives.append(
                            Alternative(
                                code=resolved_code,
                                description=resolved_desc,
                                reason_rejected=(
                                    "Отхвърлен: Този код е твърде общ. Намерена е по-специфична "
                                    "категория за този продукт."
                                    if item.language == "bg"
                                    else "Rejected: This code is too general. A more specific category was found for this product."
                                ),
                            )
                        )
                        resolved_code, resolved_desc = best_code, best_desc
                        result.debug_metadata["fallback_reason"] = "residual_llm_selection_deprioritized"
                        result.debug_metadata["specificity_score"] = best_score
                logger.info(f"LLM disambiguated {code_8} → {resolved_code}")
                result.taric_code = resolved_code
                result.taric_code_formatted = (
                    f"{resolved_code[:4]}.{resolved_code[4:6]}.{resolved_code[6:8]}.{resolved_code[8:10]}"
                )
                result.debug_metadata.setdefault(
                    "specificity_score",
                    self._score_candidate_specificity(
                        resolved_code,
                        resolved_desc,
                        item.description,
                    ),
                )
                result.debug_metadata["candidate_specificity_scores"] = self._candidate_score_metadata(
                    children,
                    item.description,
                )
                self._apply_official_description(
                    result,
                    resolved_desc,
                    item.language,
                    source="child_disambiguation",
                )
                return result
        except Exception as e:
            log_safe_event(
                logger,
                logging.WARNING,
                "classification.llm_disambiguation_failed",
                content=code_8,
                error=e,
            )

        # LLM could not disambiguate: return all candidates with MEDIUM confidence
        logger.info(f"Could not disambiguate {code_8}; returning {len(children)} candidates for user selection")
        children_codes = [code_10 for code_10, _ in children]
        result.confidence = ConfidenceLevel.MEDIUM
        result.confidence_reasoning = self._additional_digit_ambiguity_note(code_8, children_codes, item.language)
        result.alternatives = [
            Alternative(
                code=c,
                description=d,
                reason_rejected="Нужен е избор от потребителя: сравнете кода с фактическите характеристики на продукта."
                if item.language == "bg"
                else "Pending user selection: compare this code against the product facts.",
            )
            for c, d in children
        ]
        resolved_code, resolved_desc, resolved_score = self._select_best_child(
            item.description,
            children,
            explicit_code=code,
            reasoning=result.reasoning,
        )
        result.alternatives = [alternative for alternative in result.alternatives if alternative.code != resolved_code]
        result.debug_metadata.update(
            {
                "fallback_reason": "child_disambiguation_specificity_fallback",
                "specificity_score": resolved_score,
                "candidate_specificity_scores": self._candidate_score_metadata(
                    children,
                    item.description,
                ),
            }
        )
        result.taric_code = resolved_code
        result.taric_code_formatted = (
            f"{resolved_code[:4]}.{resolved_code[4:6]}.{resolved_code[6:8]}.{resolved_code[8:10]}"
        )
        self._apply_official_description(
            result,
            resolved_desc,
            item.language,
            source="child_disambiguation_specificity_fallback",
        )
        return result

    async def _broader_recording_state_children(
        self,
        product_description: str,
        code_8: str,
        selected_code: str,
        selected_description: str,
        language: str | None = None,
    ) -> list[tuple[str, str]]:
        """Fetch sibling children when a media child conflicts with recording state.

        Args:
            product_description: User-provided product description.
            code_8: Eight-digit prefix currently being resolved.
            selected_code: Candidate 10-digit code selected from the prefix.
            selected_description: Official child description for the selected code.
            language: UI language for user-facing child descriptions.

        Returns:
            Sibling children under the broader eight-digit prefix when a
            recorded/unrecorded contradiction should be checked, else an empty list.
        """

        product_state = self._recording_state_from_product(product_description)
        if product_state is None:
            return []

        selected_state = self._recording_state_from_candidate(selected_description)
        should_check_siblings = (
            (selected_state is not None and selected_state != product_state)
            or self._is_residual_code(selected_code, selected_description)
        )
        if not should_check_siblings:
            return []

        broader_code_8 = f"{code_8[:6]}00"
        if broader_code_8 == code_8:
            return []

        children_cache_key = f"{broader_code_8}:{normalize_language_code(language)}"
        if children_cache_key in self._children_cache:
            children = self._children_cache[children_cache_key]
        else:
            try:
                children = await self.duty_service.get_valid_children(
                    broader_code_8,
                    max_results=30,
                    language=language,
                )
            except Exception as exc:
                log_safe_event(
                    logger,
                    logging.WARNING,
                    "classification.broader_children_fetch_failed",
                    content=broader_code_8,
                    error=exc,
                )
                return []
            self._children_cache[children_cache_key] = children
            logger.info(
                "SOAP lookup for broader recorded/unrecorded prefix %s: %d children found",
                broader_code_8,
                len(children),
            )

        return children if len(children) > 1 else []

    @classmethod
    def _select_recording_state_child(
        cls,
        product_description: str,
        children: list[tuple[str, str]],
    ) -> tuple[str, str] | None:
        """Select a child when product and candidate recording states are clear."""

        product_state = cls._recording_state_from_product(product_description)
        if product_state is None:
            return None

        matching_children = [
            child for child in children if cls._recording_state_from_candidate(child[1]) == product_state
        ]
        if matching_children:
            return cls._sort_children_by_specificity(product_description, matching_children)[0]

        conflicting_children = [
            child for child in children if cls._recording_state_conflicts(product_state, child[1])
        ]
        non_conflicting_children = [
            child for child in children if not cls._recording_state_conflicts(product_state, child[1])
        ]
        if conflicting_children and len(non_conflicting_children) == 1:
            return non_conflicting_children[0]

        return None

    @classmethod
    def _apply_child_resolution(
        cls,
        result: ClassificationResult,
        item: Item,
        resolved_code: str,
        resolved_desc: str,
        children: list[tuple[str, str]],
        *,
        fallback_reason: str,
        rejected_reason: str,
    ) -> None:
        """Apply a deterministic child-code override with audit metadata."""

        result.taric_code = resolved_code
        result.taric_code_formatted = cls._format_code(resolved_code)
        cls._apply_official_description(
            result,
            resolved_desc,
            item.language,
            source=fallback_reason,
        )

        result.debug_metadata.update(
            {
                "fallback_reason": fallback_reason,
                "specificity_score": cls._score_candidate_specificity(
                    resolved_code,
                    resolved_desc,
                    item.description,
                ),
                "candidate_specificity_scores": cls._candidate_score_metadata(
                    children,
                    item.description,
                ),
            }
        )
        if normalize_language_code(item.language) == "bg":
            result.reasoning = (
                "Проверката на допълнителните цифри коригира крайния TARIC код до "
                f"{result.taric_code_formatted} след сравнение на официалните сродни описания "
                "с последните продуктови факти.\n\n"
                f"{result.reasoning}"
            )
        else:
            result.reasoning = (
                "Additional-digit validation corrected the final TARIC child to "
                f"{result.taric_code_formatted} ({resolved_desc}) after checking official sibling "
                "descriptions against the latest product facts.\n\n"
                f"{result.reasoning}"
            )
        cls._append_rejected_candidate_alternatives(
            result,
            children,
            selected_code=resolved_code,
            product_description=item.description,
            reason_prefix=rejected_reason,
        )

    @classmethod
    def _recording_state_from_product(cls, description: str) -> RecordingState | None:
        """Infer whether the product text says the medium is recorded or blank."""

        text = cls._normalize_recording_state_text(description)
        recorded_negations = ("not unrecorded", "not blank", "not empty")
        if any(negation in text for negation in recorded_negations):
            return "recorded"
        if any(cls._normalize_recording_state_text(term) in text for term in UNRECORDED_MEDIA_TERMS):
            return "unrecorded"
        if any(cls._normalize_recording_state_text(term) in text for term in RECORDED_MEDIA_TERMS):
            return "recorded"
        return None

    @classmethod
    def _recording_state_from_candidate(cls, description: str) -> RecordingState | None:
        """Infer recorded/unrecorded state from official candidate wording."""

        text = cls._normalize_recording_state_text(description)
        if "unrecorded" in text or "blank" in text:
            return "unrecorded"
        if "gramophone records" in text or re.search(r"\brecorded\b", text):
            return "recorded"
        return None

    @classmethod
    def _recording_state_conflicts(
        cls,
        product_state: RecordingState,
        candidate_description: str,
    ) -> bool:
        """Return whether a candidate explicitly contradicts the product state."""

        candidate_state = cls._recording_state_from_candidate(candidate_description)
        return candidate_state is not None and candidate_state != product_state

    @staticmethod
    def _normalize_recording_state_text(value: str) -> str:
        """Normalize text for recorded/unrecorded phrase matching."""

        return re.sub(r"[-\s]+", " ", (value or "").casefold())

    @staticmethod
    def _parse_disambiguation_response(
        response: str,
        children: list[tuple[str, str]],
    ) -> tuple[str, str, str] | None:
        """Parse LLM disambiguation response and match to a valid child.

        Args:
            response: Raw LLM response text.
            children: List of (code, description) tuples from get_valid_children.

        Returns:
            Tuple of (code, description, reasoning) if a valid match is found,
            else None.
        """
        valid_codes = {code for code, _ in children}
        try:
            data = json.loads(response)
            selected = data.get("selected_code")
            if selected:
                selected = str(selected).replace(".", "").strip()
                if selected in valid_codes:
                    for code, desc in children:
                        if code == selected:
                            return (code, desc, str(data.get("reasoning") or ""))
        except json.JSONDecodeError:
            pass

        json_match = re.search(r'"selected_code"\s*:\s*"(\d{10})"', response)
        if json_match:
            code = json_match.group(1)
            if code in valid_codes:
                for c, desc in children:
                    if c == code:
                        return (code, desc, response)

        return None

    @staticmethod
    def _digits(value: str) -> str:
        """Return only decimal digits from a code-like string.

        Args:
            value: Raw code value.

        Returns:
            Digit-only value.
        """

        return "".join(character for character in str(value) if character.isdigit())

    @staticmethod
    def _format_code(code: str) -> str:
        """Format an HS/CN/TARIC code without inventing missing digits.

        Args:
            code: Digit-only HS/CN/TARIC code.

        Returns:
            Dotted code at its current specificity.
        """

        digits = TARICClassifier._digits(code)
        if len(digits) >= 10:
            return f"{digits[:4]}.{digits[4:6]}.{digits[6:8]}.{digits[8:10]}"
        if len(digits) >= 8:
            return f"{digits[:4]}.{digits[4:6]}.{digits[6:8]}"
        if len(digits) >= 6:
            return f"{digits[:4]}.{digits[4:6]}"
        if len(digits) >= 4:
            return digits[:4]
        return digits

    @staticmethod
    def _split_taric_and_additional_codes(value: object) -> tuple[str, list[TaricAdditionalCode]]:
        """Split a nomenclature code from appended additional TARIC codes.

        Args:
            value: Raw LLM code value.

        Returns:
            Tuple of normalized nomenclature digits and separate additional codes.
        """

        text = str(value or "").strip().upper()
        compact = re.sub(r"[\s.:-]+", "", text)
        appended_codes: list[TaricAdditionalCode] = []
        taric_code = ""
        match = re.match(r"^(\d{4,10})([A-Z0-9]{4})?$", compact)
        if match:
            taric_code = match.group(1)[:10]
            if match.group(2) and len(taric_code) == 10:
                appended_codes.append(
                    TaricAdditionalCode(
                        code=match.group(2),
                        type="other",
                        description="Additional TARIC code appended to LLM nomenclature code",
                        required=True,
                    )
                )
            return taric_code, appended_codes

        leading = re.match(r"^(\d{10})([A-Z0-9]{4})", compact)
        if leading:
            appended_codes.append(
                TaricAdditionalCode(
                    code=leading.group(2),
                    type="other",
                    description="Additional TARIC code appended to LLM nomenclature code",
                    required=True,
                )
            )
            return leading.group(1), appended_codes

        return TARICClassifier._digits(text)[:10], appended_codes

    @staticmethod
    def _parse_additional_codes(value: object) -> list[TaricAdditionalCode]:
        """Parse LLM-supplied additional-code objects.

        Args:
            value: JSON field containing additional TARIC code objects or strings.

        Returns:
            Valid additional-code models. Invalid entries are ignored.
        """

        if value is None:
            return []
        raw_values = value if isinstance(value, list) else [value]
        additional_codes: list[TaricAdditionalCode] = []
        for raw_value in raw_values:
            try:
                if isinstance(raw_value, dict):
                    additional_codes.append(TaricAdditionalCode.model_validate(raw_value))
                else:
                    additional_codes.append(
                        TaricAdditionalCode(
                            code=str(raw_value),
                            type="other",
                            required=True,
                        )
                    )
            except Exception:
                log_safe_event(
                    logger,
                    logging.WARNING,
                    "classification.additional_code_payload_invalid",
                    content=raw_value,
                )
        return additional_codes

    @staticmethod
    def _merge_additional_codes(
        left: list[TaricAdditionalCode],
        right: list[TaricAdditionalCode],
    ) -> list[TaricAdditionalCode]:
        """Merge additional-code lists by code and measure ID."""

        merged: list[TaricAdditionalCode] = []
        seen: set[tuple[str, str]] = set()
        for additional_code in [*left, *right]:
            key = (additional_code.code, str(additional_code.measure_id or ""))
            if key in seen:
                continue
            seen.add(key)
            merged.append(additional_code)
        return merged

    @staticmethod
    def _score_specificity(code: str, description: str) -> float:
        """Score how product-specific a TARIC child description appears.

        Args:
            code: TARIC code candidate.
            description: Nomenclature description for the code.

        Returns:
            Numeric score where higher means more specific and less residual.
        """

        code_digits = TARICClassifier._digits(code)
        text = (description or "").lower()
        leaf_text = TARICClassifier._leaf_description_text(description)
        tokens = re.findall(r"[\w']+", text, flags=re.UNICODE)
        unique_tokens = {token for token in tokens if len(token) > 2 and token not in ATTRIBUTE_STOPWORDS}
        score = float(min(len(unique_tokens), 12))

        for term in GENERIC_RESIDUAL_TERMS:
            if term in leaf_text:
                score -= 8.0
        if TARICClassifier._is_residual_code(code_digits, description):
            score -= 4.0
        for term in PRODUCT_CONSTRAINT_TERMS:
            if re.search(rf"\b{re.escape(term)}\b", text):
                score += 1.25
        if re.search(r"\d", text):
            score += 1.5
        if "," in description or ";" in description:
            score += 1.0
        if len(code_digits) == 10:
            score += 1.0
        return score

    @staticmethod
    def _candidate_attribute_overlap(product_description: str, candidate_description: str) -> float:
        product_tokens = {
            token
            for token in re.findall(r"[\w']+", product_description.lower(), flags=re.UNICODE)
            if len(token) > 2 and token not in ATTRIBUTE_STOPWORDS
        }
        candidate_tokens = {
            token
            for token in re.findall(r"[\w']+", candidate_description.lower(), flags=re.UNICODE)
            if len(token) > 2 and token not in ATTRIBUTE_STOPWORDS
        }
        if not product_tokens or not candidate_tokens:
            return 0.0
        overlap = product_tokens & candidate_tokens
        return float(len(overlap) * 2)

    @classmethod
    def _score_candidate_specificity(
        cls,
        code: str,
        description: str,
        product_description: str,
    ) -> float:
        """Score a candidate against both nomenclature text and product attributes."""

        return cls._score_specificity(code, description) + cls._candidate_attribute_overlap(
            product_description,
            description,
        )

    @classmethod
    def _sort_children_by_specificity(
        cls,
        product_description: str,
        children: list[tuple[str, str]],
    ) -> list[tuple[str, str]]:
        """Return declarable children ordered by specificity score."""

        return sorted(
            children,
            key=lambda child: cls._score_candidate_specificity(
                child[0],
                child[1],
                product_description,
            ),
            reverse=True,
        )

    @classmethod
    def _select_best_child(
        cls,
        product_description: str,
        children: list[tuple[str, str]],
        *,
        explicit_code: str,
        reasoning: str,
    ) -> tuple[str, str, float]:
        """Select the best child while preserving justified residual choices."""

        child_map = {code: desc for code, desc in children}
        if (
            explicit_code in child_map
            and cls._is_residual_code(explicit_code, child_map[explicit_code])
            and cls._reasoning_supports_residual(reasoning)
        ):
            score = cls._score_candidate_specificity(
                explicit_code,
                child_map[explicit_code],
                product_description,
            )
            return explicit_code, child_map[explicit_code], score
        best_code, best_desc = cls._sort_children_by_specificity(product_description, children)[0]
        return (
            best_code,
            best_desc,
            cls._score_candidate_specificity(best_code, best_desc, product_description),
        )

    @staticmethod
    def _is_residual_code(code: str, description: str) -> bool:
        """Return whether a candidate looks like a residual Other code."""

        leaf_text = TARICClassifier._leaf_description_text(description)
        return any(term == leaf_text or term in leaf_text for term in GENERIC_RESIDUAL_TERMS)

    @staticmethod
    def _leaf_description_text(description: str) -> str:
        """Return the final nomenclature label from an inherited description path."""

        leaf = (description or "").split(":")[-1]
        return re.sub(r"\s+", " ", leaf.casefold()).strip()

    @staticmethod
    def _reasoning_supports_residual(reasoning: str) -> bool:
        """Return whether reasoning justifies use of a residual code."""

        text = (reasoning or "").lower()
        return any(term in text for term in RESIDUAL_REASONING_TERMS)

    @classmethod
    def _candidate_score_metadata(
        cls,
        children: list[tuple[str, str]],
        product_description: str,
    ) -> dict[str, float]:
        """Return per-candidate specificity scores for debug metadata."""

        return {
            code: cls._score_candidate_specificity(code, description, product_description)
            for code, description in children
        }

    @classmethod
    def _append_rejected_candidate_alternatives(
        cls,
        result: ClassificationResult,
        candidates: list[tuple[str, str]],
        *,
        selected_code: str,
        product_description: str,
        reason_prefix: str,
    ) -> None:
        """Append rejected child candidates with specificity-score reasons."""

        existing_codes = {cls._digits(alternative.code) for alternative in result.alternatives}
        for code, description in candidates:
            if code == selected_code or code in existing_codes:
                continue
            residual_note = cls._is_residual_code(code, description)
            reason = (
                "Rejected: This code is too general. A more specific category was selected for this product."
                if residual_note
                else "Rejected: A more specific category was selected for this product."
            )
            result.alternatives.append(
                Alternative(
                    code=code,
                    description=description,
                    reason_rejected=reason,
                )
            )

    async def _generate_candidates(
        self,
        description: str,
        prefix: str,
        context: str,
        language: str | None = None,
    ) -> tuple[list[tuple[str, str]], bool]:
        """
        Get valid TARIC codes under a prefix using local cache + LLM ranking.

        Uses a hybrid approach:
        1. First, get all valid declarable codes from local TARIC cache
        2. Then, ask LLM to rank them by relevance to the product description

        Returns:
            Tuple of (candidates, llm_fallback_used). When no cache match is found,
            candidates are generated purely by LLM and llm_fallback_used is True.
        """
        # Step 1: Get valid codes from local cache, trying progressively shorter prefixes
        valid_codes = None
        for prefix_len in [len(prefix), 8, 6, 4]:
            if prefix_len > len(prefix):
                continue
            check_prefix = prefix[:prefix_len]
            valid_codes = await self.duty_service.get_valid_children(
                check_prefix,
                max_results=30,
                language=language,
            )
            if valid_codes:
                logger.info(f"Found valid codes using prefix {check_prefix} (original: {prefix})")
                break

        if not valid_codes:
            logger.warning(f"No valid children found in cache for prefix {prefix} or shorter prefixes")
            # Fall back to LLM generation (less reliable)
            llm_candidates = await self._generate_candidates_llm(
                description,
                prefix,
                context,
                language=language,
            )
            return [(code, "Generated code (description extraction failed)") for code in llm_candidates], True

        valid_codes = self._sort_children_by_specificity(description, valid_codes)
        logger.info(f"Found {len(valid_codes)} valid codes under prefix {prefix}: {valid_codes[:5]}...")

        if len(valid_codes) == 1:
            return valid_codes, False  # Only one option, return just the code + desc

        # Step 2: Ask LLM to rank the valid codes using descriptions
        codes_list = "\n".join([f"- {code}: {desc}" for code, desc in valid_codes])
        heading_cn_notes = self._heading_cn_notes_for_code(prefix)
        cn_notes_section = f"\n{heading_cn_notes}\n" if heading_cn_notes else ""
        prompt = f"""Given this product description:
"{description}"

Which of these valid TARIC codes is most appropriate? Rank them by likelihood.

Valid codes with descriptions:
{codes_list}
{cn_notes_section}
Output ONLY a JSON list of the codes (10-digit numbers only) in order of relevance (most relevant first):
"""
        try:
            response = await self.llm.generate(
                prompt=prompt,
                system=(
                    "You are a TARIC code selector. Output only JSON lists of codes.\n"
                    f"{prompt_response_instruction(language)}"
                ),
                temperature=0.1,
            )

            json_match = re.search(r"\[.*\]", response, re.DOTALL)
            if json_match:
                ranked = json.loads(json_match.group(0))
                # Filter to only include codes that are in our valid list
                valid_code_map = {code: desc for code, desc in valid_codes}
                ranked_valid = [(c, valid_code_map[c]) for c in ranked if c in valid_code_map]

                if ranked_valid:
                    logger.info(f"LLM ranked {len(ranked_valid)} valid codes, top: {ranked_valid[0][0]}")
                    return ranked_valid, False
                else:
                    # LLM returned codes not in our valid set - fall back to unranked
                    log_safe_event(
                        logger,
                        logging.WARNING,
                        "classification.ranking_no_valid_codes",
                        content=response,
                        metrics={"candidate_count": len(ranked)},
                    )
                    return valid_codes, False

            logger.warning("Could not parse LLM ranking response, using unranked fallback")
            return valid_codes, False  # Return unranked if parsing fails

        except Exception as e:
            log_safe_event(
                logger,
                logging.ERROR,
                "classification.candidate_ranking_failed",
                error=e,
            )
            return valid_codes, False

    async def _generate_candidates_llm(
        self,
        description: str,
        prefix: str,
        context: str,
        language: str | None = None,
    ) -> list[str]:
        """Fallback: Ask LLM to generate candidates (less reliable)."""
        prompt = f"""
The TARIC code classification for the following item failed validation:
Item Description: "{description}"

The initially suggested code was invalid.
However, we have confirmed that the prefix "{prefix}" is valid in the TARIC database.

Please provide a list of 5 most likely valid 10-digit TARIC codes for this item, starting with "{prefix}".
Order them by likelihood (most probable first).
Ensure they are full 10-digit codes (no dots).

Additional Context:
{context[:2000]}

Output ONLY a JSON list of strings, e.g.:
["3302109000", "3302101000", ...]
"""
        try:
            response = await self.llm.generate(
                prompt=prompt,
                system=(
                    "You are a TARIC code generator. Output only JSON lists.\n"
                    f"{prompt_response_instruction(language)}"
                ),
                temperature=0.0,
            )

            json_match = re.search(r"\[.*\]", response, re.DOTALL)
            if json_match:
                candidates = json.loads(json_match.group(0))
                return [str(c) for c in candidates if isinstance(c, (str, int))]
            return []

        except Exception as e:
            log_safe_event(
                logger,
                logging.ERROR,
                "classification.candidate_generation_failed",
                error=e,
            )
            return []

    def _parse_response(
        self,
        response: str,
        language: str | None = None,
    ) -> ClassificationResult:
        """Parse LLM response into ClassificationResult."""

        # Extract JSON from response (might be wrapped in markdown)
        json_match = re.search(r"```json\s*(.*?)\s*```", response, re.DOTALL)
        if json_match:
            json_str = json_match.group(1)
        else:
            # Try to parse the whole response as JSON
            json_str = response

        try:
            log_safe_event(
                logger,
                logging.DEBUG,
                "classification.response_parse_attempt",
                content=json_str,
            )
            data = json.loads(json_str)
        except json.JSONDecodeError as je:
            # Fallback: try to extract key information using regex
            log_safe_event(
                logger,
                logging.WARNING,
                "classification.response_parse_failed",
                content=response,
                error=je,
            )

            # Regex patterns to find TARIC code
            # 1. Look for explicit label "TARIC code:" followed by digits/spaces
            # 2. Look for 10-digit codes
            # 3. Look for 8-digit codes (CN)

            # Pattern 1: Explicit label (most reliable if present)
            label_match = re.search(
                r"(?:TARIC|CN|HS)\s*(?:code|код)?[:\s-]*(\d[\d\s\.]{3,18})", response, re.IGNORECASE
            )

            extracted_code = None
            if label_match:
                extracted_code = label_match.group(1).replace(".", "").replace(" ", "")

            # Pattern 2: detailed formatted code like 8703 40 90 00
            if not extracted_code:
                fmt_match = re.search(r"\b\d{4}\s\d{2}\s\d{2}\s\d{2}\b", response)
                if fmt_match:
                    extracted_code = fmt_match.group(0).replace(" ", "")

            # Pattern 3: 10 digit sequence with valid HS chapter prefix (01-99)
            if not extracted_code:
                for ten_digit in re.finditer(r"\b\d{10}\b", response):
                    candidate = ten_digit.group(0)
                    chapter = int(candidate[:2])
                    if 1 <= chapter <= 99:
                        extracted_code = candidate
                        break

            if extracted_code:
                extracted_code, extracted_additional_codes = self._split_taric_and_additional_codes(extracted_code)

                formatted = self._format_code(extracted_code)

                logger.info(f"Regex fallback successful: Extracted {extracted_code}")

                # Attempt to extract description from text
                # Look for "Description: ..." or just assume the text contains it
                description = localized_message(
                    "classification.parser_fallback_description",
                    language,
                )

                # Try simple regex for description
                desc_match = re.search(
                    r'(?:(?:best_guess_)?description|описание|артикул|стока)"?[ \t]*[:\-][ \t]*"?([^"\n]+)',
                    response,
                    re.IGNORECASE,
                )
                if not desc_match:
                    desc_match = re.search(
                        r"(?:Description|Item|Описание|Артикул|Стока)\s*[:\-]\s*(.+?)(?:\n|$|Reasoning|Обосновка)",
                        response,
                        re.IGNORECASE,
                    )
                if desc_match:
                    description = desc_match.group(1).strip().rstrip('",')

                return ClassificationResult(
                    taric_code=extracted_code,
                    taric_code_formatted=formatted,
                    description=description,
                    llm_description=description,
                    official_description_source="regex_fallback",
                    confidence=ConfidenceLevel.LOW,
                    reasoning=response,  # Keep original text as reasoning
                    additional_codes=extracted_additional_codes,
                    needs_clarification=False,
                    debug_metadata={
                        "parse_fallback": "regex",
                        "extracted_code_length": len(extracted_code),
                    },
                )

            # Complete parse failure with no extractable code — flag for review but
            # don't emit the meaningless 0000000000 placeholder.
            return ClassificationResult(
                taric_code="",
                taric_code_formatted="",
                description=localized_message(
                    "classification.parser_failure_description",
                    language,
                ),
                llm_description=localized_message(
                    "classification.parser_failure_description",
                    language,
                ),
                official_description_source="parser_failure",
                confidence=ConfidenceLevel.LOW,
                reasoning=response,
                needs_clarification=True,
                clarification_question=localized_message(
                    "classification.parser_fallback_clarification",
                    language,
                ),
                confidence_reasoning=localized_message(
                    "classification.parser_failure_reasoning",
                    language,
                ),
            )

        # Check if clarification needed
        if data.get("needs_clarification"):
            missing_attributes = self._parse_string_list(
                data.get("missing_classification_attributes")
            )
            # Extract best-guess code if provided by the LLM
            best_guess, best_guess_additional_codes = self._split_taric_and_additional_codes(
                data.get("best_guess_code", "")
            )
            if best_guess:
                # Validate that the chapter looks plausible (01-99)
                try:
                    chapter = int(best_guess[:2])
                    if not (1 <= chapter <= 99):
                        best_guess = ""
                except ValueError:
                    best_guess = ""

            best_guess_formatted = self._format_code(best_guess) if best_guess else ""
            clarification_q = data.get(
                "clarification_question",
                localized_message("classification.clarification_default", language),
            )
            if self._generated_question_ignores_language(clarification_q, language):
                clarification_q = localized_message(
                    "classification.clarification_default",
                    language,
                )
            clarification_reason = data.get("clarification_reason", "")
            confidence_note = (
                f"⚠️ Clarification needed: {clarification_q} ({clarification_reason})" if best_guess else clarification_q
            )
            logger.info(f"Clarification needed. Best-guess code: '{best_guess}'. Question: {clarification_q[:100]}")
            return ClassificationResult(
                taric_code=best_guess,
                taric_code_formatted=best_guess_formatted,
                description=data.get(
                    "best_guess_description",
                    localized_message("classification.best_guess_description", language),
                )
                if best_guess
                else "",
                llm_description=data.get(
                    "best_guess_description",
                    localized_message("classification.best_guess_description", language),
                )
                if best_guess
                else "",
                official_description_source="llm_best_guess",
                confidence=ConfidenceLevel.LOW,
                reasoning=clarification_reason,
                additional_codes=best_guess_additional_codes,
                needs_clarification=True,
                clarification_question=clarification_q,
                confidence_reasoning=confidence_note,
                missing_classification_attributes=missing_attributes,
                debug_metadata={
                    "parse_fallback": "json_clarification",
                    "extracted_code_length": len(best_guess),
                },
            )

        # Parse successful classification
        taric_code, appended_additional_codes = self._split_taric_and_additional_codes(data.get("taric_code", ""))
        additional_codes = self._merge_additional_codes(
            appended_additional_codes,
            self._parse_additional_codes(data.get("additional_codes")),
        )

        # Format as XXXX.XX.XX.XX
        formatted = self._format_code(taric_code)

        # Parse alternatives
        alternatives = []
        for alt in data.get("alternatives", []):
            if isinstance(alt, dict):
                alternatives.append(
                    Alternative(
                        code=self._split_taric_and_additional_codes(alt.get("code", ""))[0],
                        description=alt.get("description", ""),
                        reason_rejected=self._sanitize_alternative_rejection(
                            alt.get("reason_rejected", ""),
                            language,
                        ),
                    )
                )

        # Parse confidence
        conf_str = data.get("confidence", "medium").lower()
        confidence = (
            ConfidenceLevel.HIGH
            if conf_str == "high"
            else (ConfidenceLevel.LOW if conf_str == "low" else ConfidenceLevel.MEDIUM)
        )
        missing_attributes = self._parse_string_list(
            data.get("missing_classification_attributes")
        )

        return ClassificationResult(
            taric_code=taric_code,
            taric_code_formatted=formatted,
            description=data.get("description", ""),
            llm_description=data.get("description", ""),
            official_description_source="llm_unvalidated",
            confidence=confidence,
            confidence_reasoning=data.get("confidence_reasoning"),
            missing_classification_attributes=missing_attributes,
            reasoning=data.get("reasoning", ""),
            gir_rule_applied=data.get("gir_rule_applied"),
            essential_character_factors=[
                str(factor) for factor in data.get("essential_character_factors", []) if factor
            ]
            if isinstance(data.get("essential_character_factors"), list)
            else [],
            alternatives=alternatives,
            legal_notes_used=data.get("legal_notes_used", []),
            additional_codes=additional_codes,
            needs_clarification=False,
            debug_metadata={
                "parse_fallback": "json",
                "extracted_code_length": len(taric_code),
                "additional_code_count": len(additional_codes),
            },
        )

    @staticmethod
    def _parse_string_list(value: object) -> list[str]:
        """Return a clean list of non-empty strings from LLM JSON values.

        Args:
            value: Raw JSON value emitted by the classifier.

        Returns:
            Cleaned list of strings; malformed values return an empty list.

        Raises:
            None.
        """

        if not isinstance(value, list):
            return []
        return [str(item).strip() for item in value if str(item or "").strip()]

    @staticmethod
    def _sanitize_alternative_rejection(reason: object, language: str | None = None) -> str:
        """Return a customs-broker-facing alternative rejection reason.

        Args:
            reason: Raw model or deterministic rejection reason.
            language: Optional output language code.

        Returns:
            User-facing rejection reason without internal scoring or model logs.

        Raises:
            None.
        """

        text = str(reason or "").strip()
        lowered = text.casefold()
        internal_markers = (
            "llm",
            "specificity score",
            "residual other",
            "more specific child",
            "selected a residual",
        )
        if not text or any(marker in lowered for marker in internal_markers):
            if (language or "").lower() == "bg":
                return "Отхвърлен: Намерена е по-специфична категория за този продукт."
            return "Rejected: A more specific category was found for this product."
        return text

    @staticmethod
    def _generated_question_ignores_language(
        question: object,
        language: str | None,
    ) -> bool:
        """Return whether an LLM clarification question ignores Bulgarian mode."""

        if (language or "").strip().lower() != "bg":
            return False
        text = str(question or "").strip()
        if not text or re.search(r"[А-Яа-я]", text):
            return False
        lowered = text.casefold()
        markers = (
            "please ",
            "what ",
            "which ",
            "do you ",
            "could you ",
            "is the ",
            "are the ",
            "provide ",
        )
        return "?" in text or any(marker in lowered for marker in markers)

    @staticmethod
    def _close_resource(resource: object, *, log: bool) -> None:
        """Close a dependency, passing the logging flag when supported."""
        close_method = getattr(resource, "close", None)
        if not callable(close_method):
            return

        try:
            parameters = inspect.signature(close_method).parameters
        except (TypeError, ValueError):
            close_method()
            return

        if "log" in parameters:
            close_method(log=log)
            return

        close_method()

    def close(self, *, log: bool = True) -> None:
        """Close classifier resources.

        Args:
            log: Whether to emit cleanup log messages.

        Returns:
            None.

        Raises:
            None.
        """
        if getattr(self, "_closed", False):
            return

        self._closed = True

        if hasattr(self, "bti_search") and self.bti_search:
            self._close_resource(self.bti_search, log=log)
            if log:
                logger.info("Closed BTI search engine")

        if hasattr(self, "ecj_search") and self.ecj_search:
            self._close_resource(self.ecj_search, log=log)
            if log:
                logger.info("Closed ECJ search engine")

        if hasattr(self, "llm") and self.llm:
            import asyncio

            # We can't await in sync close, but if this is called from async context (likely) or __del__ (sync)
            # logic gets tricky. Best effort:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                # No running loop, can't clean up async resources gracefully.
                pass
            except Exception as e:
                if log:
                    log_safe_event(
                        logger,
                        logging.WARNING,
                        "classification.llm_provider_close_failed",
                        error=e,
                    )
            else:
                try:
                    self._llm_close_task = loop.create_task(self.llm.close())
                except Exception as e:
                    if log:
                        log_safe_event(
                            logger,
                            logging.WARNING,
                            "classification.llm_provider_close_failed",
                            error=e,
                        )

    def __del__(self):
        """Cleanup on deletion."""
        with suppress(Exception):
            self.close(log=False)
