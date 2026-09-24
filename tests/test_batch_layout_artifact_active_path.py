from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import app.main as batch_app
from app.db.batch_files import BatchFileRepository
from customs_assistant.batch.document_intelligence import DocumentInput, DocumentReconciler
from customs_assistant.batch.document_intelligence.extraction_evidence import (
    EvidenceRegionKind,
    build_extraction_evidence_pack,
)
from customs_assistant.batch.ocr_artifacts import (
    OcrArtifactStore,
    canonicalize_layout_artifact,
)
from customs_assistant.batch.ocr_quality import OcrLayoutArtifact
from tests.fixtures.ocr_layout_customs_case import invoice_layout_payload


def test_public_preview_upload_path_uses_typed_mistral_http_adapter(monkeypatch) -> None:
    import httpx
    from PIL import Image
    from io import BytesIO

    from customs_assistant.batch import mistral_ocr_client
    from customs_assistant.batch import ocr as batch_ocr

    payload = json.loads(
        (Path(__file__).parent / "fixtures" / "mistral_ocr_response_sanitized.json").read_text(
            encoding="utf-8"
        )
    )
    seen_requests: list[dict[str, object]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen_requests.append(json.loads(request.content))
        return httpx.Response(200, json=payload)

    original_init = mistral_ocr_client.MistralOcrClient.__init__

    def init_with_mock_transport(self, api_key: str, *, timeout_seconds: float = 110.0, transport=None):
        return original_init(
            self,
            api_key,
            timeout_seconds=timeout_seconds,
            transport=httpx.MockTransport(respond),
        )

    monkeypatch.setattr(mistral_ocr_client.MistralOcrClient, "__init__", init_with_mock_transport)
    monkeypatch.setattr(batch_ocr, "get_settings", lambda: SimpleNamespace(mistral_api_key="test-key"))
    image_buffer = BytesIO()
    Image.new("RGB", (40, 30), "white").save(image_buffer, format="PNG")
    row = {
        "id": 99001,
        "filename": "synthetic.png",
        "content": image_buffer.getvalue(),
        "mime_type": "image/png",
    }
    result = asyncio.run(
        batch_app._shared_ocr_preview_result(
            row,
            ("test-owner", "synthetic-content-hash", batch_app._ocr_provider_config_version()),
        )
    )

    assert result.success is True
    assert seen_requests[0]["model"] == "mistral-ocr-latest"
    assert seen_requests[0]["include_blocks"] is True
    assert result.layout_artifact is not None
    assert result.layout_artifact.pages[0].width == 1240
    assert result.layout_artifact.provider_metadata["returned_model"] == "mistral-ocr-latest"


def test_ocr_provider_cache_profile_includes_layout_parser_version(monkeypatch, tmp_path) -> None:
    from customs_assistant.batch.mistral_ocr_client import MISTRAL_OCR_PROFILE_VERSION

    monkeypatch.setattr(
        batch_app,
        "get_settings",
        lambda: SimpleNamespace(ocr_provider_config_version="batch-preview-v3"),
    )

    assert batch_app._ocr_provider_config_version() == (
        f"batch-preview-v3:{MISTRAL_OCR_PROFILE_VERSION}"
    )
    store = OcrArtifactStore(tmp_path / "ocr-layout")
    old_artifact = canonicalize_layout_artifact(
        OcrLayoutArtifact.model_validate(invoice_layout_payload()),
        source_content=b"profile-changed-upload",
        run_id="run-old-profile",
        provider_config_version="batch-preview-v2:mistral-ocr-latest:html",
    )
    store.save(old_artifact)

    assert (
        store.find_by_source_sha256(
            old_artifact.source_sha256,
            provider_config_version=batch_app._ocr_provider_config_version(),
        )
        is None
    )


def test_upload_queue_retries_transient_mistral_http_failure_once(
    monkeypatch, tmp_path
) -> None:
    """A 429 in the page adapter reaches the configured upload retry policy."""

    import httpx
    from io import BytesIO
    from PIL import Image

    from customs_assistant.batch import mistral_ocr_client
    from customs_assistant.batch import ocr as batch_ocr
    from customs_assistant.batch.ocr_queue import BoundedOcrQueue, OcrQueueRequest

    payload = json.loads(
        (Path(__file__).parent / "fixtures" / "mistral_ocr_response_sanitized.json").read_text(
            encoding="utf-8"
        )
    )
    api_calls = 0

    def respond(_request: httpx.Request) -> httpx.Response:
        nonlocal api_calls
        api_calls += 1
        if api_calls == 1:
            return httpx.Response(429, json={"message": "busy"})
        return httpx.Response(200, json=payload)

    original_init = mistral_ocr_client.MistralOcrClient.__init__

    def init_with_retry_transport(self, api_key: str, *, timeout_seconds: float = 110.0, transport=None):
        return original_init(
            self,
            api_key,
            timeout_seconds=timeout_seconds,
            transport=httpx.MockTransport(respond),
        )

    monkeypatch.setattr(mistral_ocr_client.MistralOcrClient, "__init__", init_with_retry_transport)
    monkeypatch.setattr(batch_ocr, "get_settings", lambda: SimpleNamespace(mistral_api_key="test-key"))
    monkeypatch.setattr(
        batch_app,
        "get_settings",
        lambda: SimpleNamespace(ocr_provider_config_version="test-profile"),
    )
    artifact_store = OcrArtifactStore(tmp_path / "artifacts")
    monkeypatch.setattr(batch_app, "_ocr_layout_artifact_store", artifact_store)
    monkeypatch.setattr(batch_app, "_persist_ocr_artifact_reference", lambda **_kwargs: None)

    async def no_triage(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setattr(batch_app, "_triage_ocr_text_for_file", no_triage)
    monkeypatch.setattr(batch_app, "_build_review_document_bundle", no_triage)
    image_buffer = BytesIO()
    Image.new("RGB", (40, 30), "white").save(image_buffer, format="PNG")
    row = {
        "id": 99002,
        "filename": "retry.png",
        "content": image_buffer.getvalue(),
        "mime_type": "image/png",
    }
    content_cache_key = batch_app._ocr_content_cache_key(row, "retry-owner")
    previous_inflight = batch_app._ocr_content_inflight.pop(content_cache_key, None)
    previous_session = batch_app._session_file_map.get(99002)
    was_verified = 99002 in batch_app._ocr_verified_file_ids

    async def scenario() -> str:
        queue = BoundedOcrQueue(
            max_concurrency=1,
            max_queue_depth=1,
            timeout_seconds=5.0,
            max_attempts=2,
            retry_backoff_seconds=0.0,
            state_callback=lambda _state: None,
        )
        try:
            future = queue.submit_many(
                [
                    OcrQueueRequest(
                        file_id=99002,
                        operation=lambda: batch_app._ocr_and_triage_batch_file(
                            row, "retry-owner"
                        ),
                    )
                ]
            )[99002]
            return await future
        finally:
            await queue.shutdown()

    previous_caches = {
        cache_name: getattr(batch_app, cache_name).pop(99002, None)
        for cache_name in (
            "_ocr_cache",
            "_ocr_page_text_cache",
            "_ocr_page_result_cache",
            "_ocr_layout_artifact_cache",
            "_triage_cache",
            "_document_bundle_cache",
            "_ocr_execution_state",
        )
    }
    try:
        result = asyncio.run(scenario())
        assert result.strip()
        assert api_calls == 2
        assert batch_app._ocr_cache[99002] == result
        assert 99002 in batch_app._ocr_verified_file_ids
        saved_artifact = batch_app._ocr_layout_artifact_cache[99002]
        assert artifact_store.load(saved_artifact.artifact_id) == saved_artifact
    finally:
        for cache_name in previous_caches:
            getattr(batch_app, cache_name).pop(99002, None)
        batch_app._ocr_content_cache.pop(content_cache_key, None)
        batch_app._ocr_content_inflight.pop(content_cache_key, None)
        batch_app._ocr_cancelled_file_ids.discard(99002)
        if not was_verified:
            batch_app._ocr_verified_file_ids.discard(99002)
        if previous_session is None:
            batch_app._session_file_map.pop(99002, None)
        else:
            batch_app._session_file_map[99002] = previous_session
        if previous_inflight is not None:
            batch_app._ocr_content_inflight[content_cache_key] = previous_inflight
        if previous_caches["_ocr_execution_state"] is not None:
            batch_app._ocr_execution_state[99002] = previous_caches["_ocr_execution_state"]


def _artifact() -> OcrLayoutArtifact:
    return canonicalize_layout_artifact(
        OcrLayoutArtifact.model_validate(invoice_layout_payload()),
        source_content=b"active-path-upload",
        run_id="run-active",
    )


def test_layout_aware_reconciliation_preserves_source_ids() -> None:
    artifact = _artifact()
    document = DocumentInput(
        filename="invoice.pdf",
        text=artifact.normalized_text,
        layout_artifacts=[artifact],
    )
    bundle = DocumentReconciler().reconcile_layout_documents([document])

    assert bundle.documents
    assert bundle.documents[0].source_artifact_ids == [artifact.artifact_id]
    assert bundle.documents[0].source_page_ids == ["page-1"]
    assert bundle.documents[0].source_table_ids == ["table-1"]


def test_layout_aware_reconciliation_rejects_silent_text_substitution() -> None:
    with pytest.raises(ValueError, match="layout artifact"):
        DocumentReconciler().reconcile_layout_documents([DocumentInput(filename="invoice.pdf", text="plain text only")])


def test_active_upload_cache_and_segment_path_carry_layout(monkeypatch) -> None:
    artifact = _artifact()
    batch_app._ocr_layout_artifact_cache[71] = artifact
    monkeypatch.setattr(
        batch_app,
        "build_document_page_segments",
        lambda **kwargs: [
            batch_app.DocumentPageSegment(
                segment_id="file-71-pages-1",
                source_file_id=71,
                parent_filename="invoice.pdf",
                filename="invoice.pdf#pages=1",
                text=artifact.normalized_text,
                page_range=[1],
                layout_artifacts=kwargs["layout_artifacts"],
            )
        ],
    )

    inputs, _ = batch_app._segment_inputs_from_verified_context(
        [{"id": 71, "filename": "invoice.pdf", "is_primary": False}],
        None,
        "",
        {71: artifact.normalized_text},
        {71: [artifact.normalized_text]},
        {71: []},
        {71: batch_app.DocumentTriageResult()},
        {},
        {},
    )

    assert inputs[0].layout_artifacts[0].artifact_id == artifact.artifact_id
    assert inputs[0].layout_artifacts[0].pages[0].tables[0].table_id == "table-1"


def test_active_layout_artifact_projects_into_extraction_evidence_inventory() -> None:
    artifact = _artifact()

    pack = build_extraction_evidence_pack(
        artifact,
        requested_schema_keys=["invoice.number", "line_items.description"],
    )

    assert pack.artifact_id == artifact.artifact_id
    assert any(
        region.kind == EvidenceRegionKind.TABLE_ROW and "table-1" in region.source_ids for region in pack.regions
    )
    assert {region.page_number for region in pack.regions} == {1}


def test_batch_file_reference_rehydrates_exact_artifact_after_restart(
    tmp_path,
    monkeypatch,
) -> None:
    """Restart recovery must load the file-linked artifact without a store scan."""

    source_content = b"restart-safe-upload"
    provider_version = batch_app._ocr_provider_config_version()
    artifact = canonicalize_layout_artifact(
        OcrLayoutArtifact.model_validate(invoice_layout_payload()),
        source_content=source_content,
        run_id="run-restart",
        provider_config_version=provider_version,
    )
    initial_store = OcrArtifactStore(tmp_path / "ocr-layout")
    reference = initial_store.save(artifact)
    repository = BatchFileRepository(tmp_path / "batch-files.sqlite")
    inserted = repository.insert(
        filename="invoice.pdf",
        content=source_content,
        is_primary=True,
        session_id="owner-a",
        checksum_sha256=reference.source_sha256,
        intake_job_id="intake-a",
        evidence_id="evidence-a",
        mime_type="application/pdf",
        size_bytes=len(source_content),
        immutable_lineage_json="{}",
        ocr_artifact_ref_json="",
        review_state_json="",
    )

    restarted_store = OcrArtifactStore(tmp_path / "ocr-layout")
    monkeypatch.setattr(batch_app, "batch_files", repository)
    batch_app._persist_ocr_artifact_reference(
        session_id="owner-a",
        file_id=int(inserted["id"]),
        reference=reference,
    )
    row = repository.get_for_owner("owner-a", int(inserted["id"]))
    assert row is not None
    monkeypatch.setattr(batch_app, "_ocr_layout_artifact_store", restarted_store)
    monkeypatch.setattr(
        restarted_store,
        "find_by_source_sha256",
        lambda *_args, **_kwargs: pytest.fail(
            "linked restart recovery must not scan the artifact store"
        ),
    )

    restored = batch_app._load_persisted_ocr_artifact(row)

    assert restored == artifact
    assert restored.artifact_id == reference.artifact_id


def test_persisted_artifact_recovers_terminal_ocr_runtime(monkeypatch) -> None:
    """Restart recovery should rebuild review caches without invoking fresh OCR."""

    file_id = 811
    artifact = _artifact()
    row = {"id": file_id, "filename": "invoice.pdf", "content": b"active-path-upload"}
    calls: list[int] = []

    async def rehydrate(source: object, session_id: str) -> str:
        assert source is row
        assert session_id == "restart-owner"
        calls.append(file_id)
        batch_app._ocr_cache[file_id] = artifact.normalized_text
        return artifact.normalized_text

    monkeypatch.setattr(batch_app, "_load_persisted_ocr_artifact", lambda _row: artifact)
    monkeypatch.setattr(batch_app, "_ocr_and_triage_batch_file", rehydrate)
    previous_state = batch_app._ocr_execution_state.pop(file_id, None)

    try:
        recovered = asyncio.run(
            batch_app._recover_persisted_ocr_runtime(row, "restart-owner")
        )

        assert recovered is True
        assert calls == [file_id]
        assert batch_app._ocr_execution_state[file_id].status == batch_app.OcrExecutionStatus.COMPLETED
        assert batch_app._ocr_execution_state[file_id].cache_hit is True
    finally:
        batch_app._ocr_cache.pop(file_id, None)
        batch_app._ocr_execution_state.pop(file_id, None)
        if previous_state is not None:
            batch_app._ocr_execution_state[file_id] = previous_state
