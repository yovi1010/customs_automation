"""Shared, backwards-compatible classification evidence and decision contracts."""

from typing import Literal

from pydantic import BaseModel, Field

PIPELINE_VERSION = "evidence-comparison-v4-reviewable-leaves"


class ProductFact(BaseModel):
    """Documentary fact with stable provenance and explicit admissibility."""

    reference: str
    category: str
    field: str
    value: str
    source_document: str = ""
    source_field: str = ""
    page: int | None = None
    admissibility: Literal["included", "review_required", "excluded"] = "included"


class DocumentCoverage(BaseModel):
    """Disposition of a relevant source, including why evidence is missing."""

    source_document: str
    status: Literal["included", "excluded", "unreadable", "awaiting_review"]
    reason: str = ""
    fact_refs: list[str] = Field(default_factory=list)
    review_action: str = ""


class DocumentCode(BaseModel):
    """Attributed proposal; never an authoritative classification."""

    code: str
    source_document: str = ""
    source: str = "document_supplied"


class ProductProfile(BaseModel):
    """Compact product facts, source candidates and coverage."""

    facts: list[ProductFact] = Field(default_factory=list)
    document_codes: list[DocumentCode] = Field(default_factory=list)
    coverage: list[DocumentCoverage] = Field(default_factory=list)


class OfficialCandidate(BaseModel):
    """Server-owned nomenclature evidence, never model-generated definitions."""

    code: str
    description: str
    parent_path: list[str] = Field(default_factory=list)
    legal_notes: list[str] = Field(default_factory=list)
    declarable: bool | None = None
    sources: list[str] = Field(default_factory=list)


class CandidateAssessment(BaseModel):
    """Model judgment about an official candidate against referenced facts."""

    code: str
    decisive_requirement: str
    supporting_fact_refs: list[str] = Field(default_factory=list)
    conflicting_fact_refs: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    status: Literal["supported", "contradicted", "unresolved"]
    explanation: str
    inferences: list[str] = Field(default_factory=list)


class EvidenceComparison(BaseModel):
    """Persisted comparison; absent on historical results that predate checks."""

    pipeline_version: str = PIPELINE_VERSION
    selected_code: str = ""
    candidates: list[CandidateAssessment] = Field(default_factory=list)
    official_candidates: list[OfficialCandidate] = Field(default_factory=list)
    coverage: list[DocumentCoverage] = Field(default_factory=list)
    facts: list[ProductFact] = Field(default_factory=list)
    questions: list[str] = Field(default_factory=list)
    failures: list[str] = Field(default_factory=list)
    status: Literal["ready", "needs_review"] = "needs_review"
    candidate_coverage_complete: bool = False
    evidence_identity: str = ""
    candidate_context_identity: str = ""
