"""Tests for SPR-032 BTI and ECJ precedent refresh contracts."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from customs_assistant.classification.precedent_refresh import (
    BTI_REFRESH_PLAN_ID,
    ECJ_REFRESH_PLAN_ID,
    PrecedentFreshnessState,
    PrecedentRefreshAdapter,
    PrecedentRefreshCadence,
    PrecedentRefreshPlan,
    PrecedentRefreshRun,
    PrecedentRefreshRunStatus,
    PrecedentSource,
    build_default_precedent_refresh_plans,
    build_precedent_refresh_status,
    load_runtime_precedent_refresh_summary,
    run_precedent_refresh_plan,
)
from customs_assistant.core.models import ClassificationResult, ConfidenceLevel, LegalContext
from customs_assistant.export.audit_trail import AuditTrailExporter

if TYPE_CHECKING:
    from pathlib import Path

NOW = datetime(2026, 5, 22, 12, 0, tzinfo=UTC)


def _plan(
    *,
    source: PrecedentSource = PrecedentSource.BTI,
    max_age_hours: int = 24,
    stale_after_hours: int = 48,
    artifact_path: str | None = None,
) -> PrecedentRefreshPlan:
    return PrecedentRefreshPlan(
        plan_id=f"plan:{source.value}",
        source=source,
        source_label=f"{source.value.upper()} precedent data",
        cadence=PrecedentRefreshCadence.DAILY,
        max_age_hours=max_age_hours,
        stale_after_hours=stale_after_hours,
        schedule_utc="02:00",
        source_reference="https://example.test/source",
        local_artifact_path=artifact_path,
    )


def _successful_run(
    *,
    plan: PrecedentRefreshPlan,
    completed_at: datetime,
    content_version: str = "fixture-v1",
    record_count: int = 1,
) -> PrecedentRefreshRun:
    return PrecedentRefreshRun(
        plan_id=plan.plan_id,
        source=plan.source,
        status=PrecedentRefreshRunStatus.SUCCEEDED,
        started_at=completed_at - timedelta(minutes=5),
        completed_at=completed_at,
        latest_source_published_at=completed_at - timedelta(hours=1),
        artifact_path=plan.local_artifact_path,
        content_version=content_version,
        record_count=record_count,
        message="fixture refresh",
    )


def test_default_refresh_plans_document_bti_and_ecj_schedules() -> None:
    """Default runtime plans expose BTI daily and ECJ local-index refresh contracts."""

    plans = build_default_precedent_refresh_plans()
    by_id = {plan.plan_id: plan for plan in plans}

    assert by_id[BTI_REFRESH_PLAN_ID].source is PrecedentSource.BTI
    assert by_id[BTI_REFRESH_PLAN_ID].cadence is PrecedentRefreshCadence.DAILY
    assert "daily_publications" in by_id[BTI_REFRESH_PLAN_ID].source_reference
    assert by_id[ECJ_REFRESH_PLAN_ID].source is PrecedentSource.ECJ
    assert by_id[ECJ_REFRESH_PLAN_ID].cadence is PrecedentRefreshCadence.MONTHLY
    assert by_id[ECJ_REFRESH_PLAN_ID].refresh_command == ("python", "setup_ecj_index.py", "--update")


def test_freshness_indicator_transitions_from_fresh_to_due_and_stale() -> None:
    """Runtime freshness states derive from typed refresh age thresholds."""

    plan = _plan(max_age_hours=24, stale_after_hours=48)

    fresh = build_precedent_refresh_status(
        plan,
        _successful_run(plan=plan, completed_at=NOW - timedelta(hours=23)),
        as_of=NOW,
    )
    due = build_precedent_refresh_status(
        plan,
        _successful_run(plan=plan, completed_at=NOW - timedelta(hours=25)),
        as_of=NOW,
    )
    stale = build_precedent_refresh_status(
        plan,
        _successful_run(plan=plan, completed_at=NOW - timedelta(hours=49)),
        as_of=NOW,
    )
    missing = build_precedent_refresh_status(plan, None, as_of=NOW)

    assert fresh.freshness.state is PrecedentFreshnessState.FRESH
    assert due.freshness.state is PrecedentFreshnessState.DUE
    assert stale.freshness.state is PrecedentFreshnessState.STALE
    assert missing.freshness.state is PrecedentFreshnessState.MISSING
    assert due.freshness.next_refresh_due_at == NOW - timedelta(hours=1)


@pytest.mark.asyncio
async def test_refresh_adapter_failures_return_failed_status() -> None:
    """External refresh failures are contained in typed status instead of crashing."""

    class FailingAdapter:
        async def refresh(self, plan: PrecedentRefreshPlan) -> PrecedentRefreshRun:
            raise RuntimeError(f"cannot refresh {plan.source.value}")

    plan = _plan()
    adapter: PrecedentRefreshAdapter = FailingAdapter()

    status = await run_precedent_refresh_plan(plan, adapter, as_of=NOW)

    assert status.last_run is not None
    assert status.last_run.status is PrecedentRefreshRunStatus.FAILED
    assert status.freshness.state is PrecedentFreshnessState.FAILED
    assert "cannot refresh bti" in status.freshness.message


@pytest.mark.asyncio
async def test_runtime_summary_loads_local_bti_and_ecj_artifacts(tmp_path: Path) -> None:
    """Local manifests become runtime freshness indicators without live network calls."""

    bti_manifest = tmp_path / "bti_manifest.json"
    bti_manifest.write_text(
        json.dumps(
            {
                "generated_at": "2026-05-22T10:00:00+00:00",
                "sources": [
                    {
                        "publication_date": "2026-05-21 19:15",
                        "publication_file": "BTI_20260521_1915.zip",
                        "captured_path": "BTI_20260521_1915_fixture.zip",
                        "sha256": "a" * 64,
                        "fetched_at": "2026-05-22T10:00:00+00:00",
                        "status": "downloaded",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    ecj_metadata = tmp_path / "ecj_metadata.json"
    ecj_metadata.write_text(
        json.dumps(
            {
                "created_at": "2026-05-01T00:00:00+00:00",
                "num_cases": 1720,
                "embedding_model": "text-embedding-3-small",
            }
        ),
        encoding="utf-8",
    )
    plans = (
        _plan(source=PrecedentSource.BTI, artifact_path=str(bti_manifest)),
        _plan(
            source=PrecedentSource.ECJ,
            max_age_hours=24 * 31,
            stale_after_hours=24 * 62,
            artifact_path=str(ecj_metadata),
        ),
    )

    summary = await load_runtime_precedent_refresh_summary(plans, as_of=NOW)
    statuses = {status.plan.source: status for status in summary.statuses}

    assert summary.overall_state() is PrecedentFreshnessState.FRESH
    assert statuses[PrecedentSource.BTI].freshness.content_version == "BTI_20260521_1915.zip"
    assert statuses[PrecedentSource.BTI].freshness.record_count == 1
    assert statuses[PrecedentSource.ECJ].freshness.record_count == 1720
    assert statuses[PrecedentSource.ECJ].freshness.content_version == "text-embedding-3-small"


def test_audit_export_includes_precedent_freshness_indicators() -> None:
    """Audit exports carry BTI and ECJ freshness when callers supply runtime indicators."""

    plan = _plan()
    status = build_precedent_refresh_status(
        plan,
        _successful_run(plan=plan, completed_at=NOW - timedelta(hours=2)),
        as_of=NOW,
    )
    classification = ClassificationResult(
        taric_code="8211920000",
        taric_code_formatted="8211.92.00.00",
        description="Kitchen knives",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Applied GIR 1 and 6.",
    )

    payload = json.loads(
        AuditTrailExporter.to_json(
            classification,
            LegalContext(),
            precedent_freshness=(status.freshness,),
        )
    )
    markdown = AuditTrailExporter.to_markdown(
        classification,
        LegalContext(),
        precedent_freshness=(status.freshness,),
    )

    assert payload["precedent_freshness"][0]["state"] == "fresh"
    assert payload["precedent_freshness"][0]["source"] == "bti"
    assert "## Precedent Data Freshness" in markdown
    assert "BTI precedent data: fresh" in markdown
