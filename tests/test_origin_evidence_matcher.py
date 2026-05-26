"""Focused tests for SPR-026 origin evidence-to-rule checklist matching."""

from decimal import Decimal

from customs_assistant.origin.deterministic_evaluator import (
    CumulationClaim,
    DeterministicOriginEvaluationRequest,
    MaterialOriginStatus,
    OriginMaterial,
    PsrCriterionType,
)
from customs_assistant.origin.evidence_matcher import (
    OriginEvidenceChecklistItem,
    OriginEvidenceChecklistRequest,
    OriginEvidenceField,
    OriginEvidenceRequirementStatus,
    build_origin_evidence_checklist,
)
from customs_assistant.origin.rules_data import CumulationType


def _material(
    hs_code: str | None,
    *,
    value: str | None = None,
    weight_kg: str | None = None,
    origin_status: MaterialOriginStatus = MaterialOriginStatus.NON_ORIGINATING,
    origin_country: str | None = None,
    description: str = "component",
) -> OriginMaterial:
    return OriginMaterial(
        hs_code=hs_code,
        description=description,
        value=Decimal(value) if value is not None else None,
        weight_kg=Decimal(weight_kg) if weight_kg is not None else None,
        origin_status=origin_status,
        origin_country=origin_country,
    )


def _item(
    items: list[OriginEvidenceChecklistItem],
    requirement_id: str,
) -> OriginEvidenceChecklistItem:
    return next(item for item in items if item.requirement_id == requirement_id)


def _prompt_fields(result) -> set[OriginEvidenceField]:
    return {prompt.field for prompt in result.missing_field_prompts}


def test_cth_checklist_maps_missing_bom_inputs_manufacturing_proof_and_transport() -> None:
    """A CTH PSR produces specific missing-field prompts for each blocked requirement."""

    result = build_origin_evidence_checklist(
        OriginEvidenceChecklistRequest(
            evaluation_request=DeterministicOriginEvaluationRequest(
                hs_code="850110",
                rule_text="CTH.",
                bom_complete=False,
                materials=[],
                manufacturing_operations=[],
            ),
        )
    )

    cth_item = _item(result.checklist_items, "psr:alt-1:cth")

    assert cth_item.status == OriginEvidenceRequirementStatus.MISSING
    assert cth_item.criterion_type == PsrCriterionType.CTH
    assert cth_item.alternative_index == 1
    assert cth_item.rule_text == "CTH"
    assert set(cth_item.missing_fields) == {
        OriginEvidenceField.BOM_COMPONENTS,
        OriginEvidenceField.INPUT_HS_CODES,
    }
    assert {
        OriginEvidenceField.BOM_COMPONENTS,
        OriginEvidenceField.INPUT_HS_CODES,
        OriginEvidenceField.MANUFACTURING_NOTES,
        OriginEvidenceField.PROOF_OF_ORIGIN,
        OriginEvidenceField.DIRECT_TRANSPORT,
    } <= _prompt_fields(result)
    assert result.review_required is True
    assert result.can_claim_preference is None


def test_max_nom_checklist_connects_exw_and_material_values_to_psr() -> None:
    """Value-based PSRs explicitly require finished EXW and input-material values."""

    result = build_origin_evidence_checklist(
        OriginEvidenceChecklistRequest(
            evaluation_request=DeterministicOriginEvaluationRequest(
                hs_code="850110",
                rule_text="MaxNOM 40 % (EXW).",
                bom_complete=True,
                materials=[_material("850120")],
                manufacturing_operations=["substantial production"],
            ),
            accepted_proofs=["origin_declaration"],
            proof_of_origin_available=True,
            proof_of_origin_type="origin_declaration",
            direct_transport=True,
        )
    )

    max_nom_item = _item(
        result.checklist_items,
        "psr:alt-1:max_non_originating_materials",
    )

    assert max_nom_item.status == OriginEvidenceRequirementStatus.MISSING
    assert max_nom_item.criterion_type == PsrCriterionType.MAX_NOM
    assert set(max_nom_item.evidence_fields) == {
        OriginEvidenceField.BOM_COMPONENTS,
        OriginEvidenceField.MATERIAL_VALUES,
        OriginEvidenceField.EXW_VALUE,
    }
    assert set(max_nom_item.missing_fields) == {
        OriginEvidenceField.MATERIAL_VALUES,
        OriginEvidenceField.EXW_VALUE,
    }
    assert {
        OriginEvidenceField.MATERIAL_VALUES,
        OriginEvidenceField.EXW_VALUE,
    } <= _prompt_fields(result)


def test_supplier_declarations_and_transport_evidence_create_reviewable_items() -> None:
    """Originating inputs and transport snippets become checklist actions."""

    result = build_origin_evidence_checklist(
        OriginEvidenceChecklistRequest(
            evaluation_request=DeterministicOriginEvaluationRequest(
                hs_code="850110",
                rule_text="CTH.",
                bom_complete=True,
                materials=[
                    _material(
                        "850120",
                        origin_status=MaterialOriginStatus.ORIGINATING,
                        origin_country="United Kingdom",
                        description="UK stator",
                    )
                ],
                manufacturing_operations=["substantial production"],
            ),
            accepted_proofs=["origin_declaration"],
            proof_of_origin_available=True,
            proof_of_origin_type="origin_declaration",
            supplier_declarations_available=False,
            direct_transport_evidence=["Through bill of lading reference supplied."],
        )
    )

    supplier_item = _item(result.checklist_items, "support:supplier_declarations")
    transport_item = _item(result.checklist_items, "claim:direct_transport")

    assert supplier_item.status == OriginEvidenceRequirementStatus.MISSING
    assert supplier_item.missing_fields == [OriginEvidenceField.SUPPLIER_DECLARATION]
    assert supplier_item.criterion_type is None
    assert transport_item.status == OriginEvidenceRequirementStatus.REVIEW_REQUIRED
    assert transport_item.missing_fields == []
    assert OriginEvidenceField.SUPPLIER_DECLARATION in _prompt_fields(result)
    assert OriginEvidenceField.DIRECT_TRANSPORT not in _prompt_fields(result)
    assert result.review_required is True
    assert result.can_claim_preference is None


def test_satisfied_psr_proof_and_transport_allows_preference_claim() -> None:
    """A complete checklist produces a ready-to-claim preference state."""

    result = build_origin_evidence_checklist(
        OriginEvidenceChecklistRequest(
            evaluation_request=DeterministicOriginEvaluationRequest(
                hs_code="850110",
                rule_text="CTH.",
                agreement_slug="uk_eu",
                bom_complete=True,
                materials=[_material("731815", value="10", origin_country="China")],
                manufacturing_operations=["substantial machining and final assembly"],
                product_value=Decimal("100"),
            ),
            proof_of_origin_available=True,
            proof_of_origin_type="statement on origin",
            direct_transport=True,
        )
    )

    cth_item = _item(result.checklist_items, "psr:alt-1:cth")
    supplier_item = _item(result.checklist_items, "support:supplier_declarations")
    proof_item = _item(result.checklist_items, "claim:proof_of_origin")
    transport_item = _item(result.checklist_items, "claim:direct_transport")

    assert cth_item.status == OriginEvidenceRequirementStatus.SATISFIED
    assert supplier_item.status == OriginEvidenceRequirementStatus.NOT_APPLICABLE
    assert proof_item.status == OriginEvidenceRequirementStatus.SATISFIED
    assert transport_item.status == OriginEvidenceRequirementStatus.SATISFIED
    assert result.review_required is False
    assert result.can_claim_preference is True
    assert result.missing_field_prompts == []


def test_failed_psr_alternative_does_not_block_when_another_alternative_passes() -> None:
    """Alternative PSR failures stay reviewable but non-blocking after a pass."""

    result = build_origin_evidence_checklist(
        OriginEvidenceChecklistRequest(
            evaluation_request=DeterministicOriginEvaluationRequest(
                hs_code="850110",
                rule_text="CTH; or MaxNOM 40 % (EXW).",
                bom_complete=True,
                materials=[_material("850120", value="20", origin_country="China")],
                manufacturing_operations=["substantial production"],
                product_value=Decimal("100"),
            ),
            accepted_proofs=["origin_declaration"],
            proof_of_origin_available=True,
            proof_of_origin_type="origin_declaration",
            direct_transport=True,
        )
    )

    cth_item = _item(result.checklist_items, "psr:alt-1:cth")
    max_nom_item = _item(
        result.checklist_items,
        "psr:alt-2:max_non_originating_materials",
    )

    assert cth_item.status == OriginEvidenceRequirementStatus.FAILED
    assert cth_item.blocking is False
    assert max_nom_item.status == OriginEvidenceRequirementStatus.SATISFIED
    assert max_nom_item.blocking is True
    assert result.review_required is False
    assert result.can_claim_preference is True


def test_tolerance_rescue_marks_failed_base_psr_non_blocking() -> None:
    """A passed tolerance item can satisfy the claim despite base PSR failure."""

    result = build_origin_evidence_checklist(
        OriginEvidenceChecklistRequest(
            evaluation_request=DeterministicOriginEvaluationRequest(
                hs_code="850110",
                rule_text="CTH.",
                agreement_slug="uk_eu",
                bom_complete=True,
                materials=[_material("850120", value="8", origin_country="China")],
                manufacturing_operations=["substantial production"],
                product_value=Decimal("100"),
            ),
            proof_of_origin_available=True,
            proof_of_origin_type="statement on origin",
            direct_transport=True,
        )
    )

    cth_item = _item(result.checklist_items, "psr:alt-1:cth")
    tolerance_item = _item(result.checklist_items, "psr:alt-1:tolerance")

    assert cth_item.status == OriginEvidenceRequirementStatus.FAILED
    assert cth_item.blocking is False
    assert tolerance_item.status == OriginEvidenceRequirementStatus.SATISFIED
    assert tolerance_item.blocking is True
    assert result.review_required is False
    assert result.can_claim_preference is True


def test_textile_value_tolerance_checklist_requests_weight_evidence() -> None:
    """Textile value-tolerance attempts ask for weight-based evidence."""

    result = build_origin_evidence_checklist(
        OriginEvidenceChecklistRequest(
            evaluation_request=DeterministicOriginEvaluationRequest(
                hs_code="610910",
                rule_text="CTH.",
                tolerance_percent=Decimal("10"),
                tolerance_basis="value_exw",
                bom_complete=True,
                product_value=Decimal("100"),
                materials=[_material("610990", value="5", description="shirt panel")],
                manufacturing_operations=["substantial sewing"],
            ),
            proof_of_origin_available=True,
            proof_of_origin_type="statement on origin",
            direct_transport=True,
        )
    )

    tolerance_item = _item(result.checklist_items, "psr:alt-1:tolerance")
    assert tolerance_item.status == OriginEvidenceRequirementStatus.MISSING
    assert tolerance_item.evidence_fields == [OriginEvidenceField.TOTAL_WEIGHT]
    assert tolerance_item.missing_fields == [OriginEvidenceField.TOTAL_WEIGHT]
    assert "weight-based textile tolerance" in tolerance_item.prompt
    assert OriginEvidenceField.TOTAL_WEIGHT in _prompt_fields(result)


def test_agricultural_tolerance_checklist_requests_process_and_heading_details() -> None:
    """Agricultural exceptions surface heading and process evidence prompts."""

    result = build_origin_evidence_checklist(
        OriginEvidenceChecklistRequest(
            evaluation_request=DeterministicOriginEvaluationRequest(
                hs_code="200190",
                rule_text="Manufacture from fresh vegetables.",
                agreement_slug="uk_eu",
                bom_complete=True,
                product_value=Decimal("100"),
                materials=[_material(None, value="5", description="prepared vegetables")],
                manufacturing_operations=["substantial processing"],
            ),
            proof_of_origin_available=True,
            proof_of_origin_type="statement on origin",
            direct_transport=True,
        )
    )

    tolerance_item = _item(result.checklist_items, "psr:alt-1:tolerance")
    assert tolerance_item.status == OriginEvidenceRequirementStatus.MISSING
    assert {
        OriginEvidenceField.INPUT_HS_CODES,
        OriginEvidenceField.MANUFACTURING_NOTES,
    } <= set(tolerance_item.evidence_fields)
    assert "agricultural processing details" in tolerance_item.prompt
    assert {
        OriginEvidenceField.INPUT_HS_CODES,
        OriginEvidenceField.MANUFACTURING_NOTES,
    } <= _prompt_fields(result)


def test_explicit_agricultural_tolerance_without_agreement_requests_manual_review() -> None:
    """Agreement-less agricultural tolerance requests are routed to legal review."""

    result = build_origin_evidence_checklist(
        OriginEvidenceChecklistRequest(
            evaluation_request=DeterministicOriginEvaluationRequest(
                hs_code="200190",
                rule_text="Manufacture from fresh vegetables. Tolerance 10%.",
                bom_complete=True,
                product_value=Decimal("100"),
                materials=[_material("200110", value="5", description="prepared vegetables")],
                manufacturing_operations=["substantial processing"],
            ),
            proof_of_origin_available=True,
            proof_of_origin_type="statement on origin",
            direct_transport=True,
        )
    )

    tolerance_item = _item(result.checklist_items, "psr:alt-1:tolerance")
    assert tolerance_item.status == OriginEvidenceRequirementStatus.MISSING
    assert tolerance_item.evidence_fields == [OriginEvidenceField.MANUAL_LEGAL_REVIEW]
    assert tolerance_item.missing_fields == [OriginEvidenceField.MANUAL_LEGAL_REVIEW]
    assert "agreement-specific agricultural tolerance rule" in tolerance_item.prompt
    assert OriginEvidenceField.MANUAL_LEGAL_REVIEW in _prompt_fields(result)


def test_boundary_review_checklist_routes_to_manual_legal_review() -> None:
    """Threshold-boundary values produce a manual-review checklist action."""

    result = build_origin_evidence_checklist(
        OriginEvidenceChecklistRequest(
            evaluation_request=DeterministicOriginEvaluationRequest(
                hs_code="850110",
                rule_text="MaxNOM 40 % (EXW).",
                bom_complete=True,
                product_value=Decimal("100"),
                materials=[_material("850120", value="40")],
                manufacturing_operations=["substantial production"],
            ),
            proof_of_origin_available=True,
            proof_of_origin_type="statement on origin",
            direct_transport=True,
        )
    )

    max_nom_item = _item(
        result.checklist_items,
        "psr:alt-1:max_non_originating_materials",
    )
    assert max_nom_item.status == OriginEvidenceRequirementStatus.MISSING
    assert max_nom_item.evidence_fields == [OriginEvidenceField.MANUAL_LEGAL_REVIEW]
    assert max_nom_item.missing_fields == [OriginEvidenceField.MANUAL_LEGAL_REVIEW]
    assert "manual legal review" in max_nom_item.prompt
    assert OriginEvidenceField.MANUAL_LEGAL_REVIEW in _prompt_fields(result)


def test_bilateral_cumulation_checklist_accepts_supplier_or_origin_statement() -> None:
    """Bilateral cumulation asks for supplier declarations or origin statements."""

    result = build_origin_evidence_checklist(
        OriginEvidenceChecklistRequest(
            evaluation_request=DeterministicOriginEvaluationRequest(
                hs_code="850110",
                rule_text="CTH.",
                agreement_slug="uk_eu",
                bom_complete=True,
                materials=[
                    _material(
                        "850120",
                        origin_status=MaterialOriginStatus.CUMULATED,
                        origin_country="United Kingdom",
                        description="UK motor component",
                    )
                ],
                manufacturing_operations=["substantial production"],
                cumulation=CumulationClaim(
                    applied=True,
                    cumulation_type=CumulationType.BILATERAL,
                    supplier_declarations_available=True,
                ),
            ),
            proof_of_origin_available=True,
            proof_of_origin_type="statement on origin",
            direct_transport=True,
        )
    )

    item = _item(result.checklist_items, "support:cumulation:bilateral_supplier_proof")

    assert item.status == OriginEvidenceRequirementStatus.SATISFIED
    assert item.evidence_status == "present"
    assert {"supplier_declaration", "statement_on_origin"} <= set(item.evidence_types)


def test_diagonal_pem_cumulation_checklist_requires_partner_proof_and_compatibility() -> None:
    """Diagonal PEM cumulation renders partner proof and rule compatibility items."""

    result = build_origin_evidence_checklist(
        OriginEvidenceChecklistRequest(
            evaluation_request=DeterministicOriginEvaluationRequest(
                hs_code="850110",
                rule_text="CTH.",
                agreement_slug="pem_2023",
                bom_complete=True,
                materials=[
                    _material(
                        "850120",
                        origin_status=MaterialOriginStatus.CUMULATED,
                        origin_country="Switzerland",
                        description="Swiss motor component",
                    )
                ],
                manufacturing_operations=["substantial production"],
                cumulation=CumulationClaim(
                    applied=True,
                    cumulation_type=CumulationType.DIAGONAL,
                    supplier_declarations_available=True,
                    partner_origin_proof_available=False,
                    pem_rule_compatibility_confirmed=None,
                ),
            ),
            proof_of_origin_available=True,
            proof_of_origin_type="EUR-MED",
            direct_transport=True,
        )
    )

    partner_proof = _item(result.checklist_items, "support:cumulation:diagonal_partner_proof")
    compatibility = _item(
        result.checklist_items,
        "support:cumulation:diagonal_pem_rule_compatibility",
    )

    assert partner_proof.status == OriginEvidenceRequirementStatus.MISSING
    assert partner_proof.evidence_status == "missing"
    assert "eur_med" in partner_proof.evidence_types
    assert compatibility.status == OriginEvidenceRequirementStatus.REVIEW_REQUIRED
    assert compatibility.evidence_status == "needs_review"
    assert result.can_claim_preference is None


def test_full_cumulation_checklist_requires_manufacturing_operations_evidence() -> None:
    """Full cumulation asks for manufacturing-operation evidence."""

    result = build_origin_evidence_checklist(
        OriginEvidenceChecklistRequest(
            evaluation_request=DeterministicOriginEvaluationRequest(
                hs_code="850110",
                rule_text="CTH.",
                agreement_slug="gsp_standard",
                bom_complete=True,
                materials=[
                    _material(
                        "850120",
                        origin_status=MaterialOriginStatus.CUMULATED,
                        origin_country="Vietnam",
                        description="regional motor component",
                    )
                ],
                manufacturing_operations=[],
                cumulation=CumulationClaim(
                    applied=True,
                    cumulation_type=CumulationType.FULL,
                    supplier_declarations_available=True,
                ),
            ),
            proof_of_origin_available=True,
            proof_of_origin_type="REX",
            direct_transport=True,
        )
    )

    item = _item(result.checklist_items, "support:cumulation:full_manufacturing_operations")

    assert item.status == OriginEvidenceRequirementStatus.MISSING
    assert item.evidence_status == "missing"
    assert item.evidence_types == ["manufacturing_statement"]
    assert item.missing_fields == [OriginEvidenceField.MANUFACTURING_NOTES]


def test_repeated_supplies_add_long_term_supplier_declaration_requirement() -> None:
    """Repeated supplies add a long-term supplier declaration checklist item."""

    result = build_origin_evidence_checklist(
        OriginEvidenceChecklistRequest(
            evaluation_request=DeterministicOriginEvaluationRequest(
                hs_code="850110",
                rule_text="CTH.",
                agreement_slug="uk_eu",
                bom_complete=True,
                materials=[
                    _material(
                        "731815",
                        origin_status=MaterialOriginStatus.CUMULATED,
                        origin_country="United Kingdom",
                        description="UK fastener",
                    )
                ],
                manufacturing_operations=["substantial production"],
                cumulation=CumulationClaim(
                    applied=True,
                    cumulation_type=CumulationType.BILATERAL,
                    supplier_declarations_available=True,
                    repeated_supplies=True,
                    long_term_supplier_declaration_available=False,
                ),
            ),
            proof_of_origin_available=True,
            proof_of_origin_type="statement on origin",
            direct_transport=True,
        )
    )

    item = _item(result.checklist_items, "support:cumulation:long_term_supplier_declaration")

    assert item.status == OriginEvidenceRequirementStatus.MISSING
    assert item.evidence_status == "missing"
    assert item.evidence_types == ["long_term_supplier_declaration"]
    assert result.can_claim_preference is None
