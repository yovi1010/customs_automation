"""Tests for SPR-030 classification candidate comparison workbench."""

from __future__ import annotations

from decimal import Decimal

import pytest

from customs_assistant.classification.candidate_workbench import (
    CandidateDutySnapshot,
    CandidateEvidenceContext,
    CandidateWorkbenchSource,
    build_candidate_workbench,
    confirm_candidate,
    summarize_regulatory_exposure,
)
from customs_assistant.core.models import (
    Alternative,
    BTIDecision,
    Citation,
    ClassificationResult,
    ConfidenceLevel,
    ECJRuling,
    QuotaExposure,
    TaricMeasureRisk,
)


def test_build_candidate_workbench_compares_top_candidates_with_context() -> None:
    """Primary and alternative candidates carry legal, duty, and exposure context."""

    primary_risk = TaricMeasureRisk(
        code="8471300000",
        measure_type_id=552,
        label="Anti-dumping duty",
        risk_category="add_cvd",
        severity="review_required",
        review_fields=["manufacturer", "additional_taric_code"],
        duty_expression="12.5%",
    )
    result = ClassificationResult(
        taric_code="8471300000",
        taric_code_formatted="8471.30.00.00",
        description="Portable automatic data-processing machines",
        confidence=ConfidenceLevel.HIGH,
        confidence_reasoning="Product is described as a complete laptop.",
        missing_classification_attributes=["screen size", "processor type"],
        reasoning="GIR 1 and GIR 6 direct classification under heading 8471.",
        legal_notes_used=["Chapter 84 Note 5"],
        bti_references=[
            BTIDecision(
                bti_reference="DEBTI123",
                issuing_country="DE",
                nomenclature_code="8471300000",
                description_of_goods="Laptop computer",
                classification_justification="Portable ADP machine.",
            )
        ],
        ecj_rulings=[
            ECJRuling(
                case_number="C-123/20",
                title="Portable computer classification",
                summary="Applies GIR 1 to portable computers.",
                relevance="supports",
            )
        ],
        measure_risks=[primary_risk],
        candidate_validation_summary={
            "candidates": [
                {
                    "taric_code": "8471300000",
                    "passed": True,
                    "reasons": ["Matched complete computer facts."],
                },
                {
                    "taric_code": "8517620000",
                    "passed": False,
                    "reasons": ["Function conflict."],
                },
            ]
        },
        alternatives=[
            Alternative(
                code="8517620000",
                description="Machines for reception, conversion and transmission of data",
                reason_rejected="Rejected because the article is a complete computer.",
            )
        ],
    )
    alternative_context = CandidateEvidenceContext(
        taric_code="8517.62.00.00",
        legal_notes=["Chapter 85 Note 3"],
        cn_notes=["CNEN 8517: network apparatus excludes ADP machines."],
        citations=[
            Citation(
                source_type="cn_note",
                title="CN explanatory note 8517",
                citation="CNEN 8517",
                excerpt="Network apparatus note.",
            )
        ],
        duty=CandidateDutySnapshot(
            duty_rate=Decimal("0"),
            rate_basis="mfn",
            source=Citation(
                source_type="taric_measure",
                title="Third-country duty",
                citation="TARIC 8517620000",
            ),
        ),
        measure_risks=[
            TaricMeasureRisk(
                code="8517620000",
                measure_type_id=122,
                label="Tariff-rate quota",
                risk_category="quota",
                severity="warning",
                quota=QuotaExposure(exposed=True, order_number="09.1234"),
                review_fields=["quota_claimed"],
            )
        ],
        gir_reasoning="GIR 1 could apply only if the article is networking apparatus.",
    )

    workbench = build_candidate_workbench(
        result,
        product_description="Laptop computer with Wi-Fi",
        candidate_contexts=[alternative_context],
    )

    assert workbench.product_description == "Laptop computer with Wi-Fi"
    assert [candidate.taric_code for candidate in workbench.candidates] == [
        "8471300000",
        "8517620000",
    ]
    assert workbench.candidates[0].source is CandidateWorkbenchSource.MODEL_PRIMARY
    assert workbench.candidates[0].hierarchy.chapter == "84"
    assert workbench.candidates[0].gir_reasoning.startswith("GIR 1")
    assert workbench.candidates[0].legal_notes == ["Chapter 84 Note 5"]
    assert workbench.candidates[0].bti_references[0].bti_reference == "DEBTI123"
    assert workbench.candidates[0].ecj_references[0].case_number == "C-123/20"
    assert workbench.candidates[0].regulatory_exposure.categories == ["add_cvd"]
    assert workbench.candidates[0].validation_status == "passed"
    assert workbench.candidates[0].validation_reasons == ["Matched complete computer facts."]
    assert workbench.candidates[1].taric_code_formatted == "8517.62.00.00"
    assert workbench.candidates[1].rejection_reason.startswith("Rejected")
    assert workbench.candidates[1].validation_status == "blocked"
    assert workbench.candidates[1].cn_notes == [
        "CNEN 8517: network apparatus excludes ADP machines."
    ]
    assert workbench.candidates[1].duty is not None
    assert workbench.candidates[1].duty.duty_rate == Decimal("0")
    assert workbench.candidates[1].regulatory_exposure.categories == ["quota"]
    assert workbench.missing_classification_attributes == ["screen size", "processor type"]
    assert workbench.cn_notes == [
        "CNEN 8517: network apparatus excludes ADP machines."
    ]
    assert workbench.requires_final_confirmation


def test_summarize_regulatory_exposure_derives_review_fields_and_severity() -> None:
    """Risk summaries expose highest severity, blocking state, and review controls."""

    exposure = summarize_regulatory_exposure(
        [
            TaricMeasureRisk(
                code="8507600000",
                measure_type_id=410,
                label="Import licence",
                risk_category="licence",
                severity="review_required",
                review_fields=["proof_or_licence_present"],
            ),
            TaricMeasureRisk(
                code="8507600000",
                measure_type_id=277,
                label="Import prohibition",
                risk_category="prohibition",
                severity="blocked",
                review_fields=["manual_signoff"],
            ),
        ]
    )

    assert exposure.risk_count == 2
    assert exposure.categories == ["licence", "prohibition"]
    assert exposure.highest_severity == "blocked"
    assert exposure.blocking
    assert exposure.review_fields == ["proof_or_licence_present", "manual_signoff"]
    assert "2 regulatory exposure" in exposure.summary


def test_confirm_candidate_records_final_selection_without_mutating_original() -> None:
    """Confirmation returns a new workbench with exactly one selected candidate."""

    result = ClassificationResult(
        taric_code="8471300000",
        taric_code_formatted="8471.30.00.00",
        description="Portable automatic data-processing machines",
        confidence=ConfidenceLevel.MEDIUM,
        reasoning="GIR 1 supports heading 8471.",
        alternatives=[
            Alternative(
                code="8517620000",
                description="Network communication apparatus",
                reason_rejected="Possible if principal function is communication.",
            )
        ],
    )
    workbench = build_candidate_workbench(result)

    confirmed = confirm_candidate(
        workbench,
        selected_taric_code="8517.62.00.00",
        reviewer="classification-reviewer",
        notes="Confirmed after product datasheet review.",
    )

    assert workbench.confirmation.selected_taric_code is None
    assert confirmed.confirmation.selected_taric_code == "8517620000"
    assert confirmed.confirmed_candidate is not None
    assert confirmed.confirmed_candidate.taric_code == "8517620000"
    assert [candidate.selected for candidate in confirmed.candidates] == [False, True]
    assert not confirmed.requires_final_confirmation


def test_confirm_candidate_rejects_non_workbench_or_incomplete_codes() -> None:
    """Only complete 10-digit candidate codes may be confirmed."""

    result = ClassificationResult(
        taric_code="8471300000",
        taric_code_formatted="8471.30.00.00",
        description="Portable automatic data-processing machines",
        confidence=ConfidenceLevel.MEDIUM,
        reasoning="GIR 1 supports heading 8471.",
    )
    workbench = build_candidate_workbench(result)

    with pytest.raises(ValueError, match="10-digit workbench candidate"):
        confirm_candidate(
            workbench,
            selected_taric_code="847130",
            reviewer="classification-reviewer",
        )

    with pytest.raises(ValueError, match="10-digit workbench candidate"):
        confirm_candidate(
            workbench,
            selected_taric_code="8517620000",
            reviewer="classification-reviewer",
        )
