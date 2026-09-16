"""ABF-009 draft-duty context parity coverage.

Context mapping (verified against the current provider contracts):

| Input | Initial enrichment | Draft refresh / service argument | Selection / cache identity |
| --- | --- | --- | --- |
| Job effective date | ``TaricRegulatoryContext.effective_date`` | ``reference_date`` | dated discovery cache and draft input identity |
| UI language | service default/UI surface | ``language`` | supported service input and draft identity |
| Product origin | retained on the line | positional lookup country unless A.TR changes it | duty selection and draft identity |
| Dispatch / A.TR proof | ``duty_lookup_context`` / treatment selection | lookup-country selection before the call | handled before the endpoint, unchanged |
| Typed condition evidence | enrichment review evidence | ``condition_evidence`` | measure evaluation and draft input identity |
| Destination / procedure / preference | richer enrichment context | no ``get_duty_rate_with_warnings`` argument | handled there; unsupported by this endpoint |

This documents the confirmed argument omission only; it does not claim a live
TARIC rate was incorrect.
"""

from __future__ import annotations

import asyncio
from datetime import date
from typing import Sequence

import pytest

from customs_assistant.batch.draft_duty import (
    apply_manual_duty_percent,
    refresh_line_duty_from_taric,
)
from customs_assistant.batch.models import ItemStatus, ProcessedLineItem
from customs_assistant.batch.taric_enrichment import DeclarationTaricEnrichment
from customs_assistant.core.duty_service import DutyResult
from customs_assistant.core.duty_service import TaricDutyLookupOutcome
from customs_assistant.core.models import TaricConditionEvidence
from customs_assistant.core.regulatory_context import TaricRegulatoryContext


@pytest.mark.asyncio
async def test_refresh_missing_procedure_keeps_candidate_out_of_effective_rate() -> None:
    """An endpoint rate cannot resolve missing packet applicability inputs."""
    item = _item()
    context = _context().model_copy(update={"customs_procedure": None})
    await refresh_line_duty_from_taric(item, duty_service=_StrictContextCaptureService(), regulatory_context=context)
    assert item.duty_rate is None and item.duty_amount is None
    assert item.candidate_duty_rate is not None
    assert item.duty_treatment_review_required
    assert "customs procedure" in item.duty_review_reason


def test_candidate_review_is_consistent_in_draft_and_export() -> None:
    from app.pages.batch_flow.draft import _duty_cell
    from customs_assistant.batch.export import _items_rows
    from fasthtml.common import to_xml

    item = _item(candidate_duty_rate=6.5, duty_review_reason="Confirm customs procedure", duty_treatment_review_required=True)
    html = to_xml(_duty_cell("synthetic", item))
    assert "Confirm customs procedure" not in html
    assert "flow-duty-unavailable" in html
    assert "flow-duty-retry" not in html
    row = _items_rows([item])[0]
    assert row["Duty Rate (%)"] is None and row["Duty Amount"] is None
    assert row["Candidate Duty Rate (%)"] == 6.5


@pytest.mark.asyncio
async def test_failed_lookup_replaces_missing_evidence_action_with_retry() -> None:
    item = _item(duty_review_reason="Confirm customs procedure")
    class FailedService:
        async def get_duty_rate_with_warnings(self, *args, **kwargs):
            raise RuntimeError("Synthetic lookup failure")
    await refresh_line_duty_from_taric(item, duty_service=FailedService(), regulatory_context=_context())
    assert item.duty_lookup_failed
    assert "Retry" in item.duty_review_reason
    assert item.duty_rate is None and item.duty_amount is None


@pytest.mark.asyncio
@pytest.mark.parametrize("conditional", [False, True])
async def test_zero_is_effective_only_when_applicability_is_resolved(conditional: bool) -> None:
    item = _item()
    class ZeroService:
        async def get_duty_rate_with_warnings(self, *args, **kwargs):
            return DutyResult(rate=0.0, source="synthetic", lookup_outcome=(
                TaricDutyLookupOutcome.CONDITIONAL_MEASURE if conditional else TaricDutyLookupOutcome.SUCCESSFUL_DETERMINATION
            ))
    await refresh_line_duty_from_taric(item, duty_service=ZeroService(), regulatory_context=_context())
    if conditional:
        assert item.candidate_duty_rate == 0.0
        assert item.duty_rate is None and item.duty_amount is None
    else:
        assert item.duty_rate == 0.0 and item.duty_amount == 0.0


def _item(**overrides: object) -> ProcessedLineItem:
    """Build one synthetic, declarable draft line."""

    payload: dict[str, object] = {
        "line_number": 1,
        "line_id": "line-1",
        "description": "Synthetic pipe",
        "taric_code": "3917219000",
        "origin_country": "DE",
        "customs_value": 100.0,
        "currency": "EUR",
        "status": ItemStatus.SUCCESS,
    }
    payload.update(overrides)
    return ProcessedLineItem(**payload)


def _context(*, effective_date: date = date(2024, 2, 9)) -> TaricRegulatoryContext:
    """Build a complete typed job regulatory context."""

    return TaricRegulatoryContext(
        effective_date=effective_date,
        origin_country="DE",
        destination_country="BG",
        customs_procedure="4000",
        preference="none",
    )


def _condition_evidence() -> list[TaricConditionEvidence]:
    """Return reviewable, not-final condition evidence for the synthetic line."""

    return [
        TaricConditionEvidence(
            condition_key="synthetic-condition",
            status="needs_review",
            reason="Synthetic condition evidence for context capture.",
        )
    ]


class _StrictContextCaptureService:
    """Capture only real ``get_duty_rate_with_warnings`` arguments."""

    def __init__(self) -> None:
        self.calls: list[
            tuple[
                str,
                str,
                str | None,
                date | str | None,
                Sequence[TaricConditionEvidence] | None,
            ]
        ] = []

    async def get_duty_rate_with_warnings(
        self,
        taric_code: str,
        origin_country: str,
        language: str | None = None,
        reference_date: date | str | None = None,
        condition_evidence: Sequence[TaricConditionEvidence] | None = None,
    ) -> DutyResult:
        """Capture the exact public service signature without permissive kwargs."""

        self.calls.append(
            (taric_code, origin_country, language, reference_date, condition_evidence)
        )
        return DutyResult(rate=6.5, source="synthetic_taric")


@pytest.mark.asyncio
async def test_refresh_forwards_supported_typed_context_to_strict_service() -> None:
    """The draft helper must not lose language, date, or condition evidence."""

    item = _item()
    context = _context()
    evidence = _condition_evidence()
    service = _StrictContextCaptureService()

    await refresh_line_duty_from_taric(
        item,
        duty_service=service,
        language="bg",
        regulatory_context=context,
        condition_evidence=evidence,
    )

    assert service.calls == [
        ("3917219000", "DE", "bg", date(2024, 2, 9), evidence)
    ]


class _DateKeyedStrictService:
    """Return synthetic rates that prove reference dates remain distinct."""

    def __init__(self) -> None:
        self.reference_dates: list[date | str | None] = []

    async def get_duty_rate_with_warnings(
        self,
        taric_code: str,
        origin_country: str,
        language: str | None = None,
        reference_date: date | str | None = None,
        condition_evidence: Sequence[TaricConditionEvidence] | None = None,
    ) -> DutyResult:
        """Return a value selected solely by the explicit effective date."""

        _ = taric_code, origin_country, language, condition_evidence
        self.reference_dates.append(reference_date)
        return DutyResult(
            rate=3.0 if reference_date == date(2024, 2, 9) else 7.0,
            source="synthetic_taric",
        )


@pytest.mark.asyncio
async def test_refresh_keeps_two_effective_dates_distinct() -> None:
    """No draft refresh cache/result may cross the date-bound legal context."""

    item = _item()
    context = _context()
    service = _DateKeyedStrictService()

    await refresh_line_duty_from_taric(
        item,
        duty_service=service,
        regulatory_context=context,
    )
    context.effective_date = date(2025, 1, 1)
    await refresh_line_duty_from_taric(
        item,
        duty_service=service,
        regulatory_context=context,
    )

    assert service.reference_dates == [date(2024, 2, 9), date(2025, 1, 1)]
    assert item.duty_rate == 7.0


class _DelayedStrictService:
    """Controlled response barrier used to prove late-result protection."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def get_duty_rate_with_warnings(
        self,
        taric_code: str,
        origin_country: str,
        language: str | None = None,
        reference_date: date | str | None = None,
        condition_evidence: Sequence[TaricConditionEvidence] | None = None,
    ) -> DutyResult:
        """Wait until the test changes the draft input identity."""

        _ = taric_code, origin_country, language, reference_date, condition_evidence
        self.started.set()
        await self.release.wait()
        return DutyResult(rate=6.5, source="synthetic_taric")


@pytest.mark.asyncio
async def test_late_lookup_does_not_replace_newer_manual_duty_override() -> None:
    """A result bound to an old code/origin/context must not mutate a later edit."""

    item = _item()
    service = _DelayedStrictService()
    refresh = asyncio.create_task(
        refresh_line_duty_from_taric(
            item,
            duty_service=service,
            language="en",
            regulatory_context=_context(),
            condition_evidence=_condition_evidence(),
        )
    )
    await service.started.wait()

    item.taric_code = "3901209000"
    apply_manual_duty_percent(item, 8.0)
    service.release.set()
    await refresh

    assert item.taric_code == "3901209000"
    assert item.duty_rate == 8.0
    assert item.duty_rate_override == 8.0


def test_route_forwards_job_context_to_draft_refresh(monkeypatch) -> None:
    """An origin edit passes job language/context and matching line evidence."""

    import app.main as app_main
    from starlette.testclient import TestClient

    from customs_assistant.batch.models import BatchJob, JobStatus
    from customs_assistant.batch.processor import BatchProcessor
    from tests.batch_session_scope import bind_job_to_client

    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    captured: list[
        tuple[str | None, TaricRegulatoryContext | None, Sequence[TaricConditionEvidence] | None]
    ] = []

    async def strict_refresh(
        item: ProcessedLineItem,
        *,
        duty_service: object | None = None,
        dispatch_country: str | None = None,
        proof_types: Sequence[str] | None = None,
        language: str | None = None,
        regulatory_context: TaricRegulatoryContext | None = None,
        condition_evidence: Sequence[TaricConditionEvidence] | None = None,
    ) -> None:
        """Capture the route call without allowing unsupported kwargs."""

        _ = item, duty_service, dispatch_country, proof_types
        captured.append((language, regulatory_context, condition_evidence))

    monkeypatch.setattr(
        "app.pages.batch_flow.routes.refresh_line_duty_from_taric",
        strict_refresh,
    )
    context = _context()
    evidence = _condition_evidence()
    job = BatchJob(
        job_id="abf-009-route-context",
        owner_id="owner-1",
        status=JobStatus.COMPLETE,
        language="bg",
        regulatory_context=context,
        items=[_item()],
        declaration_taric_enrichments=[
            DeclarationTaricEnrichment(
                line_id="line-1",
                taric_code="3917219000",
                origin_country="DE",
                regulatory_context=context,
                condition_evidence=evidence,
            )
        ],
    )

    with TestClient(app_main.app) as client:
        job = bind_job_to_client(client, job)
        processor.jobs[job.job_id] = job
        response = client.post(
            f"/batch/flow/{job.job_id}/line/1/override",
            data={"kind": "origin", "value": "JP"},
        )

    assert response.status_code == 200
    assert captured == [("bg", context, evidence)]
