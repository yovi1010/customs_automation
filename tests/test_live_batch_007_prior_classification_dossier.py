"""Acceptance tests for LIVE-BATCH-007 prior classification evidence routing."""

from __future__ import annotations

from decimal import Decimal

import pytest

from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationCandidateStatus,
    approve_declaration_classification,
    build_classification_evidence_dossier,
    build_declaration_classification_workbench,
)
from customs_assistant.batch.declaration_lines import (
    ClassificationEvidenceProfile,
    NormalizedDeclarationLine,
    attach_prior_customs_classification_evidence,
)
from customs_assistant.batch.document_intelligence import (
    DocumentInput,
    DocumentReconciler,
    DocumentRole,
    DocumentTriageClassifier,
    DocumentType,
    PriorCustomsOutputField,
    extract_prior_customs_output,
)
from customs_assistant.core.models import ClassificationResult, ConfidenceLevel


@pytest.mark.parametrize(
    ("document_type", "filename"),
    [
        (DocumentType.CUSTOMS_DECLARATION, "export declaration.pdf"),
        (DocumentType.TRANSIT_ITEM_LIST, "transit item list.pdf"),
        (DocumentType.TARIFF_NOTICE, "tariff notification.pdf"),
        (DocumentType.PRIOR_CUSTOMS_CALCULATION, "prior duty calculation.pdf"),
    ],
)
def test_prior_source_families_retain_all_codes_with_provenance(
    document_type: DocumentType,
    filename: str,
) -> None:
    """All labeled prior codes survive with exact page and excerpt anchors."""

    comparison = extract_prior_customs_output(
        "Commodity code: 6806209000\fHS code: 2530100000",
        filename=filename,
        document_type=document_type,
        source_type="verified_ocr",
        page_numbers=(3, 7),
    )

    assert comparison is not None
    codes = [
        field
        for field in comparison.fields
        if field.field_key is PriorCustomsOutputField.COMMODITY_CODE
    ]
    assert [field.normalized_value for field in codes] == ["6806209000", "2530100000"]
    assert [field.provenance[0].page_number for field in codes] == [3, 7]
    assert codes[0].provenance[0].source_document == filename
    assert codes[1].provenance[0].excerpt == "HS code: 2530100000"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "expected_type"),
    [
        (
            "TARIFF NOTIFICATION\nCommodity code: 3401209000\nCustoms duty rate: 0%",
            DocumentType.TARIFF_NOTICE,
        ),
        (
            "PRIOR CUSTOMS DUTY CALCULATION\nTARIC code: 6806209000\nVAT rate: 20%",
            DocumentType.PRIOR_CUSTOMS_CALCULATION,
        ),
    ],
)
async def test_prior_classification_documents_have_dedicated_triage_types(
    text: str,
    expected_type: DocumentType,
) -> None:
    """Tariff notices and prepared calculations are not discarded as generic guidance."""

    decision = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_document(
        text,
        filename="supporting customs output.pdf",
    )

    assert decision.document_type is expected_type


def test_prior_codes_are_separate_review_only_candidates_and_money_is_not_routed() -> None:
    """A prior output informs classification but cannot become a current money source."""

    comparison = extract_prior_customs_output(
        "Commodity code: 2530100000\nCustoms duty rate: 5%\nVAT rate: 20%\nTax base: 315 EUR",
        filename="prior calculation.pdf",
        document_type=DocumentType.PRIOR_CUSTOMS_CALCULATION,
        source_type="verified_ocr",
        page_numbers=(4,),
    )
    assert comparison is not None
    line = _line("Expanded perlite", line_id="set9-line")

    [routed] = attach_prior_customs_classification_evidence([line], [comparison])
    evidence = routed.classification_evidence
    assert evidence is not None
    assert evidence.document_hs_codes == []
    assert [code.normalized_code for code in evidence.prior_customs_codes] == ["2530100000"]
    prior = evidence.prior_customs_codes[0]
    assert prior.usable_for == ["review_only"]
    assert prior.evidence_strength == "audit_only"
    assert prior.source_reliability_for_field == "review_only"
    assert prior.page_number == 4
    assert prior.excerpt == "Commodity code: 2530100000"
    assert prior.evidence_refs[0].page_number == 4

    dossier = build_classification_evidence_dossier(routed)
    [candidate] = [item for item in dossier.candidate_codes if item.source == "prior_customs_output"]
    assert candidate.code == "2530100000"
    assert candidate.status is DeclarationClassificationCandidateStatus.DOCUMENT_SUPPLIED_UNVERIFIED
    assert candidate.usable_for == ["review_only"]
    assert candidate.evidence_strength == "audit_only"
    assert candidate.page_number == 4
    assert candidate.excerpt == "Commodity code: 2530100000"
    assert candidate.evidence_refs[0].source_document == "prior calculation.pdf"

    # Rates and money remain comparison-only typed fields; the adapter only routes codes.
    assert {field.field_key for field in comparison.fields} >= {
        PriorCustomsOutputField.DUTY_RATE,
        PriorCustomsOutputField.TAX_RATE,
        PriorCustomsOutputField.TAX_BASE,
    }
    assert all(code.normalized_code != "315" for code in evidence.prior_customs_codes)


def test_prior_calculation_document_cannot_enter_current_fact_or_charge_pools() -> None:
    """The new prior-calculation family is fully suppressed from current domains."""

    bundle = DocumentReconciler(parallel_enabled=False).reconcile_documents(
        [
            DocumentInput(
                filename="prior calculation.pdf",
                text=(
                    "PRIOR CUSTOMS DUTY CALCULATION\n"
                    "Commodity code: 2530100000\n"
                    "Invoice value: 315 EUR\n"
                    "Freight: 595 EUR\n"
                    "Customs duty rate: 5%\n"
                    "VAT rate: 20%\n"
                    "Tax base: 1163.72 BGN"
                ),
                is_primary=True,
                confirmed_document_type=DocumentType.PRIOR_CUSTOMS_CALCULATION,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
            )
        ]
    )

    assert bundle.primary_goods_document is None
    assert bundle.goods_candidates == []
    assert bundle.declaration_facts.all_facts() == []
    assert bundle.valuation_evidence.freight_amounts == []
    assert bundle.valuation_evidence.insurance_amounts == []
    assert bundle.prior_customs_outputs
    assert bundle.prior_customs_outputs[0].value_for(
        PriorCustomsOutputField.TAX_BASE
    ).numeric_value == Decimal("1163.72")


@pytest.mark.parametrize(
    ("packet_id", "code"),
    [
        ("SET_5", "3904100080"),
        ("SET_6", "3401209000"),
        ("SET_9", "6806209000"),
        ("SET_10", "2530100000"),
        ("SET_11", "3401209000"),
    ],
)
def test_packet_expected_prior_code_reaches_classification_workbench(packet_id: str, code: str) -> None:
    """Representative audited packet codes reach the persisted reviewer workbench."""

    comparison = extract_prior_customs_output(
        f"TARIC code: {code}",
        filename=f"{packet_id} prior customs.pdf",
        document_type=DocumentType.CUSTOMS_DECLARATION,
        source_type="verified_ocr",
    )
    assert comparison is not None
    [line] = attach_prior_customs_classification_evidence(
        [_line(f"{packet_id} product", line_id=f"{packet_id}-line")],
        [comparison],
    )
    dossier = build_classification_evidence_dossier(line)
    workbench = build_declaration_classification_workbench(
        line,
        _result("9999999999"),
        classification_evidence_dossier=dossier,
    )

    assert code in {candidate.code for candidate in workbench.classification_evidence_dossier.candidate_codes}
    if len(code) == 10:
        top_level = next(candidate for candidate in workbench.candidates if candidate.taric_code == code)
        assert top_level.selected is False
        assert top_level.status is DeclarationClassificationCandidateStatus.DOCUMENT_SUPPLIED_UNVERIFIED
    assert any(action.action_id == "prior_customs_code_confirmation" for action in workbench.review_actions)
    assert workbench.can_advance_to_taric_enrichment is False


def test_conflicting_perlite_codes_stay_visible_until_explicit_reviewer_approval() -> None:
    """Expanded and unexpanded perlite codes remain explicit alternatives for review."""

    comparisons = [
        extract_prior_customs_output(
            f"Commodity code: {code}",
            filename=filename,
            document_type=DocumentType.CUSTOMS_DECLARATION,
            source_type="verified_ocr",
        )
        for code, filename in (
            ("6806209000", "tariff notice.pdf"),
            ("2530100000", "export declaration.pdf"),
        )
    ]
    assert all(comparison is not None for comparison in comparisons)
    [line] = attach_prior_customs_classification_evidence(
        [_line("Expanded perlite", line_id="perlite-line")],
        [comparison for comparison in comparisons if comparison is not None],
    )
    dossier = build_classification_evidence_dossier(line)
    workbench = build_declaration_classification_workbench(
        line,
        _result("6806209000"),
        classification_evidence_dossier=dossier,
    )

    assert {
        candidate.code
        for candidate in dossier.candidate_codes
        if candidate.source == "prior_customs_output"
    } == {"6806209000", "2530100000"}
    assert any(action.action_id == "prior_customs_code_confirmation" for action in workbench.review_actions)
    assert workbench.can_advance_to_taric_enrichment is False

    approved = approve_declaration_classification(
        workbench,
        selected_taric_code="6806209000",
        reviewer="customs_reviewer",
        notes="Confirmed expanded-perlite heading; rejected raw perlite evidence.",
    )

    assert not any(action.action_id == "prior_customs_code_confirmation" for action in approved.review_actions)
    assert approved.candidate_comparison.selected_code == "6806209000"
    assert any(item.startswith("2530100000:") for item in approved.candidate_comparison.alternatives_considered)
    assert not approved.candidate_comparison.rejected_facts


def _line(description: str, *, line_id: str) -> NormalizedDeclarationLine:
    """Return a minimal line with an empty current-document evidence profile."""

    return NormalizedDeclarationLine(
        line_id=line_id,
        source_line_id=f"source-{line_id}",
        description=description,
        currency="EUR",
        confidence=0.95,
        classification_evidence=ClassificationEvidenceProfile(line_id=line_id),
    )


def _result(code: str) -> ClassificationResult:
    """Return a deterministic synthetic model result."""

    return ClassificationResult(
        taric_code=code,
        taric_code_formatted=f"{code[:4]}.{code[4:6]}.{code[6:8]}.{code[8:10]}",
        description="Synthetic classification result",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Product characteristics support the selected heading.",
    )
