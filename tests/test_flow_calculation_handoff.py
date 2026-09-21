"""The existing Continue action starts an approval-bound calculation once."""

import asyncio
from datetime import date
from unittest.mock import Mock

import pytest
from starlette.testclient import TestClient

from app.pages.batch_flow import routes
from customs_assistant.batch.document_intelligence.review_state import initialize_packet_review_state
from customs_assistant.batch.orchestration import BatchJobRepository
from customs_assistant.batch.processor import BatchProcessor
from customs_assistant.core.duty_service import DutyResult, TaricDutyMeasure, TaricDutyService
from tests.batch_set1_helpers import FakeClassifier, hostalen_classification_result
from tests.test_batch_approved_stage_resume import _approved_job
from tests.test_batch_processor_document_bundle_pipeline import (
    FakeExpansionProvider,
    FakeValuationProvider,
)


class DetailedFakeTaricProvider:
    """Supply an explicit synthetic measure, without a live TARIC request."""

    async def get_duty_rate_with_warnings(
        self, taric_code: str, origin_country: str, *, reference_date: date | str | None = None,
    ) -> DutyResult:
        """Return a dated measure for the synthetic line."""
        evaluation = TaricDutyService().evaluate_duty_measures(
            [TaricDutyMeasure(measure_type_id=103, duty_rate=6.5)],
            origin_country=origin_country, reference_date=reference_date,
        )
        return DutyResult(rate=6.5, base_rate=6.5, source="taric", measure_evaluation=evaluation)


@pytest.mark.parametrize("endpoint", ["proceed", "scan/continue"])
@pytest.mark.parametrize("stale", [False, True])
def test_continue_approves_displayed_inputs_and_populates_draft(tmp_path, monkeypatch, endpoint, stale) -> None:
    import app.main as app_main

    job, _ = _approved_job("continue-calculation")
    # The operator supplies the reference date; the Bulgaria flow supplies its
    # advertised destination. Neither one is inferred from an invoice date.
    job.regulatory_effective_date = date(2026, 9, 11)
    job.regulatory_context = job.regulatory_context.model_copy(update={"destination_country": None})
    job.target_market = None
    job.document_bundle.declaration_facts.goods.lines[0].observation_ids = ["synthetic-invoice-row-observation"]
    job.packet_snapshot_ledger, job.packet_review_command_log = initialize_packet_review_state(
        packet_id=job.job_id, owner_id=job.owner_id, bundle=job.document_bundle,
        validation_report=job.document_validation_report,
    )
    job.error = "Packet inputs changed; refresh decisions for the current approved revision."
    job.decision_outputs_stale = True
    from customs_assistant.batch.document_intelligence.approval_gate import build_material_approval_gate
    gate = build_material_approval_gate(job)
    assert gate.can_approve, [(b.issue_id, b.blocks_stage) for b in gate.blockers]
    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    repository[job.job_id] = job
    processor = BatchProcessor(
        job_repository=repository, requests_per_minute=999,
        declaration_classifier=FakeClassifier(hostalen_classification_result()),
        document_code_expansion_provider=FakeExpansionProvider(),
        declaration_valuation_provider=FakeValuationProvider(),
        declaration_taric_risk_provider=DetailedFakeTaricProvider(),
    )
    launch = Mock()
    monkeypatch.setattr(processor, "_launch_approved_job_resume", launch)
    monkeypatch.setattr(app_main, "batch_processor", processor)
    monkeypatch.setattr(routes, "_flow_job", lambda *_: repository.get_scoped(
        job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id,
    ))
    with TestClient(app_main.app) as client:
        response = client.post(
            f"/batch/flow/{job.job_id}/{endpoint}",
            data={"mode": "resolve", "next": "draft", "approve_calculation": "yes", "expected_revision": "99" if stale else "0"},
            headers={"HX-Current-URL": "http://testserver/batch/flow/scan"},
        )
    assert response.status_code == 200
    if stale:
        launch.assert_not_called()
        stored = repository.get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id)
        assert stored.packet_snapshot_ledger.active_approval is None
        assert stored.packet_review_command_log.revision == 0
        return
    assert 'id="flow-draft-body"' in response.text
    from bs4 import BeautifulSoup
    assert not BeautifulSoup(response.text, "html.parser").select(".flow-banner-err")
    launch.assert_called_once()
    approved = repository.get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id)
    assert approved.packet_snapshot_ledger.active_approval is not None
    assert approved.regulatory_context.destination_country == "BG"
    assert approved.regulatory_context.customs_procedure is None
    assert approved.packet_review_command_log.commands[-1].command_type.value == "approve_domain"

    # Run the enqueued work synchronously with fake domain providers only.
    asyncio.run(processor.resume_approved_job(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id))
    result = repository.get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id)
    assert result.error is None
    assert routes._draft_refresh_state(result) == "fresh"
    assert not routes._draft_pipeline_waiting(result)
    assert result.items[0].taric_code
    assert result.items[0].customs_value is not None
    from app.pages.batch_flow.draft import _duty_estimate_panel
    from customs_assistant.batch.duty_estimate import build_duty_estimate
    item = result.items[0]
    estimate = build_duty_estimate(item.duty_taric_snapshot, customs_value=item.customs_value, currency="EUR")
    assert estimate.standard_amount is not None and estimate.standard_amount > 0, (item.duty_taric_snapshot.status, item.duty_taric_snapshot.failure_reason, item.duty_taric_snapshot.regulatory_summary)
    assert _duty_estimate_panel(item, result) is not None
    # A visible estimate does not approve classification or filing duty.
    assert item.duty_amount is None


@pytest.mark.parametrize("endpoint", ["proceed", "scan/continue"])
def test_material_blocker_opens_editable_draft_without_approval(tmp_path, monkeypatch, endpoint) -> None:
    """A hidden material blocker must leave source correction controls reachable."""
    import app.main as app_main
    from customs_assistant.batch.document_intelligence.approval_gate import build_material_approval_gate

    job, _ = _approved_job("blocked-continue")
    job.document_bundle.declaration_facts.goods.lines.clear()
    job.document_bundle.goods_candidates.clear()
    job.document_bundle.schema_extraction_results.clear()
    job.packet_snapshot_ledger, job.packet_review_command_log = initialize_packet_review_state(
        packet_id=job.job_id, owner_id=job.owner_id, bundle=job.document_bundle,
        validation_report=job.document_validation_report,
    )
    assert not build_material_approval_gate(job).can_approve
    repository = BatchJobRepository(tmp_path / "blocked.sqlite")
    repository[job.job_id] = job
    processor = BatchProcessor(job_repository=repository, requests_per_minute=999)
    launch = Mock()
    monkeypatch.setattr(processor, "_launch_approved_job_resume", launch)
    monkeypatch.setattr(app_main, "batch_processor", processor)
    monkeypatch.setattr(routes, "_flow_job", lambda *_: repository.get_scoped(
        job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id,
    ))
    # Reproduce the mismatch: visible comparison choices are resolved, but
    # the real material gate rejects the packet's missing invoice goods.
    monkeypatch.setattr(routes, "_flow_ready_for_draft", lambda _: True)
    with TestClient(app_main.app) as client:
        response = client.post(
            f"/batch/flow/{job.job_id}/{endpoint}",
            data={"mode": "resolve", "next": "draft", "approve_calculation": "yes", "expected_revision": "0"},
            headers={"HX-Current-URL": "http://testserver/batch/flow/scan"},
        )
    assert response.status_code == 200
    assert 'id="flow-draft-body"' in response.text
    assert 'id="flow-source-review"' in response.text
    assert 'href="#flow-source-review"' in response.text
    assert 'class="flow-banner flow-banner-warn"' in response.text
    assert response.headers["HX-Push-Url"] == f"/batch/flow/{job.job_id}/draft"
    launch.assert_not_called()
    stored = repository.get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id)
    assert stored.packet_snapshot_ledger.active_approval is None
    assert stored.packet_review_command_log.revision == 0
