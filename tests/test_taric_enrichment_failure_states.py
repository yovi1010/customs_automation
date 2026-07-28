"""Fail-closed TARIC enrichment precondition and lookup-outcome tests."""

from __future__ import annotations

from datetime import date
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from customs_assistant.batch.taric_enrichment import (
    DeclarationTaricLineContext,
    enrich_declaration_taric_line,
)
from customs_assistant.core.duty_service import (
    DeclarabilityCheckResult,
    DeclarabilityStatus,
    DutyResult,
    TaricDutyLookupOutcome,
    TaricDutyService,
)
from customs_assistant.core.models import EvidenceProvenance
from customs_assistant.observability.metrics import metrics_registry


class _RecordingDutyProvider:
    """Return one configured duty result and retain every attempted call."""

    def __init__(self, result: DutyResult) -> None:
        self.result = result
        self.calls: list[tuple[str, str, date | str | None]] = []

    async def get_duty_rate_with_warnings(
        self,
        taric_code: str,
        origin_country: str,
        *,
        reference_date: date | str | None = None,
    ) -> DutyResult:
        """Return the configured result without external I/O."""

        self.calls.append((taric_code, origin_country, reference_date))
        return self.result


def _complete_context(**updates: object) -> DeclarationTaricLineContext:
    values: dict[str, object] = {
        "line_id": "line-ticket-004",
        "taric_code": "2809200010",
        "origin_country": "CN",
        "reference_date": date(2020, 10, 2),
        "destination_country": "BG",
        "customs_procedure": "4000",
        "preference": "none",
        "source_references": [
            EvidenceProvenance(
                source_document="commercial_invoice.pdf",
                field_path="goods[0]",
                page_number=1,
            )
        ],
    }
    values.update(updates)
    return DeclarationTaricLineContext.model_validate(values)


@pytest.mark.asyncio
async def test_each_missing_precondition_has_stable_sourced_issue_without_provider_call() -> None:
    """Origin, date, and declarable-code gaps are separate auditable blockers."""

    provider = _RecordingDutyProvider(DutyResult(rate=5.5))

    enrichment = await enrich_declaration_taric_line(
        _complete_context(
            taric_code="28092000",
            origin_country=None,
            reference_date=None,
        ),
        duty_service=provider,
    )

    assert provider.calls == []
    assert enrichment.status == "not_checked"
    assert enrichment.lookup_outcome is TaricDutyLookupOutcome.PRECONDITION_FAILURE
    assert {action.action_id for action in enrichment.review_actions} == {
        "taric_enrichment:missing:effective_date:line-ticket-004",
        "taric_enrichment:missing:origin_country:line-ticket-004",
        "taric_enrichment:missing:taric_code:line-ticket-004",
    }
    assert {action.field_key for action in enrichment.review_actions} == {
        "regulatory_context.effective_date",
        "regulatory_context.origin_country",
        "taric_code",
    }
    assert all(action.blocking for action in enrichment.review_actions)
    assert all(
        action.source_references[0].source_document == "commercial_invoice.pdf"
        for action in enrichment.review_actions
    )


@pytest.mark.asyncio
async def test_none_rate_is_no_measure_and_never_checked() -> None:
    """A completed provider call without a usable measure cannot look successful."""

    provider = _RecordingDutyProvider(DutyResult(rate=None))

    enrichment = await enrich_declaration_taric_line(
        _complete_context(),
        duty_service=provider,
    )

    assert provider.calls == [("2809200010", "CN", date(2020, 10, 2))]
    assert enrichment.mfn_duty_rate is None
    assert enrichment.status == "not_checked"
    assert enrichment.lookup_outcome is TaricDutyLookupOutcome.NO_MEASURE
    assert enrichment.review_actions[0].category == "taric_no_measure"
    assert enrichment.blocking_action_count == 1


@pytest.mark.asyncio
async def test_conditional_measure_has_questions_and_no_final_rate() -> None:
    """Unresolved measure evidence remains a distinct human-review outcome."""

    provider = _RecordingDutyProvider(
        DutyResult(
            rate=None,
            lookup_outcome=TaricDutyLookupOutcome.CONDITIONAL_MEASURE,
            reviewer_questions=["Confirm product scope for the autonomous suspension."],
        )
    )

    enrichment = await enrich_declaration_taric_line(
        _complete_context(),
        duty_service=provider,
    )

    assert enrichment.status == "not_checked"
    assert enrichment.lookup_outcome is TaricDutyLookupOutcome.CONDITIONAL_MEASURE
    assert enrichment.mfn_duty_rate is None
    assert enrichment.review_actions[0].category == "taric_conditional_measure"
    assert "product scope" in enrichment.review_actions[0].reason


@pytest.mark.asyncio
async def test_swallowed_upstream_failure_is_redacted_and_reviewable() -> None:
    """A typed provider failure cannot degrade into no-measure or checked state."""

    provider = _RecordingDutyProvider(
        DutyResult(
            rate=None,
            lookup_outcome=TaricDutyLookupOutcome.UPSTREAM_FAILURE,
            lookup_error_code="duty_measure_retry_exhausted",
        )
    )

    enrichment = await enrich_declaration_taric_line(
        _complete_context(),
        duty_service=provider,
    )

    assert enrichment.status == "lookup_failed"
    assert enrichment.lookup_outcome is TaricDutyLookupOutcome.UPSTREAM_FAILURE
    assert enrichment.review_actions[0].category == "taric_enrichment_failure"
    assert enrichment.failure_reason == (
        "TARIC/NTM enrichment was not checked because the official lookup was unavailable; "
        "retry enrichment before relying on duty or measure status."
    )
    assert "duty_measure_retry_exhausted" not in enrichment.failure_reason


@pytest.mark.asyncio
async def test_supplemental_failure_preserves_known_rate_but_cannot_be_checked() -> None:
    """A known duty rate does not conceal an incomplete NTM/warning lookup."""

    provider = _RecordingDutyProvider(
        DutyResult(
            rate=5.5,
            lookup_outcome=TaricDutyLookupOutcome.UPSTREAM_FAILURE,
            lookup_error_code="supplemental_lookup_failed",
        )
    )

    enrichment = await enrich_declaration_taric_line(
        _complete_context(),
        duty_service=provider,
    )

    assert enrichment.mfn_duty_rate == 5.5
    assert enrichment.status == "lookup_failed"
    assert enrichment.lookup_outcome is TaricDutyLookupOutcome.UPSTREAM_FAILURE
    assert enrichment.blocking_action_count == 1


@pytest.mark.asyncio
async def test_telemetry_emits_each_lookup_outcome_as_safe_low_cardinality_metadata() -> None:
    """Operational telemetry distinguishes successful and unresolved duty outcomes."""

    metrics_registry.reset()
    provider = _RecordingDutyProvider(DutyResult(rate=5.5))

    with patch(
        "customs_assistant.batch.taric_enrichment.emit_declaration_step_event"
    ) as emit:
        enrichment = await enrich_declaration_taric_line(
            _complete_context(),
            duty_service=provider,
        )

    assert enrichment.lookup_outcome is TaricDutyLookupOutcome.SUCCESSFUL_DETERMINATION
    emit.assert_called_once()
    assert emit.call_args.kwargs["metadata"] == {
        "taric_lookup_outcome": "successful_determination",
        "taric_enrichment_status": "checked",
        "taric_discovery_status": "checked",
        "taric_applicability_status": "resolved",
        "rate_available": True,
        "blocking_action_count": 0,
    }
    assert metrics_registry.snapshot().counters[
        "taric.lookup.outcome.successful_determination"
    ] == 1


@pytest.mark.asyncio
async def test_duty_service_invalid_code_short_circuits_before_http() -> None:
    """The core adapter reports invalid declarability input without any HTTP request."""

    service = TaricDutyService()
    with patch("httpx.AsyncClient.post", new_callable=AsyncMock) as post:
        evaluation = await service.get_duty_measure_evaluation("28092000", "CN")

    post.assert_not_awaited()
    assert evaluation is not None
    assert evaluation.lookup_outcome is TaricDutyLookupOutcome.PRECONDITION_FAILURE
    assert evaluation.lookup_error_code == "taric_code_not_declarable"


@pytest.mark.asyncio
async def test_duty_measure_retry_exhaustion_returns_redacted_upstream_failure() -> None:
    """Retry exhaustion exposes a stable code and never the provider exception text."""

    service = TaricDutyService()
    service.check_declarable_status = AsyncMock(  # type: ignore[method-assign]
        return_value=DeclarabilityCheckResult(
            taric_code="2809200010",
            is_declarable=True,
            status=DeclarabilityStatus.AVAILABLE,
        )
    )
    secret_error = "connection failed for https://provider.invalid/?token=secret"
    with (
        patch(
            "httpx.AsyncClient.post",
            new_callable=AsyncMock,
            side_effect=httpx.ConnectError(secret_error),
        ) as post,
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        result = await service.get_duty_rate_with_warnings(
            "2809200010",
            "CN",
            reference_date=date(2020, 10, 2),
        )

    assert post.await_count == 3
    assert result.lookup_outcome is TaricDutyLookupOutcome.UPSTREAM_FAILURE
    assert result.lookup_error_code == "duty_measure_retry_exhausted"
    assert secret_error not in " ".join(result.reviewer_questions)
