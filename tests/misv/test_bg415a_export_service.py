from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from starlette.testclient import TestClient

from tests.batch_session_scope import bind_job_to_client

os.environ.setdefault("CUSTOMS_USE_MOCK_LLM", "true")
os.environ.setdefault("OPENAI_API_KEY", "test-key")

from customs_assistant.batch.declaration_lines import (
    DeclarationDocumentReference,
    NormalizedDeclarationLine,
)
from customs_assistant.batch.models import BatchJob, JobStatus
from customs_assistant.misv.bg415a.export_service import (
    BG415A_DRAFT_WARNING,
    Bg415AExportStatus,
    build_bg415a_draft_export,
    check_bg415a_draft_export_readiness,
)
from customs_assistant.misv.bg415a.mapper import (
    Bg415ADocumentMapping,
    Bg415AMappingContext,
    Bg415AProcedureMapping,
)
from customs_assistant.misv.bg415a.models import (
    Bg415ADeliveryTerms,
    Bg415ADocumentGroupType,
)
from customs_assistant.misv.bg415a.readiness import Bg415AReadinessStatus

if TYPE_CHECKING:
    from collections.abc import Iterator


FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "bg415a"
BATCH_ID = "syn-bg415a-batch-001"
LRN = "SYN-BG415A-LRN-001"
GENERATED_AT = datetime(2026, 6, 20, 9, 45, 30, tzinfo=UTC)


def test_bg415a_export_service_blocks_missing_metadata() -> None:
    """Missing BG415A metadata should block readiness and XML download."""

    readiness_check = check_bg415a_draft_export_readiness(
        batch_id=BATCH_ID,
        lines=_synthetic_lines(),
        metadata_profile_data=None,
        mapping_context=_synthetic_context(),
        generated_at=GENERATED_AT,
    )
    result = build_bg415a_draft_export(
        batch_id=BATCH_ID,
        lines=_synthetic_lines(),
        metadata_profile_data=None,
        mapping_context=_synthetic_context(),
        acknowledge_review=True,
        generated_at=GENERATED_AT,
    )

    assert readiness_check.readiness.status == Bg415AReadinessStatus.BLOCKED
    assert result.status == Bg415AExportStatus.BLOCKED
    assert result.status_code == 409
    assert result.xml_bytes is None
    assert result.filename is None
    assert result.readiness.blocking_issues
    assert "bg415a_metadata_missing_sender" in result.audit_metadata.model_dump_json()


def test_bg415a_export_service_requires_ack_for_needs_review() -> None:
    """Review-only readiness must not download XML without explicit acknowledgement."""

    result = build_bg415a_draft_export(
        batch_id=BATCH_ID,
        lines=_synthetic_lines(),
        metadata_profile_data=_load_fixture("synthetic_metadata.json"),
        mapping_context=_synthetic_context(),
        acknowledge_review=False,
        generated_at=GENERATED_AT,
    )

    assert result.status == Bg415AExportStatus.NEEDS_REVIEW
    assert result.status_code == 409
    assert result.readiness.status == Bg415AReadinessStatus.NEEDS_REVIEW
    assert result.readiness.requires_acknowledgement is True
    assert result.xml_bytes is None
    assert result.audit_metadata.acknowledgement_required is True
    assert result.audit_metadata.acknowledgement_recorded is False


def test_bg415a_export_service_returns_xml_for_ready_fixture() -> None:
    """The complete synthetic fixture can generate unsigned draft XML after acknowledgement."""

    result = build_bg415a_draft_export(
        batch_id=BATCH_ID,
        lines=_synthetic_lines(),
        metadata_profile_data=_load_fixture("synthetic_metadata.json"),
        mapping_context=_synthetic_context(),
        acknowledge_review=True,
        generated_at=GENERATED_AT,
    )

    assert result.status == Bg415AExportStatus.NEEDS_REVIEW
    assert result.status_code == 200
    assert result.content_type == "application/xml"
    assert result.xml_bytes is not None
    assert result.xml_bytes.startswith(b"<?xml")
    assert b"<BG415A>" in result.xml_bytes
    assert result.xsd_validation is not None
    assert result.xsd_validation.valid is True
    assert result.audit_metadata.readiness.status == Bg415AReadinessStatus.NEEDS_REVIEW


def test_bg415a_export_route_uses_application_xml(
    bg415a_route_client: tuple[TestClient, object],
) -> None:
    """The app XML export route should return application/xml for downloadable drafts."""

    client, batch_processor = bg415a_route_client
    job = BatchJob(
        job_id=BATCH_ID,
        status=JobStatus.COMPLETE,
        normalized_declaration_lines=_synthetic_lines(),
    )
    _store_job(client, batch_processor, job)

    response = client.get(f"/batch/export/{job.job_id}/xml?acknowledge_review=true")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/xml"
    assert response.content.startswith(b"<?xml")
    assert b"<BG415A>" in response.content


def test_bg415a_export_filename_contains_batch_id_and_lrn() -> None:
    """Generated filenames should preserve batch scope, LRN, and review status."""

    result = build_bg415a_draft_export(
        batch_id=BATCH_ID,
        lines=_synthetic_lines(),
        metadata_profile_data=_load_fixture("synthetic_metadata.json"),
        mapping_context=_synthetic_context(),
        acknowledge_review=True,
        generated_at=GENERATED_AT,
    )

    assert result.filename is not None
    assert result.filename.startswith(f"BG415A_DRAFT_{BATCH_ID}_{LRN}_NEEDS_REVIEW_")
    assert result.filename.endswith("20260620094530.xml")


def test_bg415a_export_records_draft_warning() -> None:
    """Audit metadata must record the draft-only warning for operator review."""

    result = build_bg415a_draft_export(
        batch_id=BATCH_ID,
        lines=_synthetic_lines(),
        metadata_profile_data=_load_fixture("synthetic_metadata.json"),
        mapping_context=_synthetic_context(),
        acknowledge_review=True,
        generated_at=GENERATED_AT,
    )

    audit_json = result.audit_metadata.model_dump_json()
    assert result.audit_metadata.draft_warning == BG415A_DRAFT_WARNING
    assert "not been submitted to MISV" in audit_json
    assert "not a customs acceptance or legal clearance decision" in audit_json
    assert result.audit_metadata.can_submit is False


@pytest.fixture()
def bg415a_route_client(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, object]]:
    """Return the FastHTML app client with BG415A fixture adapters enabled."""

    from customs_assistant.core.config import get_config, set_config

    previous_config = get_config()
    set_config(previous_config.model_copy(update={"feature_xml_export": True}))

    import app.main as app_main

    monkeypatch.setattr(
        app_main,
        "_bg415a_metadata_profile_payload_for_job",
        lambda _job: _load_fixture("synthetic_metadata.json"),
        raising=False,
    )
    monkeypatch.setattr(
        app_main,
        "_bg415a_mapping_context_for_job",
        lambda _job: _synthetic_context(),
        raising=False,
    )

    app_main.batch_processor.clear_jobs()
    with TestClient(app_main.app) as client:
        yield client, app_main.batch_processor
    app_main.batch_processor.clear_jobs()
    set_config(previous_config)


def _synthetic_context() -> Bg415AMappingContext:
    batch = _load_fixture("synthetic_batch.json")
    goods_shipment = _require_dict(batch["goods_shipment"])
    items = _require_list(goods_shipment["goods_items"])
    delivery_terms = _require_dict(batch["delivery_terms"])
    procedures = {
        str(item["line_id"]): Bg415AProcedureMapping(
            requested_procedure=str(_require_dict(item["procedure"])["requested"]),
            previous_procedure=str(_require_dict(item["procedure"])["previous"]),
            additional_procedures=tuple(
                str(code) for code in _require_list(_require_dict(item["procedure"])["additional"])
            ),
            source_references=(f"fixture:synthetic_batch.json#goods_item.{item['line_id']}.procedure",),
        )
        for item in map(_require_dict, items)
    }
    return Bg415AMappingContext(
        shipment_id=str(goods_shipment["shipment_id"]),
        lodging_office_country="BG",
        procedure_by_line=procedures,
        document_groups=tuple(_document_groups(goods_shipment)),
        delivery_terms=Bg415ADeliveryTerms(
            incoterm=str(delivery_terms["incoterm"]),
            place=str(delivery_terms["place"]),
            country=str(delivery_terms["country"]),
            source_references=("fixture:synthetic_batch.json#delivery_terms",),
        ),
        source_references=("fixture:bg415a_synthetic_standard_import_h1",),
    )


def _document_groups(goods_shipment: dict[str, Any]) -> list[Bg415ADocumentMapping]:
    document_groups: list[Bg415ADocumentMapping] = []
    for document in _require_list(goods_shipment["previous_documents"]):
        document_groups.append(_document_mapping(Bg415ADocumentGroupType.PREVIOUS_DOCUMENT, document))
    for document in _require_list(goods_shipment["supporting_documents"]):
        document_groups.append(_document_mapping(Bg415ADocumentGroupType.SUPPORTING_DOCUMENT, document))
    document_groups.append(
        Bg415ADocumentMapping(
            group_type=Bg415ADocumentGroupType.TRANSPORT_DOCUMENT,
            type_code="N730",
            reference="SYN-CMR-BG415A-001",
            document_id="doc_transport_001",
            source_references=("fixture:synthetic_batch.json#documents.doc_transport_001",),
        )
    )
    for item in map(_require_dict, _require_list(goods_shipment["goods_items"])):
        document_groups.append(
            Bg415ADocumentMapping(
                line_id=str(item["line_id"]),
                group_type=Bg415ADocumentGroupType.SUPPORTING_DOCUMENT,
                type_code="N380",
                reference="SYN-INV-BG415A-001",
                document_id="doc_invoice_001",
                source_references=("fixture:synthetic_batch.json#documents.doc_invoice_001",),
            )
        )
    return document_groups


def _document_mapping(
    group_type: Bg415ADocumentGroupType,
    payload: object,
) -> Bg415ADocumentMapping:
    document = _require_dict(payload)
    return Bg415ADocumentMapping(
        group_type=group_type,
        type_code=str(document["type"]),
        reference=str(document["reference"]),
        document_id=str(document["document_id"]),
        source_references=(f"fixture:synthetic_batch.json#documents.{document['document_id']}",),
    )


def _synthetic_lines() -> list[NormalizedDeclarationLine]:
    batch = _load_fixture("synthetic_batch.json")
    goods_shipment = _require_dict(batch["goods_shipment"])
    lines: list[NormalizedDeclarationLine] = []
    for item in map(_require_dict, _require_list(goods_shipment["goods_items"])):
        commodity = _require_dict(item["commodity"])
        measures = _require_dict(item["measures"])
        package = _require_dict(_require_list(item["packages"])[0])
        invoice_line = _require_dict(item["invoice_line"])
        origin = _require_dict(item["origin"])
        line_id = str(item["line_id"])
        lines.append(
            NormalizedDeclarationLine(
                line_id=line_id,
                source_line_id=f"src-{line_id}",
                description=str(item["description"]),
                quantity=float(str(invoice_line["quantity"])),
                unit=str(invoice_line["quantity_unit"]),
                net_mass=str(measures["net_mass_kg"]),
                gross_mass=str(measures["gross_mass_kg"]),
                package_count=str(package["count"]),
                package_type=str(package["type"]),
                value=str(invoice_line["value"]),
                currency=str(invoice_line["currency"]),
                origin_country=str(origin["country"]),
                hs_code=str(commodity["candidate_taric_code"]),
                document_references=[
                    DeclarationDocumentReference(
                        source_document="doc_invoice_001",
                        field_path="invoice_line.value",
                        page_number=1,
                    ),
                    DeclarationDocumentReference(
                        source_document="doc_packing_001",
                        field_path="measures.gross_mass_kg",
                        page_number=3,
                    ),
                ],
            )
        )
    return lines


def _store_job(client: TestClient, batch_processor: object, job: BatchJob) -> None:
    batch_processor.jobs[job.job_id] = bind_job_to_client(client, job)


def _load_fixture(name: str) -> dict[str, Any]:
    with (FIXTURE_DIR / name).open(encoding="utf-8") as fixture_file:
        payload = json.load(fixture_file)
    assert isinstance(payload, dict)
    return payload


def _require_dict(value: object) -> dict[str, Any]:
    assert isinstance(value, dict)
    return value


def _require_list(value: object) -> list[Any]:
    assert isinstance(value, list)
    return value
