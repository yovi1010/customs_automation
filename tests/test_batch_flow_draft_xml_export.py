"""Draft-screen XML/Excel export: best-effort BG415A, no snapshot gate."""

from __future__ import annotations

import os
from datetime import UTC, datetime

import pytest
from lxml import etree
from starlette.testclient import TestClient

from tests.batch_session_scope import bind_job_to_client

os.environ.setdefault("CUSTOMS_USE_MOCK_LLM", "true")
os.environ.setdefault("OPENAI_API_KEY", "test-key")

from customs_assistant.batch.document_intelligence.review_commands import ReviewedGoodsRow
from customs_assistant.batch.document_intelligence.snapshots import (
    PacketSnapshotLedger,
    ReviewedPacketSnapshot,
)
from customs_assistant.batch.models import (
    BatchJob,
    BatchReviewerOverrideRecord,
    ItemStatus,
    JobStatus,
    ProcessedLineItem,
)
from customs_assistant.misv.bg415a.wip_export import (
    WorkInProgressBg415AExportError,
    build_work_in_progress_bg415a_xml,
)
from tests.misv.test_bg415a_job_adapter import _complete_job

GENERATED_AT = datetime(2026, 9, 8, 12, 0, tzinfo=UTC)


def test_wip_xml_omits_empty_lrn_tin_and_lodging_office() -> None:
    """Incomplete draft state still serializes classified goods without fake IDs."""

    export = build_work_in_progress_bg415a_xml(
        _incomplete_job("wip-xml-unit"),
        generated_at=GENERATED_AT,
    )
    root = etree.fromstring(export.xml_bytes)

    assert export.xml_bytes.startswith(b"<?xml")
    assert root.tag == "BG415A"
    assert root.findtext("MessageType") == "BG415A"
    assert root.find("DECHEA/Lrn") is None
    assert root.find("DECLARANT") is None
    assert root.find("LODGINGOFFICE") is None
    item = root.find("./GOODSSHIPMENT/GOODITEM")
    assert item is not None
    assert item.findtext("Commodity/descriptionOfGoods") == "S-PVC resin grade K-67"
    assert item.findtext("Commodity/CommodityCode/harmonizedSystemSubheadingCode") == "390410"
    assert item.findtext("Commodity/CommodityCode/combinedNomenclatureCode") == "00"
    assert item.findtext("Commodity/CommodityCode/taricCode") == "25"
    assert item.findtext("ORIGIN/CountryOfOrigin") == "TR"


def test_wip_xml_requires_draft_lines() -> None:
    """Jobs without goods lines cannot emit an empty declaration body."""

    job = BatchJob(job_id="wip-xml-empty", status=JobStatus.COMPLETE)
    with pytest.raises(WorkInProgressBg415AExportError, match="no draft lines"):
        build_work_in_progress_bg415a_xml(job)


def test_draft_xml_route_returns_incomplete_bg415a(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /batch/flow/{job}/export/xml returns unsigned BG415A without snapshot_id."""

    import app.main as app_main
    from customs_assistant.batch.processor import BatchProcessor
    from customs_assistant.core.config import get_config, set_config

    previous = get_config()
    set_config(previous.model_copy(update={"feature_xml_export": False}))
    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    job = _incomplete_job("draft-xml-route")

    try:
        with TestClient(app_main.app) as client:
            job = bind_job_to_client(client, job)
            processor.jobs[job.job_id] = job
            response = client.get(f"/batch/flow/{job.job_id}/export/xml")
            snapshot = client.get(f"/batch/export/{job.job_id}/xml")
            excel = client.get(f"/batch/export/{job.job_id}/excel")
    finally:
        set_config(previous)

    assert response.status_code == 200
    assert "application/xml" in response.headers["content-type"]
    assert response.headers["x-bg415a-draft-only"] == "true"
    assert response.headers["x-bg415a-incomplete"] == "true"
    assert response.content.startswith(b"<?xml")
    assert b"BG415A" in response.content
    assert b"390410" in response.content
    assert b"<Lrn>" not in response.content
    assert snapshot.status_code == 404
    assert excel.status_code == 200
    assert excel.headers["content-type"] == (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert job.packet_snapshot_ledger is None
    assert job.packet_review_command_log is None


def test_official_xml_route_still_requires_snapshot_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The snapshot export path stays gated when the feature flag is on."""

    import app.main as app_main
    from customs_assistant.batch.processor import BatchProcessor
    from customs_assistant.core.config import get_config, set_config

    previous = get_config()
    set_config(previous.model_copy(update={"feature_xml_export": True}))
    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    job = _incomplete_job("draft-xml-snapshot-gate")

    try:
        with TestClient(app_main.app) as client:
            job = bind_job_to_client(client, job)
            processor.jobs[job.job_id] = job
            response = client.get(f"/batch/export/{job.job_id}/xml")
    finally:
        set_config(previous)

    assert response.status_code == 409
    assert "approved declaration snapshot_id is required" in response.text


def test_wip_xml_uses_current_draft_goods_in_mapped_and_fallback_paths() -> None:
    """Metadata completeness must not choose between stale and edited goods."""

    job = _complete_job()
    job.items = [
        ProcessedLineItem(
            line_number=1,
            line_id="decl-line-001",
            source_line_id="invoice-line-001",
            description="Synthetic steel bolts",
            taric_code="7318158890",
            quantity=25,
            unit="PCE",
            net_mass="45.0",
            gross_mass="50.0",
            package_count="3",
            invoice_value=1250.00,
            customs_value=1500.00,
            currency="EUR",
            origin_country="JP",
            status=ItemStatus.SUCCESS,
        )
    ]

    complete = etree.fromstring(
        build_work_in_progress_bg415a_xml(job, generated_at=GENERATED_AT).xml_bytes
    )
    job.bg415a_export_state = job.bg415a_export_state.model_copy(update={"lrn": None})
    incomplete = etree.fromstring(
        build_work_in_progress_bg415a_xml(job, generated_at=GENERATED_AT).xml_bytes
    )

    assert _xml_goods_fields(complete) == _xml_goods_fields(incomplete) == {
        "description": "Synthetic steel bolts",
        "hs6": "731815",
        "cn2": "88",
        "taric2": "90",
        "gross_mass": "50",
        "net_mass": "45",
        "origin": "JP",
    }
    assert complete.findtext("DECHEA/TotalAmountInvoiced") == "1250"
    assert incomplete.findtext("DECHEA/TotalAmountInvoiced") == "1250"


def test_wip_xml_current_items_define_order_and_exclude_stale_normalized_rows() -> None:
    """Current Draft membership keeps normalized metadata but not stale goods."""

    job = _complete_job()
    second = job.normalized_declaration_lines[0].model_copy(
        update={
            "line_id": "decl-line-002",
            "source_line_id": "invoice-line-002",
            "description": "Synthetic retaining nut",
            "hs_code": "7318169990",
            "package_type": "BX",
            "origin_country": "CN",
        },
        deep=True,
    )
    stale = job.normalized_declaration_lines[0].model_copy(
        update={
            "line_id": "decl-line-stale",
            "source_line_id": "invoice-line-stale",
            "description": "Stale normalized washer",
            "hs_code": "7318220000",
        },
        deep=True,
    )
    job.normalized_declaration_lines.extend((second, stale))
    job.items = [
        ProcessedLineItem(
            line_number=2,
            line_id="decl-line-002",
            source_line_id="invoice-line-002",
            description="Current retaining nut",
            taric_code="7318169990",
            quantity=5,
            unit="PCE",
            net_mass="20",
            gross_mass="25",
            package_count="1",
            invoice_value=200.00,
            currency="EUR",
            origin_country="CN",
            status=ItemStatus.SUCCESS,
        ),
        ProcessedLineItem(
            line_number=1,
            line_id="decl-line-001",
            source_line_id="invoice-line-001",
            description="Current steel bolt",
            taric_code="7318158890",
            quantity=25,
            unit="PCE",
            net_mass="45",
            gross_mass="50",
            package_count="3",
            invoice_value=1250.00,
            currency="EUR",
            origin_country="JP",
            status=ItemStatus.SUCCESS,
        ),
    ]

    complete = etree.fromstring(
        build_work_in_progress_bg415a_xml(job, generated_at=GENERATED_AT).xml_bytes
    )
    job.bg415a_export_state = job.bg415a_export_state.model_copy(update={"lrn": None})
    incomplete = etree.fromstring(
        build_work_in_progress_bg415a_xml(job, generated_at=GENERATED_AT).xml_bytes
    )

    for root in (complete, incomplete):
        items = root.findall("GOODSSHIPMENT/GOODITEM")
        assert [item.findtext("Commodity/descriptionOfGoods") for item in items] == [
            "Current retaining nut",
            "Current steel bolt",
        ]
        assert [item.findtext("PACKAGING/TypeOfPackages") for item in items] == ["BX", "CT"]
        assert root.findtext("DECHEA/TotalNumberOfItems") == "2"
        assert b"Stale normalized washer" not in etree.tostring(root)


def test_wip_xml_honors_explicit_unknown_origin_and_reviewed_mass_clear() -> None:
    """An explicit unknown/clear must not restore normalized source values."""

    job = _complete_job()
    item = ProcessedLineItem(
        line_number=1,
        line_id="decl-line-001",
        source_line_id="invoice-line-001",
        description="Synthetic pump component",
        taric_code="8413910090",
        invoice_value=1250.00,
        currency="EUR",
        origin_country=None,
        origin_country_source="explicit",
        origin_override_records=[
            BatchReviewerOverrideRecord(
                override_id="origin-cleared",
                field_path="origin_country",
                old_value="TR",
                new_value=None,
                scope="item",
                reviewer_identity="reviewer",
                reason="explicit unknown synthetic origin",
            )
        ],
        status=ItemStatus.SUCCESS,
    )
    job.items = [item]
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="wip-explicit-clear",
        packet_id=job.job_id,
        owner_id=job.owner_id,
        revision=0,
        base_artifact_hashes={"synthetic": "a" * 64},
        command_log_position=0,
        reviewed_values={},
        reviewed_rows=(
            ReviewedGoodsRow(
                line_id="invoice-line-001",
                description="Synthetic pump component",
                cleared_fields=("gross_mass",),
            ),
        ),
        actor_id="reviewer",
        created_at=GENERATED_AT,
    )
    job.packet_snapshot_ledger = PacketSnapshotLedger.empty(
        packet_id=job.job_id,
        owner_id=job.owner_id,
    ).add_snapshot(snapshot)

    complete = etree.fromstring(
        build_work_in_progress_bg415a_xml(job, generated_at=GENERATED_AT).xml_bytes
    )
    job.bg415a_export_state = job.bg415a_export_state.model_copy(update={"lrn": None})
    incomplete = etree.fromstring(
        build_work_in_progress_bg415a_xml(job, generated_at=GENERATED_AT).xml_bytes
    )

    for root in (complete, incomplete):
        assert root.find("GOODSSHIPMENT/GOODITEM/ORIGIN") is None
        assert root.find("GOODSSHIPMENT/GOODITEM/Commodity/GOODSMEASURE/GrossMassKg") is None
    assert job.normalized_declaration_lines[0].origin_country == "TR"
    assert job.normalized_declaration_lines[0].gross_mass == "100.0"


def test_wip_xml_keeps_invoice_amount_separate_from_customs_value_in_both_branches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Draft totals use reviewed invoice values with or without complete setup."""

    import customs_assistant.misv.bg415a.wip_export as wip_export

    fallback_job = _invoice_job(
        "invoice-customs-fallback",
        invoice_value=1250.25,
        customs_value=1500.00,
        currency="EUR",
    )
    fallback_root = etree.fromstring(
        build_work_in_progress_bg415a_xml(
            fallback_job,
            generated_at=GENERATED_AT,
        ).xml_bytes
    )

    assert fallback_root.findtext("DECHEA/TotalAmountInvoiced") == "1250.25"

    fallback_job.items[0].customs_value = 1900.00
    changed_customs_root = etree.fromstring(
        build_work_in_progress_bg415a_xml(
            fallback_job,
            generated_at=GENERATED_AT,
        ).xml_bytes
    )
    assert changed_customs_root.findtext("DECHEA/TotalAmountInvoiced") == "1250.25"

    mapped_job = _complete_job()
    mapped_job.items = [
        ProcessedLineItem(
            line_number=1,
            line_id="decl-line-001",
            description="Synthetic pump component",
            invoice_value=1250.25,
            customs_value=1500.00,
            currency="EUR",
            status=ItemStatus.SUCCESS,
        )
    ]

    def _fallback_must_not_run(*_args: object, **_kwargs: object) -> bytes:
        raise AssertionError("complete setup must use the mapped XML branch")

    monkeypatch.setattr(wip_export, "_serialize_from_job", _fallback_must_not_run)
    mapped_root = etree.fromstring(
        build_work_in_progress_bg415a_xml(
            mapped_job,
            generated_at=GENERATED_AT,
        ).xml_bytes
    )

    assert mapped_root.findtext("DECHEA/TotalAmountInvoiced") == "1250.25"


def test_wip_xml_aggregates_only_complete_common_currency_invoice_values() -> None:
    """A draft omits unsupported aggregates but preserves each known line."""

    complete_job = _invoice_job(
        "invoice-total-complete",
        invoice_value=100.10,
        customs_value=140.00,
        currency="EUR",
        extra_items=(
            _invoice_item(
                line_number=2,
                invoice_value=200.20,
                customs_value=300.00,
                currency="EUR",
            ),
        ),
    )
    complete_root = etree.fromstring(
        build_work_in_progress_bg415a_xml(
            complete_job,
            generated_at=GENERATED_AT,
        ).xml_bytes
    )
    assert complete_root.findtext("DECHEA/TotalAmountInvoiced") == "300.3"

    zero_job = _invoice_job(
        "invoice-total-zero",
        invoice_value=0.0,
        customs_value=900.00,
        currency="EUR",
    )
    zero_root = etree.fromstring(
        build_work_in_progress_bg415a_xml(
            zero_job,
            generated_at=GENERATED_AT,
        ).xml_bytes
    )
    assert zero_root.findtext("DECHEA/TotalAmountInvoiced") == "0"

    missing_job = _invoice_job(
        "invoice-total-missing",
        invoice_value=100.10,
        customs_value=140.00,
        currency="EUR",
        extra_items=(
            _invoice_item(
                line_number=2,
                invoice_value=None,
                customs_value=300.00,
                currency="EUR",
            ),
        ),
    )
    missing_root = etree.fromstring(
        build_work_in_progress_bg415a_xml(
            missing_job,
            generated_at=GENERATED_AT,
        ).xml_bytes
    )
    assert missing_root.find("DECHEA/TotalAmountInvoiced") is None
    assert len(missing_root.findall("GOODSSHIPMENT/GOODITEM")) == 2

    mixed_job = _complete_job()
    mixed_job.normalized_declaration_lines.append(
        mixed_job.normalized_declaration_lines[0].model_copy(
            update={
                "line_id": "decl-line-002",
                "source_line_id": "invoice-line-002",
                "value": "200.20",
                "currency": "USD",
            }
        )
    )
    mixed_root = etree.fromstring(
        build_work_in_progress_bg415a_xml(
            mixed_job,
            generated_at=GENERATED_AT,
        ).xml_bytes
    )
    assert mixed_root.find("DECHEA/TotalAmountInvoiced") is None
    assert len(mixed_root.findall("GOODSSHIPMENT/GOODITEM")) == 2


def _incomplete_job(job_id: str) -> BatchJob:
    """Return a draft job missing LRN, lodging office, and declarant TIN."""

    return BatchJob(
        job_id=job_id,
        status=JobStatus.COMPLETE,
        items=[
            ProcessedLineItem(
                line_number=1,
                line_id="line-001",
                description="S-PVC resin grade K-67",
                taric_code="3904100025",
                origin_country="TR",
                customs_value=22975.0,
                currency="EUR",
                status=ItemStatus.SUCCESS,
            )
        ],
    )


def _invoice_job(
    job_id: str,
    *,
    invoice_value: float | None,
    customs_value: float | None,
    currency: str,
    extra_items: tuple[ProcessedLineItem, ...] = (),
) -> BatchJob:
    """Return a synthetic incomplete draft with explicit invoice/customs values."""

    return BatchJob(
        job_id=job_id,
        status=JobStatus.COMPLETE,
        items=[
            _invoice_item(
                line_number=1,
                invoice_value=invoice_value,
                customs_value=customs_value,
                currency=currency,
            ),
            *extra_items,
        ],
    )


def _invoice_item(
    *,
    line_number: int,
    invoice_value: float | None,
    customs_value: float | None,
    currency: str,
) -> ProcessedLineItem:
    """Return a minimal synthetic processed item for invoice-total regression tests."""

    return ProcessedLineItem(
        line_number=line_number,
        line_id=f"invoice-line-{line_number:03d}",
        description=f"Synthetic invoice item {line_number}",
        invoice_value=invoice_value,
        customs_value=customs_value,
        currency=currency,
        status=ItemStatus.SUCCESS,
    )


def _xml_goods_fields(root: etree._Element) -> dict[str, str | None]:
    """Return the export-relevant parsed fields from the only synthetic item."""

    item = root.find("GOODSSHIPMENT/GOODITEM")
    assert item is not None
    return {
        "description": item.findtext("Commodity/descriptionOfGoods"),
        "hs6": item.findtext("Commodity/CommodityCode/harmonizedSystemSubheadingCode"),
        "cn2": item.findtext("Commodity/CommodityCode/combinedNomenclatureCode"),
        "taric2": item.findtext("Commodity/CommodityCode/taricCode"),
        "gross_mass": item.findtext("Commodity/GOODSMEASURE/GrossMassKg"),
        "net_mass": item.findtext("Commodity/GOODSMEASURE/NetMassKg"),
        "origin": item.findtext("ORIGIN/CountryOfOrigin"),
    }
