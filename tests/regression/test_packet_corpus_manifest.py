"""Contract tests for the declaration-grade packet corpus manifest."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from customs_assistant.testing.packet_corpus import (
    CorpusManifest,
    CorpusPrediction,
    evaluate_corpus,
    load_corpus_manifest,
    render_corpus_report_json,
    render_corpus_report_markdown,
)

CORPUS_ROOT = Path("tests/fixtures/packet_corpus")


def test_committed_manifest_is_valid_versioned_and_complete() -> None:
    manifest = load_corpus_manifest(CORPUS_ROOT / "manifest.json")

    assert manifest.schema_version == "packet_corpus.v1"
    assert manifest.corpus_version == "2026-07-11"
    assert manifest.license == "CC0-1.0"
    assert manifest.privacy_classification == "synthetic"
    assert {packet.split for packet in manifest.packets} == {"development", "held_out"}
    assert len(manifest.packets) >= 18

    for family in manifest.tier_1_document_families:
        statuses = {
            packet.expected_readiness
            for packet in manifest.packets
            if family in {document.document_type for document in packet.documents}
        }
        assert {"ready", "needs_review", "blocked"} <= statuses


@pytest.mark.parametrize("duplicate_field", ["packet_id", "document_id", "source_hash"])
def test_manifest_rejects_duplicate_stable_identifiers(duplicate_field: str) -> None:
    payload = _minimal_manifest_payload()
    first_document = payload["packets"][0]["documents"][0]
    second_document = payload["packets"][1]["documents"][0]
    if duplicate_field == "packet_id":
        payload["packets"][1]["packet_id"] = payload["packets"][0]["packet_id"]
    else:
        second_document[duplicate_field] = first_document[duplicate_field]

    with pytest.raises(ValidationError, match="duplicate"):
        CorpusManifest.model_validate(payload)


def test_manifest_rejects_expected_labels_without_provenance() -> None:
    payload = _minimal_manifest_payload()
    payload["packets"][0]["expected_facts"][0]["source_refs"] = []

    with pytest.raises(ValidationError, match="source_refs"):
        CorpusManifest.model_validate(payload)


def test_runtime_contract_does_not_import_held_out_expected_payloads() -> None:
    import customs_assistant.testing.packet_corpus as packet_corpus

    source = Path(packet_corpus.__file__).read_text(encoding="utf-8").lower()
    assert "held_out/expected" not in source
    assert "held_out\\expected" not in source


def test_report_serialization_and_ordering_are_deterministic() -> None:
    manifest = load_corpus_manifest(CORPUS_ROOT / "manifest.json")
    predictions = [CorpusPrediction.from_expected(packet) for packet in reversed(manifest.packets[:3])]

    first = evaluate_corpus(manifest, predictions)
    second = evaluate_corpus(manifest, list(reversed(predictions)))

    assert first == second
    assert [packet.packet_id for packet in first.packets] == sorted(packet.packet_id for packet in first.packets)
    assert render_corpus_report_json(first) == render_corpus_report_json(second)
    assert render_corpus_report_markdown(first) == render_corpus_report_markdown(second)
    assert json.loads(render_corpus_report_json(first))["schema_version"] == "packet_corpus_report.v1"


def _minimal_manifest_payload() -> dict[str, object]:
    base = {
        "schema_version": "packet_corpus.v1",
        "corpus_version": "test",
        "license": "CC0-1.0",
        "privacy_classification": "synthetic",
        "tier_1_document_families": ["commercial_invoice"],
        "supported_languages": ["en"],
        "scan_quality_bands": ["clean"],
    }
    packets = []
    for index in (1, 2):
        packets.append(
            {
                "packet_id": f"packet_{index}",
                "split": "development" if index == 1 else "held_out",
                "packet_shape": "single_document",
                "expected_readiness": "ready",
                "documents": [
                    {
                        "document_id": f"doc_{index}",
                        "source_hash": f"sha256:{index:064d}",
                        "document_type": "commercial_invoice",
                        "role": "primary_goods_invoice",
                        "language": "en",
                        "scan_quality": "clean",
                        "page_range": [1],
                    }
                ],
                "expected_facts": [
                    {
                        "fact_id": f"fact_{index}",
                        "field_key": "invoice_number",
                        "value": f"SYN-{index}",
                        "source_refs": [{"document_id": f"doc_{index}", "page": 1}],
                    }
                ],
                "expected_rows": [],
                "expected_links": [],
                "expected_issues": [],
            }
        )
    return {**base, "packets": packets}
