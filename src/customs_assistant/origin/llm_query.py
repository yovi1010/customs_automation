"""LLM prompt and parsing helpers for preferential-origin analysis."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

from customs_assistant.core.localization import prompt_response_instruction

if TYPE_CHECKING:
    import logging


def build_origin_llm_prompt(
    *,
    hs_code: str,
    question: str,
    agreement_display: str,
    context: str,
    language: str,
) -> str:
    """Build the preferential-origin LLM prompt.

    Args:
        hs_code: HS code being assessed.
        question: User or system question.
        agreement_display: Human-readable agreement name.
        context: Rules and treaty context.
        language: Response language code.

    Returns:
        Prompt text for the LLM provider.
    """

    language_instruction = prompt_response_instruction(language)
    return f"""Determine preferential origin eligibility using the strict four-step methodology below.

## Question
{question}

## HS Code
{hs_code}

## Agreement
{agreement_display}

## Rules and Context
{context}

---

## MANDATORY FOUR-STEP METHODOLOGY

Work through every step in order. Do NOT skip steps or jump to a conclusion early.

### Step 1 — Wholly Obtained (WO) Check
Ask: Was the product grown, mined, raised, or harvested entirely within the partner country,
with zero non-originating inputs?
- If YES → status is "likely_qualifies"; skip Steps 2-4 (WO goods are exempt from tolerance).
- If NO or UNKNOWN → continue to Step 2.

### Step 2 — Insufficient Operations Check
Ask: Does the manufacturing fall under the disqualifying "insufficient operations" list
provided in the context (e.g., simple mixing, labelling, packaging, cutting to length)?
- If YES → status is "likely_does_not_qualify"; document which operation disqualifies.
- If NO → continue to Step 3.

### Step 3 — Product-Specific Rule (PSR) Check
Apply the PSR from the context (tariff shift, value-added MaxNOM/RVC, or specific process):
- **Tariff shift (CTH/CTSH/CC):** You MUST have the HS codes of all non-originating inputs.
  If input HS codes are missing → set status "requires_more_info" and list them in missing_information.
- **Value-based (MaxNOM/RVC):** You MUST have the EXW price of the finished product AND
  the value of all non-originating inputs.
  If either is missing → set status "requires_more_info" and list them in missing_information.
- **'ex' rules:** Apply ONLY if the product description matches the specific 'ex' description;
  otherwise apply the general rule.
- If PSR is met → status "likely_qualifies".
- If PSR is NOT met by a small margin → continue to Step 4 (Tolerance).
- If PSR clearly not met and margin is large → status "likely_does_not_qualify".

### Step 4 — Tolerance (De Minimis) Check
Apply ONLY when PSR was missed by a small margin AND the product is NOT wholly obtained.
Tolerance NEVER applies to WO goods (Step 1 already resolved those).
- Check the applicable chapter tolerance from the context.
- If non-originating content falls within tolerance → status "likely_qualifies".
- If it exceeds tolerance → status "likely_does_not_qualify".

---

Language instruction: {language_instruction}

Output ONLY the following JSON (no markdown prose outside the code fence):

```json
{{
    "status": "requires_more_info | likely_qualifies | likely_does_not_qualify",
    "missing_information": ["exact data item needed — be specific, e.g., 'HS code of steel input', 'EXW unit price'"],
    "analysis_steps": {{
        "wholly_obtained_check": "One-sentence finding from Step 1",
        "insufficient_operations_check": "One-sentence finding from Step 2",
        "psr_check": "Finding from Step 3 — cite the rule text and whether it is met",
        "tolerance_check": "Finding from Step 4 — or 'Not reached' if PSR was met or WO applied"
    }},
    "confidence": "high | medium | low",
    "explanation": "Concise narrative tying all four steps together",
    "conditions": ["Specific documentary or procedural requirement"]
}}
```

RULES:
- "missing_information" must be an empty list unless status is "requires_more_info".
- "tolerance_check" must be "Not reached — [reason]" whenever Steps 1-3 resolved the determination.
- Confidence "high" = all inputs known and rule clearly met/not met.
  Confidence "medium" = some assumptions made.
  Confidence "low"  = insufficient information."""


def parse_origin_llm_response(
    response: str,
    *,
    logger: logging.Logger,
) -> dict[str, object]:
    """Parse an origin LLM response with JSON and fallback handling.

    Args:
        response: Raw LLM response.
        logger: Logger used for parse fallback warnings.

    Returns:
        Parsed response dictionary or a low-confidence fallback.
    """

    json_match = re.search(r"```(?:json)?\s*(.*?)\s*```", response, re.DOTALL)
    if json_match:
        try:
            parsed = json.loads(json_match.group(1))
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            logger.warning("Failed to parse fenced JSON block")

    idx = 0
    while idx < len(response):
        start_idx = response.find("{", idx)
        if start_idx == -1:
            break
        for end_idx in range(len(response) - 1, start_idx, -1):
            if response[end_idx] == "}":
                try:
                    parsed = json.loads(response[start_idx : end_idx + 1])
                    if isinstance(parsed, dict):
                        return parsed
                except json.JSONDecodeError:
                    continue
        idx = start_idx + 1

    logger.warning("No valid JSON found in LLM response, returning raw text")
    return {
        "status": "requires_more_info",
        "missing_information": [],
        "analysis_steps": {
            "wholly_obtained_check": "",
            "insufficient_operations_check": "",
            "psr_check": "",
            "tolerance_check": "",
        },
        "confidence": "low",
        "explanation": response,
        "conditions": [],
    }
