"""Tests for MVP-206: Non-preferential origin lite (LLM-only Art. 60 path).

Validates that:
- Assembly of imported components in the EU returns EU or country-based origin.
- Thin/insufficient info returns low confidence with 'undetermined' origin.
- The non_preferential_result dict is populated in the flow result.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from customs_assistant.core.models import (
    ConfidenceLevel,
    NonPreferentialResult,
    OriginEvidence,
    OriginEvidenceBundle,
    OriginRequest,
    OriginResult,
)
from customs_assistant.origin.engine import OriginEngine
from customs_assistant.origin.non_preferential_lite import (
    ANNEX_22_01_CHAPTERS,
    _parse_non_pref_response,
    determine_non_preferential_origin,
)


def _make_engine() -> OriginEngine:
    """Create an OriginEngine with LLM calls mocked."""
    mock_llm = AsyncMock()
    mock_llm.generate = AsyncMock(return_value="{}")
    with (
        patch("customs_assistant.origin.engine.get_llm_provider", return_value=mock_llm),
        patch("customs_assistant.origin.engine.get_origin_config") as mock_get_config,
        patch("customs_assistant.origin.engine.get_config") as mock_app_config,
    ):
        mock_config = MagicMock()
        mock_config.provider = MagicMock()
        mock_config.provider.value = "mock"
        mock_config.model = "mock-model"
        mock_get_config.return_value = mock_config
        mock_app_config.return_value.taric_version = "2026-01-01"
        return OriginEngine()


def _run(coro):
    import asyncio
    return asyncio.get_event_loop().run_until_complete(coro)


class TestNonPreferentialOriginLite:
    """Test the non-preferential origin LLM assessment."""

    def _covered_chapter_llm(self) -> AsyncMock:
        """Return an LLM mock that attempts a high-confidence Art. 60 result."""
        mock_llm = AsyncMock()
        mock_llm.generate = AsyncMock(return_value="""{
            "origin_country": "DE",
            "origin_country_name": "Germany",
            "rule_applied": "Art. 60 — last substantial processing",
            "processing_assessment": "The final processing is substantial.",
            "is_substantial": true,
            "confidence": "high",
            "confidence_reasoning": "The supplied manufacturing details are complete.",
            "explanation": "Germany is the non-preferential origin.",
            "art_61_check": "No minimal operation identified."
        }""")
        return mock_llm

    @pytest.mark.asyncio
    async def test_assembly_in_eu_of_chinese_components_returns_eu_or_china_with_explanation(
        self,
    ) -> None:
        """Assembly in the EU of Chinese components should return EU origin
        with an explanation citing Art. 60, or China if the assembly
        is deemed minimal."""
        mock_llm = AsyncMock()
        mock_llm.generate = AsyncMock(return_value="""{
            "origin_country": "EU",
            "origin_country_name": "European Union",
            "rule_applied": "Art. 60 — last substantial processing (assembly and programming in EU)",
            "processing_assessment": "The final assembly and programming in the EU constitutes substantial processing under Art. 60 because it results in a new product with different HS code.",
            "is_substantial": true,
            "confidence": "medium",
            "confidence_reasoning": "Assembly of imported components is a borderline case under Art. 60 — it depends on the complexity and economic significance of the processing.",
            "explanation": "Under UCC Art. 60, goods originate where the last substantial processing took place. Assembly and programming of imported Chinese components into finished laptops in the EU qualifies as substantial processing because it creates a new product (HS 8471) from raw components.",
            "art_61_check": "Simple assembly was considered and rejected because the processing involves component integration and software installation, which goes beyond minimal operations under Art. 61."
        }""")

        with patch("customs_assistant.origin.non_preferential_lite.get_llm_provider", return_value=mock_llm):
            result = await determine_non_preferential_origin(
                product_description="Laptop computers assembled in Germany from Chinese components",
                hs_code="8471.30",
                manufacturing_description="Assembly of imported components (screens, keyboards, motherboards from China) into finished laptops in Germany, including BIOS programming and quality testing.",
                bom="Chinese components: screens, keyboards, motherboards",
                source_country="CN",
            )

        assert result.origin_country in ("EU", "DE", "CN")
        assert result.confidence in ("high", "medium", "low")
        assert result.rule_applied  # Should reference Art. 60
        assert result.explanation  # Should not be empty
        assert result.decision_id.startswith("non-preferential-origin-")
        assert result.model_provider
        assert result.model_id
        assert len(result.prompt_sha) == 12
        assert result.taric_version

    @pytest.mark.asyncio
    async def test_thin_info_returns_low_confidence(self) -> None:
        """When manufacturing info is missing or vague, the result should
        have low confidence and 'undetermined' origin."""
        mock_llm = AsyncMock()
        mock_llm.generate = AsyncMock(return_value="""{
            "origin_country": "undetermined",
            "origin_country_name": "Undetermined",
            "rule_applied": "Art. 60 — insufficient information",
            "processing_assessment": "No manufacturing details provided; cannot assess whether processing is substantial.",
            "is_substantial": false,
            "confidence": "low",
            "confidence_reasoning": "No manufacturing description or BOM provided; origin cannot be reliably determined.",
            "explanation": "Without information about where the goods were manufactured or what processing was applied, non-preferential origin cannot be determined under Art. 60.",
            "art_61_check": "Not applicable — insufficient information to assess."
        }""")

        with patch("customs_assistant.origin.non_preferential_lite.get_llm_provider", return_value=mock_llm):
            result = await determine_non_preferential_origin(
                product_description="Some product",
                hs_code="",
                manufacturing_description="",
            )

        assert result.origin_country == "undetermined"
        assert result.confidence == "low"
        assert not result.is_substantial

    @pytest.mark.asyncio
    async def test_missing_manufacturing_description_uses_deterministic_precheck(self) -> None:
        """Obvious missing facts should not require an LLM to return low confidence."""

        mock_llm = AsyncMock()
        mock_llm.generate = AsyncMock(side_effect=AssertionError("LLM should not be called"))

        with patch("customs_assistant.origin.non_preferential_lite.get_llm_provider", return_value=mock_llm):
            result = await determine_non_preferential_origin(
                product_description="Some product",
                hs_code="850110",
                manufacturing_description="",
                source_country="CN",
            )

        assert result.origin_country == "undetermined"
        assert result.confidence == "low"
        assert result.manual_review_required is True
        assert result.is_substantial is False
        assert result.rule_applied == "Art. 60 pre-check — missing manufacturing details"
        mock_llm.generate.assert_not_called()

    @pytest.mark.asyncio
    async def test_simple_repacking_only_uses_deterministic_precheck(self) -> None:
        """Minimal-operation facts should be stable even with a mocked LLM provider."""

        mock_llm = AsyncMock()
        mock_llm.generate = AsyncMock(side_effect=AssertionError("LLM should not be called"))

        with patch("customs_assistant.origin.non_preferential_lite.get_llm_provider", return_value=mock_llm):
            first = await determine_non_preferential_origin(
                product_description="Retail packed screws",
                hs_code="7318150000",
                manufacturing_description="Goods are repacked and labelled in Germany.",
                source_country="CN",
            )
            second = await determine_non_preferential_origin(
                product_description="Retail packed screws",
                hs_code="7318150000",
                manufacturing_description="Goods are repacked and labelled in Germany.",
                source_country="CN",
            )

        assert first.origin_country == "undetermined"
        assert first.confidence == "low"
        assert first.manual_review_required is True
        assert first.art_61_check == "Simple operation/minimal processing blocker detected."
        assert first.processing_assessment == second.processing_assessment
        assert first.confidence_reasoning == second.confidence_reasoning
        mock_llm.generate.assert_not_called()

    @pytest.mark.asyncio
    async def test_textile_chapter_62_requires_annex_list_rule_review(self) -> None:
        """Textile chapters 50-63 require Annex 22-01 list-rule review."""
        mock_llm = self._covered_chapter_llm()

        with patch("customs_assistant.origin.non_preferential_lite.get_llm_provider", return_value=mock_llm):
            result = await determine_non_preferential_origin(
                product_description="Men's cotton trousers",
                hs_code="6203420000",
                manufacturing_description="Cutting and sewing in Germany from Chinese fabric.",
                source_country="CN",
            )

        assert 62 in ANNEX_22_01_CHAPTERS
        assert result.annex_22_01_check == "applicable_list_rule_required"
        assert result.annex_22_01_warning is not None
        assert result.manual_review_required is True
        assert result.confidence == "medium"

    @pytest.mark.asyncio
    async def test_chapter_84_machinery_requires_annex_manual_review(self) -> None:
        """Covered machinery chapters require manual review until rules are encoded."""
        mock_llm = self._covered_chapter_llm()

        with patch("customs_assistant.origin.non_preferential_lite.get_llm_provider", return_value=mock_llm):
            result = await determine_non_preferential_origin(
                product_description="Laptop computer",
                hs_code="8471300000",
                manufacturing_description="Final assembly and programming in Germany.",
                source_country="CN",
            )

        assert result.annex_22_01_check == "applicable_list_rule_required"
        assert result.manual_review_required is True
        assert result.confidence != "high"

    @pytest.mark.asyncio
    async def test_chapter_95_toy_is_not_annex_22_01_covered(self) -> None:
        """Non-covered chapters keep the previous Art. 60 behavior."""
        mock_llm = self._covered_chapter_llm()

        with patch("customs_assistant.origin.non_preferential_lite.get_llm_provider", return_value=mock_llm):
            result = await determine_non_preferential_origin(
                product_description="Plastic toy figure",
                hs_code="9503000000",
                manufacturing_description="Moulding and painting in Germany.",
                source_country="CN",
            )

        assert result.annex_22_01_check == "not_applicable"
        assert result.annex_22_01_warning is None
        assert result.manual_review_required is False
        assert result.confidence == "high"

    @pytest.mark.asyncio
    async def test_non_preferential_result_acknowledges_annex_22_02_certificate(self) -> None:
        """Non-preferential assessments carry the Annex 22-02 certificate reminder."""
        mock_llm = self._covered_chapter_llm()

        with patch("customs_assistant.origin.non_preferential_lite.get_llm_provider", return_value=mock_llm):
            result = await determine_non_preferential_origin(
                product_description="Plastic toy figure",
                hs_code="9503000000",
                manufacturing_description="Moulding and painting in Germany.",
                source_country="CN",
            )

        assert result.non_preferential_certificate_may_be_required is True
        assert result.certificate_warning is not None
        assert "Annex 22-02" in result.certificate_warning

    @pytest.mark.asyncio
    async def test_covered_chapter_high_confidence_allowed_after_manual_confirmation(self) -> None:
        """Manual list-rule confirmation allows a checked Annex result."""
        mock_llm = self._covered_chapter_llm()

        with patch("customs_assistant.origin.non_preferential_lite.get_llm_provider", return_value=mock_llm):
            result = await determine_non_preferential_origin(
                product_description="Knitted garment",
                hs_code="6109100000",
                manufacturing_description="Knitting and sewing in Germany.",
                source_country="CN",
                annex_22_01_list_rule_checked=True,
            )

        assert result.annex_22_01_check == "applicable_list_rule_checked"
        assert result.manual_review_required is False
        assert result.confidence == "high"

    @pytest.mark.asyncio
    async def test_annex_warning_is_prepended_to_prompt_for_covered_chapter(self) -> None:
        """Prompt snapshot: covered chapters prepend the Annex guardrail."""
        mock_llm = self._covered_chapter_llm()

        with patch("customs_assistant.origin.non_preferential_lite.get_llm_provider", return_value=mock_llm):
            await determine_non_preferential_origin(
                product_description="Women's jacket",
                hs_code="6204330000",
                manufacturing_description="Sewing in Germany.",
                source_country="CN",
            )

        prompt = mock_llm.generate.await_args.kwargs["prompt"]
        assert prompt.startswith("ANNEX 22-01 LIST-RULE GUARDRAIL")
        assert "Annex 22-01 list rules apply to HS/CN chapter 62" in prompt

    @pytest.mark.asyncio
    async def test_llm_failure_returns_undetermined(self) -> None:
        """When the LLM call fails entirely, the result should be undetermined
        with low confidence."""
        mock_llm = AsyncMock()
        mock_llm.generate = AsyncMock(side_effect=Exception("LLM unavailable"))

        with patch("customs_assistant.origin.non_preferential_lite.get_llm_provider", return_value=mock_llm):
            result = await determine_non_preferential_origin(
                product_description="Steel bolts from China",
                hs_code="7318.15",
            )

        assert result.origin_country == "undetermined"
        assert result.confidence == "low"

    def test_parse_non_pref_response_valid_json(self) -> None:
        """_parse_non_pref_response should handle valid JSON."""
        raw = """{
            "origin_country": "CN",
            "origin_country_name": "China",
            "rule_applied": "Art. 60",
            "processing_assessment": "Minimal operation",
            "is_substantial": false,
            "confidence": "high",
            "confidence_reasoning": "Simple repackaging",
            "explanation": "Repackaging does not confer origin",
            "art_61_check": "Art. 61(a) — repackaging"
        }"""
        result = _parse_non_pref_response(raw)
        assert result.origin_country == "CN"
        assert result.is_substantial is False
        assert result.confidence == "high"

    def test_parse_non_pref_response_invalid_json_falls_back(self) -> None:
        """_parse_non_pref_response should fall back to regex on bad JSON."""
        raw = 'Some text with "origin_country": "DE" and "confidence": "high" embedded'
        result = _parse_non_pref_response(raw)
        assert result.origin_country == "DE"
        assert result.confidence == "high"


class TestNonPreferentialInImportFlow:
    """Test that no_agreement status includes non_preferential_result."""

    @pytest.mark.asyncio
    async def test_no_agreement_includes_non_pref_result(self) -> None:
        """When no preferential agreement exists, the result should include
        a non_preferential_result dict from the Art. 60 assessment."""
        engine = _make_engine()
        request = OriginRequest(
            trade_direction="import",
            hs_code="6203.42",
            partner_country="KP",
        )
        with patch("customs_assistant.origin.engine.determine_non_preferential_origin") as mock_np:
            mock_np.return_value = NonPreferentialResult(
                origin_country="KP",
                origin_country_name="North Korea",
                rule_applied="Art. 60 — wholly obtained",
                processing_assessment="Goods wholly obtained in North Korea",
                is_substantial=True,
                confidence="medium",
                confidence_reasoning="Limited trade data available for North Korea",
                explanation="Goods wholly obtained in North Korea. Non-preferential origin is KP.",
                art_61_check="Not applicable",
            )
            result = await engine._import_flow(request)

        assert result.status == "no_agreement"
        assert result.non_preferential_result is not None
        assert result.non_preferential_result.origin_country == "KP"


class TestNonPreferentialAlwaysRuns:
    """MVP-206 audit fix: non-preferential must run alongside preferential.

    The ticket requires determine_non_preferential_origin to be called in
    ALL branches, not just the no-agreement branch.  These tests verify
    that preferential-confirmation paths also populate non_preferential_result.
    """

    def _mock_np_result(self) -> NonPreferentialResult:
        return NonPreferentialResult(
            origin_country="DE",
            origin_country_name="Germany",
            rule_applied="Art. 60 — last substantial processing",
            processing_assessment="Assembly in Germany qualifies as substantial.",
            is_substantial=True,
            confidence="medium",
            confidence_reasoning="Manufacturing details partially known",
            explanation="Non-preferential origin: DE (substantial processing under Art. 60).",
            art_61_check="Simple repackaging not applicable.",
        )

    @pytest.mark.asyncio
    async def test_import_flow_preferential_with_proof_includes_np(self) -> None:
        """Import flow: proof available, direct transport confirmed → preferential
        must include non_preferential_result."""
        engine = _make_engine()
        mock_np = AsyncMock(return_value=self._mock_np_result())

        request = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="KR",
            proof_of_origin_available=True,
            direct_transport=True,
        )
        with (
            patch("customs_assistant.origin.engine.determine_non_preferential_origin", mock_np),
            patch.object(engine, "_resolve_agreement", return_value=("eu_korea", [])),
        ):
            result = await engine._import_flow(request)

        assert result.status == "preferential", f"Expected preferential, got {result.status}"
        assert result.non_preferential_result is not None
        assert result.non_preferential_result.origin_country == "DE"
        mock_np.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_import_flow_blocks_preference_when_cumulation_proof_missing(self) -> None:
        """Import proof shortcut still blocks on missing cumulation evidence."""
        engine = _make_engine()
        mock_np = AsyncMock(return_value=self._mock_np_result())

        request = OriginRequest(
            trade_direction="import",
            hs_code="8501100000",
            partner_country="CH",
            proof_of_origin_available=True,
            proof_of_origin_type="EUR-MED",
            direct_transport=True,
            cumulation_applied=True,
            cumulation_type="diagonal",
            cumulation_partner_proof_available=False,
            pem_rule_compatibility_confirmed=True,
            evidence=OriginEvidenceBundle(
                supplier_declarations=[
                    OriginEvidence(
                        evidence_type="supplier_declaration",
                        status="present",
                        value="Supplier declaration on file.",
                    )
                ]
            ),
        )
        with (
            patch("customs_assistant.origin.engine.determine_non_preferential_origin", mock_np),
            patch.object(engine, "_resolve_agreement", return_value=("pem_2023", [])),
        ):
            result = await engine._import_flow(request)

        assert result.status == "requires_more_info"
        assert result.evidence_checklist is not None
        assert result.evidence_checklist.can_claim_preference is None
        assert any(
            item.requirement_id == "support:cumulation:diagonal_partner_proof"
            and item.status == "missing"
            for item in result.evidence_checklist.checklist_items
        )
        mock_np.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_preferential_status_is_independent_from_annex_warning(self) -> None:
        """Preferential origin status is not downgraded by companion non-pref warning."""
        engine = _make_engine()
        mock_np = AsyncMock(return_value=NonPreferentialResult(
            origin_country="DE",
            origin_country_name="Germany",
            rule_applied="Art. 60 — last substantial processing",
            processing_assessment="Assembly in Germany qualifies as substantial.",
            is_substantial=True,
            confidence="medium",
            confidence_reasoning="Annex 22-01 list rule must be checked.",
            explanation="Non-preferential origin is preliminary pending Annex 22-01 review.",
            art_61_check="Simple assembly not applicable.",
            annex_22_01_check="applicable_list_rule_required",
            annex_22_01_warning="Annex 22-01 list rules apply to HS/CN chapter 84.",
            manual_review_required=True,
        ))

        request = OriginRequest(
            trade_direction="import",
            hs_code="8471300000",
            partner_country="KR",
            proof_of_origin_available=True,
            direct_transport=True,
        )
        with (
            patch("customs_assistant.origin.engine.determine_non_preferential_origin", mock_np),
            patch.object(engine, "_resolve_agreement", return_value=("eu_korea", [])),
        ):
            result = await engine._import_flow(request)

        assert result.status == "preferential"
        assert result.non_preferential_result is not None
        assert result.non_preferential_result.manual_review_required is True

    @pytest.mark.asyncio
    async def test_import_flow_preferential_indirect_transport_includes_np(self) -> None:
        """Import flow: indirect transport requires evidence and still includes non-preferential origin."""
        engine = _make_engine()
        mock_np = AsyncMock(return_value=self._mock_np_result())

        request = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="KR",
            proof_of_origin_available=True,
            direct_transport=False,
        )
        with (
            patch("customs_assistant.origin.engine.determine_non_preferential_origin", mock_np),
            patch.object(engine, "_resolve_agreement", return_value=("eu_korea", [])),
        ):
            result = await engine._import_flow(request)

        assert result.status == "requires_more_info"
        assert result.next_field == "direct_transport_or_non_manipulation"
        assert result.non_preferential_result is not None
        assert result.non_preferential_result.origin_country == "DE"
        mock_np.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_import_flow_consult_passes_psr_includes_np(self) -> None:
        """Import flow: user accepts consult → PSR analysis returns likely_qualifies
        → preferential must include non_preferential_result."""
        engine = _make_engine()
        mock_np = AsyncMock(return_value=self._mock_np_result())

        mock_origin_result = OriginResult(
            hs_code="8471.30",
            agreement="EU-South Korea Free Trade Agreement",
            status="likely_qualifies",
            confidence=ConfidenceLevel.MEDIUM,
            explanation="PSR met",
        )

        request = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="KR",
            proof_of_origin_available=False,
            consult_if_no_proof=True,
            manufacturing_description="Assembly in Korea",
        )
        with (
            patch("customs_assistant.origin.engine.determine_non_preferential_origin", mock_np),
            patch.object(engine, "_resolve_agreement", return_value=("eu_korea", [])),
            patch.object(
                engine,
                "query",
                new_callable=AsyncMock,
                return_value=mock_origin_result,
            ),
        ):
            result = await engine._import_flow(request)

        assert result.status == "preferential"
        assert result.non_preferential_result is not None
        mock_np.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_export_flow_preferential_with_proof_includes_np(self) -> None:
        """Export flow: PSR passes + proof available → preferential
        must include non_preferential_result."""
        engine = _make_engine()
        mock_np = AsyncMock(return_value=self._mock_np_result())

        mock_origin_result = OriginResult(
            hs_code="8471.30",
            agreement="EU-South Korea Free Trade Agreement",
            status="likely_qualifies",
            confidence=ConfidenceLevel.MEDIUM,
            explanation="PSR met",
        )

        request = OriginRequest(
            trade_direction="export",
            hs_code="8471.30",
            partner_country="KR",
            proof_of_origin_available=True,
            manufacturing_description="Manufactured in EU",
        )
        with (
            patch("customs_assistant.origin.engine.determine_non_preferential_origin", mock_np),
            patch.object(engine, "_resolve_agreement", return_value=("eu_korea", [])),
            patch.object(
                engine,
                "query",
                new_callable=AsyncMock,
                return_value=mock_origin_result,
            ),
        ):
            result = await engine._export_flow(request)

        assert result.status == "preferential"
        assert result.non_preferential_result is not None
        assert result.non_preferential_result.origin_country == "DE"
        mock_np.assert_awaited_once()
