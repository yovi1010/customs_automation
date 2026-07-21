"""Durable, revision-safe OCR review draft persistence tests."""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from customs_assistant.batch.document_intelligence.review_commands import ReviewedGoodsRow
from customs_assistant.batch.ocr_artifacts import (
    OcrArtifactStore,
    OcrReviewDraft,
    OcrReviewDraftRevisionConflict,
    OcrReviewDraftStore,
    _exclusive_file_lock,
    artifact_content_hash,
    canonicalize_layout_artifact,
    ocr_artifact_document_id,
)
from customs_assistant.batch.ocr_quality import OcrLayoutArtifact
from customs_assistant.core.observations import ExactCustomsNumber
from tests.fixtures.ocr_layout_customs_case import invoice_layout_payload


def _artifact(
    store: OcrArtifactStore,
    *,
    source_content: bytes = b"synthetic-commercial-invoice",
) -> OcrLayoutArtifact:
    artifact = canonicalize_layout_artifact(
        OcrLayoutArtifact.model_validate(invoice_layout_payload()),
        source_content=source_content,
        run_id="run-review-draft",
        created_at=None,
    )
    store.save(artifact)
    return artifact


def _rows() -> tuple[ReviewedGoodsRow, ...]:
    return (
        ReviewedGoodsRow(
            line_id="source-row-1",
            description="Synthetic chemical grade A",
            quantity=ExactCustomsNumber.parse("13.3", locale="en-US"),
            unit="MT",
            unit_price=ExactCustomsNumber.parse("810", locale="en-US", currency="USD"),
            line_value=ExactCustomsNumber.parse("10773", locale="en-US", currency="USD"),
            currency="USD",
            observation_ids=("obs-row-1",),
        ),
        ReviewedGoodsRow(
            line_id="source-row-2",
            description="Synthetic chemical grade A",
            quantity=ExactCustomsNumber.parse("39.6", locale="en-US"),
            unit="MT",
            unit_price=ExactCustomsNumber.parse("785", locale="en-US", currency="USD"),
            line_value=ExactCustomsNumber.parse("31086", locale="en-US", currency="USD"),
            currency="USD",
            observation_ids=("obs-row-2",),
        ),
    )


def _draft(artifact: OcrLayoutArtifact, *, revision: int = 0) -> OcrReviewDraft:
    return OcrReviewDraft(
        draft_id="job-1:commercial-invoice",
        document_id=artifact.document_id,
        base_artifact_id=artifact.artifact_id,
        base_artifact_sha256=artifact.artifact_id,
        source_sha256=artifact.source_sha256,
        revision=revision,
        scalar_corrections={
            "invoice.number": "SYN-2026-0042",
            "invoice.currency": "USD",
        },
        reviewed_rows=_rows(),
        excluded_line_ids=("source-row-2",),
        confirmed_field_keys=("invoice.currency", "invoice.total_amount"),
    )


def _stores(root: Path) -> tuple[OcrArtifactStore, OcrReviewDraftStore]:
    artifact_store = OcrArtifactStore(root / "ocr-artifacts")
    return artifact_store, OcrReviewDraftStore(
        root / "review-drafts",
        artifact_store=artifact_store,
    )


def test_review_draft_survives_restart_with_typed_rows_and_review_state(tmp_path: Path) -> None:
    artifact_store, draft_store = _stores(tmp_path)
    artifact = _artifact(artifact_store)
    draft = _draft(artifact)

    saved = draft_store.save(draft, expected_revision=None)

    _, restarted_store = _stores(tmp_path)
    reloaded = restarted_store.load(draft.draft_id)

    assert saved == draft
    assert reloaded == draft
    assert reloaded.scalar_corrections == {
        "invoice.currency": "USD",
        "invoice.number": "SYN-2026-0042",
    }
    assert reloaded.reviewed_rows[0].quantity is not None
    assert reloaded.reviewed_rows[0].quantity.canonical == "13.3"
    assert reloaded.reviewed_rows[1].unit_price is not None
    assert reloaded.reviewed_rows[1].unit_price.canonical == "785"
    assert reloaded.excluded_line_ids == ("source-row-2",)
    assert reloaded.confirmed_field_keys == (
        "invoice.currency",
        "invoice.total_amount",
    )
    assert reloaded.revision == 0


def test_new_review_draft_persists_direct_source_binding(tmp_path: Path) -> None:
    artifact_store, draft_store = _stores(tmp_path)
    artifact = _artifact(artifact_store)
    submitted = _draft(artifact).model_copy(update={"source_sha256": None})

    saved = draft_store.save(submitted, expected_revision=None)
    persisted = next(draft_store.root.glob("*.json")).read_text(encoding="utf-8")

    assert saved.source_sha256 == artifact.source_sha256
    assert json.loads(persisted)["source_sha256"] == artifact.source_sha256


def test_canonical_artifact_derives_non_empty_document_id_from_source() -> None:
    """New artifacts never retain an empty provider document identity."""

    source = b"synthetic-empty-id-source"
    payload = invoice_layout_payload()
    payload["document_id"] = ""

    first = canonicalize_layout_artifact(
        OcrLayoutArtifact.model_validate(payload),
        source_content=source,
        run_id="canonical-empty-id-first",
    )
    second = canonicalize_layout_artifact(
        OcrLayoutArtifact.model_validate(payload),
        source_content=source,
        run_id="canonical-empty-id-second",
    )

    assert first.document_id
    assert first.document_id == second.document_id
    assert first.document_id == ocr_artifact_document_id(first)


def test_legacy_empty_document_id_binds_draft_stably_across_restart(
    tmp_path: Path,
) -> None:
    """A content-addressed legacy artifact receives one stable logical identity."""

    artifact_store, draft_store = _stores(tmp_path)
    source = b"synthetic-legacy-empty-document-id"
    source_sha256 = hashlib.sha256(source).hexdigest()
    payload = invoice_layout_payload()
    payload.update(
        {
            "schema_version": "2.0",
            "artifact_id": "",
            "document_id": "",
            "run_id": "legacy-empty-id",
            "source_sha256": source_sha256,
            "provider_config_version": "legacy",
            "created_at": "2026-01-01T00:00:00+00:00",
        }
    )
    legacy = OcrLayoutArtifact.model_validate(payload)
    legacy = legacy.model_copy(update={"artifact_id": artifact_content_hash(legacy)})
    artifact_store.root.mkdir(parents=True)
    artifact_path = artifact_store.root / f"{legacy.artifact_id}.json"
    artifact_path.write_text(legacy.model_dump_json(indent=2), encoding="utf-8")
    rebound_document_id = ocr_artifact_document_id(legacy)
    draft = OcrReviewDraft(
        draft_id="legacy-empty-id-review",
        document_id=rebound_document_id,
        base_artifact_id=legacy.artifact_id,
        base_artifact_sha256=legacy.artifact_id,
        source_sha256=source_sha256,
        revision=0,
        scalar_corrections={"field_document_review_confirmed": "true"},
    )

    draft_store.save(draft, expected_revision=None)
    restarted_artifact_store, restarted_draft_store = _stores(tmp_path)

    assert restarted_artifact_store.load(legacy.artifact_id).document_id == ""
    assert restarted_draft_store.load(draft.draft_id).document_id == rebound_document_id
    assert ocr_artifact_document_id(
        restarted_artifact_store.load(legacy.artifact_id)
    ) == rebound_document_id


def test_review_draft_compare_and_swap_rejects_stale_save(tmp_path: Path) -> None:
    artifact_store, draft_store = _stores(tmp_path)
    artifact = _artifact(artifact_store)
    initial = _draft(artifact)
    draft_store.save(initial, expected_revision=None)
    updated = initial.model_copy(
        deep=True,
        update={
            "revision": 1,
            "scalar_corrections": {
                **initial.scalar_corrections,
                "invoice.total_amount": "41859.00",
            },
        },
    )
    draft_store.save(updated, expected_revision=0)
    stale = initial.model_copy(
        deep=True,
        update={
            "revision": 1,
            "scalar_corrections": {
                **initial.scalar_corrections,
                "invoice.total_amount": "99999.00",
            },
        },
    )

    with pytest.raises(OcrReviewDraftRevisionConflict) as conflict:
        draft_store.save(stale, expected_revision=0)

    assert conflict.value.expected_revision == 0
    assert conflict.value.current_revision == 1
    assert draft_store.load(initial.draft_id) == updated


def test_multi_draft_compare_and_swap_checks_every_revision_before_writing(
    tmp_path: Path,
) -> None:
    artifact_store, draft_store = _stores(tmp_path)
    artifact = _artifact(artifact_store)
    first = _draft(artifact).model_copy(update={"draft_id": "packet:first"})
    second = _draft(artifact).model_copy(update={"draft_id": "packet:second"})
    draft_store.save_many(((first, None), (second, None)))
    newer_second = second.model_copy(
        update={"revision": 1, "scalar_corrections": {"invoice.number": "NEWER"}}
    )
    draft_store.save(newer_second, expected_revision=0)
    proposed_first = first.model_copy(
        update={"revision": 1, "scalar_corrections": {"invoice.number": "PROPOSED"}}
    )
    stale_second = second.model_copy(
        update={"revision": 1, "scalar_corrections": {"invoice.number": "STALE"}}
    )

    with pytest.raises(OcrReviewDraftRevisionConflict):
        draft_store.save_many(((proposed_first, 0), (stale_second, 0)))

    assert draft_store.load(first.draft_id) == first
    assert draft_store.load(second.draft_id) == newer_second


def test_concurrent_multi_draft_saves_use_one_lock_order_without_deadlock(
    tmp_path: Path,
) -> None:
    artifact_store, draft_store = _stores(tmp_path)
    artifact = _artifact(artifact_store)
    first = _draft(artifact).model_copy(update={"draft_id": "packet:first"})
    second = _draft(artifact).model_copy(update={"draft_id": "packet:second"})
    draft_store.save_many(((first, None), (second, None)))

    def save_pair(label: str, *, reverse: bool) -> str:
        proposed_first = first.model_copy(
            update={"revision": 1, "scalar_corrections": {"writer": label}}
        )
        proposed_second = second.model_copy(
            update={"revision": 1, "scalar_corrections": {"writer": label}}
        )
        operations = (
            ((proposed_second, 0), (proposed_first, 0))
            if reverse
            else ((proposed_first, 0), (proposed_second, 0))
        )
        try:
            draft_store.save_many(operations)
        except OcrReviewDraftRevisionConflict:
            return "conflict"
        return "saved"

    with ThreadPoolExecutor(max_workers=2) as executor:
        first_result = executor.submit(save_pair, "first", reverse=False)
        second_result = executor.submit(save_pair, "second", reverse=True)
        results = {
            first_result.result(timeout=5),
            second_result.result(timeout=5),
        }

    assert results == {"saved", "conflict"}
    assert draft_store.load(first.draft_id).revision == 1
    assert draft_store.load(second.draft_id).revision == 1


def test_crash_left_stale_review_draft_lock_is_reclaimed(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    artifact_store = OcrArtifactStore(tmp_path / "ocr-artifacts")
    draft_store = OcrReviewDraftStore(
        tmp_path / "review-drafts",
        artifact_store=artifact_store,
        lock_timeout_seconds=0.05,
    )
    artifact = _artifact(artifact_store)
    draft = _draft(artifact)
    draft_store.root.mkdir(parents=True)
    lock_path = draft_store._path(draft.draft_id).with_suffix(".lock")
    lock_path.write_text("", encoding="utf-8")
    stale_time = time.time() - 3600
    os.utime(lock_path, (stale_time, stale_time))

    assert draft_store.save(draft, expected_revision=None) == draft
    assert not lock_path.exists()
    assert lock_path.name in caplog.text
    assert "SYN-2026-0042" not in caplog.text


def test_live_review_draft_lock_is_not_stolen_after_stale_threshold(
    tmp_path: Path,
) -> None:
    lock_path = tmp_path / "live.lock"
    entered = threading.Event()
    release = threading.Event()

    def hold_lock() -> None:
        with _exclusive_file_lock(
            lock_path,
            timeout_seconds=0.2,
            stale_seconds=0.01,
        ):
            entered.set()
            release.wait(timeout=2)

    with ThreadPoolExecutor(max_workers=1) as executor:
        holder = executor.submit(hold_lock)
        assert entered.wait(timeout=1)
        time.sleep(0.02)
        with pytest.raises(TimeoutError), _exclusive_file_lock(
            lock_path,
            timeout_seconds=0.03,
            stale_seconds=0.01,
        ):
            pytest.fail("a live writer's lock must not be stolen")
        release.set()
        holder.result(timeout=2)

    assert not lock_path.exists()


def test_two_contenders_recover_one_stale_lock_with_one_successful_write(
    tmp_path: Path,
) -> None:
    artifact_store = OcrArtifactStore(tmp_path / "ocr-artifacts")
    draft_store = OcrReviewDraftStore(
        tmp_path / "review-drafts",
        artifact_store=artifact_store,
        lock_timeout_seconds=1,
        lock_stale_seconds=0.01,
    )
    artifact = _artifact(artifact_store)
    draft = _draft(artifact)
    draft_store.root.mkdir(parents=True)
    lock_path = draft_store._path(draft.draft_id).with_suffix(".lock")
    lock_path.write_text("", encoding="utf-8")
    stale_time = time.time() - 60
    os.utime(lock_path, (stale_time, stale_time))

    def save() -> str:
        try:
            draft_store.save(draft, expected_revision=None)
        except OcrReviewDraftRevisionConflict:
            return "conflict"
        return "saved"

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(save)
        second = executor.submit(save)
        results = {first.result(timeout=2), second.result(timeout=2)}

    assert results == {"saved", "conflict"}
    assert draft_store.load(draft.draft_id) == draft
    assert not lock_path.exists()


def test_fresh_orphan_lock_times_out_before_stale_threshold(tmp_path: Path) -> None:
    lock_path = tmp_path / "fresh.lock"
    lock_path.write_text("", encoding="utf-8")

    with pytest.raises(TimeoutError), _exclusive_file_lock(
        lock_path,
        timeout_seconds=0.02,
        stale_seconds=60,
    ):
        pytest.fail("a fresh unknown lock must not be reclaimed")

    assert lock_path.exists()


def test_transient_lock_sharing_violation_retries_until_acquired(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Windows-style sharing violation remains bounded lock contention."""

    lock_path = tmp_path / "sharing-violation.lock"
    original_open = os.open
    attempts = 0

    def open_with_one_sharing_violation(
        path: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        flags: int,
        mode: int = 0o777,
    ) -> int:
        nonlocal attempts
        if Path(path) == lock_path and flags & os.O_EXCL and attempts == 0:
            attempts += 1
            raise PermissionError("synthetic Windows sharing violation")
        return original_open(path, flags, mode)

    monkeypatch.setattr(os, "open", open_with_one_sharing_violation)

    with _exclusive_file_lock(
        lock_path,
        timeout_seconds=0.2,
        stale_seconds=60,
    ):
        assert lock_path.exists()

    assert attempts == 1
    assert not lock_path.exists()


def test_review_draft_never_mutates_or_rewrites_source_ocr_artifact(tmp_path: Path) -> None:
    artifact_store, draft_store = _stores(tmp_path)
    artifact = _artifact(artifact_store)
    artifact_path = artifact_store.root / f"{artifact.artifact_id}.json"
    original_bytes = artifact_path.read_bytes()
    corrected = _draft(artifact).model_copy(
        deep=True,
        update={
            "scalar_corrections": {"invoice.seller": "Reviewer supplied seller"},
        },
    )

    draft_store.save(corrected, expected_revision=None)

    assert artifact_path.read_bytes() == original_bytes
    assert artifact_store.load(artifact.artifact_id) == artifact
    assert "Reviewer supplied seller" not in artifact_path.read_text(encoding="utf-8")


def test_review_draft_rejects_unknown_or_mismatched_base_artifact(tmp_path: Path) -> None:
    artifact_store, draft_store = _stores(tmp_path)
    artifact = _artifact(artifact_store)

    with pytest.raises(ValueError, match="base artifact hash"):
        draft_store.save(
            _draft(artifact).model_copy(update={"base_artifact_sha256": "f" * 64}),
            expected_revision=None,
        )

    with pytest.raises(ValueError, match="source hash"):
        draft_store.save(
            _draft(artifact).model_copy(update={"source_sha256": "f" * 64}),
            expected_revision=None,
        )

    with pytest.raises(FileNotFoundError):
        draft_store.save(
            _draft(artifact).model_copy(update={"base_artifact_id": "e" * 64}),
            expected_revision=None,
        )


def test_review_draft_is_removed_with_its_retained_source(tmp_path: Path) -> None:
    artifact_store, draft_store = _stores(tmp_path)
    artifact = _artifact(artifact_store)
    draft = _draft(artifact)
    draft_store.save(draft, expected_revision=None)

    assert draft_store.delete_by_source_sha256(artifact.source_sha256) == 1

    with pytest.raises(FileNotFoundError):
        draft_store.load(draft.draft_id)


def test_review_draft_source_purge_survives_missing_base_artifact(tmp_path: Path) -> None:
    artifact_store, draft_store = _stores(tmp_path)
    artifact = _artifact(artifact_store)
    draft = _draft(artifact)
    draft_store.save(draft, expected_revision=None)
    assert artifact_store.delete_by_source_sha256(artifact.source_sha256) == 1

    assert draft_store.delete_by_source_sha256(artifact.source_sha256) == 1
    assert not tuple(draft_store.root.glob("*.json"))


def test_review_draft_source_purge_removes_committed_and_temporary_payloads(
    tmp_path: Path,
) -> None:
    artifact_store, draft_store = _stores(tmp_path)
    artifact = _artifact(artifact_store)
    draft = _draft(artifact)
    draft_store.save(draft, expected_revision=None)
    committed = next(draft_store.root.glob("*.json"))
    temporary = committed.with_suffix(".json.tmp")
    temporary.write_bytes(committed.read_bytes())

    assert draft_store.delete_by_source_sha256(artifact.source_sha256) == 2
    assert not committed.exists()
    assert not temporary.exists()


def test_review_draft_source_purge_preserves_unrelated_payloads(tmp_path: Path) -> None:
    artifact_store, draft_store = _stores(tmp_path)
    first_artifact = _artifact(artifact_store, source_content=b"first-source")
    second_artifact = _artifact(artifact_store, source_content=b"second-source")
    first = _draft(first_artifact).model_copy(update={"draft_id": "draft:first"})
    second = _draft(second_artifact).model_copy(update={"draft_id": "draft:second"})
    draft_store.save_many(((first, None), (second, None)))
    committed = sorted(draft_store.root.glob("*.json"))
    for path in committed:
        path.with_suffix(".json.tmp").write_bytes(path.read_bytes())

    assert draft_store.delete_by_source_sha256(first_artifact.source_sha256) == 2
    assert draft_store.load(second.draft_id) == second
    remaining_temporary = tuple(draft_store.root.glob("*.json.tmp"))
    assert len(remaining_temporary) == 1
    assert OcrReviewDraft.model_validate_json(
        remaining_temporary[0].read_text(encoding="utf-8")
    ).draft_id == second.draft_id


def test_legacy_review_draft_is_purged_through_available_artifact(tmp_path: Path) -> None:
    artifact_store, draft_store = _stores(tmp_path)
    artifact = _artifact(artifact_store)
    draft = _draft(artifact)
    draft_store.root.mkdir(parents=True)
    path = draft_store._path(draft.draft_id)
    legacy_payload = draft.model_dump(mode="json", exclude={"source_sha256"})
    path.write_text(json.dumps(legacy_payload), encoding="utf-8")

    loaded = draft_store.load(draft.draft_id)
    assert loaded.source_sha256 is None
    assert draft_store.delete_by_source_sha256(artifact.source_sha256) == 1
    assert not path.exists()


def test_corrupt_review_draft_payload_is_not_logged_during_source_purge(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _artifact_store, draft_store = _stores(tmp_path)
    draft_store.root.mkdir(parents=True)
    sensitive_marker = "SYNTHETIC-REVIEWER-CORRECTION"
    corrupt = draft_store.root / "partial.json.tmp"
    corrupt.write_text(f'{{"scalar_corrections":"{sensitive_marker}"', encoding="utf-8")

    assert draft_store.delete_by_source_sha256("a" * 64) == 0
    assert corrupt.exists()
    assert sensitive_marker not in caplog.text
