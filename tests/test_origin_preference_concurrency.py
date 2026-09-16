"""Origin preference lookups must stay within a configured concurrency bound."""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest

from customs_assistant.batch.decision_pipeline import BatchDecisionPipeline
from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
from customs_assistant.batch.declaration_origin import (
    DeclarationOriginPreferenceResult,
    DeclarationOriginPreferenceStatus,
)
from customs_assistant.batch.document_intelligence.models import DocumentBundle
from customs_assistant.batch.models import BatchJob
from customs_assistant.core.config import get_config, set_config


@pytest.mark.asyncio
async def test_origin_preference_gather_is_bounded() -> None:
    """Twenty origin lookups must not exceed the configured semaphore."""

    previous = get_config()
    set_config(previous.model_copy(update={"origin_preference_max_concurrency": 5}))
    current = 0
    peak = 0
    lock = asyncio.Lock()

    async def _fake_determine(context, *, rule_provider=None):
        nonlocal current, peak
        _ = rule_provider
        async with lock:
            current += 1
            peak = max(peak, current)
        await asyncio.sleep(0.03)
        async with lock:
            current -= 1
        return DeclarationOriginPreferenceResult(
            line_id=context.line_id,
            taric_code=context.taric_code,
            status=DeclarationOriginPreferenceStatus.MISSING_EVIDENCE,
        )

    lines = [
        NormalizedDeclarationLine(
            line_id=f"line-{index}",
            source_line_id=f"src-{index}",
            description=f"goods {index}",
            hs_code="3901209000",
        )
        for index in range(20)
    ]
    job = BatchJob(job_id="origin-bound")
    bundle = DocumentBundle(bundle_id="origin-bound")
    try:
        with patch(
            "customs_assistant.batch.decision_pipeline.determine_declaration_origin_preference",
            side_effect=_fake_determine,
        ):
            results = await BatchDecisionPipeline()._determine_origin_preferences(
                lines,
                job=job,
                bundle=bundle,
                rule_provider=None,
            )
    finally:
        set_config(previous)

    assert len(results) == 20
    assert [result.line_id for result in results] == [f"line-{index}" for index in range(20)]
    assert peak <= 5
    assert peak >= 2
