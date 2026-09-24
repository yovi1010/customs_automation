"""Explicit packet-origin unknown continuation regressions."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from lxml import etree

from app.i18n import t
from customs_assistant.batch.document_intelligence.packet_comparison import (
    ComparisonFieldStatus,
    PacketComparisonField,
    PacketComparisonMatrix,
)
from customs_assistant.batch.document_intelligence.review_commands import ReviewCommandType
from customs_assistant.batch.document_intelligence.review_state import (
    initialize_packet_review_state,
)
from customs_assistant.batch.document_intelligence.snapshots import (
    OriginUnknownDecision,
    ReviewedPacketSnapshot,
)
from customs_assistant.batch.models import (
    BatchJob,
    BatchReviewerOverrideRecord,
    ItemStatus,
    JobStatus,
    ProcessedLineItem,
)
from customs_assistant.misv.bg415a.wip_export import build_work_in_progress_bg415a_xml
from tests.batch_session_scope import bind_job_to_client
from tests.fixtures.golden_packet_fixtures import build_happy_path_golden_packet


def _missing_origin_bundle() -> object:
    """Return a synthetic packet whose packet origin is genuinely absent."""

    bundle = build_happy_path_golden_packet().document_bundle.model_copy(deep=True)
    bundle.declaration_facts.countries.origin_country = None
    return bundle


def test_origin_unknown_action_persists_without_country_or_duty_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A reviewer can continue honestly while known line origins stay intact."""

    import app.main as app_main
    from app.pages.batch_flow import routes as flow_routes
    from starlette.testclient import TestClient

    from customs_assistant.batch.processor import BatchProcessor

    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    monkeypatch.setattr(
        processor,
        "schedule_approved_job_resume",
        lambda *_args, **_kwargs: None,
    )

    async def fail_if_duty_looked_up(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("unknown origin must not make a TARIC duty lookup")

    monkeypatch.setattr(flow_routes, "refresh_line_duty_from_taric", fail_if_duty_looked_up)
    bundle = _missing_origin_bundle()
    job = BatchJob(
        job_id="flow-origin-unknown",
        owner_id="temporary-owner",
        status=JobStatus.COMPLETE,
        document_bundle=bundle,
        items=[
            ProcessedLineItem(
                line_number=1,
                line_id="decl-line-001",
                source_line_id="goods-001",
                description="Synthetic known-origin line",
                taric_code="3901209000",
                origin_country="JP",
                origin_country_source="explicit",
                origin_override_records=[
                    BatchReviewerOverrideRecord(
                        override_id="origin-jp",
                        field_path="origin_country",
                        old_value=None,
                        new_value="JP",
                        scope="item",
                        reviewer_identity="reviewer",
                        reason="flow_draft_manual_override",
                    )
                ],
                customs_value=100.0,
                currency="EUR",
                status=ItemStatus.SUCCESS,
            ),
            ProcessedLineItem(
                line_number=2,
                line_id="decl-line-002",
                source_line_id="goods-002",
                description="Synthetic inherited-origin line",
                taric_code="3902100000",
                origin_country="DE",
                origin_country_source="packet_default",
                customs_value=100.0,
                currency="EUR",
                status=ItemStatus.SUCCESS,
            ),
        ],
    )

    with TestClient(app_main.app) as client:
        job = bind_job_to_client(client, job)
        ledger, command_log = initialize_packet_review_state(
            packet_id=job.job_id,
            owner_id=job.owner_id,
            bundle=bundle,
        )
        job.packet_snapshot_ledger = ledger
        job.packet_review_command_log = command_log
        processor.jobs[job.job_id] = job

        unknown = client.post(
            f"/batch/flow/{job.job_id}/diffs/origin/unknown",
            headers={"HX-Request": "true"},
        )
        stored = processor.get_job(
            job.job_id, owner_id=job.owner_id, tenant_id="default"
        )
        assert stored is not None
        proceed = client.post(
            f"/batch/flow/{job.job_id}/proceed",
            data={"mode": "resolve", "expected_revision": str(stored.packet_review_command_log.revision)},
            headers={"HX-Request": "true"},
        )
        stored = processor.get_job(
            job.job_id, owner_id=job.owner_id, tenant_id="default"
        )

    assert unknown.status_code == 200
    assert 'id="flow-diffs-footer"' in unknown.text
    assert t("flow.diffs_origin_unknown_saved", lang="bg") in unknown.text
    assert stored is not None
    decision = stored.packet_snapshot_ledger.current_snapshot.origin_unknown_decision
    assert decision is not None
    assert decision.field_key == "country.origin_country"
    assert decision.scope == "packet_default"
    assert decision.reason == "flow_origin_insufficient_evidence"
    assert "country.origin_country" not in stored.packet_snapshot_ledger.current_snapshot.reviewed_values
    reloaded = ReviewedPacketSnapshot.model_validate_json(
        stored.packet_snapshot_ledger.current_snapshot.model_dump_json()
    )
    assert reloaded.origin_unknown_decision == decision
    assert any(
        command.command_type is ReviewCommandType.MARK_ORIGIN_UNKNOWN
        for command in stored.packet_review_command_log.commands
    )
    assert stored.items[0].origin_country == "JP"
    assert stored.items[1].origin_country is None
    assert proceed.status_code == 200
    assert t("flow.draft_origin_unknown", lang="bg") in proceed.text

    root = etree.fromstring(
        build_work_in_progress_bg415a_xml(
            stored,
            generated_at=datetime(2026, 9, 9, 12, 0, tzinfo=UTC),
        ).xml_bytes
    )
    goods = root.findall("GOODSSHIPMENT/GOODITEM")
    assert goods[0].findtext("ORIGIN/CountryOfOrigin") == "JP"
    assert goods[1].find("ORIGIN") is None


def test_unknown_origin_does_not_resolve_an_unrelated_difference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The origin-only action must not become a universal Continue bypass."""

    import app.main  # noqa: F401 - registers the batch-flow route package first.
    from app.routes.batch_flow_resolution import flow_visible_diffs_resolved

    from customs_assistant.batch.document_intelligence.packet_comparison import ComparisonSourceValue, ComparisonValueOption

    matrix = PacketComparisonMatrix(
        fields=[
            PacketComparisonField(
                field_key="country.origin_country",
                label_en="Country of origin",
                label_bg="Държава на произход",
                status=ComparisonFieldStatus.MISSING,
                required=True,
            ),
            PacketComparisonField(
                field_key="invoice.total_amount",
                label_en="Invoice total",
                label_bg="Обща сума",
                status=ComparisonFieldStatus.MISMATCH,
                sources=[ComparisonSourceValue(source_document="invoice.pdf", value_text="100"),
                         ComparisonSourceValue(source_document="supporting.pdf", value_text="120")],
                options=[ComparisonValueOption(option_id="a", value_text="100", source_documents=["invoice.pdf"]),
                         ComparisonValueOption(option_id="b", value_text="120", source_documents=["supporting.pdf"])],
                required=True,
            ),
        ]
    )
    job = SimpleNamespace(
        packet_snapshot_ledger=SimpleNamespace(
            snapshots=(object(),),
            current_snapshot=SimpleNamespace(
                origin_unknown_decision=OriginUnknownDecision(
                    actor_id="reviewer",
                    reason="flow_origin_insufficient_evidence",
                    command_id="review:unknown-origin",
                )
            ),
        )
    )
    monkeypatch.setattr(
        "app.routes.batch_flow_resolution.comparison_matrix_for_job",
        lambda _job: matrix,
    )

    assert flow_visible_diffs_resolved(job) is False
