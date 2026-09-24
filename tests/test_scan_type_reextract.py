"""Scan type-overlay continue: pending until continue, then re-extract."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.routes.batch_flow_resolution import (
    changed_scan_type_overrides,
    replace_packet_review_snapshot_preserving_reclassify,
    source_file_id_for_document,
)
from app.routes.batch_review_surface import append_packet_review_command
from customs_assistant.batch.document_intelligence import (
    DocumentInput,
    DocumentReconciler,
    DocumentRole,
    DocumentType,
)
from customs_assistant.batch.document_intelligence.packet_comparison import (
    ComparisonFieldStatus,
    build_packet_comparison_matrix,
)
from customs_assistant.batch.document_intelligence.review_commands import (
    ReviewCommandType,
)
from customs_assistant.batch.document_intelligence.review_state import (
    initialize_packet_review_state,
)
from customs_assistant.batch.models import BatchJob, JobStatus
from tests.fixtures.golden_packet_fixtures import build_happy_path_golden_packet


def _unknown_last_document(bundle):
    last = bundle.documents[-1]
    unknown = last.model_copy(
        update={
            "document_type": DocumentType.UNKNOWN,
            "role": DocumentRole.UNKNOWN,
            "source_file_id": 42,
        }
    )
    documents = list(bundle.documents)
    documents[-1] = unknown
    return bundle.model_copy(update={"documents": documents}), unknown


def test_changed_scan_type_overrides_skip_unknown_and_noops() -> None:
    """Continue must ignore unknown overlays and types that already match."""

    bundle, unknown = _unknown_last_document(
        build_happy_path_golden_packet().document_bundle.model_copy(deep=True)
    )
    stored = bundle.documents[0]
    overlays = {
        unknown.document_id: "unknown",
        stored.document_id: stored.document_type.value,
    }
    assert changed_scan_type_overrides(bundle, overlays) == {}

    overlays[unknown.document_id] = "certificate_of_origin"
    changed = changed_scan_type_overrides(bundle, overlays)
    assert changed == {unknown.document_id: "certificate_of_origin"}


def test_source_file_id_falls_back_to_document_id_pattern() -> None:
    """Segment ids like file-17-pages-1 must resolve to the upload file id."""

    record = SimpleNamespace(
        document_id="file-17-pages-1",
        source_file_id=None,
    )
    bundle = SimpleNamespace(documents=(record,))
    assert source_file_id_for_document(bundle, "file-17-pages-1") == 17


def test_replace_snapshot_keeps_reclassify_and_drops_value_picks() -> None:
    """Re-extract rebuilds Diffs options but keeps the Scan type overlay."""

    bundle, unknown = _unknown_last_document(
        build_happy_path_golden_packet().document_bundle.model_copy(deep=True)
    )
    ledger, command_log = initialize_packet_review_state(
        packet_id="reextract-1",
        owner_id="owner-1",
        bundle=bundle,
    )
    job = BatchJob(
        job_id="reextract-1",
        owner_id="owner-1",
        document_bundle=bundle,
        packet_snapshot_ledger=ledger,
        packet_review_command_log=command_log,
    )
    append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=0,
        command_type=ReviewCommandType.RECLASSIFY_DOCUMENT,
        target_id=unknown.document_id,
        reason="flow_scan_type_override",
        field_key="document.type",
        after_value="certificate_of_origin",
        idempotency_key=f"flow_doc_type:{unknown.document_id}:certificate_of_origin",
    )
    append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=1,
        command_type=ReviewCommandType.CORRECT_FACT,
        target_id="package.net_weight",
        field_key="package.net_weight",
        after_value="1 KG",
        reason="diff_resolution_value_pick",
        idempotency_key="diff_pick:package.net_weight:stale",
    )
    replace_packet_review_snapshot_preserving_reclassify(job)
    log = job.packet_review_command_log
    assert log is not None
    types = [command.command_type for command in log.commands]
    assert ReviewCommandType.RECLASSIFY_DOCUMENT in types
    assert ReviewCommandType.CORRECT_FACT not in types
    assert any(
        command.after_value == "certificate_of_origin"
        for command in log.commands
        if command.command_type is ReviewCommandType.RECLASSIFY_DOCUMENT
    )


def test_confirmed_certificate_of_origin_fills_origin_country() -> None:
    """Forcing certificate of origin must extract country onto the diffs matrix."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="commercial_invoice.pdf",
                text="COMMERCIAL INVOICE\nSeller: Example GmbH\nTotal EUR 1000\n",
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
                reviewer_confirmed=True,
                is_primary=True,
            ),
            DocumentInput(
                filename="certificat_origin.pdf",
                text=(
                    "CERTIFICATE OF ORIGIN\n"
                    "CERTIFICAT D'ORIGINE\n"
                    "Country of origin: Germany\n"
                    "Goods: HDPE granules\n"
                ),
                confirmed_document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
                confirmed_role=DocumentRole.SUPPORTING_ORIGIN,
                reviewer_confirmed=True,
            ),
        ]
    )
    origin = next(
        field
        for field in build_packet_comparison_matrix(bundle).fields
        if field.field_key == "country.origin_country"
    )
    assert origin.status is not ComparisonFieldStatus.MISSING
    combined = f"{origin.agreed_value} {' '.join(option.value_text for option in origin.options)}"
    assert "german" in combined.casefold() or "de" in combined.casefold()


def test_apply_scan_overrides_skips_enrich_when_types_unchanged(monkeypatch) -> None:
    """Continue with no type changes must not re-run document extraction."""

    from app import main as appmain

    called: list[str] = []

    async def fake_enrich(**kwargs):
        called.append(str(kwargs.get("filename") or ""))
        return kwargs["base_bundle"]

    monkeypatch.setattr(
        appmain.DocumentObjectExtractionAgent,
        "enrich_bundle",
        lambda self, **kwargs: fake_enrich(**kwargs),
    )
    bundle, _unknown = _unknown_last_document(
        build_happy_path_golden_packet().document_bundle.model_copy(deep=True)
    )
    job = BatchJob(
        job_id="reextract-noop",
        owner_id="owner-1",
        document_bundle=bundle,
    )
    asyncio.run(
        appmain.apply_flow_scan_type_overrides(
            job,
            files=[],
            session_id="session-1",
            overlays={},
        )
    )
    assert called == []


def test_apply_scan_overrides_requires_ocr_text(monkeypatch) -> None:
    """A reclassified file without OCR text must fail instead of silent skip."""

    from app import main as appmain

    monkeypatch.setattr(appmain, "_ocr_cache", {})
    bundle, unknown = _unknown_last_document(
        build_happy_path_golden_packet().document_bundle.model_copy(deep=True)
    )
    job = BatchJob(
        job_id="reextract-ocr",
        owner_id="owner-1",
        document_bundle=bundle,
    )
    try:
        asyncio.run(
            appmain.apply_flow_scan_type_overrides(
                job,
                files=[{"id": 42, "filename": unknown.filename, "is_primary": False}],
                session_id="session-1",
                overlays={unknown.document_id: "certificate_of_origin"},
            )
        )
    except ValueError as exc:
        assert str(exc) == "ocr_missing"
    else:
        raise AssertionError("expected ocr_missing")


@pytest.mark.parametrize("segmented", [False, True])
def test_apply_scan_overrides_reenriches_only_changed_file(monkeypatch, segmented) -> None:
    """Continue must force override extraction on the retyped file only."""

    from app import main as appmain
    from customs_assistant.batch.document_intelligence.models import DocumentType

    bundle, unknown = _unknown_last_document(
        build_happy_path_golden_packet().document_bundle.model_copy(deep=True)
    )
    primary = bundle.documents[0]
    upload_name = unknown.filename
    if segmented:
        bundle.documents[-1] = unknown.model_copy(update={
            "filename": f"{upload_name}#pages=1", "parent_filename": upload_name, "page_range": [1],
        })
        bundle.documents.append(unknown.model_copy(update={
            "document_id": "file-42-pages-2", "filename": f"{upload_name}#pages=2",
            "parent_filename": upload_name, "page_range": [2],
        }))
        monkeypatch.setattr(appmain, "_ocr_page_text_cache", {42: ["page one", "page two"]})
    files = [
        {"id": 1, "filename": primary.filename, "is_primary": True},
        {"id": 42, "filename": unknown.filename, "is_primary": False},
    ]
    job = BatchJob(
        job_id="reextract-one",
        owner_id="owner-1",
        document_bundle=bundle,
    )
    called: list[tuple[str, str, bool]] = []
    page_texts: list[str] = []

    async def fake_enrich(**kwargs):
        page_texts.append(kwargs["ocr_text"])
        override = kwargs.get("document_type_override")
        called.append(
            (
                str(kwargs.get("filename") or ""),
                getattr(override, "value", str(override or "")),
                bool(kwargs.get("document_type_locked")),
            )
        )
        return kwargs["base_bundle"]

    monkeypatch.setattr(
        appmain,
        "_ocr_cache",
        {
            1: "COMMERCIAL INVOICE\nTotal EUR 1000\n",
            42: "CERTIFICATE OF ORIGIN\nCountry of origin: Germany\n",
        },
    )
    monkeypatch.setattr(appmain, "_stored_review_state", lambda _files: {})
    monkeypatch.setattr(appmain, "_persist_review_state", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(appmain, "get_session_batch_files", lambda _session_id: files)
    monkeypatch.setattr(
        appmain,
        "_build_verified_documents_context",
        lambda *_args, **_kwargs: ({}, 1, bundle),
    )
    monkeypatch.setattr(
        appmain.DocumentObjectExtractionAgent,
        "enrich_bundle",
        lambda self, **kwargs: fake_enrich(**kwargs),
    )
    appmain.batch_processor.jobs[job.job_id] = job
    monkeypatch.setattr(appmain.batch_processor, "save_authorized_job", lambda _job: None)

    asyncio.run(
        appmain.apply_flow_scan_type_overrides(
            job,
            files=files,
            session_id="session-1",
            overlays={unknown.document_id: "certificate_of_origin"},
        )
    )
    expected_names = [f"{upload_name}#pages=1", f"{upload_name}#pages=2"] if segmented else [upload_name]
    assert called == [(name, DocumentType.CERTIFICATE_OF_ORIGIN.value, True) for name in expected_names]
    if segmented:
        assert page_texts == ["page one", "page two"]


def test_scan_continue_without_changes_skips_resolved_diffs(monkeypatch) -> None:
    """A resolved packet skips Diffs without repeating extraction."""

    import app.main as app_main
    from starlette.testclient import TestClient

    from customs_assistant.batch.processor import BatchProcessor
    from tests.batch_session_scope import bind_job_to_client

    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    fixture = build_happy_path_golden_packet()
    job = BatchJob(
        job_id="flow-scan-continue-noop",
        owner_id="owner-1",
        status=JobStatus.BLOCKED_BEFORE_DECISION,
        document_bundle=fixture.document_bundle,
        document_validation_report=fixture.validation_report,
    )
    with TestClient(app_main.app) as client:
        job = bind_job_to_client(client, job)
        processor.jobs[job.job_id] = job
        response = client.post(
            f"/batch/flow/{job.job_id}/scan/continue",
            data={"next": "diffs"},
        )

    assert response.status_code == 200
    assert "HX-Redirect" not in response.headers
    assert response.headers.get("HX-Retarget") == "#flow-root"
    assert 'id="flow-draft-body"' in response.text


def test_scan_continue_filename_coo_hint_does_not_reextract(monkeypatch) -> None:
    """CoO shown from the filename must not restart extraction on continue."""

    import app.main as app_main
    from starlette.testclient import TestClient

    from customs_assistant.batch.processor import BatchProcessor
    from tests.batch_session_scope import bind_job_to_client

    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    fixture = build_happy_path_golden_packet()
    last = fixture.document_bundle.documents[-1].model_copy(
        update={
            "document_type": DocumentType.UNKNOWN,
            "role": DocumentRole.UNKNOWN,
            "filename": "certificat_origin.pdf",
        }
    )
    documents = list(fixture.document_bundle.documents)
    documents[-1] = last
    bundle = fixture.document_bundle.model_copy(update={"documents": documents})
    job = BatchJob(
        job_id="flow-scan-continue-coo-hint",
        owner_id="owner-1",
        status=JobStatus.BLOCKED_BEFORE_DECISION,
        document_bundle=bundle,
        document_validation_report=fixture.validation_report,
    )
    with TestClient(app_main.app) as client:
        job = bind_job_to_client(client, job)
        processor.jobs[job.job_id] = job
        response = client.post(
            f"/batch/flow/{job.job_id}/scan/continue",
            data={"next": "diffs"},
        )

    assert response.status_code == 200
    assert "HX-Redirect" not in response.headers
    assert response.headers.get("HX-Retarget") == "#flow-root"
    assert 'id="flow-draft-body"' in response.text
    assert "The agent is reading" not in response.text
    assert "Extracting facts" not in response.text


def test_scan_continue_merges_posted_type_override_before_reextract(monkeypatch) -> None:
    """Continue must persist visible Scan selects before checking for re-extract."""

    import app.main as app_main
    from app.pages.batch_flow import routes as flow_routes
    from starlette.testclient import TestClient

    from customs_assistant.batch.processor import BatchProcessor
    from tests.batch_session_scope import bind_job_to_client

    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    fixture = build_happy_path_golden_packet()
    bundle, unknown = _unknown_last_document(
        fixture.document_bundle.model_copy(deep=True)
    )
    files = [{"id": 42, "filename": unknown.filename, "is_primary": False}]
    job = BatchJob(
        job_id="flow-scan-continue-posted-type",
        owner_id="owner-1",
        status=JobStatus.BLOCKED_BEFORE_DECISION,
        document_bundle=bundle,
        document_validation_report=fixture.validation_report,
    )
    monkeypatch.setattr(app_main, "get_session_batch_files", lambda _session_id: files)
    monkeypatch.setattr(flow_routes, "_changed_file_ids_missing_ocr", lambda *_args: False)
    monkeypatch.setattr(flow_routes, "_run_scan_type_reextract", lambda *_args: None)
    flow_routes._scan_reextract_state.pop(job.job_id, None)
    try:
        with TestClient(app_main.app) as client:
            job = bind_job_to_client(client, job)
            processor.jobs[job.job_id] = job
            response = client.post(
                f"/batch/flow/{job.job_id}/scan/continue",
                data={"next": "diffs", "document_type_42": "other"},
            )
    finally:
        flow_routes._scan_reextract_state.pop(job.job_id, None)

    saved = processor.jobs[job.job_id]
    log = saved.packet_review_command_log
    assert response.status_code == 200
    assert log is not None
    assert any(
        command.command_type is ReviewCommandType.RECLASSIFY_DOCUMENT
        and command.target_id == unknown.document_id
        and command.after_value == "other"
        for command in log.commands
    )


def test_scan_continue_preserves_posted_nonprimary_commercial_invoice(
    monkeypatch,
) -> None:
    """A second commercial document keeps its type independently of primary role."""

    import app.main as app_main
    from app.pages.batch_flow import routes as flow_routes
    from starlette.testclient import TestClient

    from customs_assistant.batch.processor import BatchProcessor
    from tests.batch_session_scope import bind_job_to_client

    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    fixture = build_happy_path_golden_packet()
    bundle, unknown = _unknown_last_document(
        fixture.document_bundle.model_copy(deep=True)
    )
    files = [{"id": 42, "filename": unknown.filename, "is_primary": False}]
    job = BatchJob(
        job_id="flow-scan-continue-secondary-invoice",
        owner_id="owner-1",
        status=JobStatus.BLOCKED_BEFORE_DECISION,
        document_bundle=bundle,
        document_validation_report=fixture.validation_report,
    )

    monkeypatch.setattr(app_main, "get_session_batch_files", lambda _session_id: files)
    monkeypatch.setattr(flow_routes, "_changed_file_ids_missing_ocr", lambda *_args: False)
    monkeypatch.setattr(flow_routes, "_run_scan_type_reextract", lambda *_args: None)
    flow_routes._scan_reextract_state.pop(job.job_id, None)
    try:
        with TestClient(app_main.app) as client:
            job = bind_job_to_client(client, job)
            processor.jobs[job.job_id] = job
            response = client.post(
                f"/batch/flow/{job.job_id}/scan/continue",
                data={"next": "diffs", "document_type_42": "commercial_invoice"},
            )
    finally:
        flow_routes._scan_reextract_state.pop(job.job_id, None)

    log = processor.jobs[job.job_id].packet_review_command_log
    assert response.status_code == 200
    assert log is not None
    assert any(
        command.command_type is ReviewCommandType.RECLASSIFY_DOCUMENT
        and command.target_id == unknown.document_id
        and command.after_value == DocumentType.COMMERCIAL_INVOICE.value
        for command in log.commands
    )


def test_scan_continue_blocks_posted_unknown_type(monkeypatch) -> None:
    """Unknown remains a blocking placeholder on post-extraction Continue."""

    import app.main as app_main
    from starlette.testclient import TestClient

    from customs_assistant.batch.processor import BatchProcessor
    from tests.batch_session_scope import bind_job_to_client

    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    fixture = build_happy_path_golden_packet()
    bundle, unknown = _unknown_last_document(
        fixture.document_bundle.model_copy(deep=True)
    )
    job = BatchJob(
        job_id="flow-scan-continue-unknown",
        owner_id="owner-1",
        status=JobStatus.BLOCKED_BEFORE_DECISION,
        document_bundle=bundle,
        document_validation_report=fixture.validation_report,
    )
    with TestClient(app_main.app) as client:
        job = bind_job_to_client(client, job)
        processor.jobs[job.job_id] = job
        response = client.post(
            f"/batch/flow/{job.job_id}/scan/continue",
            data={"next": "diffs", "document_type_42": "unknown"},
        )

    assert response.status_code == 200
    assert response.headers.get("HX-Retarget") == "#flow-root"
    assert not processor.jobs[job.job_id].packet_review_command_log.commands
