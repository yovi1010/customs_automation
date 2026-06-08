"""Tests for Chat advisory versus Batch filing origin semantics."""

from __future__ import annotations

import pytest

from customs_assistant.core.models import (
    ConfidenceLevel,
    OriginClaimEvidencePack,
    OriginFlowResult,
    OriginRequest,
    OriginResult,
)
from customs_assistant.core.services import OriginService


class PreferentialPackEngine:
    """Engine double that returns a preferential flow with a configured pack."""

    def __init__(
        self,
        pack: OriginClaimEvidencePack,
        *,
        accepted_proofs: list[str] | None = None,
        origin_result: OriginResult | None = None,
    ) -> None:
        self.pack = pack
        self.accepted_proofs = accepted_proofs or ["REX"]
        self.origin_result = origin_result

    async def determine_origin(self, request: OriginRequest) -> OriginFlowResult:
        """Return a preferential result for finality-channel assertions."""

        return OriginFlowResult(
            status="preferential",
            trade_direction=request.trade_direction,
            agreement=self.pack.agreement_name,
            accepted_proofs=self.accepted_proofs,
            origin_result=self.origin_result,
            explanation="Proof and transport facts indicate preference can be claimed.",
            origin_evidence_pack=self.pack,
        )


def _pack(
    *,
    readiness: str = "filing_ready",
    missing_evidence: list[str] | None = None,
    review_reasons: list[str] | None = None,
) -> OriginClaimEvidencePack:
    return OriginClaimEvidencePack(
        agreement_slug="gsp_standard",
        agreement_name="GSP Standard",
        claim_basis="statement_on_origin",
        exporter_authorization_type="rex",
        readiness=readiness,  # type: ignore[arg-type]
        missing_evidence=missing_evidence or [],
        review_reasons=review_reasons or [],
        source_quality="full",
    )


def _request(
    *,
    channel: str = "chat_advisory",
    proof_type: str | None = "Statement on origin with REX BDREX12345",
    direct_transport: bool | None = True,
) -> OriginRequest:
    return OriginRequest(
        trade_direction="import",
        hs_code="8501100000",
        partner_country="Bangladesh",
        proof_of_origin_available=True,
        proof_of_origin_type=proof_type,
        direct_transport=direct_transport,
        origin_decision_channel=channel,  # type: ignore[arg-type]
    )


@pytest.mark.asyncio
async def test_chat_advisory_likely_qualifies_despite_filing_corpus_gap() -> None:
    """Chat keeps a document-backed advisory likely outcome despite filing gaps."""

    service = OriginService(
        PreferentialPackEngine(
            _pack(
                readiness="review_required",
                missing_evidence=["origin_corpus_coverage"],
                review_reasons=["Agreement corpus is incomplete for filing readiness."],
            )
        )
    )

    result = await service.determine_origin(_request())

    assert result.status == "preferential"
    assert result.finality == "final"
    assert result.preference_eligible is True
    assert result.advisory_origin_status == "likely_qualifies"
    assert result.filing_readiness == "review_required"
    assert result.filing_required_evidence == ["origin_corpus_coverage"]
    assert result.blocking_reasons == []
    assert "Likely qualifies, provided" in result.explanation


@pytest.mark.asyncio
async def test_default_batch_channel_remains_strict_for_filing_corpus_gap() -> None:
    """Default origin service behavior remains declaration-filing strict."""

    service = OriginService(
        PreferentialPackEngine(
            _pack(
                readiness="review_required",
                missing_evidence=["origin_corpus_coverage"],
                review_reasons=["Agreement corpus is incomplete for filing readiness."],
            )
        )
    )

    result = await service.determine_origin(_request(channel="batch_filing"))

    assert result.status == "requires_more_info"
    assert result.finality == "requires_input"
    assert result.preference_eligible is None
    assert result.filing_readiness == "review_required"
    assert "origin_corpus_coverage" in result.required_evidence


@pytest.mark.asyncio
async def test_chat_generic_documents_still_asks_for_proof_type() -> None:
    """Chat advisory does not accept vague document possession as proof."""

    service = OriginService(
        PreferentialPackEngine(
            _pack(
                readiness="review_required",
                missing_evidence=["proof_or_licence_present", "origin_corpus_coverage"],
                review_reasons=["Provide the formal proof basis for the preference claim."],
            )
        )
    )

    result = await service.determine_origin(_request(proof_type=None))

    assert result.status == "requires_more_info"
    assert result.advisory_origin_status == "needs_more_facts"
    assert "proof_of_origin_type" in result.required_evidence
    assert "proof_or_licence_present" in result.required_evidence
    assert "origin_corpus_coverage" not in result.required_evidence
    assert result.next_question is not None
    assert "Which proof basis" in result.next_question


@pytest.mark.asyncio
async def test_chat_rex_alone_requires_statement_or_declaration() -> None:
    """REX alone remains exporter authorization, not the proof basis."""

    service = OriginService(
        PreferentialPackEngine(
            _pack(
                readiness="review_required",
                missing_evidence=["statement_on_origin"],
                review_reasons=["REX registration must be paired with a statement on origin."],
            )
        )
    )

    result = await service.determine_origin(_request(proof_type="REX BDREX12345"))

    assert result.status == "requires_more_info"
    assert result.advisory_origin_status == "needs_more_facts"
    assert "statement_on_origin" in result.required_evidence
    assert any("REX registration" in reason for reason in result.blocking_reasons)
    assert result.next_question is not None
    assert "not proof of origin by itself" in result.next_question


@pytest.mark.asyncio
async def test_chat_direct_transport_missing_still_blocks_advisory_preference() -> None:
    """Chat must still collect direct transport or non-manipulation evidence."""

    service = OriginService(PreferentialPackEngine(_pack()))

    result = await service.determine_origin(_request(direct_transport=False))

    assert result.status == "requires_more_info"
    assert result.advisory_origin_status == "needs_more_facts"
    assert "direct_transport_or_non_manipulation" in result.required_evidence


@pytest.mark.asyncio
async def test_nested_origin_result_retains_advisory_and_filing_fields() -> None:
    """Stored origin results keep the evidence pack and dual-channel fields."""

    pack = _pack(
        readiness="review_required",
        missing_evidence=["origin_corpus_coverage"],
        review_reasons=["Agreement corpus is incomplete for filing readiness."],
    )
    origin_result = OriginResult(
        hs_code="8501100000",
        agreement="GSP Standard",
        status="likely_qualifies",
        confidence=ConfidenceLevel.HIGH,
        explanation="Fixture origin result.",
    )
    service = OriginService(PreferentialPackEngine(pack, origin_result=origin_result))

    result = await service.determine_origin(_request())

    assert result.origin_result is not None
    assert result.origin_result.origin_evidence_pack == pack
    assert result.origin_result.advisory_origin_status == "likely_qualifies"
    assert result.origin_result.filing_readiness == "review_required"
    assert result.origin_result.filing_required_evidence == ["origin_corpus_coverage"]
