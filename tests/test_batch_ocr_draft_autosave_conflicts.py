"""OCR draft autosave route and revision-conflict regression tests."""

from __future__ import annotations

import base64
import json
from typing import TYPE_CHECKING

from itsdangerous import TimestampSigner
from starlette.testclient import TestClient

from app.db.batch_files import BatchFileRepository
from customs_assistant.batch.ocr_artifacts import (
    OcrArtifactStore,
    OcrReviewDraftReference,
    OcrReviewDraftStore,
    canonicalize_layout_artifact,
)
from customs_assistant.batch.ocr_quality import OcrLayoutArtifact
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

    batch_app._ocr_cache.pop(file_id, None)
    batch_app._ocr_execution_state.pop(file_id, None)
    assert reloaded.status_code == 200
    assert 'name="expected_revision"' in reloaded.text
    assert 'value="0"' in reloaded.text
    assert "Reviewer seller" in reloaded.text
    assert 'data-ocr-draft-save-state="idle"' in reloaded.text
    assert "resp.status === 409" in reloaded.text
    assert "draftRevisionInput.value = String(data.revision)" in reloaded.text
    assert "window.__batchOcrDraftConflict = true" in reloaded.text
    assert "pendingDraftText" in reloaded.text
    assert 'id="ocr-draft-conflict-reload"' in reloaded.text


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
    batch_app._ocr_cache.pop(file_id, None)
