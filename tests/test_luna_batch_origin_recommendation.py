"""Offline tests for snapshot bound Luna origin recommendations."""

from __future__ import annotations

import asyncio
import json

from customs_assistant.origin.batch_recommendation import (
    BatchOriginRecommendationRequest,
    OriginRecommendationEvidence,
    recommend_batch_origin,
)
from customs_assistant.batch.declaration_origin import (
    DeclarationOriginPreferenceResult,
    DeclarationOriginPreferenceStatus,
    attach_batch_origin_recommendation,
)


SNAPSHOT = "a" * 64


class StaticProvider:
    """Return a fixed JSON recommendation and record whether it was called."""

    def __init__(self, payload: dict[str, object]) -> None:
        self.payload = payload
        self.calls = 0

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        *,
        json_mode: bool = False,
    ) -> str:
        self.calls += 1
        assert json_mode is True
        assert "REX identity alone is not proof" in (system or "")
        assert SNAPSHOT in prompt
        return json.dumps(self.payload)


class FailedProvider:
    """Simulate an unavailable model without a live API request."""

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        *,
        json_mode: bool = False,
    ) -> str:
        _ = (prompt, system, json_mode)
        raise TimeoutError("synthetic provider outage")


def _request(
    *,
    line_id: str = "line-1",
    snapshot: str = SNAPSHOT,
    current_snapshot: str = SNAPSHOT,
    evidence: tuple[OriginRecommendationEvidence, ...] | None = None,
) -> BatchOriginRecommendationRequest:
    return BatchOriginRecommendationRequest(
        snapshot_sha256=snapshot,
        current_snapshot_sha256=current_snapshot,
        line_id=line_id,
        group_id="shared-classification-group",
        goods_description="synthetic steel fastener",
        deterministic_status="missing_evidence",
        evidence=evidence
        or (
            OriginRecommendationEvidence(
                evidence_id="obs-origin",
                kind="observation",
                label="country marking",
                value="Made in TR",
                origin_evidence_kind="country_marking",
            ),
            OriginRecommendationEvidence(
                evidence_id="rule:0",
                kind="rule",
                label="preferential rule",
                value="Product specific rule for the tariff heading",
            ),
        ),
    )


def _payload(**changes: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "status": "recommended",
        "stated_country_of_origin": "TR",
        "supported_non_preferential_origin": "TR",
        "potential_preference_country": None,
        "movement_status": "not_checked",
        "missing_evidence": ["valid proof of preferential origin"],
        "observation_citations": ["obs-origin"],
        "rule_citations": ["rule:0"],
        "reason": "The packet states origin as TR; preference proof is missing.",
    }
    payload.update(changes)
    return payload


def test_recommendation_requires_current_snapshot_and_valid_citations() -> None:
    provider = StaticProvider(_payload())

    stale = asyncio.run(
        recommend_batch_origin(
            _request(snapshot="b" * 64),
            provider=provider,
        )
    )
    fabricated = asyncio.run(
        recommend_batch_origin(
            _request(),
            provider=StaticProvider(_payload(observation_citations=["invented-observation"])),
        )
    )

    assert stale.status == "not_checked"
    assert stale.snapshot_sha256 == SNAPSHOT
    assert "stale" in stale.reason
    assert provider.calls == 0
    assert fabricated.status == "not_checked"
    assert "unknown observation" in fabricated.reason


def test_rex_identity_or_atr_movement_cannot_support_origin_claims() -> None:
    rex_only = _request(
        evidence=(
            OriginRecommendationEvidence(
                evidence_id="obs-rex",
                kind="observation",
                label="REX identity",
                value="Exporter REX number",
                origin_evidence_kind="rex_identity",
            ),
            OriginRecommendationEvidence(
                evidence_id="rule:0",
                kind="rule",
                label="rule",
                value="Preference rule",
            ),
        )
    )
    atr_only = _request(
        evidence=(
            OriginRecommendationEvidence(
                evidence_id="obs-atr",
                kind="observation",
                label="A.TR",
                value="A.TR movement certificate",
                origin_evidence_kind="movement_evidence",
            ),
            OriginRecommendationEvidence(
                evidence_id="rule:0",
                kind="rule",
                label="rule",
                value="Preference rule",
            ),
        )
    )
    claimed = _payload(
        potential_preference_country="TR",
        observation_citations=["obs-rex"],
    )
    rex_result = asyncio.run(recommend_batch_origin(rex_only, provider=StaticProvider(claimed)))
    atr_claimed = _payload(
        potential_preference_country="TR",
        observation_citations=["obs-atr"],
    )
    atr_result = asyncio.run(recommend_batch_origin(atr_only, provider=StaticProvider(atr_claimed)))

    assert rex_result.status == "not_checked"
    assert "REX identity" in rex_result.reason
    assert atr_result.status == "not_checked"
    assert "movement or REX" in atr_result.reason


def test_country_claim_must_match_the_country_in_its_cited_observation() -> None:
    request = _request(
        evidence=(
            OriginRecommendationEvidence(
                evidence_id="obs-pl",
                kind="observation",
                label="country marking",
                value="Made in PL",
                origin_evidence_kind="country_marking",
            ),
            OriginRecommendationEvidence(
                evidence_id="rule:0",
                kind="rule",
                label="preferential rule",
                value="Product specific rule for the tariff heading",
            ),
        )
    )
    result = asyncio.run(
        recommend_batch_origin(
            request,
            provider=StaticProvider(
                _payload(
                    stated_country_of_origin="TR",
                    supported_non_preferential_origin="TR",
                    observation_citations=["obs-pl"],
                )
            ),
        )
    )

    assert result.status == "not_checked"
    assert result.stated_country_of_origin is None
    assert result.supported_non_preferential_origin is None
    assert "country claim is not supported" in result.reason


def test_recommendations_remain_per_line_with_shared_classification_group() -> None:
    first = asyncio.run(
        recommend_batch_origin(_request(line_id="line-1"), provider=StaticProvider(_payload()))
    )
    second_request = _request(line_id="line-2", evidence=(
        OriginRecommendationEvidence(
            evidence_id="obs-origin-2",
            kind="observation",
            label="country marking",
            value="Made in PL",
            origin_evidence_kind="country_marking",
        ),
        OriginRecommendationEvidence(
            evidence_id="rule:0",
            kind="rule",
            label="preferential rule",
            value="Product specific rule",
        ),
    ))
    second_payload = _payload(
        stated_country_of_origin="PL",
        supported_non_preferential_origin="PL",
        observation_citations=["obs-origin-2"],
    )
    second = asyncio.run(
        recommend_batch_origin(second_request, provider=StaticProvider(second_payload))
    )

    assert first.group_id == second.group_id
    assert first.line_id == "line-1"
    assert second.line_id == "line-2"
    assert first.supported_non_preferential_origin == "TR"
    assert second.supported_non_preferential_origin == "PL"
    assert first.observation_citations != second.observation_citations


def test_provider_outage_returns_explicit_not_checked_result() -> None:
    result = asyncio.run(recommend_batch_origin(_request(), provider=FailedProvider()))

    assert result.status == "not_checked"
    assert result.snapshot_sha256 == SNAPSHOT
    assert result.line_id == "line-1"
    assert result.missing_evidence


def test_model_domain_conflict_becomes_review_action_without_changing_eligibility() -> None:
    recommendation = asyncio.run(
        recommend_batch_origin(
            _request(),
            provider=StaticProvider(
                _payload(
                    potential_preference_country="TR",
                    missing_evidence=[],
                )
            ),
        )
    )
    deterministic = DeclarationOriginPreferenceResult(
        line_id="line-1",
        taric_code="7318159000",
        status=DeclarationOriginPreferenceStatus.DOES_NOT_QUALIFY,
        preference_eligible=False,
    )

    combined = attach_batch_origin_recommendation(deterministic, recommendation)

    assert combined.status is DeclarationOriginPreferenceStatus.DOES_NOT_QUALIFY
    assert combined.preference_eligible is False
    assert combined.batch_recommendation is not None
    assert combined.batch_recommendation.status == "abstained"
    assert any(action.category == "recommendation_conflict" for action in combined.review_actions)

    from customs_assistant.batch.decision_pipeline import _apply_declaration_origin_to_item
    from customs_assistant.batch.models import ProcessedLineItem

    item = ProcessedLineItem(line_number=1, description="Synthetic fastener")
    _apply_declaration_origin_to_item(item, combined)
    assert item.origin_review_required
    assert item.origin_recommendation_review_reasons
