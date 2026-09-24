"""Tests for batch classification evidence dossier rendering."""

from __future__ import annotations

import pytest

from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationCandidate,
    DeclarationClassificationCandidateSource,
    DeclarationClassificationCandidateStatus,
    DeclarationClassificationDecision,
    DeclarationClassificationDecisionStatus,
    DocumentCodeCandidateExpansion,
    _item_from_line,
    approve_declaration_classification,
    build_classification_evidence_dossier,
    build_declaration_classification_workbench,
    build_group_classification_evidence_dossier,
    classify_declaration_line,
    classify_declaration_line_groups,
)
from customs_assistant.batch.declaration_line_grouping import (
    DeclarationClassificationCandidateGroup,
    DeclarationClassificationProductIdentity,
)
from customs_assistant.batch.declaration_lines import (
    ClassificationEvidenceIndicator,
    ClassificationEvidenceProfile,
    DocumentSuppliedClassificationCode,
    NormalizedDeclarationLine,
    classification_eligible_line_hs_code,
)
from customs_assistant.batch.document_intelligence import DocumentType
from customs_assistant.core.models import Alternative, ClassificationResult, ConfidenceLevel, Item


class RecordingClassifier:
    """Fake classifier that records item inputs."""

    def __init__(self, result: ClassificationResult) -> None:
        """Initialize the fake classifier."""

        self.result = result
        self.items: list[Item] = []

    async def classify(self, item: Item) -> ClassificationResult:
        """Return the configured result."""

        self.items.append(item)
        return self.result


class SoapExpansionProvider:
    """Fake expansion provider for SET_6-style soap candidates."""

    def __init__(self) -> None:
        """Initialize recorded inputs."""

        self.codes: list[str] = []

    async def expand(
        self,
        code: str,
        *,
        language: str | None = None,
    ) -> list[DocumentCodeCandidateExpansion]:
        """Return a deterministic expansion."""

        _ = language
        self.codes.append(code)
        if code == "34012090":
            return [
                DocumentCodeCandidateExpansion(
                    source_code=code,
                    taric_code="3401209000",
                    description="Soap in other forms: Other",
                    source_document="TARIC child lookup",
                )
            ]
        return []


def test_candidate_status_backfills_existing_constructor_payloads() -> None:
    """Legacy constructors receive a derived status without migration failures."""

    candidate = DeclarationClassificationCandidate(
        rank=1,
        taric_code="3401209000",
        source=DeclarationClassificationCandidateSource.MODEL_PRIMARY,
    )
    placeholder = DeclarationClassificationCandidate(
        rank=2,
        taric_code="0000000000",
        source=DeclarationClassificationCandidateSource.MODEL_PRIMARY,
    )

    assert candidate.status is DeclarationClassificationCandidateStatus.DECLARABLE_TARIC
    assert placeholder.status is DeclarationClassificationCandidateStatus.HISTORICAL_OR_UNKNOWN


def test_dossier_candidate_status_backfills_persisted_payload() -> None:
    """A pre-status dossier payload remains readable from stored decision traces."""

    dossier = build_classification_evidence_dossier(_soap_line())
    payload = dossier.model_dump(mode="json")
    for candidate in payload["candidate_codes"]:
        candidate.pop("status", None)

    restored = type(dossier).model_validate(payload)
    statuses = {candidate.code: candidate.status for candidate in restored.candidate_codes}

    assert statuses["34012030"] is DeclarationClassificationCandidateStatus.DOCUMENT_SUPPLIED_UNVERIFIED


def test_missing_candidate_explanation_blocks_approval_and_persists() -> None:
    """Incomplete alternative reasoning is review-blocked and survives serialization."""

    result = _soap_result().model_copy(
        update={
            "alternatives": [
                Alternative(
                    code="3401201000",
                    description="Soap flakes, chips or similar",
                    reason_rejected="\n\t",
                )
            ]
        },
        deep=True,
    )
    dossier = build_classification_evidence_dossier(_soap_line())

    workbench = build_declaration_classification_workbench(
        _soap_line(),
        result,
        classification_evidence_dossier=dossier,
    )
    restored = type(workbench).model_validate(workbench.model_dump(mode="json"))

    assert any(action.action_id == "candidate_comparison_required" for action in workbench.review_actions)
    assert workbench.can_advance_to_taric_enrichment is False
    assert any(
        alternative.startswith("3401201000:")
        for alternative in restored.candidate_comparison.alternatives_considered
    )
    assert not any(
        rejected.startswith("3401201000:")
        for rejected in restored.candidate_comparison.rejected_facts
    )


def test_missing_selected_reasoning_blocks_comparison_despite_dossier_facts() -> None:
    """Product facts cannot substitute for the selected-code rationale."""

    result = _soap_result().model_copy(update={"reasoning": ""}, deep=True)
    workbench = build_declaration_classification_workbench(
        _soap_line(),
        result,
        classification_evidence_dossier=build_classification_evidence_dossier(_soap_line()),
    )

    assert workbench.candidate_comparison.accepted_facts
    assert workbench.candidate_comparison.selected_reasoning == ""
    assert any(action.action_id == "candidate_comparison_required" for action in workbench.review_actions)


def test_existing_decision_drives_comparison_alternative_selection() -> None:
    """A restored reviewer decision, not stale candidate flags, controls the audit comparison."""

    workbench = build_declaration_classification_workbench(
        _soap_line(),
        _soap_result(),
        decision=DeclarationClassificationDecision(
            status=DeclarationClassificationDecisionStatus.APPROVED,
            selected_taric_code="3401201000",
            reviewer="customs_reviewer",
        ),
        classification_evidence_dossier=build_classification_evidence_dossier(_soap_line()),
    )

    assert workbench.candidate_comparison.selected_code == "3401201000"
    assert not any(
        alternative.startswith("3401201000:")
        for alternative in workbench.candidate_comparison.alternatives_considered
    )
    assert any(
        alternative.startswith("3401209000:")
        for alternative in workbench.candidate_comparison.alternatives_considered
    )


def test_approval_rechecks_restored_incomplete_comparison() -> None:
    """Approval cannot bypass comparison validation on an older restored workbench."""

    workbench = build_declaration_classification_workbench(_soap_line(), _soap_result())
    candidates = [
        candidate.model_copy(update={"reasoning": ""}, deep=True)
        if candidate.taric_code == "3401209000"
        else candidate
        for candidate in workbench.candidates
    ]
    restored = workbench.model_copy(
        update={
            "candidates": candidates,
            "candidate_comparison": type(workbench.candidate_comparison)(),
            "review_actions": [
                action
                for action in workbench.review_actions
                if action.action_id != "candidate_comparison_required"
            ],
        },
        deep=True,
    )

    approved = approve_declaration_classification(
        restored,
        selected_taric_code="3401209000",
        reviewer="customs_reviewer",
    )

    assert any(action.action_id == "candidate_comparison_required" for action in approved.review_actions)
    assert approved.can_advance_to_taric_enrichment is False


def test_set6_dossier_contains_supporting_codes_and_excludes_valuation_origin_noise() -> None:
    """SET_6-style dossier keeps classification facts and suppresses non-classification facts."""

    dossier = build_classification_evidence_dossier(
        _soap_line(),
        document_code_expansions=[
            DocumentCodeCandidateExpansion(
                source_code="34012090",
                taric_code="3401209000",
                description="Soap in other forms: Other",
                source_document="TARIC child lookup",
            )
        ],
    )
    context = dossier.rendered_context
    facts_by_type = {fact.fact_type: fact for fact in dossier.facts}
    candidates_by_code = {candidate.code: candidate for candidate in dossier.candidate_codes}

    assert "Soap Noodles 80/20 (TFM 78%, Moisture 14%)" in context
    assert "22 BAGS" in context
    assert "22.000 KG" in context
    assert "22.440 KG" in context
    assert "34012030" in context
    assert "3401201000" in context
    assert "3401209000" in context
    assert "review-only/audit-only" in context
    assert "Candidate comparison instruction" in context
    assert "34012030" in context
    assert "status=document_supplied_unverified" in context
    assert facts_by_type["physical_form"].value == "soap noodles"
    assert facts_by_type["material_family"].value == "soap"
    assert facts_by_type["grade_or_application"].value == "80/20; TFM 78%; moisture 14%"
    assert candidates_by_code["34012030"].reliability == "review_only"
    assert candidates_by_code["34012030"].evidence_strength == "audit_only"
    assert candidates_by_code["34012030"].usable_for == ["review_only"]

    assert "18.581,20" not in context
    assert "CIF" not in context
    assert "A.TR" not in context
    assert "insurance" not in context.casefold()
    # Supplier identity remains in the audit dossier but is omitted from product narrative.
    assert facts_by_type["supplier"].value == "ASLANKAYA KIMYA example address"
    assert "Supplier/seller: ASLANKAYA KIMYA example address" not in context
    assert "Quantity: 22000 KG" in context


@pytest.mark.asyncio
async def test_classifier_input_receives_dossier_after_document_code_expansion() -> None:
    """Document-code expansion is available before the classifier receives context."""

    classifier = RecordingClassifier(_soap_result())
    expansion_provider = SoapExpansionProvider()

    workbench = await classify_declaration_line(
        _soap_line(),
        classifier=classifier,
        document_code_expansion_provider=expansion_provider,
    )

    context = classifier.items[0].additional_context or ""

    assert classification_eligible_line_hs_code(_soap_line()) == "34012090"
    assert expansion_provider.codes == ["34012090"]
    assert "## Supporting Document Evidence Dossier" in context
    assert "Candidate codes to compare" in context
    assert "3401201000" in context
    assert "3401209000" in context
    assert workbench.classification_evidence_dossier is not None
    assert "3401201000" in workbench.classification_evidence_dossier.rendered_context
    assert "3401209000" in workbench.classification_evidence_dossier.rendered_context


@pytest.mark.asyncio
async def test_review_only_code_is_visible_but_does_not_auto_promote_selection() -> None:
    """Review-only dossier codes do not override the classifier-selected candidate."""

    classifier = RecordingClassifier(_soap_result())

    workbench = await classify_declaration_line(
        _soap_line(),
        classifier=classifier,
        document_code_expansion_provider=SoapExpansionProvider(),
    )

    selected = next(candidate for candidate in workbench.candidates if candidate.selected)
    dossier_codes = {
        candidate.code: candidate
        for candidate in (workbench.classification_evidence_dossier.candidate_codes if workbench.classification_evidence_dossier else [])
    }

    assert selected.taric_code == "3401209000"
    assert dossier_codes["3401201000"].usable_for == ["review_only"]
    assert dossier_codes["3401201000"].evidence_strength == "audit_only"
    assert not any(
        candidate.taric_code == "3401201000" and candidate.selected
        for candidate in workbench.candidates
    )
    assert not workbench.can_advance_to_taric_enrichment
    document_candidate = dossier_codes["34012030"]
    assert document_candidate.status is DeclarationClassificationCandidateStatus.DOCUMENT_SUPPLIED_UNVERIFIED
    comparison = workbench.candidate_comparison
    assert comparison.selected_code == "3401209000"
    assert {"34012030", "3401201000", "34012090", "3401209000"} <= set(
        comparison.source_codes_considered
    )
    assert any("3401201000" in alternative for alternative in comparison.alternatives_considered)
    assert not comparison.rejected_facts
    assert comparison.selected_reasoning
    assert not any(fact.startswith("3401209000:") for fact in comparison.accepted_facts)
    assert not any(action.action_id == "candidate_comparison_required" for action in workbench.review_actions)
    approved = approve_declaration_classification(
        workbench,
        selected_taric_code="3401201000",
        reviewer="customs_reviewer",
    )
    assert approved.candidate_comparison.selected_code == "3401201000"
    assert approved.candidate_comparison.selected_reasoning
    assert any(
        alternative.startswith("3401209000:")
        for alternative in approved.candidate_comparison.alternatives_considered
    )
    assert not any(
        rejected.startswith("3401201000:")
        for rejected in approved.candidate_comparison.rejected_facts
    )
    assert not any(
        "human reviewer must approve" in requirement.casefold()
        for requirement in approved.candidate_comparison.review_requirements
    )


def _soap_line() -> NormalizedDeclarationLine:
    return NormalizedDeclarationLine(
        line_id="decl-line-001",
        source_line_id="goods-001",
        description="Soap Noodles 80/20 (TFM 78%, Moisture 14%)",
        quantity=22000,
        unit="KG",
        value="18.581,20 USD",
        currency="USD",
        supplier="ASLANKAYA KIMYA example address",
        hs_code="34012090",
        classification_evidence=ClassificationEvidenceProfile(
            line_id="decl-line-001",
            material_family="soap",
            grade_or_application="80/20; TFM 78%; moisture 14%",
            physical_form="soap noodles",
            packaging_summary="22 BAGS",
            package_count="22",
            package_type="BAGS",
            net_weight="22.000 KG",
            gross_weight="22.440 KG",
            document_hs_codes=[
                DocumentSuppliedClassificationCode(
                    code="34012030",
                    source_document="BILL OF LADING.pdf",
                    document_type=DocumentType.BILL_OF_LADING,
                    role="transport",
                    source_reliability_for_field="review_only",
                    usable_for=["review_only"],
                    evidence_strength="audit_only",
                    excerpt="SOAP NOODLES HS CODE:34012030 TOTAL : 22 BAGS",
                ),
                DocumentSuppliedClassificationCode(
                    code="3401201000",
                    source_document="Notificaiton Letter - Global Links.pdf",
                    document_type=DocumentType.OTHER,
                    role="supporting",
                    source_role="ignore",
                    shipment_match_status="needs_review",
                    source_reliability_for_field="review_only",
                    usable_for=["review_only"],
                    evidence_strength="audit_only",
                    excerpt="Стока: сапунена база. Митнически тарифен номер: 3401201000",
                ),
            ],
            primary_form_indicators=[
                ClassificationEvidenceIndicator(
                    indicator_type="primary_form",
                    value="bags",
                    source_document="BILL OF LADING.pdf",
                    usable_for=["review_only"],
                    source_reliability_for_field="review_only",
                    evidence_strength="audit_only",
                )
            ],
            summary=(
                "packaging 22 BAGS; document HS/CN 34012030; "
                "soap noodles 80/20 with TFM 78% and moisture 14%"
            ),
        ),
    )


def _sibling_line(index: int, description: str, hs_code: str | None = None) -> NormalizedDeclarationLine:
    return NormalizedDeclarationLine(
        line_id=f"decl-line-{index:03d}",
        source_line_id=f"goods-{index:03d}",
        description=description,
        hs_code=hs_code,
        value="999,00 EUR",
    )


def _group_for(lines: list[NormalizedDeclarationLine]) -> DeclarationClassificationCandidateGroup:
    return DeclarationClassificationCandidateGroup(
        group_id="group-001",
        product_identity=DeclarationClassificationProductIdentity(
            source_code=classification_eligible_line_hs_code(lines[0]),
            normalized_description_family=lines[0].description.casefold(),
            sku=lines[0].sku,
        ),
        representative_line_id=lines[0].line_id,
        line_ids=[line.line_id for line in lines],
        lines=lines,
    )


def test_item_from_line_populates_material_use_sku_and_candidate_codes() -> None:
    """Chapter pre-pass and BTI term extraction read Item.material/intended_use."""

    line = _soap_line().model_copy(update={"sku": "SN-8020"}, deep=True)
    dossier = build_classification_evidence_dossier(line)

    item = _item_from_line(line, language="en", dossier=dossier)

    assert item.material == "soap"
    assert item.intended_use == "80/20; TFM 78%; moisture 14%"
    assert item.taric_code == "34012090"
    # Review-only document codes are not offered as CN-note candidates.
    assert item.candidate_codes == ["34012090"]
    assert "SKU / article number: SN-8020" in (item.additional_context or "")
    assert "Supplier/seller: ASLANKAYA KIMYA example address" not in (item.additional_context or "")


def test_item_from_line_material_falls_back_to_family_and_polymer_type() -> None:
    line = NormalizedDeclarationLine(
        line_id="decl-line-010",
        source_line_id="goods-010",
        description="Hostalen GC 7260 granules",
        classification_evidence=ClassificationEvidenceProfile(
            line_id="decl-line-010",
            material_family="polyethylene",
            polymer_type="HDPE",
            intended_use_indicators=[
                ClassificationEvidenceIndicator(indicator_type="intended_use", value="blow moulding"),
                ClassificationEvidenceIndicator(
                    indicator_type="intended_use",
                    value="audit only use",
                    usable_for=["review_only"],
                ),
            ],
            other_document_notes=["Datasheet.pdf: HDPE grade for blow moulding"],
        ),
    )

    item = _item_from_line(line, language="en")

    assert item.material == "polyethylene (HDPE)"
    assert item.intended_use == "blow moulding"
    assert "Other supporting documents (reviewer-routed): Datasheet.pdf: HDPE grade for blow moulding" not in (
        item.additional_context or ""
    )


def test_item_from_line_without_evidence_leaves_material_and_use_unset() -> None:
    item = _item_from_line(_sibling_line(1, "Widget"), language="en")

    assert item.material is None
    assert item.intended_use is None
    assert item.candidate_codes == []


def test_group_dossier_renders_capped_sibling_lines_excluding_own_group() -> None:
    """Sibling block is deterministic, capped, excludes group members, and carries no values."""

    group_lines = [_sibling_line(1, "Hydraulic pump spare parts kit"), _sibling_line(2, "Hydraulic pump spare parts kit")]
    packet_lines = list(group_lines) + [
        _sibling_line(index, f"Hydraulic gear pump model {index} " + "x" * 120, hs_code="84136031")
        for index in range(3, 20)
    ]
    group = _group_for(group_lines)

    dossier = build_group_classification_evidence_dossier(group, packet_lines=packet_lines)
    context = dossier.rendered_context

    assert "Other goods lines on the same invoice (showing 12 of 17):" in context
    sibling_section = context.split("Other goods lines on the same invoice", 1)[1]
    assert sibling_section.count("\n- ") == 12
    assert "Hydraulic pump spare parts kit" not in sibling_section
    assert "(printed HS/CN: 84136031)" in sibling_section
    assert "999,00" not in sibling_section
    first_entry = sibling_section.splitlines()[1]
    assert first_entry.startswith("- Hydraulic gear pump model 3 ")
    assert first_entry.endswith("… (printed HS/CN: 84136031)")
    assert len(first_entry.split(" (printed", 1)[0]) <= 2 + 80

    # Deterministic regardless of input order.
    shuffled = list(reversed(packet_lines))
    assert build_group_classification_evidence_dossier(group, packet_lines=shuffled).rendered_context == context


def test_group_dossier_without_siblings_has_no_sibling_block() -> None:
    group_lines = [_sibling_line(1, "Single article")]
    group = _group_for(group_lines)

    with_only_self = build_group_classification_evidence_dossier(group, packet_lines=group_lines)
    without_packet = build_group_classification_evidence_dossier(group)

    assert "Other goods lines" not in with_only_self.rendered_context
    assert with_only_self.rendered_context == without_packet.rendered_context


@pytest.mark.asyncio
async def test_classify_groups_passes_sibling_context_to_classifier() -> None:
    classifier = RecordingClassifier(_soap_result())
    group_lines = [_soap_line()]
    packet_lines = group_lines + [_sibling_line(2, "Glycerine 99.5% USP drums", hs_code="29054500")]

    workbenches = await classify_declaration_line_groups(
        [_group_for(group_lines)],
        classifier=classifier,
        packet_lines=packet_lines,
        snapshot_id="snap-classification",
        snapshot_sha256="a" * 64,
    )

    context = classifier.items[0].additional_context or ""
    assert "Classification group ID: group-001" in context
    assert "Reviewed packet snapshot SHA-256: " + "a" * 64 in context
    assert "Other goods lines on the same invoice:" in context
    assert "- Glycerine 99.5% USP drums (printed HS/CN: 29054500)" in context
    assert classifier.items[0].country_of_origin is None
    assert workbenches[0].classification_evidence_dossier is not None
    assert "Glycerine 99.5% USP drums" in workbenches[0].classification_evidence_dossier.rendered_context


def test_workbench_carries_prompt_and_context_hashes() -> None:
    result = _soap_result().model_copy(
        update={"decision_id": "classification-abc", "prompt_sha": "deadbeef0001", "context_sha": "cafebabe0002"},
        deep=True,
    )

    workbench = build_declaration_classification_workbench(_soap_line(), result)

    assert workbench.classification_decision_id == "classification-abc"
    assert workbench.classification_prompt_sha == "deadbeef0001"
    assert workbench.classification_context_sha == "cafebabe0002"

    bare = build_declaration_classification_workbench(_soap_line(), _soap_result())
    assert bare.classification_context_sha is None


def _soap_result() -> ClassificationResult:
    return ClassificationResult(
        taric_code="3401209000",
        taric_code_formatted="3401.20.90.00",
        description="Soap in other forms: Other",
        confidence=ConfidenceLevel.MEDIUM,
        confidence_reasoning="Soap noodles require review against flakes, chips or similar.",
        reasoning="GIR 1 identifies heading 3401; the model selected other soap forms.",
        alternatives=[
            Alternative(
                code="3401201000",
                description="Soap in the form of flakes, chips or similar",
                reason_rejected="Rejected by model because noodles were treated as distinct.",
            )
        ],
        legal_notes_used=["Chapter 34 Note 2"],
    )
