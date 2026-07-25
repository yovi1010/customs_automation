"""Regression coverage for LIVE-BATCH-001 regulatory-context propagation."""

from __future__ import annotations

import os
from datetime import date
from unittest.mock import patch

import pytest
from fasthtml.core import to_xml

from app.i18n import set_lang
from app.main import _batch_regulatory_context_from_form
from app.pages.batch.fasthtml_routes import BatchOriginControls
from customs_assistant.batch.decision_pipeline import _taric_lines_with_reviewed_origins
from customs_assistant.batch.decision_trace import build_packet_decision_trace
from customs_assistant.batch.declaration_classification import _line_regulatory_context
from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
from customs_assistant.batch.models import ProcessedLineItem, UploadedInvoice
from customs_assistant.batch.orchestration import BatchJobRepository
from customs_assistant.batch.processor import BatchProcessor
from customs_assistant.batch.taric_enrichment import (
    DeclarationTaricLineContext,
    enrich_declaration_taric_line,
)
from customs_assistant.core.duty_service import DutyResult, TaricDutyService
from customs_assistant.core.regulatory_context import TaricRegulatoryContext
from tests.batch_set1_helpers import hostalen_document_bundle


def _complete_context(*, origin_country: str | None = "TR") -> TaricRegulatoryContext:
    return TaricRegulatoryContext(
        effective_date=date(2024, 12, 4),
        origin_country=origin_country,
        destination_country="BG",
        customs_procedure="4000",
        preference="none",
    )


def test_upload_form_builds_typed_context_without_using_invoice_date() -> None:
    context = _batch_regulatory_context_from_form(
        {
            "regulatory_effective_date": "2024-12-04",
            "regulatory_origin_country": "tr",
            "regulatory_destination_country": "Bulgaria",
            "customs_procedure": " 4000 ",
            "preference_claim": "none",
            "invoice_date": "2024-11-29",
        }
    )

    assert context == _complete_context()
    assert _batch_regulatory_context_from_form(
        {"invoice_date": "2024-11-29"}
    ).effective_date is None
    assert _batch_regulatory_context_from_form(
        {"regulatory_origin_country": "CN"},
        fallback=context,
    ) == context.model_copy(update={"origin_country": "CN"})


def test_upload_controls_collect_each_regulatory_input() -> None:
    set_lang("en")
    html = to_xml(BatchOriginControls())

    assert 'name="regulatory_effective_date"' in html
    assert 'name="regulatory_origin_country"' in html
    assert 'name="regulatory_destination_country"' in html
    assert 'name="customs_procedure"' in html
    assert 'name="preference_claim"' in html
    assert 'value="none"' in html
    assert 'value="claimed"' in html
    assert "Use the customs declaration acceptance date, not the invoice date." in html


def test_upload_controls_keep_one_stable_grid_for_auto_and_manual_origin() -> None:
    """Document-derived origin fields should change state without changing layout."""

    set_lang("en")
    html = to_xml(BatchOriginControls(trade_direction="export"))

    assert 'class="row g-3 vibe-regulatory-grid"' in html
    assert html.count('class="col-md-4"') == 9
    assert 'id="batch-origin-manual-fields"' not in html
    assert "display:none;" not in html
    assert html.count('class="form-control vibe-origin-mode-field"') == 4
    assert html.count("readonly") >= 4
    assert html.count(">Automatic extraction</p>") == 4
    assert "field.readOnly=auto" in html
    assert "field.dataset.manualValue" in html


def test_preference_claim_uses_styled_dropdown_with_hidden_form_value() -> None:
    """Preference choices should be styled while preserving the submitted contract."""

    set_lang("en")
    html = to_xml(BatchOriginControls())

    assert 'type="hidden" name="preference_claim" value="" id="regulatory-preference-claim"' in html
    assert 'id="regulatory-preference-claim-trigger"' in html
    assert 'class="dropdown-menu vibe-preference-menu"' in html
    assert html.count('class="dropdown-item vibe-preference-option') == 3
    assert '<select id="regulatory-preference-claim"' not in html.lower()


def test_submit_job_persists_one_typed_regulatory_context(tmp_path) -> None:
    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    processor = BatchProcessor(job_repository=repository)
    context = _complete_context()

    with patch("customs_assistant.batch.processor.threading.Thread"):
        job_id = processor.submit_job(
            UploadedInvoice(filename="invoice.pdf", file_type="pdf", raw_content=b"pdf"),
            regulatory_context=context,
        )

    persisted = repository[job_id]
    assert persisted.regulatory_context == context
    assert persisted.regulatory_effective_date == context.effective_date
    assert persisted.customs_procedure == context.customs_procedure
    assert persisted.preference_claim == context.preference
    assert persisted.target_market == context.destination_country
    assert persisted.invoice_date is None
    assert "regulatory_context" in persisted.model_dump(mode="json")


def test_reviewed_item_origin_is_bound_to_taric_or_conflict_is_blocked() -> None:
    line = NormalizedDeclarationLine(
        line_id="line-1",
        source_line_id="source-1",
        description="Expanded perlite",
        hs_code="6806201000",
    )
    item = ProcessedLineItem(
        line_number=1,
        line_id="line-1",
        description=line.description,
        origin_country="TR",
    )

    propagated = _taric_lines_with_reviewed_origins(
        [line],
        [item],
        _complete_context(origin_country=None),
    )
    assert propagated[0].origin_country == "TR"
    assert item.missing_information == []

    conflicted = _taric_lines_with_reviewed_origins(
        [line],
        [item],
        _complete_context(origin_country="CN"),
    )
    assert conflicted[0].origin_country is None
    assert "regulatory_context.origin_country_conflict" in item.missing_information
    assert _line_regulatory_context(
        line.model_copy(update={"origin_country": "TR"}),
        _complete_context(origin_country="CN"),
    ).origin_country is None


def test_packet_decision_trace_audits_the_full_regulatory_context() -> None:
    context = _complete_context()
    trace = build_packet_decision_trace(
        job_id="job-1",
        status="processing",
        language="en",
        document_bundle=hostalen_document_bundle(),
        validation_report=None,
        outcome="processing",
        regulatory_context=context,
    )

    assert trace.regulatory_context == context
    assert trace.regulatory_context.audit_key == "2024-12-04/TR/BG/4000/none"


@pytest.mark.asyncio
async def test_each_missing_regulatory_input_creates_one_reviewer_action() -> None:
    class NeverCallTaricProvider:
        def __init__(self) -> None:
            self.called = False

        async def get_duty_rate_with_warnings(
            self,
            taric_code: str,
            origin_country: str,
            reference_date: date | str | None = None,
        ) -> DutyResult:
            self.called = True
            raise AssertionError(
                f"Provider called with incomplete context: {taric_code}/{origin_country}/{reference_date}"
            )

    provider = NeverCallTaricProvider()
    enrichment = await enrich_declaration_taric_line(
        DeclarationTaricLineContext(
            line_id="missing-context",
            taric_code="6806201000",
            regulatory_context=TaricRegulatoryContext(),
        ),
        duty_service=provider,
    )

    assert provider.called is False
    assert {action.field_key for action in enrichment.review_actions} == {
        "regulatory_context.effective_date",
        "regulatory_context.origin_country",
        "regulatory_context.destination_country",
        "regulatory_context.customs_procedure",
        "regulatory_context.preference",
    }


@pytest.mark.integration
@pytest.mark.asyncio
async def test_opt_in_live_taric_records_the_actual_outgoing_context() -> None:
    """Record the real SET_9 provider call only when explicitly enabled."""

    if os.environ.get("LIVE_TARIC_CONTEXT_INTEGRATION") != "1":
        pytest.skip("Set LIVE_TARIC_CONTEXT_INTEGRATION=1 to call the live TARIC service.")

    class RecordingLiveTaricProvider:
        def __init__(self) -> None:
            self.service = TaricDutyService()
            self.calls: list[tuple[str, str, date | str | None]] = []

        async def get_duty_rate_with_warnings(
            self,
            taric_code: str,
            origin_country: str,
            reference_date: date | str | None = None,
        ) -> DutyResult:
            self.calls.append((taric_code, origin_country, reference_date))
            return await self.service.get_duty_rate_with_warnings(
                taric_code,
                origin_country,
                reference_date=reference_date,
            )

    context = _complete_context()
    provider = RecordingLiveTaricProvider()
    enrichment = await enrich_declaration_taric_line(
        DeclarationTaricLineContext(
            line_id="set-9-line-1",
            taric_code="6806201000",
            regulatory_context=context,
        ),
        duty_service=provider,
    )

    assert provider.calls == [("6806201000", "TR", date(2024, 12, 4))]
    assert enrichment.regulatory_context == context
    assert enrichment.status == "checked"
    assert enrichment.mfn_duty_rate == 0.0
