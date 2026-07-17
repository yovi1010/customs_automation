from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import BaseModel, Field

from customs_assistant.batch.document_intelligence.extraction_shadow import (
    ExtractionShadowResult,
    ExtractionShadowStore,
    content_sha256,
    run_extraction_shadow,
)
from customs_assistant.core.extraction_profiles import (
    CANDIDATE_R3_EXTRACTION_PROFILE,
    LEGACY_EXTRACTION_PROFILE,
)
from customs_assistant.testing.document_ai_eval import (
    ShadowObservation,
    build_shadow_report,
    render_evaluation_report_json,
)


class _ShadowTrace(BaseModel):
    terminal_status: str


class _ShadowState(BaseModel):
    documents: list[str] = Field(default_factory=list)
    goods_candidates: list[str] = Field(default_factory=list)
    review_messages: list[str] = Field(default_factory=list)
    extraction_run_traces: list[_ShadowTrace] = Field(default_factory=list)


def test_shadow_report_is_deterministic_redacted_and_never_changes_decision() -> None:
    observations = [
        ShadowObservation(
            failure_id="fail-002",
            document_family="commercial_invoice",
            template_cohort="scan",
            production_decision="needs_review",
            candidate_decision="ready",
            raw_text="ACME Ltd invoice 123 customer@example.com",
        ),
        ShadowObservation(
            failure_id="fail-001",
            document_family="packing_list",
            template_cohort="digital",
            production_decision="ready",
            candidate_decision="blocked",
            raw_text="Sensitive payload",
        ),
    ]

    first = build_shadow_report(observations)
    second = build_shadow_report(list(reversed(observations)))

    assert render_evaluation_report_json(first) == render_evaluation_report_json(second)
    payload = render_evaluation_report_json(first)
    assert "ACME" not in payload
    assert "customer@example.com" not in payload
    assert [item.production_decision for item in first.observations] == ["ready", "needs_review"]
    assert all(item.disposition == "needs_review" for item in first.observations)


@pytest.mark.asyncio
async def test_runtime_shadow_is_isolated_redacted_once_only_and_cost_guarded(tmp_path) -> None:
    store = ExtractionShadowStore(tmp_path / "shadow.sqlite")
    active = _ShadowState(documents=["opaque-doc"], goods_candidates=["active-row"])
    raw = "Synthetic Supplier invoice amount 123.45"
    digest = content_sha256(raw)
    calls = 0

    async def candidate_runner(state: BaseModel) -> ExtractionShadowResult:
        nonlocal calls
        calls += 1
        assert isinstance(state, _ShadowState)
        state.goods_candidates.append("candidate-row")
        return ExtractionShadowResult(state=state, provider_cost_usd=Decimal("2.00"))

    report = await run_extraction_shadow(
        active_state=active,
        candidate_input_state=_ShadowState(documents=["opaque-doc"]),
        content_sha256=digest,
        active_profile=LEGACY_EXTRACTION_PROFILE,
        candidate_profile=CANDIDATE_R3_EXTRACTION_PROFILE,
        candidate_runner=candidate_runner,
        store=store,
        sample_percent=100,
        active_latency_ms=1,
        active_cost_usd=Decimal("1.00"),
    )
    repeated = await run_extraction_shadow(
        active_state=active,
        content_sha256=digest,
        active_profile=LEGACY_EXTRACTION_PROFILE,
        candidate_profile=CANDIDATE_R3_EXTRACTION_PROFILE,
        candidate_runner=candidate_runner,
        store=store,
        sample_percent=100,
    )

    assert report is not None
    assert report.status == "needs_review"
    assert "cost_limit_exceeded" in report.reason_codes
    assert active.goods_candidates == ["active-row"]
    assert repeated is None
    assert calls == 1
    persisted = store.reports()[0].model_dump_json()
    assert raw not in persisted
    assert "Synthetic Supplier" not in persisted
    assert "candidate-row" not in ExtractionShadowResult(state=active).model_dump_json()


@pytest.mark.asyncio
async def test_provider_failure_is_reported_and_never_retried(tmp_path) -> None:
    store = ExtractionShadowStore(tmp_path / "shadow.sqlite")
    digest = content_sha256("synthetic failure input")
    calls = 0

    async def failing_runner(_state: BaseModel) -> BaseModel:
        nonlocal calls
        calls += 1
        raise RuntimeError("provider payload must not persist")

    report = await run_extraction_shadow(
        active_state=_ShadowState(),
        content_sha256=digest,
        active_profile=LEGACY_EXTRACTION_PROFILE,
        candidate_profile=CANDIDATE_R3_EXTRACTION_PROFILE,
        candidate_runner=failing_runner,
        store=store,
        sample_percent=100,
    )
    retry = await run_extraction_shadow(
        active_state=_ShadowState(),
        content_sha256=digest,
        active_profile=LEGACY_EXTRACTION_PROFILE,
        candidate_profile=CANDIDATE_R3_EXTRACTION_PROFILE,
        candidate_runner=failing_runner,
        store=store,
        sample_percent=100,
    )

    assert report is not None
    assert report.reason_codes == ("candidate_profile_failed", "cost_not_checked")
    assert retry is None
    assert calls == 1


@pytest.mark.asyncio
async def test_failed_candidate_trace_is_reviewable_without_exposing_state(tmp_path) -> None:
    store = ExtractionShadowStore(tmp_path / "shadow.sqlite")

    async def candidate_runner(_state: BaseModel) -> BaseModel:
        return _ShadowState(
            goods_candidates=["candidate-value-must-not-persist"],
            extraction_run_traces=[_ShadowTrace(terminal_status="failed")],
        )

    report = await run_extraction_shadow(
        active_state=_ShadowState(),
        content_sha256=content_sha256("synthetic terminal failure"),
        active_profile=LEGACY_EXTRACTION_PROFILE,
        candidate_profile=CANDIDATE_R3_EXTRACTION_PROFILE,
        candidate_runner=candidate_runner,
        store=store,
        sample_percent=100,
    )

    assert report is not None
    assert report.status == "needs_review"
    assert "candidate_profile_failed" in report.reason_codes
    assert "candidate-value-must-not-persist" not in store.reports()[0].model_dump_json()
