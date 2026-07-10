"""Tests for SPR-056 declaration origin preference determination."""

from __future__ import annotations

from decimal import Decimal

import pytest

from customs_assistant.batch.declaration_origin import (
    DeclarationOriginLineContext,
    DeclarationOriginMaterial,
    DeclarationOriginPreferenceStatus,
    DeclarationOriginPsrRule,
    determine_declaration_origin_preference,
)
from customs_assistant.core.models import (
    OriginClaimEvidencePack,
    OriginClaimEvidencePackRequest,
    OriginEvidence,
)
from customs_assistant.origin.filing_requirements import OriginClaimRequirementService
from customs_assistant.origin.deterministic_evaluator import (
    DeterministicOriginStatus,
    MaterialOriginStatus,
)

pytestmark = pytest.mark.asyncio


class FakeOriginRuleProvider:
    """Async fake for declaration PSR lookup."""

    def __init__(self, rules: list[DeclarationOriginPsrRule]) -> None:
        self.rules = rules
        self.calls: list[tuple[str, str]] = []

    async def get_origin_rules(
        self,
        agreement_slug: str,
        hs_code: str,
    ) -> list[DeclarationOriginPsrRule]:
        """Return configured rules and record the lookup."""

        self.calls.append((agreement_slug, hs_code))
        return self.rules


def _uk_cth_rule() -> DeclarationOriginPsrRule:
    return DeclarationOriginPsrRule(
        agreement_slug="uk_eu",
        agreement_name="EU-UK Trade and Cooperation Agreement",
        hs_range="8501",
        rule_text="CTH.",
        source_citation="EU-UK TCA Annex ORIG-2, row 8501",
        article_ref="Annex ORIG-2",
    )


def _pem_cth_rule() -> DeclarationOriginPsrRule:
    return DeclarationOriginPsrRule(
        agreement_slug="pem_2023",
        agreement_name="PEM Convention (2023 Transitional Rules)",
        hs_range="8501",
        rule_text="CTH.",
        source_citation="PEM Appendix I, row 8501",
        article_ref="Appendix I",
    )


def _unsupported_psr_rule() -> DeclarationOriginPsrRule:
    return DeclarationOriginPsrRule(
        agreement_slug="uk_eu",
        hs_range="8501",
        rule_text="Compliance with appendix condition 7.",
        source_citation="EU-UK TCA Annex ORIG-2, row 8501",
    )


def _base_context(
    *,
    rule: DeclarationOriginPsrRule | None = None,
    materials: list[DeclarationOriginMaterial] | None = None,
    proof_available: bool | None = True,
    proof_type: str | None = "Statement on Origin",
    direct_transport: bool | None = True,
    source_country: str = "United Kingdom",
) -> DeclarationOriginLineContext:
    return DeclarationOriginLineContext(
        line_id="decl-line-001",
        taric_code="8501100000",
        description="Electric motor",
        source_country=source_country,
        destination_market="EU",
        agreement_slug="uk_eu",
        psr_rules=[rule or _uk_cth_rule()],
        product_value=Decimal("100"),
        bom_components=materials
        if materials is not None
        else [
            DeclarationOriginMaterial(
                hs_code="731815",
                description="Steel screws",
                origin_country="China",
                value=Decimal("10"),
            )
        ],
        bom_complete=True,
        manufacturing_operations=["Substantial machining and final assembly"],
        proof_available=proof_available,
        proof_type=proof_type,
        direct_transport=direct_transport,
    )


async def test_preference_qualifies_with_psr_proof_transport_and_cumulation() -> None:
    """A line qualifies only when PSR, proof, transport, and cumulation evidence pass."""

    context = _base_context(
        materials=[
            DeclarationOriginMaterial(
                hs_code="731815",
                description="Steel screws",
                origin_country="China",
                value=Decimal("10"),
            ),
            DeclarationOriginMaterial(
                hs_code="850120",
                description="UK stator",
                origin_country="United Kingdom",
                origin_status=MaterialOriginStatus.CUMULATED,
                supplier_declaration_available=True,
                value=Decimal("25"),
            ),
        ],
    )
    context.cumulation_applied = True
    context.supplier_declarations_available = True

    result = await determine_declaration_origin_preference(context)

    assert result.status == DeclarationOriginPreferenceStatus.QUALIFIES
    assert result.preference_eligible is True
    assert result.deterministic_status == DeterministicOriginStatus.LIKELY_QUALIFIES
    assert result.psr_evaluation is not None
    assert result.psr_evaluation.cumulation_applied is True
    assert result.selected_rule is not None
    assert result.selected_rule.source_citation == "EU-UK TCA Annex ORIG-2, row 8501"
    assert {citation.source_type for citation in result.treaty_citations} >= {
        "origin_psr",
        "origin_proof",
        "origin_transport",
        "origin_cumulation",
    }
    assert result.finality == "final"
    assert result.required_evidence == []
    assert result.to_origin_flow_result().status == "preferential"
    assert result.review_actions == []


@pytest.mark.parametrize(
    ("published_proof_type", "published_proof_citation"),
    [
        ("A.TR", "a_tr.pdf"),
        ("Certificate of Origin", "certificate_of_origin.pdf"),
        ("EUR.1", "eur1.pdf"),
    ],
)
async def test_weaker_proof_type_uses_valid_statement_before_preference_gates(
    monkeypatch: pytest.MonkeyPatch,
    published_proof_type: str,
    published_proof_citation: str,
) -> None:
    """A stale, movement, or generic proof cannot hide a valid origin statement."""

    captured_request: OriginClaimEvidencePackRequest | None = None
    original_build = OriginClaimRequirementService.build_evidence_pack

    async def capture_request(
        service: OriginClaimRequirementService,
        request: OriginClaimEvidencePackRequest,
    ) -> OriginClaimEvidencePack:
        nonlocal captured_request
        captured_request = request
        return await original_build(service, request)

    monkeypatch.setattr(
        OriginClaimRequirementService,
        "build_evidence_pack",
        capture_request,
    )
    context = _base_context(proof_type=published_proof_type)
    context.proof_citation = published_proof_citation
    context.proof_evidence = [
        OriginEvidence(
            evidence_type="atr",
            status="present",
            value="A.TR movement certificate",
            document_reference="a_tr.pdf",
        ),
        OriginEvidence(
            evidence_type="other",
            status="present",
            value="certificate_of_origin",
            country="GB",
            document_reference="certificate_of_origin.pdf",
        ),
        OriginEvidence(
            evidence_type="other",
            status="present",
            value="Statement on Origin; A.TR attached",
            country="GB",
            document_reference="commercial_invoice.pdf",
        ),
    ]

    result = await determine_declaration_origin_preference(context)

    assert result.status == DeclarationOriginPreferenceStatus.QUALIFIES
    assert result.preference_eligible is True
    assert result.proof_type == "statement_on_origin"
    assert result.preferential_origin_statement == "statement_on_origin"
    assert captured_request is not None
    assert captured_request.proof_citation == "commercial_invoice.pdf"
    assert result.preference_origin_result is not None
    assert result.preference_origin_result.missing_evidence == []
    assert result.origin_workbench is not None
    assert result.origin_workbench.duty_treatment.route == "preferential_agreement"
    assert [
        evidence.value for evidence in result.origin_workbench.origin_evidence
    ] == ["certificate_of_origin", "Statement on Origin; A.TR attached"]
    assert [
        evidence.value
        for evidence in result.origin_workbench.movement_free_circulation_evidence
    ] == ["A.TR movement certificate"]


async def test_preference_fails_when_deterministic_psr_fails() -> None:
    """A failed deterministic PSR becomes a non-qualifying declaration state."""

    result = await determine_declaration_origin_preference(
        _base_context(
            materials=[
                DeclarationOriginMaterial(
                    hs_code="850120",
                    description="Non-originating motor part",
                    origin_country="China",
                    value=Decimal("35"),
                )
            ]
        )
    )

    assert result.status == DeclarationOriginPreferenceStatus.DOES_NOT_QUALIFY
    assert result.preference_eligible is False
    assert result.deterministic_status == DeterministicOriginStatus.LIKELY_DOES_NOT_QUALIFY
    assert result.missing_evidence == []


async def test_pem_diagonal_cumulation_maps_partner_proof_and_ltsd_evidence() -> None:
    """PEM diagonal and LTSD evidence can satisfy the strengthened cumulation gate."""

    context = _base_context(
        rule=_pem_cth_rule(),
        materials=[
            DeclarationOriginMaterial(
                hs_code="850120",
                description="Swiss stator",
                origin_country="Switzerland",
                origin_status=MaterialOriginStatus.CUMULATED,
                supplier_declaration_available=True,
                value=Decimal("25"),
            )
        ],
        proof_type="EUR-MED",
        source_country="Switzerland",
    )
    context.agreement_slug = "pem_2023"
    context.agreement_name = "PEM Convention (2023 Transitional Rules)"
    context.cumulation_applied = True
    context.cumulation_type = "diagonal"
    context.supplier_declarations_available = True
    context.cumulation_partner_proof_available = True
    context.pem_rule_compatibility_confirmed = True
    context.repeated_supplies = True
    context.long_term_supplier_declaration_available = True

    result = await determine_declaration_origin_preference(context)

    assert result.status == DeclarationOriginPreferenceStatus.QUALIFIES
    assert result.deterministic_status == DeterministicOriginStatus.LIKELY_QUALIFIES
    assert result.missing_evidence == []


async def test_missing_proof_and_transport_keep_line_in_review_state() -> None:
    """PSR success is not enough when formal claim evidence is missing."""

    result = await determine_declaration_origin_preference(
        _base_context(
            proof_available=None,
            proof_type=None,
            direct_transport=None,
        )
    )

    assert result.status == DeclarationOriginPreferenceStatus.MISSING_EVIDENCE
    assert result.preference_eligible is None
    assert result.deterministic_status == DeterministicOriginStatus.LIKELY_QUALIFIES
    assert result.missing_evidence == [
        "proof_or_licence_present",
        "direct_transport",
    ]
    assert result.finality == "requires_input"
    assert result.required_evidence == [
        "proof_or_licence_present",
        "direct_transport",
    ]
    flow = result.to_origin_flow_result()
    assert flow.status == "requires_more_info"
    assert flow.finality == "requires_input"
    assert flow.preference_eligible is None
    assert {action.field_key for action in result.review_actions} == {
        "proof_or_licence_present",
        "direct_transport",
    }


async def test_rex_alone_does_not_make_declaration_origin_filing_ready() -> None:
    """REX registration alone does not satisfy a filing-ready origin proof."""

    context = _base_context(
        rule=DeclarationOriginPsrRule(
            agreement_slug="gsp_standard",
            agreement_name="GSP Standard",
            hs_range="8501",
            rule_text="CTH.",
            source_citation="GSP origin rules, row 8501",
        ),
        source_country="Bangladesh",
        proof_type="REX BDREX12345",
    )
    context.agreement_slug = "gsp_standard"
    context.agreement_name = "GSP Standard"

    result = await determine_declaration_origin_preference(context)

    assert result.status == DeclarationOriginPreferenceStatus.MISSING_EVIDENCE
    assert result.preference_eligible is None
    assert result.origin_evidence_pack is not None
    assert result.origin_evidence_pack.readiness == "review_required"
    assert "statement_on_origin" in result.missing_evidence


async def test_statement_on_origin_with_rex_can_be_filing_ready_for_gsp() -> None:
    """A REX-backed statement can satisfy GSP proof and authorization layers."""

    context = _base_context(
        rule=DeclarationOriginPsrRule(
            agreement_slug="gsp_standard",
            agreement_name="GSP Standard",
            hs_range="8501",
            rule_text="CTH.",
            source_citation="GSP origin rules, row 8501",
        ),
        source_country="Bangladesh",
        proof_type="Statement on origin with REX BDREX12345",
    )
    context.agreement_slug = "gsp_standard"
    context.agreement_name = "GSP Standard"

    result = await determine_declaration_origin_preference(context)

    assert result.status == DeclarationOriginPreferenceStatus.QUALIFIES
    assert result.preference_eligible is True
    assert result.origin_evidence_pack is not None
    assert result.origin_evidence_pack.readiness == "filing_ready"


async def test_statement_evidence_outranks_separate_rex_authorization() -> None:
    """A separate REX number cannot mask the actual statement on origin."""

    context = _base_context(
        rule=DeclarationOriginPsrRule(
            agreement_slug="gsp_standard",
            agreement_name="GSP Standard",
            hs_range="8501",
            rule_text="CTH.",
            source_citation="GSP origin rules, row 8501",
        ),
        source_country="Bangladesh",
        proof_type=None,
    )
    context.agreement_slug = "gsp_standard"
    context.agreement_name = "GSP Standard"
    context.proof_evidence = [
        OriginEvidence(
            evidence_type="other",
            status="present",
            value="REX BDREX12345",
            document_reference="exporter_registration.pdf",
        ),
        OriginEvidence(
            evidence_type="other",
            status="present",
            value="Statement on Origin",
            document_reference="commercial_invoice.pdf",
        ),
    ]

    result = await determine_declaration_origin_preference(context)

    assert result.status == DeclarationOriginPreferenceStatus.QUALIFIES
    assert result.proof_type == "statement_on_origin"
    assert result.origin_evidence_pack is not None
    assert result.origin_evidence_pack.readiness == "filing_ready"
    assert "exporter_authorization" not in result.missing_evidence


async def test_metadata_only_agreement_keeps_declaration_in_review_fallback() -> None:
    """Metadata-only source coverage prevents direct filing readiness."""

    class MetadataOnlyRepository:
        def get_agreement_coverage(self, agreement_slug: str):
            from customs_assistant.core.content.models import AgreementCoverage

            return AgreementCoverage(
                agreement_slug=agreement_slug,
                status="metadata-only",
                missing_categories=["articles", "psr_rules", "core_rules"],
            )

        def get_origin_core_rules(self, agreement_slug: str):
            from customs_assistant.core.content.models import OriginCoreRules

            return OriginCoreRules(
                agreement_slug=agreement_slug,
                proof_requirements="Origin declaration required.",
                direct_transport=None,
                cumulation="Bilateral cumulation applies.",
                insufficient_operations="Simple operations are insufficient.",
            )

        def get_manifest(self):
            from types import SimpleNamespace

            return SimpleNamespace(corpus_version="metadata-fixture")

        def search_origin_chunks(self, *args: object, **kwargs: object) -> list[object]:
            return []

        def get_agreement_articles(self, *args: object, **kwargs: object) -> list[object]:
            return []

    context = _base_context(
        rule=DeclarationOriginPsrRule(
            agreement_slug="eu_korea",
            agreement_name="EU-Korea FTA",
            hs_range="8501",
            rule_text="CTH.",
            source_citation="EU-Korea origin rules, row 8501",
        ),
        source_country="South Korea",
        proof_type="origin declaration",
    )
    context.agreement_slug = "eu_korea"
    context.agreement_name = "EU-Korea FTA"

    result = await determine_declaration_origin_preference(
        context,
        content_repository=MetadataOnlyRepository(),
    )

    assert result.status == DeclarationOriginPreferenceStatus.MISSING_EVIDENCE
    assert result.preference_eligible is None
    assert result.origin_evidence_pack is not None
    assert result.origin_evidence_pack.readiness == "review_required"
    assert "origin_corpus_coverage" in result.missing_evidence


async def test_async_rule_provider_supplies_psr_when_context_has_no_rules() -> None:
    """Declaration origin can fetch PSRs through the async provider contract."""

    provider = FakeOriginRuleProvider([_uk_cth_rule()])
    context = _base_context()
    context.psr_rules = []

    result = await determine_declaration_origin_preference(
        context,
        rule_provider=provider,
    )

    assert provider.calls == [("uk_eu", "8501100000")]
    assert result.status == DeclarationOriginPreferenceStatus.QUALIFIES
    assert result.selected_rule is not None
    assert result.selected_rule.hs_range == "8501"


async def test_missing_psr_rule_creates_blocking_review_action() -> None:
    """Missing PSR content produces a deterministic missing-evidence state."""

    provider = FakeOriginRuleProvider([])
    context = _base_context()
    context.psr_rules = []

    result = await determine_declaration_origin_preference(
        context,
        rule_provider=provider,
    )

    assert result.status == DeclarationOriginPreferenceStatus.MISSING_EVIDENCE
    assert result.missing_evidence == ["product_specific_rule"]
    assert result.review_actions[0].action_id == "origin:product_specific_rule"


async def test_unsupported_psr_rule_requires_manual_legal_review() -> None:
    """Unsupported deterministic PSR text does not become a silent pass or fail."""

    result = await determine_declaration_origin_preference(
        _base_context(rule=_unsupported_psr_rule())
    )

    assert result.status == DeclarationOriginPreferenceStatus.UNSUPPORTED_RULE
    assert result.preference_eligible is None
    assert result.deterministic_status == DeterministicOriginStatus.UNSUPPORTED_RULE
    assert "manual legal review of unsupported PSR text" in result.missing_evidence
    assert "manual legal review of unsupported PSR text" in result.required_evidence
    assert any(
        "manual legal review" in reason.casefold()
        for reason in result.blocking_reasons
    )
    assert result.finality == "requires_review"
    flow = result.to_origin_flow_result()
    assert flow.status == "requires_more_info"
    assert flow.finality == "requires_review"
    assert flow.preference_eligible is None
    assert "manual legal review of unsupported PSR text" in flow.required_evidence
    assert (
        flow.origin_evidence_pack is None
        or flow.origin_evidence_pack.readiness != "filing_ready"
    )
    assert {action.field_key for action in result.review_actions} == {
        "manual_signoff",
    }
    assert {action.category for action in result.review_actions} == {
        "manual_origin_review",
    }


async def test_source_country_must_be_covered_by_selected_agreement() -> None:
    """Agreement/source/destination mismatch blocks a preference claim."""

    result = await determine_declaration_origin_preference(
        _base_context(source_country="China")
    )

    assert result.status == DeclarationOriginPreferenceStatus.DOES_NOT_QUALIFY
    assert result.preference_eligible is False
    assert result.psr_evaluation is None
    assert "does not cover China to EU" in result.explanation
