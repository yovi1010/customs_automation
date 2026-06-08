"""Tests for filing-prep origin claim evidence packs."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest

from customs_assistant.core.content.models import AgreementCoverage, OriginCoreRules
from customs_assistant.core.models import OriginClaimEvidencePackRequest
from customs_assistant.origin.filing_requirements import OriginClaimRequirementService


class FakeOriginContentRepository:
    """Small source-backed repository double for requirement retrieval tests."""

    def __init__(self, *, coverage_status: str = "full") -> None:
        self.coverage_status = coverage_status
        self.manifest = SimpleNamespace(corpus_version="test-corpus-v1")

    def get_manifest(self) -> object:
        """Return a minimal manifest object used by the hybrid retriever."""

        return self.manifest

    def get_agreement_coverage(self, agreement_slug: str) -> AgreementCoverage:
        """Return configured agreement coverage."""

        missing = ["articles", "psr_rules", "core_rules"] if self.coverage_status == "metadata-only" else []
        return AgreementCoverage(
            agreement_slug=agreement_slug,
            status=self.coverage_status,  # type: ignore[arg-type]
            missing_categories=missing,
        )

    def get_origin_core_rules(self, agreement_slug: str) -> OriginCoreRules:
        """Return proof and transport core rules with official-source text."""

        return OriginCoreRules(
            agreement_slug=agreement_slug,
            proof_requirements=(
                "An importer may claim preferential tariff treatment on the basis "
                "of a statement on origin or importer knowledge."
            ),
            direct_transport="Products shall not be altered outside the parties.",
            cumulation="Bilateral cumulation applies.",
            insufficient_operations="Simple operations are insufficient.",
        )

    def search_origin_chunks(
        self,
        query: str,
        agreement_slug: str | None = None,
        content_types: list[str] | None = None,
        limit: int = 8,
    ) -> list[object]:
        """Return no chunks; core rules are enough for these tests."""

        return []

    def get_agreement_articles(self, agreement_slug: str, query: str | None = None) -> list[object]:
        """Return no article fallback rows."""

        return []


@pytest.mark.asyncio
async def test_rex_number_without_statement_does_not_satisfy_origin_proof() -> None:
    """A REX registration alone is exporter authorization, not proof of origin."""

    request = OriginClaimEvidencePackRequest(
        agreement_slug="gsp_standard",
        agreement_name="GSP Standard",
        source_country="Bangladesh",
        destination_market="EU",
        hs_code="8501100000",
        accepted_proofs=["REX"],
        proof_available=True,
        proof_type="REX BDREX12345",
        direct_transport=True,
        coverage_status="full",
    )

    pack = await OriginClaimRequirementService().build_evidence_pack(request)

    assert pack.readiness == "review_required"
    assert pack.claim_basis is None
    assert pack.exporter_authorization_type == "rex"
    assert "statement_on_origin" in pack.missing_evidence
    assert "REX registration must be paired" in " ".join(pack.review_reasons)


@pytest.mark.asyncio
async def test_statement_on_origin_with_rex_satisfies_gsp_authorization() -> None:
    """A statement on origin carrying a REX reference can satisfy both layers."""

    request = OriginClaimEvidencePackRequest(
        agreement_slug="gsp_standard",
        agreement_name="GSP Standard",
        source_country="Bangladesh",
        destination_market="EU",
        hs_code="8501100000",
        accepted_proofs=["REX"],
        proof_available=True,
        proof_type="Statement on origin with REX BDREX12345",
        direct_transport=True,
        coverage_status="full",
    )

    pack = await OriginClaimRequirementService().build_evidence_pack(request)

    assert pack.readiness == "filing_ready"
    assert pack.claim_basis == "statement_on_origin"
    assert pack.exporter_authorization_type == "rex"
    assert pack.missing_evidence == []


@pytest.mark.asyncio
async def test_eu_japan_japanese_exporter_uses_corporate_number_not_rex() -> None:
    """Japanese EU-Japan statements require Japan Corporate Number evidence."""

    request = OriginClaimEvidencePackRequest(
        agreement_slug="eu_japan",
        agreement_name="EU-Japan EPA",
        source_country="Japan",
        destination_market="EU",
        hs_code="8501100000",
        accepted_proofs=["origin_declaration", "statement_on_invoice"],
        proof_available=True,
        proof_type="Statement on origin with REX JP123",
        direct_transport=True,
        coverage_status="full",
    )

    pack = await OriginClaimRequirementService().build_evidence_pack(request)

    assert pack.readiness == "review_required"
    assert pack.claim_basis == "statement_on_origin"
    assert pack.exporter_authorization_type == "japan_corporate_number"
    assert "exporter_authorization" in pack.missing_evidence


@pytest.mark.asyncio
async def test_importers_knowledge_requires_supporting_records() -> None:
    """Importer knowledge is not complete without importer-held records."""

    request = OriginClaimEvidencePackRequest(
        agreement_slug="eu_japan",
        agreement_name="EU-Japan EPA",
        source_country="Japan",
        destination_market="EU",
        hs_code="8501100000",
        accepted_proofs=["importer's knowledge"],
        proof_available=True,
        proof_type="importer's knowledge",
        direct_transport=True,
        coverage_status="full",
    )

    pack = await OriginClaimRequirementService().build_evidence_pack(request)

    assert pack.readiness == "review_required"
    assert pack.claim_basis == "importers_knowledge"
    assert "importer_knowledge_records" in pack.missing_evidence


@pytest.mark.asyncio
async def test_declaration_hints_require_source_backing() -> None:
    """Declaration-code hints are only emitted when source content is present."""

    request = OriginClaimEvidencePackRequest(
        agreement_slug="eu_japan",
        agreement_name="EU-Japan EPA",
        source_country="Japan",
        destination_market="EU",
        hs_code="8501100000",
        accepted_proofs=["origin_declaration", "statement_on_invoice"],
        proof_available=True,
        proof_type="Statement on origin with Japan Corporate Number 1234567890123",
        direct_transport=True,
        coverage_status="full",
    )

    no_source_pack = await OriginClaimRequirementService().build_evidence_pack(request)
    source_pack = await OriginClaimRequirementService(
        content_repository=FakeOriginContentRepository(),
    ).build_evidence_pack(request)

    assert [hint.code for hint in no_source_pack.document_hints if hint.code] == []
    assert {"U110"} <= {hint.code for hint in source_pack.document_hints}
    assert all(hint.source_backed for hint in source_pack.document_hints)


@pytest.mark.asyncio
async def test_metadata_only_agreement_uses_review_fallback() -> None:
    """Metadata-only content can support broker review but not filing readiness."""

    request = OriginClaimEvidencePackRequest(
        agreement_slug="eu_korea",
        agreement_name="EU-Korea FTA",
        source_country="Korea",
        destination_market="EU",
        hs_code="8501100000",
        accepted_proofs=["origin_declaration"],
        proof_available=True,
        proof_type="origin declaration",
        direct_transport=True,
        coverage_status="full",
        checked_at=datetime(2026, 6, 5),
    )

    pack = await OriginClaimRequirementService(
        content_repository=FakeOriginContentRepository(coverage_status="metadata-only"),
    ).build_evidence_pack(request)

    assert pack.readiness == "review_required"
    assert pack.source_quality == "metadata-only"
    assert "origin_corpus_coverage" in pack.missing_evidence
