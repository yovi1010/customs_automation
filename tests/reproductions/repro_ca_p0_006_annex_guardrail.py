"""Reproduce missing Annex 22-01 guardrail for non-preferential origin."""

from __future__ import annotations

import asyncio
import os
import sys
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.abspath("src"))


LLM_RESPONSE = """{
  "origin_country": "DE",
  "origin_country_name": "Germany",
  "rule_applied": "Art. 60 - last substantial processing",
  "processing_assessment": "Final assembly takes place in Germany.",
  "is_substantial": true,
  "confidence": "high",
  "confidence_reasoning": "The final process is substantial.",
  "explanation": "Germany is the non-preferential origin.",
  "art_61_check": "Simple assembly was considered."
}"""


async def _run_case() -> None:
    from customs_assistant.origin.non_preferential_lite import (
        determine_non_preferential_origin,
    )

    llm = AsyncMock()
    llm.generate = AsyncMock(return_value=LLM_RESPONSE)

    with patch(
        "customs_assistant.origin.non_preferential_lite.get_llm_provider",
        return_value=llm,
    ):
        result = await determine_non_preferential_origin(
            product_description="Men's cotton trousers",
            hs_code="6203420000",
            manufacturing_description="Cutting and sewing performed in Germany.",
            source_country="CN",
        )

    assert result.annex_22_01_check == "applicable_list_rule_required"
    assert result.manual_review_required is True
    assert result.confidence != "high"
    assert result.annex_22_01_warning


if __name__ == "__main__":
    asyncio.run(_run_case())
