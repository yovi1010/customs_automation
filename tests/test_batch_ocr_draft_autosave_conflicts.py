"""OCR draft autosave route and revision-conflict regression tests."""

from __future__ import annotations

import base64
import hashlib
import json
from typing import TYPE_CHECKING

import pytest
from itsdangerous import TimestampSigner
from starlette.testclient import TestClient

from app.db.batch_files import BatchFileRepository
from customs_assistant.batch.document_intelligence import DocumentBundle
from customs_assistant.batch.ocr_artifacts import (
    OcrArtifactReference,
    OcrArtifactStore,
    OcrReviewDraftReference,
    OcrReviewDraftStore,
    artifact_content_hash,
    canonicalize_layout_artifact,
    ocr_artifact_document_id,
)
from customs_assistant.batch.ocr_quality import OcrLayoutArtifact
from customs_assistant.batch.processor import BatchProcessor
from customs_assistant.batch.sse_events import OcrExecutionStatus, OcrFileExecutionState
from tests.fixtures.ocr_layout_customs_case import invoice_layout_payload

if TYPE_CHECKING:
    from pathlib import Path


def _client_session_id(client: TestClient) -> str:
    client.get("/batch")
    cookie = client.cookies.get("session_")
    assert cookie
    encoded = TimestampSigner("customs-assistant-dev-secret").unsign(cookie)
    return str(json.loads(base64.b64decode(encoded))["session_id"])


def _durable_row(row: object) -> dict[str, object]:
    """Compare persisted file rows without volatile access timestamps."""

    payload = dict(row)
    payload.pop("last_accessed_at", None)
    return payload


def _configure_bound_file(
    tmp_path: Path,
    monkeypatch,
    *,
    owner_id: str,
) -> tuple[object, BatchFileRepository, OcrReviewDraftStore]:
    import app.main as batch_app
    import app.pages.batch.fasthtml_routes as batch_routes

    source = b"synthetic autosave invoice"
    artifact_store = OcrArtifactStore(tmp_path / "ocr-layout")
    artifact = canonicalize_layout_artifact(
        OcrLayoutArtifact.model_validate(invoice_layout_payload()),
        source_content=source,
        run_id="run-autosave-route",
        provider_config_version=batch_app._ocr_provider_config_version(),
    )
    artifact_reference = artifact_store.save(artifact)
    draft_store = OcrReviewDraftStore(
        tmp_path / "ocr-review-drafts",
        artifact_store=artifact_store,
    )
    repository = BatchFileRepository(tmp_path / "batch-files.sqlite")
    row = repository.insert(
        filename="commercial-invoice.pdf",
        content=source,
        is_primary=True,
        session_id=owner_id,
        checksum_sha256=artifact_reference.source_sha256,
        intake_job_id="intake-autosave",
        evidence_id="evidence-autosave",
        mime_type="application/pdf",
        size_bytes=len(source),
        immutable_lineage_json="{}",
        ocr_artifact_ref_json=artifact_reference.model_dump_json(),
        ocr_review_draft_ref_json="",
        review_state_json="",
    )
    monkeypatch.setattr(batch_app, "batch_files", repository)
    monkeypatch.setattr(batch_routes, "batch_files", repository)
    monkeypatch.setattr(batch_app, "_ocr_layout_artifact_store", artifact_store)
    monkeypatch.setattr(batch_app, "_ocr_review_draft_store", draft_store)
    return row, repository, draft_store


def _autosave_payload(
    file_id: int,
    *,
    expected_revision: int | None,
    seller: str,
    ocr_text: str = "Synthetic commercial invoice OCR",
) -> dict[str, str]:
    return {
        "document_file_id": str(file_id),
        "expected_revision": "" if expected_revision is None else str(expected_revision),
        "ocr_text": ocr_text,
        "field_review_state_json": json.dumps(
            {
                str(file_id): {
                    "field_seller": seller,
                    "field_currency": "USD",
                    "field_goods_candidate_1": "Synthetic goods",
                    "field_goods_candidate_1_quantity": "13.3",
                    "field_goods_candidate_1_unit": "MT",
                    "field_goods_candidate_1_value": "10773 USD",
                }
            }
        ),
    }


def _insert_bound_file(
    repository: BatchFileRepository,
    draft_store: OcrReviewDraftStore,
    *,
    owner_id: str,
    filename: str,
    source: bytes,
    is_primary: bool,
) -> dict[str, object]:
    """Insert another synthetic file bound to its own immutable OCR artifact."""

    import app.main as batch_app

    artifact = canonicalize_layout_artifact(
        OcrLayoutArtifact.model_validate(invoice_layout_payload()),
        source_content=source,
        run_id=f"run-{filename}",
        provider_config_version=batch_app._ocr_provider_config_version(),
    )
    artifact_reference = draft_store.artifact_store.save(artifact)
    return repository.insert(
        filename=filename,
        content=source,
        is_primary=is_primary,
        session_id=owner_id,
        checksum_sha256=artifact_reference.source_sha256,
        intake_job_id=f"intake-{filename}",
        evidence_id=f"evidence-{filename}",
        mime_type="application/pdf",
        size_bytes=len(source),
        immutable_lineage_json="{}",
        ocr_artifact_ref_json=artifact_reference.model_dump_json(),
        ocr_review_draft_ref_json="",
        review_state_json="",
    )


def _configure_legacy_empty_id_file(
    tmp_path: Path,
    monkeypatch,
    *,
    owner_id: str,
) -> tuple[dict[str, object], BatchFileRepository, OcrReviewDraftStore]:
    """Persist an integrity-valid pre-migration artifact with no document id."""

    import app.main as batch_app
    import app.pages.batch.fasthtml_routes as batch_routes

    source = b"synthetic legacy empty document id"
    source_sha256 = hashlib.sha256(source).hexdigest()
    payload = invoice_layout_payload()
    payload.update(
        {
            "schema_version": "2.0",
            "artifact_id": "",
            "document_id": "",
            "run_id": "legacy-empty-document-id",
            "source_sha256": source_sha256,
            "provider_config_version": "legacy",
            "created_at": "2026-01-01T00:00:00+00:00",
        }
    )
    artifact = OcrLayoutArtifact.model_validate(payload)
    artifact = artifact.model_copy(
        update={"artifact_id": artifact_content_hash(artifact)}
    )
    artifact_store = OcrArtifactStore(tmp_path / "legacy-ocr-layout")
    artifact_store.root.mkdir(parents=True)
    (artifact_store.root / f"{artifact.artifact_id}.json").write_text(
        artifact.model_dump_json(indent=2),
        encoding="utf-8",
    )
    artifact_reference = OcrArtifactReference(
        artifact_id=artifact.artifact_id,
        source_sha256=source_sha256,
        schema_version="2.0",
    )
    draft_store = OcrReviewDraftStore(
        tmp_path / "legacy-review-drafts",
        artifact_store=artifact_store,
    )
    repository = BatchFileRepository(tmp_path / "legacy-batch-files.sqlite")
    row = repository.insert(
        filename="legacy-commercial-invoice.pdf",
        content=source,
        is_primary=True,
        session_id=owner_id,
        checksum_sha256=source_sha256,
        intake_job_id="intake-legacy-empty-id",
        evidence_id="evidence-legacy-empty-id",
        mime_type="application/pdf",
        size_bytes=len(source),
        immutable_lineage_json="{}",
        ocr_artifact_ref_json=artifact_reference.model_dump_json(),
        ocr_review_draft_ref_json="",
        review_state_json="",
    )
    monkeypatch.setattr(batch_app, "batch_files", repository)
    monkeypatch.setattr(batch_routes, "batch_files", repository)
    monkeypatch.setattr(batch_app, "_ocr_layout_artifact_store", artifact_store)
    monkeypatch.setattr(batch_app, "_ocr_review_draft_store", draft_store)
    return row, repository, draft_store


def test_normal_autosave_returns_revision_and_restart_renders_bound_draft(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    import app.main as batch_app

    with TestClient(batch_app.app) as client:
        owner_id = _client_session_id(client)
        row, repository, draft_store = _configure_bound_file(
            tmp_path,
            monkeypatch,
            owner_id=owner_id,
        )
        file_id = int(row["id"])

        saved = client.post(
            "/batch/ocr/draft",
            data=_autosave_payload(
                file_id,
                expected_revision=None,
                seller="Reviewer seller",
            ),
        )

        assert saved.status_code == 200
        assert saved.json() == {"status": "saved", "revision": 0}
        persisted = repository.get_for_owner(owner_id, file_id)
        assert persisted is not None
        reference = OcrReviewDraftReference.model_validate_json(
            persisted["ocr_review_draft_ref_json"]
        )
        assert draft_store.load(reference.draft_id).scalar_corrections["field_seller"] == (
            "Reviewer seller"
        )

        repository.update_for_owner(owner_id, file_id, {"review_state_json": ""})
        batch_app._ocr_cache[file_id] = "Synthetic commercial invoice OCR"
        batch_app._ocr_execution_state[file_id] = OcrFileExecutionState(
            file_id=file_id,
            status=OcrExecutionStatus.COMPLETED,
            attempts=1,
            max_attempts=2,
        )
        reloaded = client.get(f"/batch/verify/{file_id}")
        full_panel = client.get("/batch/ocr/run")

    batch_app._ocr_cache.pop(file_id, None)
    batch_app._ocr_execution_state.pop(file_id, None)
    assert reloaded.status_code == 200
    assert 'name="expected_revision"' in reloaded.text
    assert 'value="0"' in reloaded.text
    assert "Reviewer seller" in reloaded.text
    assert 'data-ocr-draft-save-state="idle"' not in reloaded.text
    assert 'data-ocr-draft-save-state="idle"' in full_panel.text
    assert "resp.status === 409" in reloaded.text
    assert "draftRevisionInput.value = String(data.revision)" in reloaded.text
    assert "window.__batchOcrDraftConflict = true" in reloaded.text
    assert "pendingDraftText" in reloaded.text
    assert "updateDraftRevisionSnapshot" in reloaded.text
    assert 'id="ocr-draft-conflict-reload"' not in reloaded.text
    assert 'id="ocr-draft-conflict-reload"' in full_panel.text
    assert full_panel.status_code == 200
    assert 'name="draft_review_revisions_json"' in full_panel.text
    assert 'id="draft-review-revisions-json"' in full_panel.text


def test_legacy_empty_artifact_document_id_autosaves_with_stable_rebinding(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Recoverable legacy artifacts must not turn review autosave into HTTP 500."""

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    import app.main as batch_app

    launched: list[object] = []
    monkeypatch.setattr(batch_app, "_launch_confirmed_batch_finalization", launched.append)
    monkeypatch.setattr(batch_app, "batch_processor", BatchProcessor())
    with TestClient(batch_app.app) as client:
        owner_id = _client_session_id(client)
        row, repository, draft_store = _configure_legacy_empty_id_file(
            tmp_path,
            monkeypatch,
            owner_id=owner_id,
        )
        file_id = int(row["id"])

        saved = client.post(
            "/batch/ocr/draft",
            data=_autosave_payload(
                file_id,
                expected_revision=None,
                seller="Reviewer correction",
            ),
        )
        persisted = repository.get_for_owner(owner_id, file_id)
        assert persisted is not None
        reference = OcrReviewDraftReference.model_validate_json(
            persisted["ocr_review_draft_ref_json"]
        )
        rebound_artifact_reference = OcrArtifactReference.model_validate_json(
            persisted["ocr_artifact_ref_json"]
        )
        draft = draft_store.load(reference.draft_id)
        artifact = draft_store.artifact_store.load(draft.base_artifact_id)
        restarted_store = OcrReviewDraftStore(
            draft_store.root,
            artifact_store=OcrArtifactStore(draft_store.artifact_store.root),
        )
        confirmed_fields = {
            "field_seller": "Reviewer correction",
            "field_document_review_confirmed": "true",
            "field_goods_candidates_reviewed": "true",
        }
        confirmation_payload = _autosave_payload(
            file_id,
            expected_revision=0,
            seller="Reviewer correction",
        )
        confirmation_payload.update(confirmed_fields)
        confirmation_payload["field_review_state_json"] = json.dumps(
            {str(file_id): confirmed_fields}
        )
        confirmation_payload["draft_review_revisions_json"] = json.dumps(
            {str(file_id): 0}
        )
        accepted = client.post("/batch/process/confirmed", data=confirmation_payload)

    batch_app._ocr_cache.pop(file_id, None)
    batch_app._ocr_page_result_cache.pop(file_id, None)
    batch_app._ocr_layout_artifact_cache.pop(file_id, None)
    assert saved.status_code == 200
    assert saved.json() == {"status": "saved", "revision": 0}
    assert reference.document_id == ocr_artifact_document_id(artifact)
    assert rebound_artifact_reference.document_id == reference.document_id
    assert draft.document_id == reference.document_id
    assert restarted_store.load(reference.draft_id).document_id == reference.document_id
    assert accepted.status_code == 202
    assert len(launched) == 1


@pytest.mark.parametrize("route", ["/batch/ocr/draft", "/batch/process/confirmed"])
def test_unrecoverable_artifact_binding_returns_409_without_state_mutation(
    tmp_path: Path,
    monkeypatch,
    route: str,
) -> None:
    """Missing immutable evidence fails closed before draft or OCR cache writes."""

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    import app.main as batch_app

    with TestClient(batch_app.app) as client:
        owner_id = _client_session_id(client)
        row, repository, draft_store = _configure_bound_file(
            tmp_path,
            monkeypatch,
            owner_id=owner_id,
        )
        file_id = int(row["id"])
        artifact_reference = batch_app._ocr_artifact_reference_from_row(row)
        assert artifact_reference is not None
        (draft_store.artifact_store.root / f"{artifact_reference.artifact_id}.json").unlink()
        before = repository.get_for_owner(owner_id, file_id)
        batch_app._ocr_cache[file_id] = "Preserved OCR cache"

        rejected = client.post(
            route,
            data=_autosave_payload(
                file_id,
                expected_revision=None,
                seller="Must not persist",
                ocr_text="Must not replace cache",
            ),
        )
        after = repository.get_for_owner(owner_id, file_id)

    cached = batch_app._ocr_cache.pop(file_id, None)
    assert rejected.status_code == 409
    assert rejected.json() == {
        "status": "conflict",
        "code": "ocr_review_draft_binding_unavailable",
    }
    assert after == before
    assert cached == "Preserved OCR cache"


def test_autosave_rejects_contradictory_document_and_segment_role_state(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """A stale document summary cannot overwrite a canonical segment role."""

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    import app.main as batch_app

    with TestClient(batch_app.app) as client:
        owner_id = _client_session_id(client)
        row, repository, _draft_store = _configure_bound_file(
            tmp_path,
            monkeypatch,
            owner_id=owner_id,
        )
        file_id = int(row["id"])
        fields = {
            "field_segment_1_segment_id": "segment-main",
            "field_segment_1_document_type": "commercial_invoice",
            "field_segment_1_role": "primary_goods_invoice",
            "field_segment_1_primary": "true",
            "field_document_type": "commercial_invoice",
            "field_document_role": "supporting_goods_detail",
        }

        rejected = client.post(
            "/batch/ocr/draft",
            data={
                "document_file_id": str(file_id),
                "expected_revision": "",
                "ocr_text": "Synthetic commercial invoice OCR",
                "field_review_state_json": json.dumps({str(file_id): fields}),
            },
        )
        persisted = repository.get_for_owner(owner_id, file_id)

    assert rejected.status_code == 409
    assert rejected.json() == {
        "status": "conflict",
        "code": "review_role_state_conflict",
        "conflicts": [
            {
                "file_id": file_id,
                "segment_id": "segment-main",
                "field": "field_document_role",
                "code": "document_segment_role_mismatch",
            }
        ],
    }
    assert persisted is not None
    assert persisted["ocr_review_draft_ref_json"] == ""


def test_stale_two_writer_autosave_returns_safe_409_without_overwriting(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    import app.main as batch_app

    with TestClient(batch_app.app) as client:
        owner_id = _client_session_id(client)
        row, repository, draft_store = _configure_bound_file(
            tmp_path,
            monkeypatch,
            owner_id=owner_id,
        )
        file_id = int(row["id"])
        initial = client.post(
            "/batch/ocr/draft",
            data=_autosave_payload(file_id, expected_revision=None, seller="Initial seller"),
        )
        writer_a = client.post(
            "/batch/ocr/draft",
            data=_autosave_payload(
                file_id,
                expected_revision=0,
                seller="Writer A seller",
                ocr_text="Writer A OCR",
            ),
        )
        writer_b = client.post(
            "/batch/ocr/draft",
            data=_autosave_payload(
                file_id,
                expected_revision=0,
                seller="Writer B seller",
                ocr_text="Writer B OCR",
            ),
        )

    assert initial.json()["revision"] == 0
    assert writer_a.json()["revision"] == 1
    assert writer_b.status_code == 409
    assert writer_b.json() == {
        "status": "conflict",
        "code": "ocr_review_draft_revision_conflict",
        "current_revision": 1,
    }
    assert "Writer B seller" not in writer_b.text
    assert "field_seller" not in writer_b.text
    persisted = repository.get_for_owner(owner_id, file_id)
    assert persisted is not None
    reference = OcrReviewDraftReference.model_validate_json(
        persisted["ocr_review_draft_ref_json"]
    )
    draft = draft_store.load(reference.draft_id)
    assert draft.revision == 1
    assert draft.scalar_corrections["field_seller"] == "Writer A seller"
    assert batch_app._ocr_cache[file_id] == "Writer A OCR"
    batch_app._ocr_cache.pop(file_id, None)


def test_autosave_cannot_mutate_another_owner_file(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    import app.main as batch_app

    with TestClient(batch_app.app) as owner_client:
        owner_id = _client_session_id(owner_client)
        row, repository, _draft_store = _configure_bound_file(
            tmp_path,
            monkeypatch,
            owner_id=owner_id,
        )
        file_id = int(row["id"])

    with TestClient(batch_app.app) as other_client:
        _client_session_id(other_client)
        denied = other_client.post(
            "/batch/ocr/draft",
            data=_autosave_payload(
                file_id,
                expected_revision=None,
                seller="Cross-owner overwrite",
            ),
        )

    assert denied.status_code in {404, 409}
    persisted = repository.get_for_owner(owner_id, file_id)
    assert persisted is not None
    assert persisted["ocr_review_draft_ref_json"] == ""
    assert persisted["review_state_json"] == ""


def test_stale_final_confirmation_cannot_overwrite_newer_draft(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Bind workflow submission to the same draft revision shown to the user."""

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    import app.main as batch_app

    with TestClient(batch_app.app) as client:
        owner_id = _client_session_id(client)
        row, repository, draft_store = _configure_bound_file(
            tmp_path,
            monkeypatch,
            owner_id=owner_id,
        )
        file_id = int(row["id"])
        initial = client.post(
            "/batch/ocr/draft",
            data=_autosave_payload(file_id, expected_revision=None, seller="Initial seller"),
        )
        newer = client.post(
            "/batch/ocr/draft",
            data=_autosave_payload(file_id, expected_revision=0, seller="Newer seller"),
        )
        stale_payload = _autosave_payload(
            file_id,
            expected_revision=0,
            seller="Stale final submit",
            ocr_text="Stale final OCR",
        )
        stale_payload["field_document_review_confirmed"] = "true"
        stale_payload["field_goods_candidates_reviewed"] = "true"
        rejected = client.post("/batch/process/confirmed", data=stale_payload)

    assert initial.json()["revision"] == 0
    assert newer.json()["revision"] == 1
    assert rejected.status_code == 409
    assert rejected.json() == {
        "status": "conflict",
        "code": "ocr_review_draft_revision_conflict",
        "current_revision": 1,
    }
    persisted = repository.get_for_owner(owner_id, file_id)
    assert persisted is not None
    reference = OcrReviewDraftReference.model_validate_json(
        persisted["ocr_review_draft_ref_json"]
    )
    draft = draft_store.load(reference.draft_id)
    assert draft.revision == 1
    assert draft.scalar_corrections["field_seller"] == "Newer seller"
    assert batch_app._ocr_cache[file_id] == "Synthetic commercial invoice OCR"
    batch_app._ocr_cache.pop(file_id, None)


def test_final_confirmation_requires_revisions_for_every_submitted_bound_draft(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """A supporting-document submit cannot omit the primary draft revision."""

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    import app.main as batch_app

    with TestClient(batch_app.app) as client:
        owner_id = _client_session_id(client)
        primary_row, repository, draft_store = _configure_bound_file(
            tmp_path,
            monkeypatch,
            owner_id=owner_id,
        )
        supporting_row = _insert_bound_file(
            repository,
            draft_store,
            owner_id=owner_id,
            filename="packing-list.pdf",
            source=b"synthetic supporting document",
            is_primary=False,
        )
        primary_id = int(primary_row["id"])
        supporting_id = int(supporting_row["id"])
        client.post(
            "/batch/ocr/draft",
            data=_autosave_payload(
                primary_id,
                expected_revision=None,
                seller="Primary initial",
            ),
        )
        client.post(
            "/batch/ocr/draft",
            data=_autosave_payload(
                supporting_id,
                expected_revision=None,
                seller="Supporting initial",
            ),
        )
        payload = _autosave_payload(
            supporting_id,
            expected_revision=0,
            seller="Supporting submitted",
        )
        payload["field_review_state_json"] = json.dumps(
            {
                str(primary_id): {"field_seller": "Primary submitted"},
                str(supporting_id): {"field_seller": "Supporting submitted"},
            }
        )
        payload["draft_review_revisions_json"] = json.dumps(
            {str(supporting_id): 0}
        )

        rejected = client.post("/batch/process/confirmed", data=payload)

    batch_app._ocr_cache.pop(primary_id, None)
    batch_app._ocr_cache.pop(supporting_id, None)
    assert rejected.status_code == 409
    assert rejected.json() == {
        "status": "conflict",
        "code": "missing_ocr_review_draft_revisions",
        "file_ids": [primary_id],
    }


def test_final_confirmation_rejects_malformed_revision_map_before_cache_mutation(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    import app.main as batch_app

    with TestClient(batch_app.app) as client:
        owner_id = _client_session_id(client)
        row, _repository, _draft_store = _configure_bound_file(
            tmp_path,
            monkeypatch,
            owner_id=owner_id,
        )
        file_id = int(row["id"])
        batch_app._ocr_cache[file_id] = "Committed OCR"
        payload = _autosave_payload(
            file_id,
            expected_revision=None,
            seller="Rejected seller",
            ocr_text="Rejected OCR",
        )
        payload["draft_review_revisions_json"] = "not-json"

        rejected = client.post("/batch/process/confirmed", data=payload)
        cached_text = batch_app._ocr_cache[file_id]

    batch_app._ocr_cache.pop(file_id, None)
    assert rejected.status_code == 409
    assert rejected.json() == {
        "status": "conflict",
        "code": "invalid_ocr_review_draft_revisions",
    }
    assert cached_text == "Committed OCR"


def test_successful_multi_document_confirmation_saves_every_draft_then_finalizes(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    import app.main as batch_app

    launched: list[object] = []
    monkeypatch.setattr(
        batch_app,
        "_launch_confirmed_batch_finalization",
        launched.append,
    )
    monkeypatch.setattr(batch_app, "batch_processor", BatchProcessor())
    with TestClient(batch_app.app) as client:
        owner_id = _client_session_id(client)
        primary_row, repository, draft_store = _configure_bound_file(
            tmp_path,
            monkeypatch,
            owner_id=owner_id,
        )
        supporting_row = _insert_bound_file(
            repository,
            draft_store,
            owner_id=owner_id,
            filename="packing-list.pdf",
            source=b"synthetic supporting document",
            is_primary=False,
        )
        primary_id = int(primary_row["id"])
        supporting_id = int(supporting_row["id"])
        client.post(
            "/batch/ocr/draft",
            data=_autosave_payload(
                primary_id,
                expected_revision=None,
                seller="Primary initial",
            ),
        )
        client.post(
            "/batch/ocr/draft",
            data=_autosave_payload(
                supporting_id,
                expected_revision=None,
                seller="Supporting initial",
            ),
        )
        confirmed_fields = {
            "field_document_review_confirmed": "true",
            "field_goods_candidates_reviewed": "true",
        }
        payload = _autosave_payload(
            supporting_id,
            expected_revision=0,
            seller="Supporting committed",
        )
        payload.update(confirmed_fields)
        payload["field_review_state_json"] = json.dumps(
            {
                str(primary_id): {
                    "field_seller": "Primary committed",
                    **confirmed_fields,
                },
                str(supporting_id): {
                    "field_seller": "Supporting committed",
                    **confirmed_fields,
                },
            }
        )
        payload["draft_review_revisions_json"] = json.dumps(
            {str(primary_id): 0, str(supporting_id): 0}
        )

        accepted = client.post("/batch/process/confirmed", data=payload)
        persisted_primary = repository.get_for_owner(owner_id, primary_id)
        persisted_supporting = repository.get_for_owner(owner_id, supporting_id)

    batch_app._ocr_cache.pop(primary_id, None)
    batch_app._ocr_cache.pop(supporting_id, None)
    assert accepted.status_code == 202
    assert len(launched) == 1
    assert persisted_primary is not None
    assert persisted_supporting is not None
    primary_reference = OcrReviewDraftReference.model_validate_json(
        persisted_primary["ocr_review_draft_ref_json"]
    )
    supporting_reference = OcrReviewDraftReference.model_validate_json(
        persisted_supporting["ocr_review_draft_ref_json"]
    )
    primary_draft = draft_store.load(primary_reference.draft_id)
    supporting_draft = draft_store.load(supporting_reference.draft_id)
    assert primary_draft.revision == 1
    assert supporting_draft.revision == 1
    assert primary_draft.scalar_corrections["field_seller"] == "Primary committed"
    assert supporting_draft.scalar_corrections["field_seller"] == (
        "Supporting committed"
    )


def test_multi_document_conflict_is_rejected_before_any_draft_or_cache_mutation(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """All submitted revisions must pass before any durable or cache write."""

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    import app.main as batch_app

    with TestClient(batch_app.app) as client:
        owner_id = _client_session_id(client)
        primary_row, repository, draft_store = _configure_bound_file(
            tmp_path,
            monkeypatch,
            owner_id=owner_id,
        )
        supporting_row = _insert_bound_file(
            repository,
            draft_store,
            owner_id=owner_id,
            filename="packing-list.pdf",
            source=b"synthetic supporting document",
            is_primary=False,
        )
        primary_id = int(primary_row["id"])
        supporting_id = int(supporting_row["id"])
        client.post(
            "/batch/ocr/draft",
            data=_autosave_payload(
                primary_id,
                expected_revision=None,
                seller="Primary initial",
            ),
        )
        client.post(
            "/batch/ocr/draft",
            data=_autosave_payload(
                supporting_id,
                expected_revision=None,
                seller="Supporting initial",
            ),
        )
        client.post(
            "/batch/ocr/draft",
            data=_autosave_payload(
                primary_id,
                expected_revision=0,
                seller="Primary newer",
            ),
        )
        primary_before = repository.get_for_owner(owner_id, primary_id)
        supporting_before = repository.get_for_owner(owner_id, supporting_id)
        assert primary_before is not None
        assert supporting_before is not None
        primary_reference = OcrReviewDraftReference.model_validate_json(
            primary_before["ocr_review_draft_ref_json"]
        )
        supporting_reference = OcrReviewDraftReference.model_validate_json(
            supporting_before["ocr_review_draft_ref_json"]
        )
        primary_draft_before = draft_store.load(primary_reference.draft_id)
        supporting_draft_before = draft_store.load(supporting_reference.draft_id)
        cached_page_results_before = list(
            batch_app._ocr_page_result_cache[supporting_id]
        )
        cached_layout_before = batch_app._ocr_layout_artifact_cache[supporting_id]
        cached_bundle = DocumentBundle(bundle_id="preserve-on-conflict")
        batch_app._document_bundle_cache[supporting_id] = cached_bundle
        batch_app._document_enrichment_complete_ids.add(supporting_id)
        batch_app._ocr_verified_file_ids.add(supporting_id)

        payload = _autosave_payload(
            supporting_id,
            expected_revision=0,
            seller="Supporting stale submit",
            ocr_text="Stale supporting OCR",
        )
        payload["field_review_state_json"] = json.dumps(
            {
                str(primary_id): {"field_seller": "Primary stale submit"},
                str(supporting_id): {"field_seller": "Supporting stale submit"},
            }
        )
        payload["draft_review_revisions_json"] = json.dumps(
            {str(primary_id): 0, str(supporting_id): 0}
        )

        rejected = client.post("/batch/process/confirmed", data=payload)

        primary_after = repository.get_for_owner(owner_id, primary_id)
        supporting_after = repository.get_for_owner(owner_id, supporting_id)
        primary_draft_after = draft_store.load(primary_reference.draft_id)
        supporting_draft_after = draft_store.load(supporting_reference.draft_id)
        cached_text_after = batch_app._ocr_cache[supporting_id]
        cached_page_results_after = list(
            batch_app._ocr_page_result_cache[supporting_id]
        )
        cached_layout_after = batch_app._ocr_layout_artifact_cache[supporting_id]
        cached_bundle_after = batch_app._document_bundle_cache.get(supporting_id)
        enrichment_after = supporting_id in batch_app._document_enrichment_complete_ids
        verified_after = supporting_id in batch_app._ocr_verified_file_ids

    for cache in (
        batch_app._ocr_cache,
        batch_app._ocr_page_result_cache,
        batch_app._ocr_layout_artifact_cache,
        batch_app._document_bundle_cache,
    ):
        cache.pop(primary_id, None)
        cache.pop(supporting_id, None)
    batch_app._document_enrichment_complete_ids.discard(primary_id)
    batch_app._document_enrichment_complete_ids.discard(supporting_id)
    batch_app._ocr_verified_file_ids.discard(primary_id)
    batch_app._ocr_verified_file_ids.discard(supporting_id)

    assert rejected.status_code == 409
    assert rejected.json() == {
        "status": "conflict",
        "code": "ocr_review_draft_revision_conflict",
        "current_revision": 1,
    }
    assert _durable_row(primary_after) == _durable_row(primary_before)
    assert _durable_row(supporting_after) == _durable_row(supporting_before)
    assert primary_draft_after == primary_draft_before
    assert supporting_draft_after == supporting_draft_before
    assert cached_text_after == "Synthetic commercial invoice OCR"
    assert cached_page_results_after == cached_page_results_before
    assert cached_layout_after == cached_layout_before
    assert cached_bundle_after is cached_bundle
    assert enrichment_after is True
    assert verified_after is True
