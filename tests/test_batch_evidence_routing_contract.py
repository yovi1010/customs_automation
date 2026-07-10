"""Regression tests for generalized BATCH evidence routing contracts."""

from __future__ import annotations

from decimal import Decimal

import pytest

from customs_assistant.batch.declaration_classification import (
    DocumentCodeCandidateExpansion,
    classify_declaration_line,
)
from customs_assistant.batch.declaration_lines import normalize_declaration_lines
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentEvidenceUse,
    DocumentLink,
    DocumentLinkApplicability,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    GoodsDeclarationFacts,
)
from customs_assistant.batch.origin import build_ocr_fields_from_context
from customs_assistant.core.models import ClassificationResult, ConfidenceLevel

from .batch_set1_helpers import FakeClassifier, hostalen_classification_result


class RecordingExpansionProvider:
    """Fake expansion provider that records expansion attempts."""

    def __init__(self) -> None:
        """Initialize call capture."""

        self.codes: list[str] = []

    async def expand(
        self,
        code: str,
        *,
        language: str | None = None,
    ) -> list[DocumentCodeCandidateExpansion]:
        """Return a deterministic expansion for 39012090."""

        _ = language
        self.codes.append(code)
        if code != "39012090":
            return []
        return [
            DocumentCodeCandidateExpansion(
                source_code=code,
                taric_code="3901209000",
                description="Polymers of ethylene, specific gravity >= 0.94",
                source_document="support.pdf",
                confidence=0.9,
            )
        ]


@pytest.mark.parametrize(
    "hs_code_key",
    ["goods.document_hs_code", "document_hs_code", "hs_code"],
)
def test_linked_supporting_hs_code_gets_decision_metadata(hs_code_key: str) -> None:
    """Linked classification evidence is decisive and eligible for expansion."""

    line = _normalize_single_line(
        DocumentLinkApplicability.LINKED,
        usable_for=[DocumentEvidenceUse.CLASSIFICATION],
        classification_code_validated=True,
        hs_code_key=hs_code_key,
    )

    evidence = line.classification_evidence
    assert evidence is not None
    assert evidence.shipment_match_status == "linked"
    assert evidence.document_hs_codes[0].normalized_code == "39012090"
    assert evidence.document_hs_codes[0].shipment_match_status == "linked"
    assert evidence.document_hs_codes[0].usable_for == ["classification"]
    assert evidence.document_hs_codes[0].source_reliability_for_field == "high"
    assert evidence.document_hs_codes[0].evidence_strength == "decisive"


@pytest.mark.asyncio
async def test_needs_review_hs_code_creates_candidate_but_does_not_expand_or_promote() -> None:
    """Needs-review source codes cannot be the sole basis for filing-ready promotion."""

    line = _normalize_single_line(
        DocumentLinkApplicability.NEEDS_REVIEW,
        usable_for=[DocumentEvidenceUse.CLASSIFICATION],
        classification_code_validated=True,
    )
    result = hostalen_classification_result().model_copy(
        update={
            "taric_code": "3901200000",
            "taric_code_formatted": "3901.20.00.00",
            "description": "Polymers of ethylene, specific gravity >= 0.94",
            "selection_decision_source": "chapter39_primary_form_guardrail",
        },
        deep=True,
    )
    expansion_provider = RecordingExpansionProvider()

    workbench = await classify_declaration_line(
        line,
        classifier=FakeClassifier(result),
        document_code_expansion_provider=expansion_provider,
    )

    candidates = {candidate.taric_code: candidate for candidate in workbench.candidates}
    assert expansion_provider.codes == []
    assert "39012090" in candidates
    assert "3901209000" not in candidates
    assert candidates["3901200000"].selected is True


def test_unlinked_supporting_hs_code_is_audit_only_not_classification_evidence() -> None:
    """Unlinked helper documents do not supply document HS candidates."""

    line = _normalize_single_line(
        DocumentLinkApplicability.UNLINKED,
        usable_for=[DocumentEvidenceUse.REVIEW_ONLY],
    )

    evidence = line.classification_evidence
    assert evidence is not None
    assert evidence.document_hs_codes == []


@pytest.mark.parametrize(
    "hs_code_key",
    ["goods.document_hs_code", "document_hs_code", "hs_code"],
)
def test_linked_bill_of_lading_hs_code_requires_explicit_validation(hs_code_key: str) -> None:
    """Automatic B/L links do not validate source HS codes by themselves."""

    line = _normalize_single_line(
        DocumentLinkApplicability.LINKED,
        usable_for=[DocumentEvidenceUse.CLASSIFICATION],
        hs_code_key=hs_code_key,
    )

    evidence = line.classification_evidence
    assert evidence is not None
    assert evidence.document_hs_codes[0].normalized_code == "39012090"
    assert evidence.document_hs_codes[0].shipment_match_status == "linked"
    assert evidence.document_hs_codes[0].usable_for == ["review_only"]
    assert evidence.document_hs_codes[0].source_reliability_for_field == "review_only"
    assert evidence.document_hs_codes[0].evidence_strength == "audit_only"


@pytest.mark.asyncio
async def test_physical_form_conflict_blocks_classification_approval() -> None:
    """Conflicting linked physical-form evidence creates a blocker."""

    line = _normalize_single_line(
        DocumentLinkApplicability.LINKED,
        usable_for=[DocumentEvidenceUse.CLASSIFICATION],
        classification_code_validated=True,
        add_finished_article_indicator=True,
    )
    result = ClassificationResult(
        taric_code="3901209000",
        taric_code_formatted="3901.20.90.00",
        confidence=ConfidenceLevel.HIGH,
        description="Polymers of ethylene, specific gravity >= 0.94",
        reasoning="Document evidence supports polyethylene primary forms.",
    )

    workbench = await classify_declaration_line(
        line,
        classifier=FakeClassifier(result),
        document_code_expansion_provider=RecordingExpansionProvider(),
    )

    assert any(
        action.action_id == "physical_form_conflict" and action.blocking
        for action in workbench.review_actions
    )
    assert workbench.can_advance_to_taric_enrichment is False


def test_origin_bridge_normalizes_member_state_and_retains_invalid_raw_evidence() -> None:
    """Raw invalid origin strings must not become origin country codes."""

    invalid = build_ocr_fields_from_context(origin_country="CE")
    assert invalid.claimed_origin_country is None
    assert any("Invalid origin country OCR value ignored: CE" in value for value in invalid.evidence)

    normalized = build_ocr_fields_from_context(
        supporting_context={
            "origin_certificates": [
                {
                    "document_type": "certificate_of_origin",
                    "country_of_origin": "European Union (Germany)",
                    "details": "Country of Origin: European Union (Germany)",
                }
            ]
        }
    )
    assert normalized.claimed_origin_country == "DE"
    assert any("country DE" in value for value in normalized.origin_country_evidence)


def _normalize_single_line(
    applicability: DocumentLinkApplicability,
    *,
    usable_for: list[DocumentEvidenceUse],
    classification_code_validated: bool = False,
    add_finished_article_indicator: bool = False,
    hs_code_key: str = "goods.document_hs_code",
):
    bundle = _bundle(
        applicability,
        usable_for=usable_for,
        classification_code_validated=classification_code_validated,
        add_finished_article_indicator=add_finished_article_indicator,
        hs_code_key=hs_code_key,
    )
    result = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={document.filename: document.document_type for document in bundle.documents},
        primary_goods_document=bundle.primary_goods_document,
        document_links=bundle.document_links,
    )
    assert len(result.lines) == 1
    return result.lines[0]


def _bundle(
    applicability: DocumentLinkApplicability,
    *,
    usable_for: list[DocumentEvidenceUse],
    classification_code_validated: bool,
    add_finished_article_indicator: bool,
    hs_code_key: str,
) -> DocumentBundle:
    primary_line = DeclarationGoodsLine(
        line_id="goods-primary",
        description=_fact(
            "goods.description",
            "PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
            source_document="invoice.pdf",
            source_type=DocumentType.COMMERCIAL_INVOICE,
        ),
        value=_fact(
            "goods.value",
            "25712.50 EUR",
            source_document="invoice.pdf",
            source_type=DocumentType.COMMERCIAL_INVOICE,
        ),
        currency=_fact(
            "goods.currency",
            "EUR",
            source_document="invoice.pdf",
            source_type=DocumentType.COMMERCIAL_INVOICE,
        ),
        source_document_type=DocumentType.COMMERCIAL_INVOICE,
    )
    support_line = DeclarationGoodsLine(
        line_id="goods-support",
        description=_fact(
            "goods.description",
            "Hostalen CRP 100 Black HDPE bags",
            source_document="support.pdf",
            source_type=DocumentType.BILL_OF_LADING,
            excerpt="HS-No 39012090 Hostalen CRP 100 Black 935 bags",
        ),
        hs_code=_fact(
            hs_code_key,
            "39012090",
            source_document="support.pdf",
            source_type=DocumentType.BILL_OF_LADING,
            excerpt="HS-No 39012090 Hostalen CRP 100 Black 935 bags",
        ),
        source_document_type=DocumentType.BILL_OF_LADING,
    )
    alternatives = [
        _fact(
            "goods.primary_form_indicators",
            "bags, pallets, compound",
            source_document="support.pdf",
            source_type=DocumentType.BILL_OF_LADING,
            excerpt="935 bags / 17 pallets",
        ),
        _fact(
            "goods.density_value",
            Decimal("0.959"),
            source_document="support.pdf",
            source_type=DocumentType.BILL_OF_LADING,
            excerpt="Density 0.959 g/cm3",
        ),
        _fact(
            "goods.density_unit",
            "g/cm3",
            source_document="support.pdf",
            source_type=DocumentType.BILL_OF_LADING,
            excerpt="Density 0.959 g/cm3",
        ),
    ]
    if add_finished_article_indicator:
        alternatives.append(
            _fact(
                "goods.finished_article_indicators",
                "diameter, wall thickness",
                source_document="support.pdf",
                source_type=DocumentType.BILL_OF_LADING,
                excerpt="Pipe diameter 110 mm wall thickness 10 mm",
            )
        )
    return DocumentBundle(
        bundle_id="evidence-routing",
        primary_goods_document="invoice.pdf",
        documents=[
            DocumentRecord(
                filename="invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
            ),
            DocumentRecord(
                filename="support.pdf",
                document_type=DocumentType.BILL_OF_LADING,
                role=DocumentRole.SUPPORTING_TRANSPORT,
            ),
        ],
        document_links=[
            DocumentLink(
                source_filename="support.pdf",
                target_filename="invoice.pdf",
                relation="same product tokens and shipment support",
                confidence=0.88 if applicability == DocumentLinkApplicability.LINKED else 0.55,
                applicability=applicability,
                usable_for=usable_for,
                classification_code_validated=classification_code_validated,
                exclusion_reasons=["requires reviewer confirmation"] if applicability != DocumentLinkApplicability.LINKED else [],
            )
        ],
        declaration_facts=DeclarationFactBundle(
            goods=GoodsDeclarationFacts(lines=[primary_line, support_line]),
            alternatives=alternatives,
        ),
    )


def _fact(
    key: str,
    value: object,
    *,
    source_document: str,
    source_type: DocumentType,
    excerpt: str | None = None,
) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=DeclarationFactCategory.GOODS,
        value=value,
        confidence=0.92,
        material=True,
        anchors=[
            DeclarationSourceAnchor(
                source_document=source_document,
                source_type=source_type.value,
                field_path=key,
                excerpt=excerpt or str(value),
                page_number=1,
                confidence=0.92,
            )
        ],
    )
