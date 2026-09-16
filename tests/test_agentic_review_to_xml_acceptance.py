"""Cross-stage acceptance for the reviewed packet to draft-XML workflow.

The checks intentionally use only synthetic fixtures and strict local fakes.
They exercise persisted review state and downstream inputs instead of page-copy
or success-label assertions.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from lxml import etree
from starlette.testclient import TestClient

# Importing the registered route package first avoids its intentional
# registration-time circular dependency when this acceptance file runs alone.
from app.pages.batch_flow.routes import _DRAFT_FREE_TEXT_KEYS
from app.routes.batch_flow_resolution import (
    apply_diff_value_pick,
    apply_explicit_unknown_origin,
    flow_visible_diffs_resolved,
)
from app.routes.batch_review_surface import (
    append_packet_review_command,
    approve_packet_after_flow_diffs,
)
from customs_assistant.batch import decision_pipeline as pipeline_module
from customs_assistant.batch.decision_pipeline import BatchDecisionPipeline
from customs_assistant.batch.document_intelligence.review_commands import ReviewCommandType
from customs_assistant.batch.document_intelligence.review_state import (
    initialize_packet_review_state,
    project_reviewed_packet,
)
from customs_assistant.batch.draft_duty import (
    apply_manual_duty_percent,
    refresh_line_duty_from_taric,
)
from customs_assistant.batch.models import (
    BatchJob,
    BatchReviewerOverrideRecord,
    ItemStatus,
    JobStatus,
    ProcessedLineItem,
)
from customs_assistant.batch.orchestration import BatchJobRepository
from customs_assistant.batch.processor import ApprovedStageResumeBlockedError
from customs_assistant.core.duty_service import DutyResult
from customs_assistant.core.models import ConfidenceLevel, ValuationResult
from customs_assistant.core.regulatory_context import TaricRegulatoryContext
from customs_assistant.misv.bg415a.wip_export import (
    build_work_in_progress_bg415a_xml,
)
from tests.batch_session_scope import bind_job_to_client
from tests.batch_set1_helpers import hostalen_classification_result
from tests.fixtures.golden_packet_fixtures import build_happy_path_golden_packet
from tests.misv.test_bg415a_job_adapter import _complete_job


NOW = datetime(2026, 9, 9, 12, 0, tzinfo=UTC)
_ = _DRAFT_FREE_TEXT_KEYS


def _reload(job: BatchJob) -> BatchJob:
    """Round-trip a job through the durable Pydantic payload contract."""

    return BatchJob.model_validate_json(job.model_dump_json())


def _review_job(
    job_id: str = "acceptance-review",
    *,
    source_line_origins: bool = True,
) -> BatchJob:
    """Build a two-row synthetic packet with an initialized immutable ledger."""

    fixture = build_happy_path_golden_packet()
    if not source_line_origins:
        for line in fixture.document_bundle.declaration_facts.goods.lines:
            line.origin_country = None
    ledger, command_log = initialize_packet_review_state(
        packet_id=job_id,
        owner_id="acceptance-owner",
        bundle=fixture.document_bundle,
        validation_report=fixture.validation_report,
        created_at=NOW,
    )
    return BatchJob(
        job_id=job_id,
        owner_id="acceptance-owner",
        tenant_id="acceptance-tenant",
        status=JobStatus.AWAITING_REVIEW,
        document_bundle=fixture.document_bundle,
        document_validation_report=fixture.validation_report,
        normalized_declaration_lines=fixture.normalized_lines,
        packet_snapshot_ledger=ledger,
        packet_review_command_log=command_log,
    )


def _items_from_normalized(job: BatchJob) -> list[ProcessedLineItem]:
    """Return deliberately source-bound UI rows for a synthetic draft."""

    return [
        ProcessedLineItem(
            line_number=index,
            line_id=line.line_id,
            source_line_id=line.source_line_id,
            description=line.description,
            taric_code=line.hs_code,
            quantity=line.quantity,
            unit=line.unit,
            net_mass=line.net_mass,
            gross_mass=line.gross_mass,
            package_count=line.package_count,
            invoice_value=float(Decimal(line.value.split()[0])) if line.value else None,
            currency=line.currency or "EUR",
            origin_country=line.origin_country,
            status=ItemStatus.SUCCESS,
        )
        for index, line in enumerate(job.normalized_declaration_lines, start=1)
    ]


def _xml_business_fields(root: etree._Element) -> tuple[object, ...]:
    """Return only authority-bearing XML fields for complete/fallback comparison."""

    goods = root.findall("GOODSSHIPMENT/GOODITEM")
    return (
        root.findtext("DECHEA/TotalAmountInvoiced"),
        tuple(
            (
                item.findtext("Commodity/descriptionOfGoods"),
                item.findtext("Commodity/CommodityCode/harmonizedSystemSubheadingCode"),
                item.findtext("Commodity/CommodityCode/combinedNomenclatureCode"),
                item.findtext("Commodity/CommodityCode/taricCode"),
                item.findtext("Commodity/GOODSMEASURE/GrossMassKg"),
                item.findtext("Commodity/GOODSMEASURE/NetMassKg"),
                item.findtext("ORIGIN/CountryOfOrigin"),
            )
            for item in goods
        ),
    )


class _CaptureClassifier:
    """Local classifier fake that records the effective classification input."""

    def __init__(self) -> None:
        self.items: list[object] = []

    async def classify(self, item: object) -> object:
        self.items.append(item)
        return hostalen_classification_result()


class _LocalValuation:
    """Deterministic valuation fake with no FX or provider I/O."""

    async def calculate(self, valuation_input: object, item_info: object) -> ValuationResult:
        _ = item_info
        value = Decimal(str(getattr(valuation_input, "base_price")))
        return ValuationResult(
            transaction_value=value,
            currency=str(getattr(valuation_input, "currency")),
            customs_value=value,
            valuation_method="Method A - synthetic",
            confidence=ConfidenceLevel.HIGH,
            finality="final",
            duty_rate=Decimal("0"),
            duty_amount=Decimal("0"),
            total_landed_cost=value,
        )


class _LocalTaric:
    """Strict TARIC fake that guarantees the acceptance suite stays offline."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, date | str | None]] = []

    async def get_duty_rate_with_warnings(
        self,
        taric_code: str,
        origin_country: str,
        *,
        reference_date: date | str | None = None,
    ) -> DutyResult:
        self.calls.append((taric_code, origin_country, reference_date))
        return DutyResult(rate=0.0, source="acceptance-fake")


class _NoOriginRules:
    """Local origin-rule fake preventing content-service activity."""

    async def get_origin_rules(self, agreement_slug: str, hs_code: str) -> list[object]:
        _ = agreement_slug, hs_code
        return []


@pytest.mark.asyncio
async def test_selected_facts_are_the_only_domain_and_xml_authority(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reviewed scalars and a source-row edit survive projection, work, and XML."""

    job = _review_job("acceptance-selected-facts", source_line_origins=False)
    assert job.packet_snapshot_ledger is not None
    assert job.packet_review_command_log is not None
    source = job.document_bundle
    assert source is not None
    raw_origin = source.declaration_facts.countries.origin_country
    raw_incoterm = source.declaration_facts.incoterms.incoterm
    raw_description = source.declaration_facts.goods.lines[0].description
    raw_second_description = source.declaration_facts.goods.lines[1].description

    assert apply_diff_value_pick(
        job,
        field_key="country.origin_country",
        value="JP",
        actor_id="reviewer-acceptance",
    )
    assert apply_diff_value_pick(
        job,
        field_key="incoterm.code",
        value="FOB",
        actor_id="reviewer-acceptance",
    )
    source_row = job.packet_snapshot_ledger.current_snapshot.reviewed_rows[0]
    assert append_packet_review_command(
        job,
        actor_id="reviewer-acceptance",
        expected_revision=job.packet_review_command_log.revision,
        command_type=ReviewCommandType.EDIT_GOODS_ROW,
        target_id=source_row.line_id,
        field_key="description",
        description="Reviewed synthetic bolts",
        reason="acceptance_selected_goods_description",
        idempotency_key="acceptance:selected-description",
    )
    job = _reload(job)
    assert job.packet_snapshot_ledger is not None
    assert job.document_bundle is not None

    effective = project_reviewed_packet(
        job.document_bundle,
        job.packet_snapshot_ledger.current_snapshot,
    )
    assert effective.declaration_facts.countries.origin_country.value == "JP"
    assert effective.declaration_facts.incoterms.incoterm.value == "FOB"
    assert effective.declaration_facts.goods.lines[0].description.value == "Reviewed synthetic bolts"
    assert effective.declaration_facts.goods.lines[1].description.value == raw_second_description.value
    assert raw_origin is not None and raw_origin.value == "DE"
    assert raw_incoterm is not None and raw_incoterm.value == "DAP"
    assert raw_description is not None and raw_description.value != "Reviewed synthetic bolts"

    captured_normalization: list[tuple[str | None, str | None, str | None]] = []
    original_normalize = pipeline_module.normalize_declaration_lines

    def capture_normalization(facts: object, **kwargs: object):
        countries = getattr(facts, "countries")
        incoterms = getattr(facts, "incoterms")
        goods = getattr(facts, "goods")
        captured_normalization.append(
            (
                getattr(getattr(countries, "origin_country"), "value", None),
                getattr(getattr(incoterms, "incoterm"), "value", None),
                getattr(getattr(goods.lines[0], "description"), "value", None),
            )
        )
        return original_normalize(facts, **kwargs)

    monkeypatch.setattr(pipeline_module, "normalize_declaration_lines", capture_normalization)
    classifier = _CaptureClassifier()
    taric = _LocalTaric()
    result = await BatchDecisionPipeline().run(
        job=job,
        document_bundle=job.document_bundle,
        classifier=classifier,
        valuation_provider=_LocalValuation(),
        origin_rule_provider=_NoOriginRules(),
        taric_risk_provider=taric,
    )

    assert captured_normalization == [("JP", "FOB", "Reviewed synthetic bolts")]
    assert result.normalized_lines[0].description == "Reviewed synthetic bolts"
    assert classifier.items
    assert getattr(classifier.items[0], "description") == "Reviewed synthetic bolts"
    assert result.processed_items[0].description == "Reviewed synthetic bolts"
    assert result.processed_items[0].origin_country == "JP"
    assert all(item.invoice_value != 1940.0 for item in result.processed_items)

    job.items = result.processed_items
    # Reuse only synthetic complete metadata to force the mapped XML branch;
    # clearing LRN below then exercises the incomplete current-draft branch.
    job.bg415a_export_state = _complete_job().bg415a_export_state
    complete = etree.fromstring(
        build_work_in_progress_bg415a_xml(job, generated_at=NOW).xml_bytes
    )
    job.bg415a_export_state = job.bg415a_export_state.model_copy(update={"lrn": None})
    incomplete = etree.fromstring(
        build_work_in_progress_bg415a_xml(job, generated_at=NOW).xml_bytes
    )
    assert _xml_business_fields(complete) == _xml_business_fields(incomplete)
    assert _xml_business_fields(complete)[1][0][0] == "Reviewed synthetic bolts"
    assert _xml_business_fields(complete)[1][0][-1] == "JP"


def test_source_row_edits_remain_two_rows_after_reload_reorder_and_export(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Normalized display identity never becomes a third reviewed source row."""

    import app.main as app_main
    from customs_assistant.batch.processor import BatchProcessor

    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    job = _review_job("acceptance-source-identity")
    items = _items_from_normalized(job)
    # Presentation order is deliberately independent of source identity.
    items[0].line_number = 2
    items[1].line_number = 1
    job.items = [items[1], items[0]]
    job.status = JobStatus.COMPLETE

    with TestClient(app_main.app) as client:
        job = bind_job_to_client(client, job)
        ledger, command_log = initialize_packet_review_state(
            packet_id=job.job_id,
            owner_id=job.owner_id,
            bundle=job.document_bundle,
            validation_report=job.document_validation_report,
            created_at=NOW,
        )
        job.packet_snapshot_ledger = ledger
        job.packet_review_command_log = command_log
        processor.jobs[job.job_id] = job
        first = client.post(
            f"/batch/flow/{job.job_id}/line/2/goods",
            data={"field": "description", "value": "Edited source-one description"},
        )
        quantity = client.post(
            f"/batch/flow/{job.job_id}/line/2/goods",
            data={"field": "quantity", "value": "777"},
        )
        retry = client.post(
            f"/batch/flow/{job.job_id}/line/2/goods",
            data={"field": "quantity", "value": "777"},
        )
        stored = processor.get_job(
            job.job_id,
            owner_id=job.owner_id,
            tenant_id=job.tenant_id,
        )

    assert first.status_code == quantity.status_code == retry.status_code == 200
    assert stored is not None
    restored = _reload(stored)
    assert restored.packet_snapshot_ledger is not None
    assert restored.packet_review_command_log is not None
    rows = restored.packet_snapshot_ledger.current_snapshot.reviewed_rows
    assert [row.line_id for row in rows] == ["goods-001", "goods-002"]
    assert len(rows) == 2
    assert rows[0].description == "Edited source-one description"
    assert rows[0].quantity is not None and rows[0].quantity.canonical == "777"
    assert rows[1].description == "Synthetic PP resin pellets, grade B200"
    assert restored.items[0].source_line_id == "goods-002"
    assert restored.items[1].source_line_id == "goods-001"
    assert len(restored.packet_review_command_log.commands) == 2

    root = etree.fromstring(
        build_work_in_progress_bg415a_xml(restored, generated_at=NOW).xml_bytes
    )
    exported = root.findall("GOODSSHIPMENT/GOODITEM")
    assert len(exported) == 2
    assert {item.findtext("Commodity/descriptionOfGoods") for item in exported} == {
        "Edited source-one description",
        "Synthetic PP resin pellets, grade B200",
    }


@pytest.mark.asyncio
async def test_late_approved_worker_cannot_win_a_revised_snapshot_or_duplicate(
    tmp_path,
) -> None:
    """Revision N remains stale while N+1 is the only commit authority."""

    from tests.test_batch_approved_stage_resume import _approved_job, _processor

    repository = BatchJobRepository(tmp_path / "acceptance-approved.sqlite")
    job, old_result = _approved_job("acceptance-late-worker")
    job.status = JobStatus.COMPLETE
    repository[job.job_id] = job
    processor = _processor(repository, old_result)
    first_started = asyncio.Event()
    second_started = asyncio.Event()
    release_first = asyncio.Event()
    release_second = asyncio.Event()
    run_count = 0

    async def staged_run(**_: object):
        nonlocal run_count
        run_count += 1
        if run_count == 1:
            first_started.set()
            await release_first.wait()
            return old_result
        second_started.set()
        await release_second.wait()
        return next_result

    processor.decision_pipeline.run = AsyncMock(side_effect=staged_run)
    first = asyncio.create_task(
        processor.resume_approved_job(
            job.job_id,
            owner_id="owner-1",
            tenant_id="tenant-1",
        )
    )
    await first_started.wait()
    duplicate = await processor.resume_approved_job(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )
    assert duplicate.status.value == "in_progress"
    assert processor.decision_pipeline.run.await_count == 1

    revised = repository.get_scoped(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )
    assert revised is not None
    assert revised.packet_snapshot_ledger is not None
    assert revised.packet_review_command_log is not None
    source_row = revised.packet_snapshot_ledger.current_snapshot.reviewed_rows[0]
    assert append_packet_review_command(
        revised,
        actor_id="reviewer-acceptance",
        expected_revision=revised.packet_review_command_log.revision,
        command_type=ReviewCommandType.EDIT_GOODS_ROW,
        target_id=source_row.line_id,
        field_key="description",
        description="Revision N plus one synthetic item",
        reason="acceptance_newer_reviewed_fact",
        idempotency_key="acceptance:revision-n-plus-one",
    )
    assert approve_packet_after_flow_diffs(
        revised,
        actor_id="reviewer-acceptance",
        reason="acceptance_refresh_after_newer_fact",
    )
    approval = revised.packet_snapshot_ledger.active_approval
    assert approval is not None
    # This override models a reviewer decision made while the old worker is
    # pending.  The stale N result must not erase it before N+1 replaces it.
    reviewer_override = BatchReviewerOverrideRecord(
        override_id="acceptance-manual-origin",
        field_path="origin_country",
        old_value="DE",
        new_value="JP",
        reason="acceptance_manual_override",
    )
    preserved_item = old_result.processed_items[0].model_copy(
        update={
            "description": "Revision N plus one synthetic item",
            "origin_country": "JP",
            "origin_country_source": "explicit",
            "origin_override_records": [reviewer_override],
        },
        deep=True,
    )
    revised.items = [preserved_item]
    revised.status = JobStatus.COMPLETE
    next_result = old_result.model_copy(
        update={
            "normalized_lines": [
                old_result.normalized_lines[0].model_copy(
                    update={"description": "Revision N plus one synthetic item"},
                    deep=True,
                )
            ],
            "processed_items": [preserved_item.model_copy(deep=True)],
            "approved_snapshot_handoff": old_result.approved_snapshot_handoff.model_copy(
                update={
                    "approval_id": approval.approval_id,
                    "snapshot_id": approval.snapshot_id,
                    "snapshot_sha256": approval.snapshot_sha256,
                }
            ),
        },
        deep=True,
    )
    repository[revised.job_id] = revised

    second = asyncio.create_task(
        processor.resume_approved_job(
            job.job_id,
            owner_id="owner-1",
            tenant_id="tenant-1",
        )
    )
    await second_started.wait()
    release_first.set()
    with pytest.raises(ApprovedStageResumeBlockedError, match="revision changed"):
        await first

    pending = repository.get_scoped(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )
    assert pending is not None
    assert pending.status is JobStatus.PROCESSING
    assert pending.items[0].origin_override_records == [reviewer_override]
    assert pending.packet_snapshot_ledger is not None
    assert pending.packet_snapshot_ledger.active_approval == approval

    release_second.set()
    completed = await second
    assert completed.status.value == "completed"
    persisted = repository.get_scoped(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )
    assert persisted is not None
    restored = _reload(persisted)
    assert restored.status is JobStatus.COMPLETE
    assert restored.items[0].description == "Revision N plus one synthetic item"
    assert restored.items[0].origin_override_records == [reviewer_override]


def test_complete_and_incomplete_xml_use_the_same_current_draft_authority() -> None:
    """Metadata completeness changes metadata only, never the selected goods."""

    job = _complete_job()
    job.items = [
        ProcessedLineItem(
            line_number=1,
            line_id="decl-line-001",
            source_line_id="invoice-line-001",
            description="Edited synthetic steel bolts",
            taric_code="7318158890",
            quantity=25,
            unit="PCE",
            net_mass="45",
            gross_mass="50",
            package_count="3",
            invoice_value=1250.0,
            customs_value=1500.0,
            currency="EUR",
            origin_country="JP",
            status=ItemStatus.SUCCESS,
        )
    ]
    complete = etree.fromstring(
        build_work_in_progress_bg415a_xml(job, generated_at=NOW).xml_bytes
    )
    job.bg415a_export_state = job.bg415a_export_state.model_copy(update={"lrn": None})
    incomplete = etree.fromstring(
        build_work_in_progress_bg415a_xml(job, generated_at=NOW).xml_bytes
    )

    expected = (
        "1250",
        (("Edited synthetic steel bolts", "731815", "88", "90", "50", "45", "JP"),),
    )
    assert _xml_business_fields(complete) == expected
    assert _xml_business_fields(incomplete) == expected
    assert complete.findtext("DECHEA/Lrn") is not None
    assert incomplete.find("DECHEA/Lrn") is None


class _StrictDutyCapture:
    """Capture only the supported draft-duty service signature."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str | None, date | str | None, object]] = []

    async def get_duty_rate_with_warnings(
        self,
        taric_code: str,
        origin_country: str,
        language: str | None = None,
        reference_date: date | str | None = None,
        condition_evidence: object = None,
    ) -> DutyResult:
        self.calls.append(
            (taric_code, origin_country, language, reference_date, condition_evidence)
        )
        return DutyResult(
            rate=3.0 if reference_date == date(2024, 2, 9) else 7.0,
            source="acceptance-fake",
        )


@pytest.mark.asyncio
async def test_mixed_and_explicit_unknown_origins_preserve_inputs_and_omit_xml() -> None:
    """Packet defaults never replace explicit mixed origins or invent an unknown."""

    job = _complete_job()
    # These source IDs are intentionally independent of the adapter fixture;
    # current items must remain exportable without positional reconciliation.
    job.normalized_declaration_lines = []
    job.items = [
        ProcessedLineItem(
            line_number=1,
            line_id="line-jp",
            description="Synthetic JP goods",
            taric_code="3917219000",
            origin_country="JP",
            origin_country_source="explicit",
            customs_value=100.0,
            invoice_value=50.0,
            currency="EUR",
            status=ItemStatus.SUCCESS,
        ),
        ProcessedLineItem(
            line_number=2,
            line_id="line-de",
            description="Synthetic DE goods",
            taric_code="3901209000",
            origin_country="DE",
            origin_country_source="explicit",
            customs_value=100.0,
            invoice_value=75.0,
            currency="EUR",
            status=ItemStatus.SUCCESS,
        ),
        ProcessedLineItem(
            line_number=3,
            line_id="line-unknown",
            description="Synthetic origin unknown goods",
            taric_code="3902100000",
            origin_country=None,
            origin_country_source="explicit",
            origin_override_records=[
                BatchReviewerOverrideRecord(
                    override_id="acceptance-unknown-origin",
                    field_path="origin_country",
                    old_value="DE",
                    new_value=None,
                    reason="insufficient synthetic origin evidence",
                )
            ],
            customs_value=100.0,
            invoice_value=25.0,
            currency="EUR",
            status=ItemStatus.WARNING,
        ),
    ]
    restored = _reload(job)
    capture = _StrictDutyCapture()
    context = TaricRegulatoryContext(effective_date=date(2024, 2, 9))
    for item in restored.items:
        await refresh_line_duty_from_taric(
            item,
            duty_service=capture,
            language="bg",
            regulatory_context=context,
        )

    assert [(call[0], call[1]) for call in capture.calls] == [
        ("3917219000", "JP"),
        ("3901209000", "DE"),
    ]
    assert restored.items[2].origin_country is None
    assert restored.items[2].duty_rate is None
    root = etree.fromstring(
        build_work_in_progress_bg415a_xml(restored, generated_at=NOW).xml_bytes
    )
    origins = [
        item.findtext("ORIGIN/CountryOfOrigin")
        for item in root.findall("GOODSSHIPMENT/GOODITEM")
    ]
    assert origins == ["JP", "DE", None]

    # The packet-level unknown decision is a typed null, not a pseudo-country,
    # and it makes the existing Continue predicate available for a packet whose
    # only unresolved difference is origin.
    unknown_fixture = build_happy_path_golden_packet()
    unknown_fixture.document_bundle.declaration_facts.countries.origin_country = None
    ledger, command_log = initialize_packet_review_state(
        packet_id="acceptance-packet-origin-unknown",
        owner_id="acceptance-owner",
        bundle=unknown_fixture.document_bundle,
        validation_report=unknown_fixture.validation_report,
        created_at=NOW,
    )
    unknown_job = BatchJob(
        job_id="acceptance-packet-origin-unknown",
        owner_id="acceptance-owner",
        document_bundle=unknown_fixture.document_bundle,
        packet_snapshot_ledger=ledger,
        packet_review_command_log=command_log,
    )
    assert apply_explicit_unknown_origin(unknown_job, actor_id="reviewer-acceptance")
    unknown_reloaded = _reload(unknown_job)
    assert unknown_reloaded.packet_snapshot_ledger is not None
    assert unknown_reloaded.packet_snapshot_ledger.current_snapshot.origin_unknown_decision is not None
    assert flow_visible_diffs_resolved(unknown_reloaded) is True


@pytest.mark.asyncio
async def test_excluded_evidence_reloads_as_inactive_then_reincludes_and_refreshes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Excluded evidence is retained for audit but absent from active inputs."""

    from tests.test_flow_document_inclusion import _bundle, _job

    job = _job(_bundle())
    assert job.packet_snapshot_ledger is not None
    assert job.packet_review_command_log is not None
    captured_alternatives: list[tuple[str, ...]] = []
    original_normalize = pipeline_module.normalize_declaration_lines

    def capture_normalization(facts: object, **kwargs: object):
        captured_alternatives.append(
            tuple(str(fact.value) for fact in getattr(facts, "alternatives"))
        )
        return original_normalize(facts, **kwargs)

    monkeypatch.setattr(pipeline_module, "normalize_declaration_lines", capture_normalization)
    await BatchDecisionPipeline().run(job=job, document_bundle=job.document_bundle)
    assert captured_alternatives == [("CN",)]

    assert append_packet_review_command(
        job,
        actor_id="reviewer-acceptance",
        expected_revision=job.packet_review_command_log.revision,
        command_type=ReviewCommandType.CONFIRM_DOCUMENT,
        target_id="support-1",
        field_key="document.role",
        after_value="ignore",
        reason="synthetic conflicting evidence excluded",
        idempotency_key="acceptance:ignore-support-1",
    )
    ignored = _reload(job)
    assert ignored.packet_snapshot_ledger is not None
    effective = project_reviewed_packet(
        ignored.document_bundle,
        ignored.packet_snapshot_ledger.current_snapshot,
    )
    assert [document.document_id for document in effective.documents] == ["invoice-1"]
    assert ignored.document_bundle is not None and len(ignored.document_bundle.documents) == 2
    assert ignored.packet_snapshot_ledger.current_snapshot.revision == 1
    await BatchDecisionPipeline().run(job=ignored, document_bundle=ignored.document_bundle)
    assert captured_alternatives == [("CN",), ()]

    assert ignored.packet_review_command_log is not None
    assert append_packet_review_command(
        ignored,
        actor_id="reviewer-acceptance",
        expected_revision=ignored.packet_review_command_log.revision,
        command_type=ReviewCommandType.CONFIRM_DOCUMENT,
        target_id="support-1",
        field_key="document.role",
        after_value="support",
        reason="synthetic evidence restored for revalidation",
        idempotency_key="acceptance:support-support-1",
    )
    reintroduced = _reload(ignored)
    assert reintroduced.packet_snapshot_ledger is not None
    assert reintroduced.packet_snapshot_ledger.current_snapshot.revision == 2
    effective = project_reviewed_packet(
        reintroduced.document_bundle,
        reintroduced.packet_snapshot_ledger.current_snapshot,
    )
    assert [document.document_id for document in effective.documents] == [
        "invoice-1",
        "support-1",
    ]
    await BatchDecisionPipeline().run(
        job=reintroduced,
        document_bundle=reintroduced.document_bundle,
    )
    assert captured_alternatives == [("CN",), (), ("CN",)]


@pytest.mark.asyncio
async def test_duty_refresh_uses_context_and_rejects_late_responses() -> None:
    """Date/evidence reach the strict service and stale answers lose to overrides."""

    item = ProcessedLineItem(
        line_number=1,
        line_id="acceptance-duty-line",
        description="Synthetic duty item",
        taric_code="3917219000",
        origin_country="DE",
        customs_value=100.0,
        currency="EUR",
        status=ItemStatus.SUCCESS,
    )
    evidence = {"synthetic-condition": True}
    capture = _StrictDutyCapture()
    first_context = TaricRegulatoryContext(effective_date=date(2024, 2, 9))
    await refresh_line_duty_from_taric(
        item,
        duty_service=capture,
        language="bg",
        regulatory_context=first_context,
        condition_evidence=evidence,
    )
    second_context = TaricRegulatoryContext(effective_date=date(2025, 1, 1))
    await refresh_line_duty_from_taric(
        item,
        duty_service=capture,
        language="bg",
        regulatory_context=second_context,
        condition_evidence=evidence,
    )
    assert [(call[2], call[3], call[4]) for call in capture.calls] == [
        ("bg", date(2024, 2, 9), evidence),
        ("bg", date(2025, 1, 1), evidence),
    ]
    # A dated lookup without declaration applicability inputs is a candidate,
    # not an approved duty rate. Keep this guard while checking stale replies.
    assert item.candidate_duty_rate == 7.0
    assert item.duty_rate is None
    assert item.duty_amount is None
    assert item.duty_treatment_review_required

    started = asyncio.Event()
    release = asyncio.Event()

    class DelayedDuty:
        async def get_duty_rate_with_warnings(
            self,
            taric_code: str,
            origin_country: str,
            language: str | None = None,
            reference_date: date | str | None = None,
            condition_evidence: object = None,
        ) -> DutyResult:
            _ = taric_code, origin_country, language, reference_date, condition_evidence
            started.set()
            await release.wait()
            return DutyResult(rate=2.5, source="acceptance-delayed")

    waiting = asyncio.create_task(
        refresh_line_duty_from_taric(
            item,
            duty_service=DelayedDuty(),
            regulatory_context=second_context,
            condition_evidence=evidence,
        )
    )
    await started.wait()
    item.taric_code = "3901209000"
    apply_manual_duty_percent(item, 8.0)
    release.set()
    await waiting
    assert item.taric_code == "3901209000"
    assert item.duty_rate == 8.0
    assert item.duty_rate_override == 8.0
