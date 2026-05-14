"""Non-preferential origin determination (lite — LLM-only Art. 60 path).

UCC Article 60 provides the primary rule for non-preferential origin:
goods originate in the country where the last substantial, economically
justified processing or working took place.

This module provides a straight LLM call to assess non-preferential
origin based on the manufacturing description and BOM.  It is
intentionally conservative — it marks confidence honestly and refuses
to determine origin when information is too thin.

MVP scope (MVP-206):
- Single LLM call with Art. 60 prompt.
- No Annex 22-01 list rules (deferred).
- Runs alongside preferential determination.
"""

import json
import logging
import re
from typing import Optional

from customs_assistant.core.llm_providers import get_llm_provider
from customs_assistant.core.config import get_config
from customs_assistant.core.models import NonPreferentialResult

logger = logging.getLogger(__name__)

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
  "art_61_check": "<Which Art. 61 minimal operations were considered and rejected, if any>"
}}
```

If the information is too thin to make a determination, set:
- "origin_country": "undetermined"
- "confidence": "low"
- "confidence_reasoning": explanation of what information is missing
- "is_substantial": false

Never fabricate manufacturing details. Only use what is provided.
"""


def _extract_fenced_json(raw: str) -> Optional[str]:
    """Extract JSON from ```json ... ``` fenced blocks if present."""
    match = re.search(r"```(?:json)?\s*\n?(.*?)\n?```", raw, re.DOTALL)
    return match.group(1).strip() if match else None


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


async def determine_non_preferential_origin(
    product_description: str,
    hs_code: str = "",
    manufacturing_description: str = "",
    bom: Optional[str] = None,
    source_country: Optional[str] = None,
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

    Returns:
        NonPreferentialResult with the origin assessment.
    """
    config = get_config()
    llm = get_llm_provider(config)

    bom_section = f"**Bill of Materials:** {bom}" if bom else ""
    source_country_section = (
        f"**Source country of components:** {source_country}" if source_country else ""
    )

    prompt = NON_PREF_ORIGIN_PROMPT.format(
        product_description=product_description,
        hs_code=hs_code or "Not provided",
        manufacturing_description=manufacturing_description or "Not provided",
        bom_section=bom_section,
        source_country_section=source_country_section,
    )

    logger.info(
        "Non-pref origin assessment: hs_code=%s, product=%s",
        hs_code,
        product_description[:80],
    )

    try:
        response = await llm.generate(
            prompt=prompt,
            system="You are a EU customs origin expert. Always respond with valid JSON only.",
            temperature=0.1,
            json_mode=True,
        )
        result = _parse_non_pref_response(response)
        logger.info(
            "Non-pref origin result: country=%s, confidence=%s, substantial=%s",
            result.origin_country,
            result.confidence,
            result.is_substantial,
        )
        return result
    except Exception as e:
        logger.error("Non-pref origin LLM call failed: %s", e)
        return NonPreferentialResult(
            origin_country="undetermined",
            origin_country_name="Undetermined",
            rule_applied="Art. 60 — assessment failed",
            processing_assessment="LLM call failed",
            is_substantial=False,
            confidence="low",
            confidence_reasoning=f"LLM call failed: {e}",
            explanation="Non-preferential origin could not be determined due to a technical error.",
            art_61_check="",
        )