"""Regressions for AUDIT-BATCH-013 declaration-grade golden packets."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from customs_assistant.testing.packet_corpus import (
    CorpusPrediction,
    evaluate_corpus,
    load_corpus_manifest,
)

CORPUS_PATH = Path("tests/fixtures/packet_corpus/manifest.json")


def test_set5_and_set8_have_all_three_declaration_readiness_variants() -> None:
    """Synthetic declaration packets cover both audited business patterns."""

    manifest = load_corpus_manifest(CORPUS_PATH)
    declaration_packets = [packet for packet in manifest.packets if packet.source_pattern in {"SET_5", "SET_8"}]

    assert len(declaration_packets) == 6
    for source_pattern in ("SET_5", "SET_8"):
        variants = {
            packet.expected_readiness for packet in declaration_packets if packet.source_pattern == source_pattern
        }
        assert variants == {"ready", "needs_review", "blocked"}
    assert all(packet.release_gate_required for packet in declaration_packets)


def test_declaration_packets_label_every_required_customs_layer() -> None:
    """Labels span evidence segmentation through declaration readiness."""

    manifest = load_corpus_manifest(CORPUS_PATH)
    for packet in manifest.packets:
        if packet.source_pattern not in {"SET_5", "SET_8"}:
            continue
        labels = packet.declaration_labels
        assert labels is not None
        assert labels.segments
        assert labels.lines
        assert labels.tariff_groups
        assert labels.effective_measures
        assert labels.supplementary_units
        assert labels.readiness == packet.expected_readiness
        assert all(line.source_row_ids for line in labels.lines)
        assert all(line.group_id for line in labels.lines)
        assert all(line.classification_status for line in labels.lines)
        assert all(line.origin_status for line in labels.lines)
        assert any(adjustment.treatment in {"addition", "exclusion"} for adjustment in labels.valuation_adjustments)


def test_perfect_declaration_corpus_passes_zero_silent_error_gate() -> None:
    """A complete exact replay exposes all required declaration metrics."""

    manifest = load_corpus_manifest(CORPUS_PATH)
    report = evaluate_corpus(
        manifest,
        [CorpusPrediction.from_expected(packet) for packet in manifest.packets],
    )

    for metric_name in (
        "field_precision",
        "field_recall",
        "exact_money_currency_match",
        "group_consistency",
        "blocking_issue_recall",
        "silent_loss_rate",
    ):
        metric = report.metrics[metric_name]
        assert metric.status == "ready"
        assert metric.value == (0.0 if metric_name == "silent_loss_rate" else 1.0)
    assert report.counts["declaration_delta_count"] == 0
    assert report.release_gate.critical_silent_error_count == 0
    assert report.release_gate.can_promote is True


def test_ready_declaration_delta_blocks_release_as_critical_silent_error() -> None:
    """A wrong ready-state classification can never pass the corpus gate."""

    manifest = load_corpus_manifest(CORPUS_PATH)
    predictions = [CorpusPrediction.from_expected(packet) for packet in manifest.packets]
    target_index = next(
        index
        for index, packet in enumerate(manifest.packets)
        if packet.source_pattern == "SET_8" and packet.expected_readiness == "ready"
    )
    target = predictions[target_index]
    assert target.declaration_labels is not None
    wrong_classification = {line_id: "9999999999" for line_id in target.declaration_labels.classification_codes}
    predictions[target_index] = target.model_copy(
        update={
            "declaration_labels": target.declaration_labels.model_copy(
                update={"classification_codes": wrong_classification}
            )
        }
    )

    report = evaluate_corpus(manifest, predictions)

    assert report.counts["declaration_delta_count"] >= 1
    assert report.release_gate.critical_silent_error_count >= 1
    assert report.release_gate.can_promote is False
    assert "set8_declaration_ready" in report.release_gate.failed_required_packet_ids


def test_missing_required_packet_blocks_release_even_without_observed_delta() -> None:
    """The release gate fails closed when a required packet was not replayed."""

    manifest = load_corpus_manifest(CORPUS_PATH)
    omitted_id = "set5_declaration_blocked"
    predictions = [
        CorpusPrediction.from_expected(packet) for packet in manifest.packets if packet.packet_id != omitted_id
    ]

    report = evaluate_corpus(manifest, predictions)

    assert report.release_gate.can_promote is False
    assert report.release_gate.missing_required_packet_ids == [omitted_id]


def test_declaration_fixture_checksum_is_enforced(tmp_path: Path) -> None:
    """Golden labels cannot change without updating the reviewed root manifest."""

    fixture_root = tmp_path / "packet_corpus"
    shutil.copytree(CORPUS_PATH.parent, fixture_root)
    fixture_path = fixture_root / "declaration_grade_set5_set8.json"
    fixture_path.write_text(
        fixture_path.read_text(encoding="utf-8").replace("Phosphoric acid 85%", "Phosphoric acid changed", 1),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="checksum"):
        load_corpus_manifest(fixture_root / "manifest.json")
