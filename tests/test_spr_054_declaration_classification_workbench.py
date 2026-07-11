"""Tests for SPR-054 declaration classification reviewer workbench."""

from __future__ import annotations

from decimal import Decimal

import pytest
from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import ItemDetailPanel
from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationCandidateSource,
    DocumentCodeCandidateExpansion,
    TaricDocumentCodeExpansionProvider,
    approve_declaration_classification,
    classify_declaration_line,
)
from customs_assistant.batch.declaration_lines import (
    ClassificationEvidenceIndicator,
    ClassificationEvidenceProfile,
    DocumentSuppliedClassificationCode,
    NormalizedDeclarationLine,
)
from customs_assistant.batch.document_intelligence import DocumentType
from customs_assistant.batch.models import ProcessedLineItem
from customs_assistant.core.models import Alternative, ClassificationResult, ConfidenceLevel, Item

pytestmark = pytest.mark.asyncio


class FakeClassifier:
    """Async classifier fake that records declaration item inputs."""

    def __init__(self, result: ClassificationResult) -> None:
        """Initialize fake classifier.

        Args:
            result: Classification result to return.
        """

        self.result = result
        self.items: list[Item] = []

    async def classify(self, item: Item) -> ClassificationResult:
        """Return the configured classification result.

        Args:
            item: Classification input.

        Returns:
            Configured classification result.
        """

        self.items.append(item)
        return self.result


class FakeDocumentCodeExpansionProvider:
    """Document code expansion fake for workbench tests."""

    def __init__(self) -> None:
        """Initialize the fake provider."""

        self.codes: list[str] = []

    async def expand(
        self,
        code: str,
        *,
        language: str | None = None,
    ) -> list[DocumentCodeCandidateExpansion]:
        """Return deterministic expansions for document-supplied codes."""

        _ = language
        self.codes.append(code)
        if code == "39012090":
            return [
                DocumentCodeCandidateExpansion(
                    source_code=code,
                    taric_code="3901209000",
                    description="Polyethylene having a specific gravity of 0.94 or more, in primary forms",
                    source_document="Bill_of_Landing.pdf",
                )
            ]
        if code == "390410":
            return [
                DocumentCodeCandidateExpansion(
                    source_code=code,
                    taric_code="3904100015",
                    description="PVC, for use in certain types of aircraft",
                    source_document="commercial_invoice.pdf",
                ),
                DocumentCodeCandidateExpansion(
                    source_code=code,
                    taric_code="3904100080",
                    description="Poly(vinyl chloride), not mixed with any other substances",
                    source_document="commercial_invoice.pdf",
                )
            ]
        return []


class EmptyDocumentCodeExpansionProvider:
    """Document code expansion fake that records calls and returns no children."""

    def __init__(self) -> None:
        """Initialize the fake provider."""

        self.codes: list[str] = []

    async def expand(
        self,
        code: str,
        *,
        language: str | None = None,
    ) -> list[DocumentCodeCandidateExpansion]:
        """Return no expanded TARIC children."""

        _ = language
        self.codes.append(code)
        return []


class FakeDutyService:
    """TARIC duty service fake for document-code expansion provider tests."""

    def __init__(self) -> None:
        """Initialize recorded calls."""

        self.calls: list[tuple[str, int, str | None, bool, bool]] = []

    async def get_valid_children(
        self,
        prefix: str,
        max_results: int = 10,
        language: str | None = None,
        include_ancestor_descriptions: bool = False,
        validate_declarability: bool = False,
    ) -> list[tuple[str, str]]:
        """Return deterministic local-cache children."""

        self.calls.append(
            (
                prefix,
                max_results,
                language,
                include_ancestor_descriptions,
                validate_declarability,
            )
        )
        return [
            ("3904100015", "PVC, in granules"),
            ("3904100080", "PVC, other than for aircraft use"),
            ("3904100090", "PVC, other"),
            ("3904900000", "Other vinyl chloride polymers"),
        ]


def _pvc_line_with_gtip_document_code() -> NormalizedDeclarationLine:
    """Return a PVC line with Turkish GTIP evidence."""

    return NormalizedDeclarationLine(
        line_id="decl-line-336",
        source_line_id="goods-336",
        description="PVC INOVYN 267RD",
        classification_evidence=ClassificationEvidenceProfile(
            line_id="decl-line-336",
            trade_name="INOVYN 267RD",
            material_family="polyvinyl chloride",
            polymer_type="PVC",
            document_hs_codes=[
                DocumentSuppliedClassificationCode(
                    code="390410000019",
                    source_document="e_faktura.pdf",
                    document_type=DocumentType.COMMERCIAL_INVOICE,
                    role="source_declared",
                )
            ],
        ),
    )


def _pvc_line_with_hs_subheading_document_code() -> NormalizedDeclarationLine:
    """Return a PVC line with only 6-digit source HS evidence."""

    return NormalizedDeclarationLine(
        line_id="decl-line-390410",
        source_line_id="goods-390410",
        description="PVC INOVYN 267RD",
        hs_code="390410",
        classification_evidence=ClassificationEvidenceProfile(
            line_id="decl-line-390410",
            trade_name="INOVYN 267RD",
            material_family="polyvinyl chloride",
            polymer_type="PVC",
            document_hs_codes=[
                DocumentSuppliedClassificationCode(
                    code="390410",
                    source_document="commercial_invoice.pdf",
                    document_type=DocumentType.COMMERCIAL_INVOICE,
                    role="source_declared",
                    excerpt="HS CODE : 390410",
                )
            ],
        ),
    )


def _hostalen_line_with_document_cn_and_primary_form_evidence(
    *,
    finished_indicators: list[ClassificationEvidenceIndicator] | None = None,
) -> NormalizedDeclarationLine:
    """Return SET_1-style line evidence for workbench promotion tests."""

    return NormalizedDeclarationLine(
        line_id="decl-line-001",
        source_line_id="goods-001",
        description="PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
        hs_code="39012090",
        classification_evidence=ClassificationEvidenceProfile(
            line_id="decl-line-001",
            trade_name="Hostalen CRP 100 Black",
            material_family="polyethylene",
            polymer_type="HDPE",
            packaging_summary="935 bags on 17 pallets",
            density_value=Decimal("0.959"),
            density_unit="g/cm3",
            document_hs_codes=[
                DocumentSuppliedClassificationCode(
                    code="39012090",
                    source_document="Bill_of_Landing.pdf",
                    document_type=DocumentType.BILL_OF_LADING,
                    role="transport",
                    source_reliability_for_field="high",
                    evidence_strength="decisive",
                )
            ],
            primary_form_indicators=[
                ClassificationEvidenceIndicator(
                    indicator_type="primary_form",
                    value="bags",
                    source_document="packing_list.pdf",
                ),
                ClassificationEvidenceIndicator(
                    indicator_type="primary_form",
                    value="pallets",
                    source_document="packing_list.pdf",
                ),
            ],
            finished_article_indicators=finished_indicators or [],
        ),
    )


async def test_pvc_3904_guardrail_promotes_gtip_over_chapter_61_model() -> None:
    """PVC with linked 3904 GTIP evidence cannot keep an apparel candidate selected."""

    line = _pvc_line_with_gtip_document_code()
    document_code = line.classification_evidence.document_hs_codes[0]
    classifier = FakeClassifier(
        ClassificationResult(
            taric_code="6109100010",
            taric_code_formatted="6109.10.00.10",
            description="T-shirts, singlets and other vests, of cotton",
            confidence=ConfidenceLevel.HIGH,
            confidence_reasoning="Synthetic bad model choice.",
            reasoning="Incorrectly treated supplier material code as apparel.",
            legal_notes_used=[],
        )
    )

    workbench = await classify_declaration_line(line, classifier=classifier)
    selected = next(candidate for candidate in workbench.candidates if candidate.selected)
    rejected = next(candidate for candidate in workbench.candidates if candidate.taric_code == "6109100010")

    assert document_code.raw_code == "390410000019"
    assert document_code.normalized_code == "390410000019"
    assert document_code.jurisdiction_hint == "TR_GTIP"
    assert document_code.candidate_prefixes[:3] == ["3904100000", "39041000", "390410"]
    assert selected.taric_code.startswith("3904")
    assert selected.taric_code == "3904100080"
    assert rejected.selected is False
    assert "TARIC child evidence gate" in selected.reasoning
    assert "PVC/3904" in rejected.reasoning
    assert not any(action.action_id == "declarable_taric_required" for action in workbench.review_actions)


async def test_pvc_3904_guardrail_does_not_promote_hs_subheading_as_taric() -> None:
    """6-digit HS evidence stays review evidence, not the selected TARIC candidate."""

    line = _pvc_line_with_hs_subheading_document_code()
    classifier = FakeClassifier(
        ClassificationResult(
            taric_code="0000000000",
            taric_code_formatted="0000.00.00.00",
            description="Unknown placeholder",
            confidence=ConfidenceLevel.LOW,
            confidence_reasoning="Mock classifier did not resolve a declarable code.",
            reasoning="No declarable TARIC candidate was available.",
            legal_notes_used=[],
        )
    )

    workbench = await classify_declaration_line(line, classifier=classifier)
    selected = next(candidate for candidate in workbench.candidates if candidate.selected)
    hs_candidate = next(candidate for candidate in workbench.candidates if candidate.taric_code == "390410")

    assert selected.taric_code != "390410"
    assert hs_candidate.selected is False
    assert any(action.action_id == "declarable_taric_required" for action in workbench.review_actions)


async def test_pvc_hs_subheading_expansion_rejects_aircraft_child_without_evidence() -> None:
    """6-digit PVC HS evidence should reject aircraft-use child without end-use evidence."""

    line = _pvc_line_with_hs_subheading_document_code()
    classifier = FakeClassifier(
        ClassificationResult(
            taric_code="6109100010",
            taric_code_formatted="6109.10.00.10",
            description="T-shirts, singlets and other vests, of cotton",
            confidence=ConfidenceLevel.HIGH,
            confidence_reasoning="Synthetic bad model choice.",
            reasoning="Incorrectly treated the material grade as apparel.",
            legal_notes_used=[],
        )
    )
    expansion_provider = FakeDocumentCodeExpansionProvider()

    workbench = await classify_declaration_line(
        line,
        classifier=classifier,
        document_code_expansion_provider=expansion_provider,
    )

    selected = next(candidate for candidate in workbench.candidates if candidate.selected)
    aircraft_child = next(candidate for candidate in workbench.candidates if candidate.taric_code == "3904100015")
    ordinary_child = next(candidate for candidate in workbench.candidates if candidate.taric_code == "3904100080")
    rejected = next(candidate for candidate in workbench.candidates if candidate.taric_code == "6109100010")

    assert expansion_provider.codes == ["390410"]
    assert selected.taric_code == "3904100080"
    assert aircraft_child.selected is False
    assert ordinary_child.selected is True
    assert aircraft_child.source is DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED_EXPANDED
    assert "aircraft/end-use child requires explicit" in aircraft_child.reasoning
    assert "PVC/polyvinyl chloride evidence supports ordinary 3904100080" in ordinary_child.reasoning
    assert rejected.selected is False
    assert not any(action.action_id == "declarable_taric_required" for action in workbench.review_actions)


async def test_pvc_aircraft_end_use_evidence_allows_special_child() -> None:
    """Aircraft-use evidence keeps the special-use PVC child eligible."""

    base_line = _pvc_line_with_hs_subheading_document_code()
    assert base_line.classification_evidence is not None
    line = base_line.model_copy(
        update={
            "classification_evidence": base_line.classification_evidence.model_copy(
                update={
                    "grade_or_application": "for use in certain types of aircraft",
                    "intended_use_indicators": [
                        ClassificationEvidenceIndicator(
                            indicator_type="intended_use",
                            value="for use in aircraft",
                            source_document="end_use_certificate.pdf",
                        )
                    ],
                },
                deep=True,
            )
        },
        deep=True,
    )
    classifier = FakeClassifier(
        ClassificationResult(
            taric_code="3904100015",
            taric_code_formatted="3904.10.00.15",
            description="PVC, for use in certain types of aircraft",
            confidence=ConfidenceLevel.HIGH,
            confidence_reasoning="Synthetic aircraft-use evidence.",
            reasoning="Model selected aircraft-use child.",
            legal_notes_used=[],
        )
    )

    workbench = await classify_declaration_line(
        line,
        classifier=classifier,
        document_code_expansion_provider=FakeDocumentCodeExpansionProvider(),
    )

    selected = next(candidate for candidate in workbench.candidates if candidate.selected)
    aircraft_child = next(candidate for candidate in workbench.candidates if candidate.taric_code == "3904100015")

    assert selected.taric_code == "3904100015"
    assert aircraft_child.selected is True
    assert "retained aircraft/end-use child" in aircraft_child.reasoning


async def test_taric_document_code_expansion_provider_accepts_hs6_input() -> None:
    """The TARIC expansion provider must enumerate children for 6-digit HS codes."""

    duty_service = FakeDutyService()
    provider = TaricDocumentCodeExpansionProvider(duty_service=duty_service)

    expansions = await provider.expand("3904.10", language="bg")

    assert duty_service.calls == [("390410", 20, "bg", True, False)]
    assert [expansion.taric_code for expansion in expansions] == [
        "3904100015",
        "3904100080",
        "3904100090",
    ]
    assert {expansion.source_code for expansion in expansions} == {"390410"}


async def test_phosphoric_acid_85_selects_specific_taric_child() -> None:
    """Phosphoric acid concentration evidence should select 2809200010 over padded parent."""

    line = NormalizedDeclarationLine(
        line_id="decl-line-acid",
        source_line_id="goods-acid",
        description="phosphoric acid 85%",
        hs_code="280920",
        classification_evidence=ClassificationEvidenceProfile(
            line_id="decl-line-acid",
            material_family="phosphoric acid",
            grade_or_application="85 pct solution",
            summary="phosphoric acid 85 pct solution",
            document_hs_codes=[
                DocumentSuppliedClassificationCode(
                    code="280920",
                    source_document="commercial_invoice.pdf",
                    document_type=DocumentType.COMMERCIAL_INVOICE,
                    role="source_declared",
                )
            ],
        ),
    )
    classifier = FakeClassifier(
        ClassificationResult(
            taric_code="2809200000",
            taric_code_formatted="2809.20.00.00",
            description="Phosphoric acid and polyphosphoric acids",
            confidence=ConfidenceLevel.HIGH,
            confidence_reasoning="Synthetic padded parent.",
            reasoning="Model stopped at generic padded code.",
            legal_notes_used=[],
        )
    )

    workbench = await classify_declaration_line(line, classifier=classifier)

    candidates = {candidate.taric_code: candidate for candidate in workbench.candidates}
    assert candidates["2809200010"].selected is True
    assert candidates["2809200000"].selected is False
    assert "phosphoric acid concentration/CAS evidence" in candidates["2809200010"].reasoning
    assert "padded with 00 is incomplete" in candidates["2809200000"].reasoning


async def test_perlite_child_survives_workbench_serialization() -> None:
    """Expanded perlite should select and serialize 6806209000, not 6806200000."""

    line = NormalizedDeclarationLine(
        line_id="decl-line-perlite",
        source_line_id="goods-perlite",
        description="Expanded Perlite",
        hs_code="680620",
        classification_evidence=ClassificationEvidenceProfile(
            line_id="decl-line-perlite",
            material_family="expanded mineral material",
            physical_form="expanded perlite",
            summary="expanded perlite under 6806.20 other",
            document_hs_codes=[
                DocumentSuppliedClassificationCode(
                    code="680620",
                    source_document="commercial_invoice.pdf",
                    document_type=DocumentType.COMMERCIAL_INVOICE,
                    role="source_declared",
                )
            ],
        ),
    )
    classifier = FakeClassifier(
        ClassificationResult(
            taric_code="6806200000",
            taric_code_formatted="6806.20.00.00",
            description="Exfoliated vermiculite, expanded clays, foamed slag and similar expanded mineral materials",
            confidence=ConfidenceLevel.HIGH,
            confidence_reasoning="Synthetic padded parent.",
            reasoning="Model stopped at generic padded code.",
            legal_notes_used=[],
        )
    )

    workbench = await classify_declaration_line(line, classifier=classifier)
    serialized = workbench.model_dump(mode="json")

    candidates = {candidate.taric_code: candidate for candidate in workbench.candidates}
    serialized_candidates = {
        str(candidate["taric_code"]): candidate
        for candidate in serialized["candidates"]
    }
    assert candidates["6806209000"].selected is True
    assert candidates["6806200000"].selected is False
    assert serialized_candidates["6806209000"]["selected"] is True
    assert serialized_candidates["6806200000"]["selected"] is False


async def test_pvc_3904_guardrail_blocks_chapter_38_model() -> None:
    """PVC with linked 3904 document evidence cannot keep a chapter 38 candidate selected."""

    line = _pvc_line_with_gtip_document_code()
    classifier = FakeClassifier(
        ClassificationResult(
            taric_code="3824999699",
            taric_code_formatted="3824.99.96.99",
            description="Other chemical products and preparations",
            confidence=ConfidenceLevel.HIGH,
            confidence_reasoning="Synthetic bad model choice.",
            reasoning="Incorrectly treated corrupted row text as chemical preparations.",
            legal_notes_used=[],
        )
    )

    workbench = await classify_declaration_line(line, classifier=classifier)
    selected = next(candidate for candidate in workbench.candidates if candidate.selected)

    assert selected.taric_code.startswith("3904")
    assert selected.taric_code != "3824999699"
    assert any(candidate.taric_code == "3824999699" and not candidate.selected for candidate in workbench.candidates)


async def test_no_reliable_pvc_source_code_preserves_normal_model_selection() -> None:
    """Without reliable source-code evidence, the normal classifier selection remains visible."""

    line = NormalizedDeclarationLine(
        line_id="decl-line-337",
        source_line_id="goods-337",
        description="PVC INOVYN 267RD",
        classification_evidence=ClassificationEvidenceProfile(
            line_id="decl-line-337",
            trade_name="INOVYN 267RD",
            material_family="polyvinyl chloride",
            polymer_type="PVC",
            document_hs_codes=[
                DocumentSuppliedClassificationCode(
                    code="390410000019",
                    source_document="unlinked.pdf",
                    document_type=DocumentType.COMMERCIAL_INVOICE,
                    role="source_declared",
                    shipment_match_status="unlinked",
                )
            ],
        ),
    )
    classifier = FakeClassifier(
        ClassificationResult(
            taric_code="6109100010",
            taric_code_formatted="6109.10.00.10",
            description="T-shirts, singlets and other vests, of cotton",
            confidence=ConfidenceLevel.HIGH,
            confidence_reasoning="Synthetic bad model choice.",
            reasoning="Normal model behavior is preserved without linked source evidence.",
            legal_notes_used=[],
        )
    )

    workbench = await classify_declaration_line(line, classifier=classifier)
    selected = next(candidate for candidate in workbench.candidates if candidate.selected)

    assert selected.taric_code == "6109100010"
    assert not any("PVC/3904" in candidate.reasoning for candidate in workbench.candidates)


async def test_classify_declaration_line_builds_reviewable_candidate_workbench() -> None:
    """Declaration lines classify into candidates, legal context, and approval gate."""

    line = NormalizedDeclarationLine(
        line_id="decl-line-001",
        source_line_id="goods-001",
        sku="LAP-100",
        description="Laptop computer SKU LAP-100",
        quantity=10,
        unit="pcs",
        value="18000 EUR",
        currency="EUR",
        origin_country="VN",
        supplier="Vietnam Laptop Co",
        hs_code="847130",
    )
    classifier = FakeClassifier(
        ClassificationResult(
            taric_code="8471300000",
            taric_code_formatted="8471.30.00.00",
            description="Portable automatic data-processing machines",
            confidence=ConfidenceLevel.HIGH,
            confidence_reasoning="Description identifies a complete laptop.",
            reasoning="GIR 1 applies because heading 8471 covers portable computers.",
            alternatives=[
                Alternative(
                    code="8517620000",
                    description="Network communication apparatus",
                    reason_rejected="Rejected because the article is a complete computer.",
                )
            ],
            legal_notes_used=["Chapter 84 Note 5"],
        )
    )

    workbench = await classify_declaration_line(line, classifier=classifier)

    assert classifier.items[0].description == "Laptop computer SKU LAP-100"
    assert "Declaration line ID: decl-line-001" in (classifier.items[0].additional_context or "")
    assert [candidate.taric_code for candidate in workbench.candidates] == [
        "8471300000",
        "8517620000",
        "847130",
    ]
    assert workbench.candidates[0].hierarchy.chapter == "84"
    assert workbench.legal_notes == ["Chapter 84 Note 5"]
    assert workbench.chapter_attribute_prompts
    assert not workbench.can_advance_to_taric_enrichment
    assert {action.action_id for action in workbench.review_actions} == {
        "reviewer_decision_required",
    }

    approved = approve_declaration_classification(
        workbench,
        selected_taric_code="8471300000",
        reviewer="customs-reviewer",
    )

    assert approved.decision.status == "approved"
    assert approved.can_advance_to_taric_enrichment
    assert approved.review_actions == []


async def test_workbench_blocks_clarification_low_confidence_and_source_mismatch() -> None:
    """Risky classifier outputs produce blocking reviewer actions."""

    line = NormalizedDeclarationLine(
        line_id="decl-line-002",
        source_line_id="goods-002",
        description="Rechargeable lithium battery pack",
        origin_country="CN",
        hs_code="850760",
    )
    classifier = FakeClassifier(
        ClassificationResult(
            taric_code="8471300000",
            taric_code_formatted="8471.30.00.00",
            description="Portable automatic data-processing machines",
            confidence=ConfidenceLevel.LOW,
            confidence_reasoning="Battery composition and function are unclear.",
            missing_classification_attributes=["battery chemistry", "principal function"],
            reasoning="Best guess only; additional product details are needed.",
            legal_notes_used=[],
            needs_clarification=True,
            clarification_question="Is this a standalone battery or part of a laptop kit?",
        )
    )

    workbench = await classify_declaration_line(line, classifier=classifier)

    assert {candidate.taric_code for candidate in workbench.candidates} == {
        "8471300000",
        "850760",
    }
    assert {
        "reviewer_decision_required",
        "clarification_required",
        "low_confidence_review",
        "source_code_mismatch",
    } <= {action.action_id for action in workbench.review_actions}
    assert workbench.missing_classification_attributes == [
        "battery chemistry",
        "principal function",
    ]
    assert not workbench.can_advance_to_taric_enrichment


async def test_classification_input_includes_attached_evidence_profile() -> None:
    """Classifier context includes decisive technical and packing evidence."""

    line = NormalizedDeclarationLine(
        line_id="decl-line-001",
        source_line_id="goods-001",
        description="PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
        quantity=23.375,
        unit="MT",
        value="25712.50 EUR",
        currency="EUR",
        hs_code="39012090",
        classification_evidence=ClassificationEvidenceProfile(
            line_id="decl-line-001",
            trade_name="Hostalen CRP 100 Black",
            material_family="polyethylene",
            polymer_type="HDPE",
            grade_or_application="pipe grade",
            packaging_summary="935 bags on 17 pallets",
            package_count="935",
            package_type="bags",
            net_weight="23,375 kg",
            gross_weight="23,923 kg",
            density_value=Decimal("0.959"),
            density_unit="g/cm3",
            document_hs_codes=[
                DocumentSuppliedClassificationCode(
                    code="39012090",
                    source_document="Bill_of_Landing.pdf",
                    document_type=DocumentType.BILL_OF_LADING,
                    role="transport",
                    source_reliability_for_field="high",
                    evidence_strength="decisive",
                )
            ],
            primary_form_indicators=[
                ClassificationEvidenceIndicator(
                    indicator_type="primary_form",
                    value="bags",
                    source_document="packing_list.pdf",
                ),
                ClassificationEvidenceIndicator(
                    indicator_type="primary_form",
                    value="pallets",
                    source_document="packing_list.pdf",
                ),
            ],
            intended_use_indicators=[
                ClassificationEvidenceIndicator(
                    indicator_type="intended_use",
                    value="pipe grade",
                    source_document="inspection_certificate.pdf",
                )
            ],
            summary=(
                "Hostalen CRP 100 Black; material polyethylene/HDPE; density 0.959 g/cm3; "
                "packaging 935 bags on 17 pallets; document HS/CN 39012090; "
                "finished-article indicators none evidenced"
            ),
        ),
    )
    classifier = FakeClassifier(
        ClassificationResult(
            taric_code="3901209000",
            taric_code_formatted="3901.20.90.00",
            description="Polyethylene having a specific gravity of 0.94 or more, in primary forms",
            confidence=ConfidenceLevel.HIGH,
            confidence_reasoning="Documents identify HDPE material in bags, not finished pipe.",
            reasoning="Density and primary-form presentation support heading 3901.",
            legal_notes_used=[],
        )
    )

    workbench = await classify_declaration_line(line, classifier=classifier)
    context = classifier.items[0].additional_context or ""

    assert "density 0.959 g/cm3" in context
    assert "935 bags on 17 pallets" in context
    assert "39012090" in context
    assert "Finished-article indicators: none evidenced" in context
    assert {candidate.taric_code for candidate in workbench.candidates} == {
        "3901209000",
        "39012090",
    }


async def test_workbench_expands_document_code_before_approval_and_blocks_conflict() -> None:
    """Document CN expansion promotes primary-form 3901 over model-selected 3917."""

    line = NormalizedDeclarationLine(
        line_id="decl-line-001",
        source_line_id="goods-001",
        description="PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
        hs_code="39012090",
        classification_evidence=ClassificationEvidenceProfile(
            line_id="decl-line-001",
            trade_name="Hostalen CRP 100 Black",
            material_family="polyethylene",
            polymer_type="HDPE",
            packaging_summary="935 bags on 17 pallets",
            density_value=Decimal("0.959"),
            density_unit="g/cm3",
            document_hs_codes=[
                DocumentSuppliedClassificationCode(
                    code="39012090",
                    source_document="Bill_of_Landing.pdf",
                    document_type=DocumentType.BILL_OF_LADING,
                    role="transport",
                    source_reliability_for_field="high",
                    evidence_strength="decisive",
                )
            ],
            primary_form_indicators=[
                ClassificationEvidenceIndicator(
                    indicator_type="primary_form",
                    value="bags",
                    source_document="packing_list.pdf",
                )
            ],
        ),
    )
    classifier = FakeClassifier(
        ClassificationResult(
            taric_code="3917211010",
            taric_code_formatted="3917.21.10.10",
            description="Rigid pipes of polymers of ethylene",
            confidence=ConfidenceLevel.HIGH,
            confidence_reasoning="Initial model selected pipe heading.",
            reasoning="Model treated HDPE PIPE as finished pipe.",
            legal_notes_used=[],
        )
    )
    expansion_provider = FakeDocumentCodeExpansionProvider()

    workbench = await classify_declaration_line(
        line,
        classifier=classifier,
        document_code_expansion_provider=expansion_provider,
    )

    expanded = next(candidate for candidate in workbench.candidates if candidate.taric_code == "3901209000")
    assert expansion_provider.codes == ["39012090"]
    assert expanded.source == DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED_EXPANDED
    assert expanded.selected is True
    assert any(candidate.taric_code == "3917211010" for candidate in workbench.candidates)
    pipe_candidate = next(candidate for candidate in workbench.candidates if candidate.taric_code == "3917211010")
    assert pipe_candidate.selected is False
    assert workbench.candidate_comparison.selected_code == "3901209000"
    assert workbench.candidate_comparison.selected_reasoning == expanded.reasoning
    assert "Model treated HDPE PIPE as finished pipe." not in workbench.candidate_comparison.selected_reasoning
    assert not any(action.action_id == "source_code_mismatch" for action in workbench.review_actions)
    assert not workbench.can_advance_to_taric_enrichment


async def test_generic_placeholder_selects_confirmed_document_taric_expansion() -> None:
    """Confirmed document CN expansion supersedes generic 3901200000."""

    line = _hostalen_line_with_document_cn_and_primary_form_evidence()
    classifier = FakeClassifier(
        ClassificationResult(
            taric_code="3901200000",
            taric_code_formatted="3901.20.00.00",
            description="Generic polymers of ethylene placeholder",
            confidence=ConfidenceLevel.HIGH,
            confidence_reasoning="Initial model selected a generic heading placeholder.",
            reasoning="Model stopped at the HS subheading.",
            legal_notes_used=[],
        )
    )
    expansion_provider = FakeDocumentCodeExpansionProvider()

    workbench = await classify_declaration_line(
        line,
        classifier=classifier,
        document_code_expansion_provider=expansion_provider,
    )

    candidates = {candidate.taric_code: candidate for candidate in workbench.candidates}
    assert expansion_provider.codes == ["39012090"]
    assert candidates["3901209000"].selected is True
    assert candidates["3901209000"].source is DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED_EXPANDED
    assert candidates["3901200000"].selected is False


async def test_unavailable_document_expansion_keeps_cn_visible_and_blocks_generic_placeholder() -> None:
    """An unexpanded document CN is visible, but a generic 3901200000 is not filing-ready."""

    line = _hostalen_line_with_document_cn_and_primary_form_evidence()
    classifier = FakeClassifier(
        ClassificationResult(
            taric_code="3901200000",
            taric_code_formatted="3901.20.00.00",
            description="Generic polymers of ethylene placeholder",
            confidence=ConfidenceLevel.HIGH,
            confidence_reasoning="Initial model selected a generic heading placeholder.",
            reasoning="Model stopped at the HS subheading.",
            legal_notes_used=[],
        )
    )
    expansion_provider = EmptyDocumentCodeExpansionProvider()

    workbench = await classify_declaration_line(
        line,
        classifier=classifier,
        document_code_expansion_provider=expansion_provider,
    )

    candidates = {candidate.taric_code: candidate for candidate in workbench.candidates}
    assert expansion_provider.codes == ["39012090"]
    assert "39012090" in candidates
    assert "3901209000" not in candidates
    assert candidates["3901200000"].selected is False
    assert any(
        action.action_id == "declarable_taric_required" and action.blocking
        for action in workbench.review_actions
    )
    assert workbench.can_advance_to_taric_enrichment is False


async def test_finished_pipe_evidence_does_not_promote_primary_form_over_3917() -> None:
    """True finished pipe indicators keep the selected 3917 candidate."""

    line = _hostalen_line_with_document_cn_and_primary_form_evidence(
        finished_indicators=[
            ClassificationEvidenceIndicator(
                indicator_type="finished_article",
                value="diameter 110 mm",
                source_document="packing_list.pdf",
            ),
            ClassificationEvidenceIndicator(
                indicator_type="finished_article",
                value="100 pieces",
                source_document="packing_list.pdf",
            ),
        ]
    )
    classifier = FakeClassifier(
        ClassificationResult(
            taric_code="3917211090",
            taric_code_formatted="3917.21.10.90",
            description="Rigid pipes of polymers of ethylene",
            confidence=ConfidenceLevel.HIGH,
            confidence_reasoning="Finished pipe dimensions are present.",
            reasoning="Model selected finished pipe heading from dimensions and pieces.",
            legal_notes_used=[],
        )
    )

    workbench = await classify_declaration_line(
        line,
        classifier=classifier,
        document_code_expansion_provider=FakeDocumentCodeExpansionProvider(),
    )

    candidates = {candidate.taric_code: candidate for candidate in workbench.candidates}
    assert candidates["3917211090"].selected is True
    assert candidates["3901209000"].selected is False


async def test_item_detail_panel_renders_classification_workbench() -> None:
    """Batch detail panel exposes candidates, legal notes, and review gate."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="Laptop computer",
        taric_code="8471300000",
        taric_description="Portable automatic data-processing machines",
        classification_confidence=ConfidenceLevel.MEDIUM,
        confidence_reasoning="Confirm screen size and configuration.",
        classification_reasoning="GIR 1 directs classification under heading 8471.",
        legal_notes=["Chapter 84 Note 5"],
        alternatives=[
            Alternative(
                code="8517620000",
                description="Network communication apparatus",
                reason_rejected="Not principally communication equipment.",
            )
        ],
    )

    html = to_xml(ItemDetailPanel("job-1", 0, item)).lower()

    assert "classification workbench" in html
    assert "8471300000" in html
    assert "8517620000" in html
    assert "chapter 84 note 5" in html
    assert "reviewer approval required" in html


async def test_item_detail_panel_renders_taric_editor_when_code_is_missing() -> None:
    """A blocked line without TARIC must still expose manual TARIC entry."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="PVC INOVYN 267RD",
        taric_code="",
        origin_country="BE",
        invoice_value=Decimal("20700.00"),
        currency="EUR",
        status="requires_input",
        classification_confidence=ConfidenceLevel.MEDIUM,
        missing_information=["declarable_taric_required"],
    )

    html = to_xml(ItemDetailPanel("missing-taric", 0, item))

    assert "vibe-taric-inline-editor" in html
    assert "vibe-taric-inline-input" in html
    assert 'name="taric_code"' in html
    assert 'value=""' in html
    assert "Edit TARIC code" in html
