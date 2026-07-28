"""Deterministic goods-line source lineage regression tests."""

from __future__ import annotations

from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DocumentBundle,
    GoodsLineCandidate,
)
from customs_assistant.batch.document_intelligence.review_state import (
    initialize_packet_review_state,
)
from customs_assistant.core.observations import ExactCustomsNumber
from customs_assistant.observability.metrics import metrics_registry


def _fact(key: str, value: str) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=DeclarationFactCategory.GOODS,
        value=value,
        label=key,
    )


def _line(*, candidate_ids: list[str] | None = None) -> DeclarationGoodsLine:
    return DeclarationGoodsLine(
        line_id="canonical-line",
        description=_fact("goods.canonical-line.description", "PVC resin."),
        quantity=_fact("goods.canonical-line.quantity", "10"),
        value=_fact("goods.canonical-line.line_value", "100.00"),
        currency=_fact("goods.canonical-line.currency", "EUR"),
        source_candidate_ids=candidate_ids or [],
    )


def _candidate(candidate_id: str, observation_id: str, *, description: str = "PVC resin") -> GoodsLineCandidate:
    return GoodsLineCandidate(
        candidate_id=candidate_id,
        description=description,
        exact_quantity=ExactCustomsNumber.parse("10", locale="en", currency=None),
        exact_value=ExactCustomsNumber.parse("100.00", locale="en", currency="EUR"),
        currency="EUR",
        observation_ids=[observation_id],
    )


def _reviewed_observations(bundle: DocumentBundle) -> tuple[str, ...]:
    ledger, _ = initialize_packet_review_state(
        packet_id="packet-lineage",
        owner_id="owner-lineage",
        bundle=bundle,
    )
    return ledger.current_snapshot.reviewed_rows[0].observation_ids


def test_explicit_candidate_lineage_survives_candidate_reordering() -> None:
    metrics_registry.reset()
    bundle = DocumentBundle(merged_goods_candidates=[
        _candidate("candidate-other", "obs-other", description="Other goods"),
        _candidate("candidate-source", "obs-source"),
    ])
    bundle.declaration_facts.goods.lines = [_line(candidate_ids=["candidate-source"])]

    assert _reviewed_observations(bundle) == ("obs-source",)
    assert "document_ai.goods_source_relink.success" not in (
        metrics_registry.snapshot().counters
    )


def test_legacy_line_relinks_only_one_normalized_exact_match() -> None:
    metrics_registry.reset()
    bundle = DocumentBundle(merged_goods_candidates=[
        _candidate("candidate-other", "obs-other", description="Other goods"),
        _candidate("candidate-source", "obs-source", description="  pvc resin  "),
    ])
    bundle.declaration_facts.goods.lines = [_line()]

    assert _reviewed_observations(bundle) == ("obs-source",)
    assert (
        metrics_registry.snapshot().counters[
            "document_ai.goods_source_relink.success"
        ]
        == 1
    )


def test_ambiguous_legacy_line_is_not_linked_by_array_position() -> None:
    metrics_registry.reset()
    bundle = DocumentBundle(merged_goods_candidates=[
        _candidate("candidate-a", "obs-a"),
        _candidate("candidate-b", "obs-b"),
    ])
    bundle.declaration_facts.goods.lines = [_line()]

    assert _reviewed_observations(bundle) == ()
    assert (
        metrics_registry.snapshot().counters[
            "document_ai.goods_source_relink.failure"
        ]
        == 1
    )
