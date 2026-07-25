from __future__ import annotations

import asyncio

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
