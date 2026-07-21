"""Active-path binding between OCR artifacts and durable reviewer drafts."""

from __future__ import annotations

import app.main as batch_app
from app.db.batch_files import BatchFileRepository
from customs_assistant.batch.ocr_artifacts import (
    OcrArtifactStore,
    OcrReviewDraftReference,
    OcrReviewDraftStore,
    canonicalize_layout_artifact,
)
from customs_assistant.batch.ocr_quality import OcrLayoutArtifact
from tests.fixtures.ocr_layout_customs_case import invoice_layout_payload


def _bound_file(tmp_path, monkeypatch):
    source = b"review-draft-active-path"
    artifact_store = OcrArtifactStore(tmp_path / "ocr-layout")
    artifact = canonicalize_layout_artifact(
        OcrLayoutArtifact.model_validate(invoice_layout_payload()),
        source_content=source,
        run_id="run-active-review-draft",
        provider_config_version=batch_app._ocr_provider_config_version(),
    )
    artifact_reference = artifact_store.save(artifact)
    draft_store = OcrReviewDraftStore(
        tmp_path / "ocr-review-drafts",
        artifact_store=artifact_store,
    )
    repository = BatchFileRepository(tmp_path / "batch-files.sqlite")
    inserted = repository.insert(
        filename="invoice.pdf",
        content=source,
        is_primary=True,
        session_id="owner-a",
        checksum_sha256=artifact_reference.source_sha256,
        intake_job_id="intake-a",
        evidence_id="evidence-a",
        mime_type="application/pdf",
        size_bytes=len(source),
        immutable_lineage_json="{}",
        ocr_artifact_ref_json=artifact_reference.model_dump_json(),
        ocr_review_draft_ref_json="",
        review_state_json="",
    )
    monkeypatch.setattr(batch_app, "batch_files", repository)
    monkeypatch.setattr(batch_app, "_ocr_layout_artifact_store", artifact_store)
    monkeypatch.setattr(batch_app, "_ocr_review_draft_store", draft_store)
    row = repository.get_for_owner("owner-a", int(inserted["id"]))
    assert row is not None
    return repository, artifact_store, draft_store, artifact, row


def _review_state(file_id: int) -> dict[int, dict[str, object]]:
    return {
        file_id: {
            "field_currency": "USD",
            "field_invoice_total": "41,859.00 USD",
            "field_document_review_confirmed": "true",
            "field_goods_candidate_1": "Synthetic chemical grade A",
            "field_goods_candidate_1_quantity": "13.3",
            "field_goods_candidate_1_unit": "MT",
            "field_goods_candidate_1_unit_price": "810 USD",
            "field_goods_candidate_1_value": "10,773.00 USD",
            "field_goods_candidate_1_decision": "use",
            "field_goods_candidate_2": "Synthetic chemical grade A",
            "field_goods_candidate_2_quantity": "39.6",
            "field_goods_candidate_2_unit": "MT",
            "field_goods_candidate_2_value": "31,086.00 USD",
            "field_goods_candidate_2_decision": "exclude",
        }
    }


def test_review_state_is_persisted_as_typed_draft_bound_to_exact_artifact(
    tmp_path,
    monkeypatch,
) -> None:
    repository, _artifact_store, draft_store, artifact, row = _bound_file(
        tmp_path,
        monkeypatch,
    )
    file_id = int(row["id"])
    state = _review_state(file_id)

    changed = batch_app._persist_review_state("owner-a", [row], state)

    assert changed == {file_id}
    persisted = repository.get_for_owner("owner-a", file_id)
    assert persisted is not None
    reference = OcrReviewDraftReference.model_validate_json(
        persisted["ocr_review_draft_ref_json"]
    )
    draft = draft_store.load(reference.draft_id)
    assert reference.base_artifact_id == artifact.artifact_id
    assert draft.base_artifact_id == artifact.artifact_id
    assert draft.base_artifact_sha256 == artifact.artifact_id
    assert draft.scalar_corrections["field_invoice_total"] == "41,859.00 USD"
    assert len(draft.reviewed_rows) == 1
    assert draft.reviewed_rows[0].quantity is not None
    assert draft.reviewed_rows[0].quantity.canonical == "13.3"
    assert draft.reviewed_rows[0].line_value is not None
    assert draft.reviewed_rows[0].line_value.canonical == "10773.00"
    assert draft.excluded_line_ids == ("field_goods_candidate_2",)


def test_restart_reads_authoritative_bound_draft_without_legacy_review_json(
    tmp_path,
    monkeypatch,
) -> None:
    repository, _artifact_store, _draft_store, _artifact, row = _bound_file(
        tmp_path,
        monkeypatch,
    )
    file_id = int(row["id"])
    state = _review_state(file_id)
    batch_app._persist_review_state("owner-a", [row], state)
    repository.update_for_owner("owner-a", file_id, {"review_state_json": ""})

    restarted_row = repository.get_for_owner("owner-a", file_id)
    assert restarted_row is not None

    assert batch_app._stored_review_state([restarted_row]) == state


def test_mismatched_artifact_and_draft_binding_fails_closed(
    tmp_path,
    monkeypatch,
) -> None:
    repository, artifact_store, _draft_store, _artifact, row = _bound_file(
        tmp_path,
        monkeypatch,
    )
    file_id = int(row["id"])
    state = _review_state(file_id)
    batch_app._persist_review_state("owner-a", [row], state)
    replacement = canonicalize_layout_artifact(
        OcrLayoutArtifact.model_validate(invoice_layout_payload()),
        source_content=b"different-source",
        run_id="run-replacement",
        provider_config_version=batch_app._ocr_provider_config_version(),
    )
    replacement_reference = artifact_store.save(replacement)
    repository.update_for_owner(
        "owner-a",
        file_id,
        {
            "ocr_artifact_ref_json": replacement_reference.model_dump_json(),
            "review_state_json": '{"unsafe":"legacy-fallback"}',
        },
    )
    mismatched_row = repository.get_for_owner("owner-a", file_id)
    assert mismatched_row is not None

    assert batch_app._stored_review_state([mismatched_row]) == {}
