"""Tests for MVP-205: Direct-transport question in import flow.

Validates that:
- Transit through a third country requires non-manipulation evidence.
- Direct transport yields a clean preferential result.
- The direct_transport_required status triggers the correct substage.
- ConversationContext and OriginRequest carry the direct_transport field.
"""

from unittest.mock import MagicMock, patch

import pytest

from customs_assistant.core.models import (
    ConversationContext,
    OriginEvidence,
    OriginEvidenceBundle,
    OriginRequest,
    OriginSubStage,
)
from customs_assistant.origin.engine import OriginEngine


@pytest.fixture
def engine() -> OriginEngine:
    config = MagicMock()
    config.llm_provider = "mock"
    config.llm_model = "mock"
    config.language = "en"
    return OriginEngine(config)


class TestDirectTransportImportFlow:
    """Test the direct-transport question in _import_flow."""

    @pytest.mark.asyncio
    async def test_transit_requires_non_manipulation_evidence(self, engine: OriginEngine) -> None:
        """When proof exists but goods transited through third country,
        preferential status is blocked until non-manipulation evidence exists."""
        request = OriginRequest(
            trade_direction="import",
            hs_code="070200",
            partner_country="TR",
            proof_of_origin_available=True,
            direct_transport=False,
        )
        with patch.object(
            engine, "_resolve_agreement", return_value=("eu_turkey", [])
        ):
            result = await engine._import_flow(request)

        assert result.status == "requires_more_info"
        assert result.next_field == "direct_transport_or_non_manipulation"
        assert any(
            "non-manipulation evidence" in w.lower() or "non-manipulation" in w.lower()
            for w in result.warnings
        ), f"Expected non-manipulation warning, got: {result.warnings}"

    @pytest.mark.asyncio
    async def test_direct_yields_clean_preferential(self, engine: OriginEngine) -> None:
        """When proof exists and goods travelled directly, preferential status
        is returned without warnings."""
        request = OriginRequest(
            trade_direction="import",
            hs_code="070200",
            partner_country="TR",
            proof_of_origin_available=True,
            direct_transport=True,
        )
        with patch.object(
            engine, "_resolve_agreement", return_value=("eu_turkey", [])
        ):
            result = await engine._import_flow(request)

        assert result.status == "preferential"
        assert len(result.warnings) == 0
        assert "directly" in result.explanation.lower()

    @pytest.mark.asyncio
    async def test_non_manipulation_evidence_yields_preferential(self, engine: OriginEngine) -> None:
        """Confirmed non-manipulation evidence satisfies the transport condition."""

        request = OriginRequest(
            trade_direction="import",
            hs_code="070200",
            partner_country="TR",
            proof_of_origin_available=True,
            proof_of_origin_type="A.TR",
            direct_transport=False,
            evidence=OriginEvidenceBundle(
                direct_transport=OriginEvidence(
                    evidence_type="non_alteration",
                    status="present",
                    value="Customs control certificate confirms non-manipulation during transit.",
                    document_reference="transport-cert:12",
                )
            ),
        )
        with patch.object(
            engine, "_resolve_agreement", return_value=("eu_turkey", [])
        ):
            result = await engine._import_flow(request)

        assert result.status == "preferential"
        assert "non-manipulation" in result.explanation.lower()

    @pytest.mark.asyncio
    async def test_direct_transport_not_set_returns_question(
        self, engine: OriginEngine
    ) -> None:
        """When proof exists but direct_transport is None, the flow
        returns direct_transport_required and asks the question."""
        request = OriginRequest(
            trade_direction="import",
            hs_code="070200",
            partner_country="TR",
            proof_of_origin_available=True,
            direct_transport=None,
        )
        with patch.object(
            engine, "_resolve_agreement", return_value=("eu_turkey", [])
        ):
            result = await engine._import_flow(request)

        assert result.status == "direct_transport_required"
        assert result.next_field == "direct_transport"
        assert "direct" in result.next_question.lower()

    @pytest.mark.asyncio
    async def test_direct_transport_question_mentions_country(
        self, engine: OriginEngine
    ) -> None:
        """The question text includes the partner country name."""
        request = OriginRequest(
            trade_direction="import",
            hs_code="070200",
            partner_country="KR",
            proof_of_origin_available=True,
            direct_transport=None,
        )
        with patch.object(
            engine, "_resolve_agreement", return_value=("eu_korea", [])
        ):
            result = await engine._import_flow(request)

        assert "KR" in result.next_question


class TestDirectTransportConversationContext:
    """Test that ConversationContext and OriginSubStage are correctly wired."""

    def test_origin_substage_has_direct_transport(self) -> None:
        assert OriginSubStage.ASK_DIRECT_TRANSPORT.value == "ask_direct_transport"

    def test_conversation_context_has_direct_transport(self) -> None:
        ctx = ConversationContext()
        assert ctx.direct_transport is None

    def test_conversation_context_direct_transport_set(self) -> None:
        ctx = ConversationContext(direct_transport=True)
        assert ctx.direct_transport is True

    def test_origin_request_has_direct_transport(self) -> None:
        req = OriginRequest(
            trade_direction="import",
            hs_code="070200",
            partner_country="TR",
            direct_transport=False,
        )
        assert req.direct_transport is False
