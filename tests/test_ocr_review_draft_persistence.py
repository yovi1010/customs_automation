"""Durable, revision-safe OCR review draft persistence tests."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from customs_assistant.batch.document_intelligence.review_commands import ReviewedGoodsRow
from customs_assistant.batch.ocr_artifacts import (
    OcrArtifactStore,
    OcrReviewDraft,
    OcrReviewDraftRevisionConflict,
    OcrReviewDraftStore,
    canonicalize_layout_artifact,
)
from customs_assistant.batch.ocr_quality import OcrLayoutArtifact
from customs_assistant.core.observations import ExactCustomsNumber
from tests.fixtures.ocr_layout_customs_case import invoice_layout_payload

if TYPE_CHECKING:
    from pathlib import Path


def _artifact(store: OcrArtifactStore) -> OcrLayoutArtifact:
    artifact = canonicalize_layout_artifact(
        OcrLayoutArtifact.model_validate(invoice_layout_payload()),
        source_content=b"synthetic-commercial-invoice",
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
