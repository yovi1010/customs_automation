from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime, timedelta

import pytest

from customs_assistant.batch.ocr_artifacts import OcrArtifactStore, canonicalize_layout_artifact
from customs_assistant.batch.ocr_quality import OcrLayoutArtifact
from tests.fixtures.ocr_layout_customs_case import invoice_layout_payload


def _artifact() -> OcrLayoutArtifact:
    payload = invoice_layout_payload()
    page = payload["pages"][0]  # type: ignore[index]
    page["rotation_degrees"] = 90  # type: ignore[index]
    page["reading_order"] = ["p1-b-title"]  # type: ignore[index]
    cell = page["tables"][0]["cells"][0]  # type: ignore[index]
    cell["row_span"] = 2  # type: ignore[index]
    cell["column_span"] = 3  # type: ignore[index]
    return canonicalize_layout_artifact(
        OcrLayoutArtifact.model_validate(payload),
        source_content=b"synthetic-invoice-pdf",
        run_id="run-001",
        provider_config_version="mistral-ocr-latest:html",
    )


def test_content_addressed_round_trip_preserves_layout(tmp_path) -> None:
    artifact = _artifact()
    store = OcrArtifactStore(tmp_path)
    reference = store.save(artifact)
    restored = store.load(reference.artifact_id)

    assert restored == artifact
    assert restored.source_sha256 == hashlib.sha256(b"synthetic-invoice-pdf").hexdigest()
    assert restored.artifact_id == reference.artifact_id
    assert restored.pages[0].rotation_degrees == 90
    assert restored.pages[0].reading_order == ["p1-b-title"]
    assert restored.pages[0].tables[0].cells[0].row_span == 2
    assert restored.pages[0].tables[0].cells[0].column_span == 3


def test_store_is_immutable_and_restart_safe(tmp_path) -> None:
    artifact = _artifact()
    OcrArtifactStore(tmp_path).save(artifact)
    restarted = OcrArtifactStore(tmp_path)
    assert restarted.load(artifact.artifact_id) == artifact

    path = tmp_path / f"{artifact.artifact_id}.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["normalized_text"] = "tampered"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="content hash"):
        restarted.load(artifact.artifact_id)


def test_backward_compatible_load_marks_missing_geometry(tmp_path) -> None:
    legacy = {
        "document_id": "legacy-doc",
        "provider": "legacy",
        "source": "cache",
        "normalized_text": "legacy page text",
        "pages": [{"page_number": 1, "blocks": [{"text": "legacy page text"}]}],
    }
    restored = OcrArtifactStore(tmp_path).load_payload(legacy)

    assert restored.schema_version == "2.0"
    assert restored.pages[0].page_id == "page-1"
    assert restored.layout_capability == "missing_geometry"
    assert "layout_geometry_unavailable" in restored.extraction_warnings


def test_duplicate_pages_are_rejected() -> None:
    payload = invoice_layout_payload()
    payload["pages"] = [payload["pages"][0], payload["pages"][0]]  # type: ignore[index]
    with pytest.raises(ValueError, match="duplicate page"):
        canonicalize_layout_artifact(
            OcrLayoutArtifact.model_validate(payload),
            source_content=b"duplicate",
            run_id="run-duplicate",
        )


def test_stale_atomic_write_files_are_removed_without_touching_fresh_files(
    tmp_path,
) -> None:
    """Periodic retention removes abandoned OCR writes after the shared TTL."""

    store = OcrArtifactStore(tmp_path)
    stale = tmp_path / "stale.json.tmp"
    fresh = tmp_path / "fresh.json.tmp"
    stale.write_text("incomplete", encoding="utf-8")
    fresh.write_text("incomplete", encoding="utf-8")
    old = datetime.now(UTC) - timedelta(days=1)
    os.utime(stale, (old.timestamp(), old.timestamp()))

    assert store.cleanup_stale_temporary_files(
        cutoff=datetime.now(UTC) - timedelta(hours=2)
    ) == 1
    assert not stale.exists()
    assert fresh.exists()
