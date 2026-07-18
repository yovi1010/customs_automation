"""Hand-calculated tests for declaration-grade packet quality metrics."""

from __future__ import annotations

from customs_assistant.testing.packet_corpus import (
    BinaryCounts,
    CorpusPrediction,
    evaluate_corpus,
    load_corpus_manifest,
    wilson_interval,
)


def test_binary_counts_use_exact_hand_calculated_precision_and_recall() -> None:
    counts = BinaryCounts(true_positive=3, false_positive=1, false_negative=2, abstained=1)

    assert counts.precision().value == 0.75
    assert counts.recall().value == 0.6
    assert counts.silent_loss_rate().value == 0.0


def test_abstention_is_separate_from_wrong_auto_accept() -> None:
    counts = BinaryCounts(
        true_positive=94,
        false_positive=1,
        false_negative=5,
        abstained=20,
        auto_accepted_correct=94,
        auto_accepted_wrong=1,
    )

    assert counts.auto_accept_precision().numerator == 94
    assert counts.auto_accept_precision().denominator == 95
    assert counts.abstention_rate().numerator == 20
    assert counts.abstention_rate().denominator == 120


def test_silent_missing_is_separate_from_surfaced_false_negative() -> None:
    counts = BinaryCounts(true_positive=8, false_negative=1, silent_missing=2)

    recall = counts.recall()
    silent_loss = counts.silent_loss_rate()
    assert (recall.numerator, recall.denominator, recall.value) == (8, 11, 8 / 11)
    assert (silent_loss.numerator, silent_loss.denominator, silent_loss.value) == (2, 11, 2 / 11)


def test_wilson_interval_and_zero_denominator_are_explicit() -> None:
    low, high = wilson_interval(50, 100)
    assert round(low, 6) == 0.403832
    assert round(high, 6) == 0.596168

    metric = BinaryCounts().precision()
    assert metric.status == "not_checked"
    assert metric.value is None
    assert metric.confidence_interval_95 is None


def test_wilson_interval_is_clamped_at_probability_boundaries() -> None:
    assert wilson_interval(0, 74)[0] == 0.0
    assert wilson_interval(74, 74)[1] == 1.0


def test_source_anchor_validity_has_an_exact_expected_observation_denominator() -> None:
    manifest = load_corpus_manifest("tests/fixtures/packet_corpus/manifest.json")
    packet = manifest.packets[0]
    prediction = CorpusPrediction.from_expected(packet)
    prediction.source_refs.pop(next(iter(prediction.source_refs)))

    report = evaluate_corpus(
        manifest.model_copy(update={"packets": [packet]}, deep=True),
        [prediction],
    )

    metric = report.metrics["source_anchor_validity"]
    assert metric.denominator == len(packet.expected_facts) + len(packet.expected_rows) + len(packet.expected_issues)
    assert metric.numerator == metric.denominator - 1
