"""Filing-prep origin proof and document requirement retrieval."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import TYPE_CHECKING

from customs_assistant.core.models import (
    Citation,
    DeclarationDocumentHint,
    EvidenceStatus,
    ExporterAuthorizationType,
    OriginClaimBasis,
    OriginClaimEvidencePack,
    OriginClaimEvidencePackRequest,
    OriginDocumentRequirementCategory,
    OriginFilingReadiness,
    OriginDocumentRequirement,
)
from customs_assistant.origin.hybrid_retriever import OriginHybridRetriever
from customs_assistant.origin.rules_data import get_agreement_rules

if TYPE_CHECKING:
    from customs_assistant.core.content import ContentRepository, OriginCoreRules
    from customs_assistant.core.models import ArticleSource


_STATEMENT_KEYS = {
    "statementonorigin",
    "originstatement",
    "statementoninvoice",
    "origindeclaration",
    "declarationoforigin",
}
_CERTIFICATE_BASIS_BY_KEY: dict[str, OriginClaimBasis] = {
    "eur1": "eur1",
    "eurmed": "eur_med",
    "forma": "form_a",
    "atr": "atr",
}
_CERTIFICATE_ACCEPTED_KEYS = {
    "eur1": {"eur1"},
    "eur_med": {"eurmed"},
    "form_a": {"forma"},
    "atr": {"atr"},
}


class OriginClaimRequirementService:
    """Build filing-prep document requirements for preferential-origin claims.

    Args:
        content_repository: Optional regulatory content repository used for
            source-backed core rules, coverage, FTS, and optional vector retrieval.
    """

    def __init__(self, content_repository: "ContentRepository | None" = None) -> None:
        self.content_repository = content_repository

    async def build_evidence_pack(
        self,
        request: OriginClaimEvidencePackRequest,
    ) -> OriginClaimEvidencePack:
        """Build a source-backed origin claim evidence pack.

        Args:
            request: Filing-prep proof, shipment, agreement, and coverage facts.

        Returns:
            Origin claim evidence pack with readiness, requirements, hints, and citations.
        """

        coverage_status, missing_corpus = self._agreement_coverage(request)
        core_rules = self._core_rules(request.agreement_slug)
        article_sources = await self._supporting_articles(request)
        citations = _dedupe_citations(
            [
                *_core_citations(request, core_rules),
                *_article_citations(article_sources),
            ]
        )
        source_backed = bool(core_rules.proof_requirements if core_rules else False) or bool(article_sources)
        accepted_proofs = _accepted_proofs(request)
        claim_basis = _claim_basis(request.proof_type)
        exporter_authorization = _exporter_authorization_type(request, claim_basis)

        requirements = [
            _proof_requirement(request, accepted_proofs, claim_basis, citations),
            _authorization_requirement(
                request,
                claim_basis,
                exporter_authorization,
                citations,
            ),
            _importer_knowledge_records_requirement(request, claim_basis, citations),
            _transport_requirement(request, citations),
            _corpus_requirement(
                request,
                coverage_status=coverage_status,
                missing_corpus=missing_corpus,
                citations=citations,
            ),
        ]
        requirements = [
            requirement
            for requirement in requirements
            if requirement.status != "not_applicable" or requirement.requirement_id == "origin:corpus_coverage"
        ]
        document_hints = _document_hints(
            request,
            claim_basis=claim_basis,
            source_backed=source_backed,
            citations=citations,
        )
        for hint in document_hints:
            if requirements:
                requirements[0].document_hints.append(hint)

        missing_evidence = _dedupe(
            value
            for requirement in requirements
            if requirement.blocking and requirement.status in {"missing", "needs_review", "conflicting"}
            for value in requirement.missing_evidence
        )
        blocking_reasons = _dedupe(
            requirement.prompt
            for requirement in requirements
            if requirement.blocking and requirement.status == "conflicting" and requirement.prompt
        )
        review_reasons = _dedupe(
            requirement.prompt
            for requirement in requirements
            if requirement.blocking and requirement.status in {"missing", "needs_review"} and requirement.prompt
        )
        readiness = _readiness(requirements)
        return OriginClaimEvidencePack(
            agreement_slug=request.agreement_slug,
            agreement_name=request.agreement_name,
            claim_basis=claim_basis,
            exporter_authorization_type=exporter_authorization,
            readiness=readiness,
            requirements=requirements,
            document_hints=document_hints,
            missing_evidence=missing_evidence,
            blocking_reasons=blocking_reasons,
            review_reasons=review_reasons,
            citations=citations,
            source_quality=coverage_status or "unknown",
        )

    def _agreement_coverage(
        self,
        request: OriginClaimEvidencePackRequest,
    ) -> tuple[str | None, list[str]]:
        if self.content_repository is None or not request.agreement_slug:
            return request.coverage_status, list(request.missing_corpus_categories)
        try:
            coverage = self.content_repository.get_agreement_coverage(request.agreement_slug)
        except Exception:
            return request.coverage_status, list(request.missing_corpus_categories)
        return coverage.status, list(coverage.missing_categories)

    def _core_rules(self, agreement_slug: str | None) -> "OriginCoreRules | None":
        if self.content_repository is None or not agreement_slug:
            return None
        try:
            return self.content_repository.get_origin_core_rules(agreement_slug)
        except Exception:
            return None

    async def _supporting_articles(
        self,
        request: OriginClaimEvidencePackRequest,
    ) -> list["ArticleSource"]:
        if self.content_repository is None or not request.agreement_slug:
            return []
        retriever = OriginHybridRetriever(
            self.content_repository,
            {request.agreement_slug: request.agreement_name or request.agreement_slug},
        )
        try:
            return await retriever.query_articles(
                (
                    "proof of origin statement on origin importer knowledge "
                    "registered exporter direct transport non-alteration records verification"
                ),
                request.agreement_slug,
                limit=4,
            )
        except Exception:
            return []


def _proof_requirement(
    request: OriginClaimEvidencePackRequest,
    accepted_proofs: list[str],
    claim_basis: OriginClaimBasis | None,
    citations: list[Citation],
) -> OriginDocumentRequirement:
    proof_value = request.proof_type or ""
    proof_key = _proof_key(proof_value)
    if request.proof_available is False:
        return _requirement(
            requirement_id="origin:proof_basis",
            label="Proof basis",
            category="proof_basis",
            status="conflicting",
            prompt="Proof of origin is absent; preferential origin cannot be filed.",
            supplied_value=proof_value or None,
            missing_evidence=[],
            citation=_first_citation(citations, "origin_proof"),
        )
    if request.proof_available is None or not proof_value.strip():
        return _requirement(
            requirement_id="origin:proof_basis",
            label="Proof basis",
            category="proof_basis",
            status="missing",
            prompt="Provide the formal proof basis for the preference claim.",
            missing_evidence=["proof_or_licence_present"],
            citation=_first_citation(citations, "origin_proof"),
        )
    if claim_basis is None and "rex" in proof_key:
        return _requirement(
            requirement_id="origin:proof_basis",
            label="Proof basis",
            category="proof_basis",
            status="missing",
            prompt="REX registration must be paired with a statement on origin.",
            supplied_value=proof_value,
            missing_evidence=["statement_on_origin"],
            citation=_first_citation(citations, "origin_proof"),
        )
    if claim_basis is None:
        return _requirement(
            requirement_id="origin:proof_basis",
            label="Proof basis",
            category="proof_basis",
            status="missing",
            prompt="Confirm the formal proof basis used for the preference claim.",
            supplied_value=proof_value,
            missing_evidence=["proof_or_licence_present"],
            citation=_first_citation(citations, "origin_proof"),
        )
    if accepted_proofs and not _basis_matches_accepted(claim_basis, accepted_proofs):
        return _requirement(
            requirement_id="origin:proof_basis",
            label="Proof basis",
            category="proof_basis",
            status="conflicting",
            prompt=(
                f"Proof basis {proof_value} is not accepted for this agreement; "
                f"accepted proofs: {', '.join(accepted_proofs)}."
            ),
            supplied_value=proof_value,
            missing_evidence=[],
            citation=_first_citation(citations, "origin_proof"),
        )
    return _requirement(
        requirement_id="origin:proof_basis",
        label="Proof basis",
        category="proof_basis",
        status="present",
        supplied_value=proof_value,
        citation=_first_citation(citations, "origin_proof"),
    )


def _authorization_requirement(
    request: OriginClaimEvidencePackRequest,
    claim_basis: OriginClaimBasis | None,
    authorization_type: ExporterAuthorizationType,
    citations: list[Citation],
) -> OriginDocumentRequirement:
    proof_value = request.proof_type or ""
    proof_key = _proof_key(proof_value)
    if claim_basis in {"eur1", "eur_med", "form_a", "atr"}:
        return _requirement(
            requirement_id="origin:exporter_authorization",
            label="Exporter authorization",
            category="exporter_authorization",
            status="present",
            blocking=False,
            supplied_value=proof_value,
            citation=_first_citation(citations, "origin_proof"),
        )
    if claim_basis != "statement_on_origin":
        return _requirement(
            requirement_id="origin:exporter_authorization",
            label="Exporter authorization",
            category="exporter_authorization",
            status="not_applicable",
            blocking=False,
            citation=_first_citation(citations, "origin_proof"),
        )
    if authorization_type == "japan_corporate_number":
        if "corporate" in proof_key or re.search(r"\b\d{13}\b", proof_value):
            status: EvidenceStatus = "present"
            missing: list[str] = []
            prompt = ""
        else:
            status = "missing"
            missing = ["exporter_authorization"]
            prompt = "Provide the Japanese exporter's Japan Corporate Number on the statement on origin."
        return _requirement(
            requirement_id="origin:exporter_authorization",
            label="Exporter authorization",
            category="exporter_authorization",
            status=status,
            prompt=prompt,
            supplied_value=proof_value,
            missing_evidence=missing,
            citation=_first_citation(citations, "origin_proof"),
        )
    if authorization_type == "rex":
        if "rex" in proof_key or "registeredexporter" in proof_key:
            status = "present"
            missing = []
            prompt = ""
        else:
            status = "missing"
            missing = ["exporter_authorization"]
            prompt = "Provide the exporter's REX number with the statement on origin."
        return _requirement(
            requirement_id="origin:exporter_authorization",
            label="Exporter authorization",
            category="exporter_authorization",
            status=status,
            prompt=prompt,
            supplied_value=proof_value,
            missing_evidence=missing,
            citation=_first_citation(citations, "origin_proof"),
        )
    return _requirement(
        requirement_id="origin:exporter_authorization",
        label="Exporter authorization",
        category="exporter_authorization",
        status="not_applicable",
        blocking=False,
        citation=_first_citation(citations, "origin_proof"),
    )


def _importer_knowledge_records_requirement(
    request: OriginClaimEvidencePackRequest,
    claim_basis: OriginClaimBasis | None,
    citations: list[Citation],
) -> OriginDocumentRequirement:
    if claim_basis != "importers_knowledge":
        return _requirement(
            requirement_id="origin:importer_knowledge_records",
            label="Importer knowledge records",
            category="supporting_records",
            status="not_applicable",
            blocking=False,
            citation=_first_citation(citations, "origin_proof"),
        )
    text = f"{request.proof_type or ''} {request.proof_citation or ''}"
    if _has_records_signal(text):
        status: EvidenceStatus = "present"
        missing: list[str] = []
        prompt = ""
    else:
        status = "missing"
        missing = ["importer_knowledge_records"]
        prompt = "Importer knowledge requires importer-held origin records supporting the PSR."
    return _requirement(
        requirement_id="origin:importer_knowledge_records",
        label="Importer knowledge records",
        category="supporting_records",
        status=status,
        prompt=prompt,
        supplied_value=request.proof_citation,
        missing_evidence=missing,
        citation=_first_citation(citations, "origin_proof"),
    )


def _transport_requirement(
    request: OriginClaimEvidencePackRequest,
    citations: list[Citation],
) -> OriginDocumentRequirement:
    if request.direct_transport is True:
        status: EvidenceStatus = "present"
        missing: list[str] = []
        prompt = ""
    elif request.direct_transport is False:
        status = "conflicting"
        missing = []
        prompt = "Direct transport or non-alteration evidence is not satisfied."
    elif request.direct_transport_evidence:
        status = "needs_review"
        missing = ["direct_transport"]
        prompt = "Review supplied transport evidence for direct transport or non-alteration."
    else:
        status = "missing"
        missing = ["direct_transport"]
        prompt = "Provide direct transport or non-alteration evidence."
    return _requirement(
        requirement_id="origin:direct_transport",
        label="Direct transport / non-alteration",
        category="transport",
        status=status,
        prompt=prompt,
        supplied_value="; ".join(request.direct_transport_evidence) or None,
        missing_evidence=missing,
        citation=_first_citation(citations, "origin_transport"),
    )


def _corpus_requirement(
    request: OriginClaimEvidencePackRequest,
    *,
    coverage_status: str | None,
    missing_corpus: list[str],
    citations: list[Citation],
) -> OriginDocumentRequirement:
    missing = _dedupe([*request.missing_corpus_categories, *missing_corpus])
    if coverage_status in {None, "full"} and not missing:
        status: EvidenceStatus = "present"
        requirement_missing: list[str] = []
        prompt = ""
    else:
        status = "needs_review"
        requirement_missing = ["origin_corpus_coverage"]
        detail = ", ".join(missing) if missing else coverage_status or "unknown coverage"
        prompt = f"Agreement corpus is incomplete for filing readiness: {detail}."
    return _requirement(
        requirement_id="origin:corpus_coverage",
        label="Agreement corpus coverage",
        category="origin_corpus",
        status=status,
        prompt=prompt,
        missing_evidence=requirement_missing,
        citation=_first_citation(citations, "origin_proof"),
    )


def _requirement(
    *,
    requirement_id: str,
    label: str,
    category: OriginDocumentRequirementCategory,
    status: EvidenceStatus,
    blocking: bool = True,
    prompt: str = "",
    supplied_value: str | None = None,
    missing_evidence: list[str] | None = None,
    citation: Citation | None = None,
) -> OriginDocumentRequirement:
    return OriginDocumentRequirement(
        requirement_id=requirement_id,
        label=label,
        category=category,
        status=status,
        blocking=blocking,
        prompt=prompt,
        supplied_value=supplied_value,
        missing_evidence=missing_evidence or [],
        citation=citation,
    )


def _claim_basis(value: str | None) -> OriginClaimBasis | None:
    proof_key = _proof_key(value or "")
    if not proof_key:
        return None
    if "importerknowledge" in proof_key or "importersknowledge" in proof_key:
        return "importers_knowledge"
    if proof_key in _CERTIFICATE_BASIS_BY_KEY:
        return _CERTIFICATE_BASIS_BY_KEY[proof_key]
    for key, basis in _CERTIFICATE_BASIS_BY_KEY.items():
        if key in proof_key:
            return basis
    if any(key in proof_key for key in _STATEMENT_KEYS):
        return "statement_on_origin"
    if "rex" in proof_key and not any(key in proof_key for key in _STATEMENT_KEYS):
        return None
    return "other"


def _exporter_authorization_type(
    request: OriginClaimEvidencePackRequest,
    claim_basis: OriginClaimBasis | None,
) -> ExporterAuthorizationType:
    proof_key = _proof_key(request.proof_type or "")
    accepted_keys = {_proof_key(value) for value in _accepted_proofs(request)}
    if request.agreement_slug == "eu_japan" and _country_key(request.source_country) == "japan":
        return "japan_corporate_number"
    if "rex" in proof_key:
        return "rex"
    if claim_basis in {"eur1", "eur_med", "form_a", "atr"}:
        return "authority_certificate"
    if claim_basis != "statement_on_origin":
        if "rex" in accepted_keys:
            return "rex"
        return "not_required"
    if "rex" in accepted_keys or _eu_japan_eu_exporter(request):
        return "rex"
    if "approvedexporter" in proof_key:
        return "approved_exporter"
    return "not_required"


def _accepted_proofs(request: OriginClaimEvidencePackRequest) -> list[str]:
    if request.accepted_proofs:
        return list(request.accepted_proofs)
    rules = get_agreement_rules(request.agreement_slug or "")
    if rules is None:
        return []
    return [proof.value for proof in rules.proof_requirements.accepted_proofs]


def _eu_japan_eu_exporter(request: OriginClaimEvidencePackRequest) -> bool:
    if request.agreement_slug != "eu_japan":
        return False
    return _country_key(request.source_country) in {
        "eu",
        "europeanunion",
        "austria",
        "belgium",
        "bulgaria",
        "croatia",
        "cyprus",
        "czechia",
        "czechrepublic",
        "denmark",
        "estonia",
        "finland",
        "france",
        "germany",
        "greece",
        "hungary",
        "ireland",
        "italy",
        "latvia",
        "lithuania",
        "luxembourg",
        "malta",
        "netherlands",
        "poland",
        "portugal",
        "romania",
        "slovakia",
        "slovenia",
        "spain",
        "sweden",
    }


def _basis_matches_accepted(
    claim_basis: OriginClaimBasis,
    accepted_proofs: list[str],
) -> bool:
    accepted_keys = {_proof_key(value) for value in accepted_proofs}
    if claim_basis == "statement_on_origin":
        return bool(accepted_keys & (_STATEMENT_KEYS | {"rex"}))
    if claim_basis == "origin_declaration":
        return bool(accepted_keys & {"origindeclaration", "declarationoforigin"})
    if claim_basis == "statement_on_invoice":
        return "statementoninvoice" in accepted_keys
    if claim_basis == "importers_knowledge":
        return bool(accepted_keys & {"importersknowledge", "importerknowledge"})
    return bool(accepted_keys & _CERTIFICATE_ACCEPTED_KEYS.get(claim_basis, {claim_basis}))


def _document_hints(
    request: OriginClaimEvidencePackRequest,
    *,
    claim_basis: OriginClaimBasis | None,
    source_backed: bool,
    citations: list[Citation],
) -> list[DeclarationDocumentHint]:
    if not source_backed:
        return []
    citation = _first_citation(citations, "origin_proof")
    if request.agreement_slug == "eu_japan" and claim_basis == "statement_on_origin":
        code = "U111" if "multiple" in _proof_key(request.proof_type or "") else "U110"
        return [
            DeclarationDocumentHint(
                code=code,
                code_type="additional_reference",
                label="EU-Japan statement on origin",
                applies_when="Preferential tariff treatment is claimed on a statement on origin.",
                citation=citation,
                source_backed=True,
            )
        ]
    if request.agreement_slug == "eu_japan" and claim_basis == "importers_knowledge":
        return [
            DeclarationDocumentHint(
                code="U112",
                code_type="additional_reference",
                label="EU-Japan importer's knowledge",
                applies_when="Preferential tariff treatment is claimed on importer knowledge.",
                citation=citation,
                source_backed=True,
            )
        ]
    return [
        DeclarationDocumentHint(
            code=None,
            code_type="supporting_document",
            label="Preferential origin proof",
            applies_when="Preferential tariff treatment is claimed.",
            citation=citation,
            source_backed=True,
        )
    ]


def _core_citations(
    request: OriginClaimEvidencePackRequest,
    core_rules: "OriginCoreRules | None",
) -> list[Citation]:
    if core_rules is None:
        return []
    citations: list[Citation] = []
    if core_rules.proof_requirements:
        citations.append(
            Citation(
                source_type="origin_proof",
                title=f"{request.agreement_name or request.agreement_slug} proof requirements",
                citation="origin_core_rules:proof_requirements",
                excerpt=core_rules.proof_requirements[:500],
                confidence=0.9,
            )
        )
    if core_rules.direct_transport:
        citations.append(
            Citation(
                source_type="origin_transport",
                title=f"{request.agreement_name or request.agreement_slug} transport requirements",
                citation="origin_core_rules:direct_transport",
                excerpt=core_rules.direct_transport[:500],
                confidence=0.9,
            )
        )
    return citations


def _article_citations(article_sources: list["ArticleSource"]) -> list[Citation]:
    citations: list[Citation] = []
    for article in article_sources:
        citations.append(
            Citation(
                source_type="origin_article",
                title=article.title or article.article_number,
                citation=article.article_number,
                excerpt=article.excerpt[:500],
                confidence=article.similarity_score,
            )
        )
    return citations


def _first_citation(citations: list[Citation], source_type: str) -> Citation | None:
    for citation in citations:
        if citation.source_type == source_type:
            return citation
    return citations[0] if citations else None


def _readiness(requirements: list[OriginDocumentRequirement]) -> OriginFilingReadiness:
    blocking_statuses = [
        requirement.status
        for requirement in requirements
        if requirement.blocking and requirement.status != "not_applicable"
    ]
    if any(status == "conflicting" for status in blocking_statuses):
        return "blocked"
    if any(status in {"missing", "needs_review"} for status in blocking_statuses):
        return "review_required"
    return "filing_ready"


def _has_records_signal(value: str) -> bool:
    key = _proof_key(value)
    return any(signal in key for signal in ("record", "evidence", "supporting", "bom", "supplier"))


def _proof_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower())


def _country_key(value: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (value or "").lower())


def _dedupe(values: Iterable[object]) -> list[str]:
    deduped: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = str(value).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        deduped.append(text)
    return deduped


def _dedupe_citations(citations: list[Citation]) -> list[Citation]:
    deduped: list[Citation] = []
    seen: set[tuple[str, str, str]] = set()
    for citation in citations:
        key = (citation.source_type, citation.title, citation.citation)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(citation)
    return deduped
