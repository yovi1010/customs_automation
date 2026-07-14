"""Non-preferential origin determination (lite — LLM-only Art. 60 path).

UCC Article 60 provides the primary rule for non-preferential origin:
goods originate in the country where the last substantial, economically
justified processing or working took place.

This module provides a straight LLM call to assess non-preferential
origin based on the manufacturing description and BOM.  It is
intentionally conservative — it marks confidence honestly and refuses
to determine origin when information is too thin.

MVP scope (MVP-206, CA-P0-006):
- Single LLM call with Art. 60 prompt.
- Annex 22-01 covered chapters are guarded and require manual list-rule review.
- Runs alongside preferential determination.
"""

import hashlib
import json
import logging
import re
from datetime import UTC, datetime

from customs_assistant.core.config import get_config, get_origin_config
from customs_assistant.core.lineage import compute_decision_id
from customs_assistant.core.llm_providers import get_llm_provider
from customs_assistant.core.localization import localized_message, prompt_response_instruction
from customs_assistant.core.log_safety import log_safe_event
from customs_assistant.core.models import NonPreferentialResult

logger = logging.getLogger(__name__)

ANNEX_22_01_CHAPTERS: set[int] = {
    2,
    14,
    15,
    20,
    22,
    32,
    33,
    34,
    35,
    38,
    39,
    42,
    43,
    *range(50, 64),
    64,
    70,
    71,
    82,
    84,
    85,
    90,
    91,
    94,
}

# TODO(CA-P0-006): Replace this guard with encoded Annex 22-01 list-rule
# evaluation by chapter/CN subdivision. Until then, covered chapters must remain
# manual-review only for non-preferential origin finalisation.
ANNEX_22_01_RULES_ENCODED = False

ANNEX_22_01_WARNING_TEMPLATE = (
    "Annex 22-01 list rules apply to HS/CN chapter {chapter:02d}. "
    "The simplified UCC Article 60 assessment is advisory only until the "
    "applicable list rule is checked or manually confirmed; do not treat this "
    "as a high-confidence final non-preferential origin determination."
)

ANNEX_22_02_CERTIFICATE_WARNING = (
    "Non-preferential origin may require a certificate of origin using the "
    "Annex 22-02 model or equivalent documentary proof when TARIC measures, "
    "quota/surveillance rules, or customs authorities require origin evidence. "
    "Verify certificate requirements before lodging the declaration."
)

_SIMPLE_OPERATION_TERMS = (
    "simple assembly",
    "assembly only",
    "repack",
    "repacking",
    "repacked",
    "packaging only",
    "label",
    "labelling",
    "labeling",
    "sorting",
    "washing",
    "preserving",
)

_SUBSTANTIAL_OPERATION_TERMS = (
    "programming",
    "machining",
    "manufactur",
    "fabricat",
    "mould",
    "mold",
    "knit",
    "weav",
    "sew",
    "weld",
    "chemical reaction",
    "complex assembly",
)

NON_PREF_ORIGIN_PROMPT = """\
You are a customs origin expert applying EU non-preferential origin rules
under UCC Article 60 (Regulation (EU) No 952/2013, Articles 59-63).

## Rule (Art. 60)

Goods whose production involved more than one country shall be deemed
to originate in the country where the **last substantial, economically
justified processing or working** took place, provided that:

1. The processing resulted in a new product or represented an **important
   stage of manufacture**; AND
2. The processing was **economically justified** (not a minimal operation
   such as simple assembly, repackaging, or preservation).

## Minimal operations that do NOT confer origin (Art. 61)

- Preserving operations (drying, freezing, chilling, etc.)
- Simple repackaging, sorting, or washing
- Simple assembly of parts
- Mixing of products of the same kind
- Operations whose sole purpose is to circumvent origin rules

## Task

Given the product description and manufacturing details below, determine
the non-preferential origin.

**Product:** {product_description}
**HS Code:** {hs_code}
**Manufacturing details:** {manufacturing_description}
{bom_section}
{source_country_section}

## Required JSON output

Respond with a single JSON object:

```json
{{
  "origin_country": "<ISO 3166-1 alpha-2 country code or 'undetermined'>",
  "origin_country_name": "<Full country name or 'Undetermined'>",
  "rule_applied": "<Which rule was applied, e.g. 'Art. 60 — last substantial processing'>",
  "processing_assessment": "<1-3 sentence assessment of whether the processing is substantial>",
  "is_substantial": true/false,
  "confidence": "<high/medium/low>",
  "confidence_reasoning": "<Why this confidence level>",
  "explanation": "<Clear explanation of the origin determination>",
  "art_61_check": "<Which Art. 61 minimal operations were considered and rejected, if any>",
  "non_preferential_certificate_may_be_required": true,
  "certificate_warning": "<Annex 22-02 certificate reminder or null>"
}}
```

If the information is too thin to make a determination, set:
- "origin_country": "undetermined"
- "confidence": "low"
- "confidence_reasoning": explanation of what information is missing
- "is_substantial": false

Never fabricate manufacturing details. Only use what is provided.
"""


def _extract_fenced_json(raw: str) -> str | None:
    """Extract JSON from ```json ... ``` fenced blocks if present."""
    match = re.search(r"```(?:json)?\s*\n?(.*?)\n?```", raw, re.DOTALL)
    return match.group(1).strip() if match else None


def _extract_hs_chapter(hs_code: str) -> int | None:
    """Extract the two-digit HS/CN/TARIC chapter from a goods code.

    Args:
        hs_code: HS, CN, or TARIC code in formatted or unformatted form.

    Returns:
        Integer chapter when the code starts with two digits, otherwise ``None``.
    """
    digits = re.sub(r"\D", "", hs_code or "")
    if len(digits) < 2:
        return None
    try:
        return int(digits[:2])
    except ValueError:
        return None


def _annex_22_01_warning(chapter: int | None) -> str | None:
    """Return the Annex 22-01 manual-review warning for covered chapters.

    Args:
        chapter: Parsed HS/CN/TARIC chapter.

    Returns:
        Warning text when Annex 22-01 may apply, otherwise ``None``.
    """
    if chapter not in ANNEX_22_01_CHAPTERS:
        return None
    return ANNEX_22_01_WARNING_TEMPLATE.format(chapter=chapter)


def _localized_annex_22_01_warning(
    chapter: int | None,
    language: str | None,
) -> str | None:
    """Return the localized Annex 22-01 warning for covered chapters."""

    if chapter not in ANNEX_22_01_CHAPTERS:
        return None
    return localized_message(
        "origin.annex_22_01_warning",
        language,
        chapter=f"{chapter:02d}",
    )


def _apply_annex_22_01_guardrail(
    result: NonPreferentialResult,
    annex_warning: str | None,
    *,
    list_rule_checked: bool = False,
) -> NonPreferentialResult:
    """Apply Annex 22-01 confidence and manual-review fields.

    Args:
        result: Parsed non-preferential result.
        annex_warning: Warning text for covered chapters, if applicable.
        list_rule_checked: Whether the applicable Annex 22-01 list rule was
            checked or manually confirmed outside this lite evaluator.

    Returns:
        Result with Annex 22-01 typed fields and capped confidence where needed.
    """
    if annex_warning is None:
        return result.model_copy(
            update={
                "annex_22_01_check": "not_applicable",
                "annex_22_01_warning": None,
                "manual_review_required": result.manual_review_required,
            }
        )

    if list_rule_checked or ANNEX_22_01_RULES_ENCODED:
        return result.model_copy(
            update={
                "annex_22_01_check": "applicable_list_rule_checked",
                "annex_22_01_warning": None,
                "manual_review_required": result.manual_review_required,
            }
        )

    confidence = str(result.confidence or "low").lower()
    confidence_reasoning = result.confidence_reasoning or ""
    if confidence == "high":
        confidence = "medium"
        confidence_reasoning = f"{confidence_reasoning} {annex_warning}".strip()

    explanation = result.explanation or ""
    if annex_warning.lower() not in explanation.lower():
        explanation = f"{annex_warning} {explanation}".strip()

    return result.model_copy(
        update={
            "confidence": confidence,
            "confidence_reasoning": confidence_reasoning,
            "explanation": explanation,
            "annex_22_01_check": "applicable_list_rule_required",
            "annex_22_01_warning": annex_warning,
            "manual_review_required": True,
        }
    )


def _apply_annex_22_02_certificate_acknowledgement(
    result: NonPreferentialResult,
    language: str | None = None,
) -> NonPreferentialResult:
    """Add the Annex 22-02 certificate requirement acknowledgement.

    Non-preferential origin certificates are measure- and authority-driven, so
    this lite evaluator cannot decide that a certificate is definitely required.
    It does, however, need to make the possible Annex 22-02 proof obligation
    visible wherever a non-preferential result is shown.

    Args:
        result: Parsed and guardrailed non-preferential result.

    Returns:
        Result with the certificate warning populated.
    """

    return result.model_copy(
        update={
            "non_preferential_certificate_may_be_required": True,
            "certificate_warning": localized_message(
                "origin.annex_22_02_certificate_warning",
                language,
            ),
        }
    )


def _parse_non_pref_response(raw: str) -> NonPreferentialResult:
    """Parse the LLM JSON response into a NonPreferentialResult.

    Handles fenced JSON blocks, raw JSON, and falls back to regex extraction.
    """
    # Try fenced JSON first (providers sometimes wrap JSON in fences)
    fenced = _extract_fenced_json(raw)
    if fenced:
        try:
            data = json.loads(fenced)
            return NonPreferentialResult(**data)
        except (json.JSONDecodeError, ValueError):
            pass

    # Try raw JSON parse
    try:
        data = json.loads(raw)
        return NonPreferentialResult(**data)
    except (json.JSONDecodeError, ValueError):
        pass

    # Fallback: regex extraction
    logger.warning("Non-pref origin: JSON parse failed, attempting regex extraction")

    def _extract(key: str) -> str:
        pattern = rf'"{key}"\s*:\s*"([^"]*)"'
        match = re.search(pattern, raw)
        return match.group(1) if match else ""

    def _extract_bool(key: str) -> bool:
        pattern = rf'"{key}"\s*:\s*(true|false)'
        match = re.search(pattern, raw, re.IGNORECASE)
        return match.group(1).lower() == "true" if match else False

    return NonPreferentialResult(
        origin_country=_extract("origin_country") or "undetermined",
        origin_country_name=_extract("origin_country_name") or "Undetermined",
        rule_applied=_extract("rule_applied") or "Art. 60 — last substantial processing",
        processing_assessment=_extract("processing_assessment"),
        is_substantial=_extract_bool("is_substantial"),
        confidence=_extract("confidence") or "low",
        confidence_reasoning=_extract("confidence_reasoning"),
        explanation=_extract("explanation"),
        art_61_check=_extract("art_61_check"),
    )


def _stamp_non_preferential_lineage(
    result: NonPreferentialResult,
    *,
    product_description: str,
    hs_code: str,
    manufacturing_description: str,
    bom: str | None,
    source_country: str | None,
    annex_22_01_list_rule_checked: bool,
) -> NonPreferentialResult:
    """Attach model lineage to an Art. 60 non-preferential assessment.

    Args:
        result: Parsed and guardrailed non-preferential result.
        product_description: Product description sent to the LLM.
        hs_code: HS code sent to the LLM.
        manufacturing_description: Manufacturing facts sent to the LLM.
        bom: Bill of materials text sent to the LLM, if any.
        source_country: Source country fact sent to the LLM, if any.
        annex_22_01_list_rule_checked: Whether manual/encoded list-rule review
            was supplied for Annex 22-01 covered chapters.

    Returns:
        Result with audit lineage fields populated.

    Raises:
        TypeError: If lineage values cannot be deterministically hashed.
    """

    config = get_origin_config()
    app_config = get_config()
    prompt_sha = hashlib.sha256(NON_PREF_ORIGIN_PROMPT.encode("utf-8")).hexdigest()[:12]
    decided_at = datetime.now(UTC)
    decision_id = compute_decision_id(
        domain="non-preferential-origin",
        input_fields={
            "product_description": product_description,
            "hs_code": hs_code,
            "manufacturing_description": manufacturing_description,
            "bom": bom,
            "source_country": source_country,
            "annex_22_01_list_rule_checked": annex_22_01_list_rule_checked,
        },
        result_fields={
            "origin_country": result.origin_country,
            "origin_country_name": result.origin_country_name,
            "rule_applied": result.rule_applied,
            "processing_assessment": result.processing_assessment,
            "is_substantial": result.is_substantial,
            "confidence": result.confidence,
            "confidence_reasoning": result.confidence_reasoning,
            "annex_22_01_check": result.annex_22_01_check,
            "manual_review_required": result.manual_review_required,
            "non_preferential_certificate_may_be_required": result.non_preferential_certificate_may_be_required,
        },
        model_id=config.model,
        prompt_sha=prompt_sha,
        content_version=app_config.taric_version,
        decided_at=decided_at,
    )
    return result.model_copy(
        update={
            "decision_id": decision_id,
            "model_provider": config.provider.value,
            "model_id": config.model,
            "prompt_sha": prompt_sha,
            "taric_version": app_config.taric_version,
            "decided_at": decided_at,
        }
    )


def _simple_operation_only(manufacturing_description: str) -> bool:
    """Return whether the supplied facts only describe minimal operations."""

    normalized = manufacturing_description.casefold()
    if not any(term in normalized for term in _SIMPLE_OPERATION_TERMS):
        return False
    return not any(term in normalized for term in _SUBSTANTIAL_OPERATION_TERMS)


def _non_preferential_precheck_result(
    manufacturing_description: str,
) -> NonPreferentialResult | None:
    """Return a conservative deterministic result for obvious blockers."""

    if not manufacturing_description.strip():
        return NonPreferentialResult(
            origin_country="undetermined",
            origin_country_name="Undetermined",
            rule_applied="Art. 60 pre-check — missing manufacturing details",
            processing_assessment=(
                "No manufacturing country or processing description was provided; "
                "last substantial processing cannot be assessed."
            ),
            is_substantial=False,
            confidence="low",
            confidence_reasoning=(
                "Missing final manufacturing location and process facts block a "
                "non-preferential origin decision."
            ),
            explanation=(
                "Provide the final manufacturing country and the operations performed "
                "there before relying on a non-preferential origin decision."
            ),
            art_61_check="Not assessed because manufacturing facts are missing.",
            manual_review_required=True,
        )

    if _simple_operation_only(manufacturing_description):
        return NonPreferentialResult(
            origin_country="undetermined",
            origin_country_name="Undetermined",
            rule_applied="Art. 60/61 pre-check — minimal operation blocker",
            processing_assessment=(
                "The supplied facts describe only simple assembly, repacking, "
                "labelling, sorting, washing, or preservation-type work."
            ),
            is_substantial=False,
            confidence="low",
            confidence_reasoning=(
                "Minimal operations do not establish last substantial processing "
                "without additional manufacturing facts."
            ),
            explanation=(
                "The facts provided are an obvious Art. 61 blocker. Provide evidence "
                "of substantial processing before treating the operation as origin-conferring."
            ),
            art_61_check="Simple operation/minimal processing blocker detected.",
            manual_review_required=True,
        )

    return None


async def determine_non_preferential_origin(
    product_description: str,
    hs_code: str = "",
    manufacturing_description: str = "",
    bom: str | None = None,
    source_country: str | None = None,
    annex_22_01_list_rule_checked: bool = False,
    language: str = "en",
) -> NonPreferentialResult:
    """Determine non-preferential origin via UCC Art. 60 (LLM assessment).

    This is a conservative, transparency-first assessment.  When the
    manufacturing information is insufficient, it returns
    ``confidence="low"`` and ``origin_country="undetermined"`` rather
    than guessing.

    Args:
        product_description: Description of the product.
        hs_code: HS code (6-digit or more).
        manufacturing_description: What processes were applied and where.
        bom: Optional bill of materials description.
        source_country: Country of raw materials / components.
        annex_22_01_list_rule_checked: Whether the applicable Annex 22-01 list
            rule was checked or manually confirmed outside this lite evaluator.
        language: Preferred language for user-facing explanations.

    Returns:
        NonPreferentialResult with the origin assessment.
    """
    chapter = _extract_hs_chapter(hs_code)
    annex_warning = _localized_annex_22_01_warning(chapter, language)
    precheck_result = _non_preferential_precheck_result(
        manufacturing_description,
    )
    if precheck_result is not None:
        guarded_result = _apply_annex_22_01_guardrail(
            precheck_result,
            annex_warning,
            list_rule_checked=annex_22_01_list_rule_checked,
        )
        acknowledged_result = _apply_annex_22_02_certificate_acknowledgement(
            guarded_result,
            language,
        )
        return _stamp_non_preferential_lineage(
            acknowledged_result,
            product_description=product_description,
            hs_code=hs_code,
            manufacturing_description=manufacturing_description,
            bom=bom,
            source_country=source_country,
            annex_22_01_list_rule_checked=annex_22_01_list_rule_checked,
        )

    config = get_origin_config()

    bom_section = f"**Bill of Materials:** {bom}" if bom else ""
    source_country_section = (
        f"**Source country of components:** {source_country}" if source_country else ""
    )
    language_instruction = prompt_response_instruction(language)

    prompt = NON_PREF_ORIGIN_PROMPT.format(
        product_description=product_description,
        hs_code=hs_code or "Not provided",
        manufacturing_description=manufacturing_description or "Not provided",
        bom_section=bom_section,
        source_country_section=source_country_section,
    )
    prompt = f"{prompt}\n\nLanguage instruction: {language_instruction}"
    if annex_warning and not (
        annex_22_01_list_rule_checked or ANNEX_22_01_RULES_ENCODED
    ):
        prompt = f"ANNEX 22-01 LIST-RULE GUARDRAIL:\n{annex_warning}\n\n{prompt}"

    logger.info(
        "Non-pref origin assessment: hs_code=%s, annex_22_01=%s, product=%s",
        hs_code,
        "required" if annex_warning else "not_applicable",
        product_description[:80],
    )

    try:
        llm = get_llm_provider(config)
        response = await llm.generate(
            prompt=prompt,
            system=(
                "You are a EU customs origin expert. Always respond with valid "
                f"JSON only. {language_instruction}"
            ),
            temperature=0.1,
            json_mode=True,
        )
        result = _parse_non_pref_response(response)
        result = _apply_annex_22_01_guardrail(
            result,
            annex_warning,
            list_rule_checked=annex_22_01_list_rule_checked,
        )
        result = _apply_annex_22_02_certificate_acknowledgement(result, language)
        logger.info(
            "Non-pref origin result: country=%s, confidence=%s, substantial=%s, manual_review=%s",
            result.origin_country,
            result.confidence,
            result.is_substantial,
            result.manual_review_required,
        )
        return _stamp_non_preferential_lineage(
            result,
            product_description=product_description,
            hs_code=hs_code,
            manufacturing_description=manufacturing_description,
            bom=bom,
            source_country=source_country,
            annex_22_01_list_rule_checked=annex_22_01_list_rule_checked,
        )
    except Exception as e:
        log_safe_event(logger, logging.ERROR, "origin.non_pref_llm_failed", error=e)
        result = NonPreferentialResult(
            origin_country="undetermined",
            origin_country_name="Undetermined",
            rule_applied=localized_message("origin.llm_failed_rule", language),
            processing_assessment=localized_message("origin.llm_failed_processing", language),
            is_substantial=False,
            confidence="low",
            confidence_reasoning=f"{localized_message('origin.llm_failed_processing', language)}: {e}",
            explanation=localized_message("origin.failure_fallback", language),
            art_61_check="",
        )
        guarded_result = _apply_annex_22_01_guardrail(
            result,
            annex_warning,
            list_rule_checked=annex_22_01_list_rule_checked,
        )
        acknowledged_result = _apply_annex_22_02_certificate_acknowledgement(
            guarded_result,
            language,
        )
        return _stamp_non_preferential_lineage(
            acknowledged_result,
            product_description=product_description,
            hs_code=hs_code,
            manufacturing_description=manufacturing_description,
            bom=bom,
            source_country=source_country,
            annex_22_01_list_rule_checked=annex_22_01_list_rule_checked,
        )
