"""Golden regression fixture for SET_1 Hostalen HDPE batch decisions."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import TypeVar

import pytest
from pydantic import BaseModel, Field

from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationCandidateSource,
    approve_declaration_classification,
    classify_declaration_line,
)
from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine  # noqa: TC001
from customs_assistant.batch.declaration_valuation import declaration_valuation_input_from_lines
from customs_assistant.batch.document_intelligence import (
    DocumentEvidenceUse,
    DocumentRole,
    DocumentType,
)
from customs_assistant.core.models import Alternative, ClassificationResult, ConfidenceLevel, Item
from customs_assistant.valuation.declaration_worksheet import DeclarationValuationShipmentInput

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "batch" / "set_1_hostalen_hdpe"

ModelT = TypeVar("ModelT", bound=BaseModel)


class FixtureFact(BaseModel):
    """One compact extracted fact with source context."""

    field: str
    value: str
    page_number: int | None = None
    excerpt: str = ""


class DocumentSegmentFixture(BaseModel):
    """Expected logical segment for a bundled customs document."""

    page_range: list[int]
    document_type: DocumentType
    role: DocumentRole
    evidence_uses: list[DocumentEvidenceUse] = Field(default_factory=list)


class DocumentFixture(BaseModel):
    """Expected triage and evidence-use contract for one document."""

    filename: str
    document_type: DocumentType
    role: DocumentRole
    evidence_uses: list[DocumentEvidenceUse] = Field(default_factory=list)
    legal_function: str
    ocr_snippets: list[str] = Field(default_factory=list)
    extracted_facts: list[FixtureFact] = Field(default_factory=list)
    segments: list[DocumentSegmentFixture] = Field(default_factory=list)


class DocumentSetFixture(BaseModel):
    """SET_1 document-fixture envelope."""

    case_id: str
    schema_version: int
    documents: list[DocumentFixture]


class OriginEvidenceFixture(BaseModel):
    """Origin or movement evidence extracted from one supporting document."""

    source_document: str
    value: str
    normalized_value: str
    legal_function: str


class DeclarationFactsFixture(BaseModel):
    """Normalized SET_1 facts used by declaration decisions."""

    case_id: str
    schema_version: int
    shipment_id: str
    product_trade_name: str
    commercial_description: str
    material_family: str
    density_g_cm3: Decimal
    package_presentation: str
    bag_count: int
    pallet_count: int
    net_weight_kg: Decimal
    gross_weight_kg: Decimal
    invoice_value: Decimal
    currency: str
    unit_price_eur_per_mt: Decimal
    incoterm: str
    incoterm_named_place: str
    document_supplied_hs: str
    origin_country: str
    normalized_origin_country: str
    atr_legal_function: str
    absent_finished_pipe_indicators: list[str]
    normalized_line: NormalizedDeclarationLine
    origin_evidence: list[OriginEvidenceFixture]


class RejectedAlternativeFixture(BaseModel):
    """Rejected classification candidate with reviewer-facing rationale."""

    code: str
    description: str
    reason: str


class ExpectedClassificationFixture(BaseModel):
    """Expected classification decision for the golden case."""

    selected_taric: str
    formatted_taric: str
    source_document_hs: str
    selected_description: str
    reasoning: list[str]
    rejected_alternatives: list[RejectedAlternativeFixture]
    reviewer_explanation: str


class ExpectedOriginFixture(BaseModel):
    """Expected origin-country decision for the golden case."""

    origin_country: str
    normalized_origin_country: str
    basis: str
    atr_legal_function: str


class ExpectedValuationFixture(BaseModel):
    """Expected valuation decision for the golden case."""

    customs_value: Decimal
    currency: str
    valuation_method: str
    incoterm: str
    incoterm_named_place: str
    basis: str
    warnings: list[str]


class ExpectedReadinessFixture(BaseModel):
    """Decision-readiness flags asserted by the golden fixture."""

    classification_ready: bool
    origin_ready: bool
    valuation_ready: bool
    export_declaration_generation_ready: bool
    export_declaration_generation_note: str


class ExpectedDecisionFixture(BaseModel):
    """Expected broker decision envelope for SET_1."""

    case_id: str
    schema_version: int
    classification: ExpectedClassificationFixture
    origin: ExpectedOriginFixture
    valuation: ExpectedValuationFixture
    readiness: ExpectedReadinessFixture


class FakeClassifier:
    """Async classifier fake that returns a deterministic result."""

    def __init__(self, result: ClassificationResult) -> None:
        """Initialize the fake classifier.

        Args:
            result: Classification result to return.
        """

        self.result = result
        self.items: list[Item] = []

    async def classify(self, item: Item) -> ClassificationResult:
        """Return the configured classification result.

        Args:
            item: Product item passed by the declaration workflow.

        Returns:
            Configured deterministic classification result.
        """

        self.items.append(item)
        return self.result


def _load_model(filename: str, model_type: type[ModelT]) -> ModelT:
    """Load one JSON fixture file into a Pydantic model."""

    data: object = json.loads((FIXTURE_DIR / filename).read_text(encoding="utf-8"))
    return model_type.model_validate(data)


def _load_documents() -> DocumentSetFixture:
    """Load the SET_1 document fixture."""

    return _load_model("extracted_documents.json", DocumentSetFixture)


def _load_facts() -> DeclarationFactsFixture:
    """Load the SET_1 normalized fact fixture."""

    return _load_model("declaration_facts.json", DeclarationFactsFixture)


def _load_decision() -> ExpectedDecisionFixture:
    """Load the SET_1 expected broker decision fixture."""

    return _load_model("expected_decision.json", ExpectedDecisionFixture)


def test_set_1_fixture_documents_preserve_roles_and_atr_semantics() -> None:
    """Document triage expectations keep A.TR separate from origin-country proof."""

    fixture = _load_documents()
    documents = {document.filename: document for document in fixture.documents}

    expected_roles = {
        "commercial_invoice.pdf": (DocumentType.COMMERCIAL_INVOICE, DocumentRole.PRIMARY_GOODS_INVOICE),
        "packing_list.pdf": (DocumentType.PACKING_LIST, DocumentRole.SUPPORTING_PACKING),
        "inspection_certificate.pdf": (DocumentType.INSPECTION_CERTIFICATE, DocumentRole.SUPPORTING_GOODS_DETAIL),
        "Bill_of_Landing.pdf": (DocumentType.BILL_OF_LADING, DocumentRole.SUPPORTING_TRANSPORT),
        "CMR.pdf": (DocumentType.CMR, DocumentRole.SUPPORTING_TRANSPORT),
        "A_TR.pdf": (DocumentType.ATR_MOVEMENT_CERTIFICATE, DocumentRole.SUPPORTING_ORIGIN),
        "A_TR_DE.pdf": (DocumentType.ATR_MOVEMENT_CERTIFICATE, DocumentRole.SUPPORTING_ORIGIN),
        "certificat_origin.pdf": (DocumentType.CERTIFICATE_OF_ORIGIN, DocumentRole.SUPPORTING_ORIGIN),
        "certificat_origin__2.pdf": (DocumentType.CERTIFICATE_OF_ORIGIN, DocumentRole.SUPPORTING_ORIGIN),
        "custom_import_inv.pdf": (DocumentType.SERVICE_INVOICE, DocumentRole.SUPPORTING_VALUATION),
        "declaration_temp_storage.pdf": (DocumentType.TEMPORARY_STORAGE_DECLARATION, DocumentRole.IGNORE),
        "some_helper_custom_doc.pdf": (DocumentType.TRANSIT_DECLARATION, DocumentRole.SUPPORTING_TRANSPORT),
    }

    assert set(documents) == set(expected_roles)
    for filename, (document_type, role) in expected_roles.items():
        assert documents[filename].document_type is document_type
        assert documents[filename].role is role
        assert documents[filename].ocr_snippets

    bill_of_lading = documents["Bill_of_Landing.pdf"]
    assert DocumentEvidenceUse.CLASSIFICATION in bill_of_lading.evidence_uses
    assert DocumentEvidenceUse.TRANSPORT in bill_of_lading.evidence_uses
    assert any(fact.field == "goods.hs_code" and fact.value == "39012090" for fact in bill_of_lading.extracted_facts)

    for filename in ("A_TR.pdf", "A_TR_DE.pdf"):
        legal_function = documents[filename].legal_function.lower()
        assert "movement/free-circulation" in legal_function
        assert "not product-origin proof" in legal_function

    review_only_documents = {
        "custom_import_inv.pdf",
        "declaration_temp_storage.pdf",
    }
    assert all(DocumentEvidenceUse.REVIEW_ONLY in documents[filename].evidence_uses for filename in review_only_documents)

    helper_segments = documents["some_helper_custom_doc.pdf"].segments
    assert helper_segments[-1].document_type is DocumentType.CUSTOMS_DECLARATION
    assert helper_segments[-1].role is DocumentRole.IGNORE
    assert helper_segments[-1].evidence_uses == [DocumentEvidenceUse.REVIEW_ONLY]


@pytest.mark.asyncio
async def test_set_1_expected_decision_approves_primary_form_hdpe_and_rejects_pipe() -> None:
    """The golden decision selects 3901209000, rejects 3917211010, and carries value."""

    facts = _load_facts()
    decision = _load_decision()
    rejected_pipe = next(
        alternative
        for alternative in decision.classification.rejected_alternatives
        if alternative.code == "3917211010"
    )

    assert decision.classification.selected_taric == "3901209000"
    assert len(decision.classification.selected_taric) == 10
    assert decision.classification.source_document_hs == "39012090"
    assert facts.normalized_line.hs_code == "39012090"
    assert facts.density_g_cm3 == Decimal("0.959")
    assert facts.package_presentation == "bags on pallets"
    assert facts.bag_count == 935
    assert facts.pallet_count == 17

    rejection_reason = rejected_pipe.reason.lower()
    assert "no finished pipe dimensions" in rejection_reason
    assert "bags/pallets" in rejection_reason
    assert "density 0.959" in rejection_reason

    classifier = FakeClassifier(
        ClassificationResult(
            taric_code=decision.classification.selected_taric,
            taric_code_formatted=decision.classification.formatted_taric,
            description=decision.classification.selected_description,
            confidence=ConfidenceLevel.HIGH,
            confidence_reasoning="SET_1 fixture contains material, density, package, and HS evidence.",
            reasoning="\n".join(decision.classification.reasoning),
            alternatives=[
                Alternative(
                    code=rejected_pipe.code,
                    description=rejected_pipe.description,
                    reason_rejected=rejected_pipe.reason,
                )
            ],
            legal_notes_used=["Chapter 39 Note 6"],
        )
    )

    workbench = await classify_declaration_line(facts.normalized_line, classifier=classifier)
    approved = approve_declaration_classification(
        workbench,
        selected_taric_code=decision.classification.selected_taric,
        reviewer="golden-fixture",
        notes=decision.classification.reviewer_explanation,
    )

    candidates = {candidate.taric_code: candidate for candidate in approved.candidates}
    assert approved.decision.selected_taric_code == "3901209000"
    assert approved.can_advance_to_taric_enrichment is True
    assert candidates["3917211010"].reasoning == rejected_pipe.reason
    assert candidates["39012090"].source is DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED
    assert "Source code: 39012090" in (classifier.items[0].additional_context or "")

    approved_line = facts.normalized_line.model_copy(
        update={
            "hs_code": decision.classification.selected_taric,
            "origin_country": decision.origin.normalized_origin_country,
        },
        deep=True,
    )
    valuation_input = declaration_valuation_input_from_lines(
        [approved_line],
        DeclarationValuationShipmentInput(
            shipment_id=facts.shipment_id,
            invoice_date=date(2024, 2, 9),
            currency=decision.valuation.currency,
            incoterm=decision.valuation.incoterm,
            incoterm_named_place=decision.valuation.incoterm_named_place,
            notes=decision.valuation.warnings,
        ),
    )
    valuation_line = valuation_input.lines[0]

    assert valuation_line.invoice_value == Decimal("25712.50")
    assert valuation_line.invoice_value == decision.valuation.customs_value
    assert valuation_line.currency == "EUR"
    assert valuation_line.taric_code == "3901209000"
    assert valuation_line.origin_country == "DE"
    assert decision.valuation.valuation_method == "Method A - Transaction Value"
    assert any("no separable post-border deduction" in warning for warning in decision.valuation.warnings)

    assert decision.origin.normalized_origin_country == facts.normalized_origin_country == "DE"
    assert all(
        "not product-origin proof" in evidence.legal_function
        for evidence in facts.origin_evidence
        if evidence.source_document.startswith("A_TR")
    )
    assert decision.readiness.export_declaration_generation_ready is False


@pytest.mark.asyncio
async def test_set_1_pipe_candidate_is_blocked_when_it_conflicts_with_source_hs() -> None:
    """A synthetic 3917211010 result cannot advance over the fixture source evidence."""

    facts = _load_facts()
    classifier = FakeClassifier(
        ClassificationResult(
            taric_code="3917211010",
            taric_code_formatted="3917.21.10.10",
            description="Rigid tubes, pipes and hoses of polymers of ethylene",
            confidence=ConfidenceLevel.MEDIUM,
            confidence_reasoning="Unsafe synthetic result based only on the word PIPE.",
            reasoning="Incorrectly treats the commercial text as finished pipe.",
            alternatives=[
                Alternative(
                    code="3901209000",
                    description="Polyethylene, specific gravity 0.94 or more, other",
                    reason_rejected="Not rejected in the golden fixture; this is the correct target code.",
                )
            ],
            legal_notes_used=[],
        )
    )

    workbench = await classify_declaration_line(facts.normalized_line, classifier=classifier)

    action_ids = {action.action_id for action in workbench.review_actions}
    candidate_sources = {candidate.taric_code: candidate.source for candidate in workbench.candidates}

    assert workbench.candidates[0].taric_code == "3917211010"
    assert "source_code_mismatch" in action_ids
    assert "reviewer_decision_required" in action_ids
    assert workbench.can_advance_to_taric_enrichment is False
    assert candidate_sources["39012090"] is DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED
