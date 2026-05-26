"""Tests for SPR-035 reusable audit evidence packs."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError

from customs_assistant.core.approval import (
    ApprovalActor,
    ApprovalDecision,
    ApprovalState,
    ApprovalTargetType,
    ReviewerRole,
)
from customs_assistant.core.audit_evidence import (
    AUDIT_EVIDENCE_PACK_SCHEMA_VERSION,
    AuditClassificationReasoning,
    AuditEvidencePack,
    AuditEvidenceProvenance,
    AuditLineageReference,
    AuditOriginQualification,
    AuditOriginQualificationCheck,
    AuditProductFact,
    AuditReviewerDecision,
    AuditSourceExcerpt,
    AuditSubject,
    AuditTaricMeasureEvidence,
    AuditValuationMethod,
    build_audit_evidence_pack,
)
from customs_assistant.core.models import (
    Alternative,
    ClassificationResult,
    ClassificationWarning,
    ConfidenceLevel,
    OriginResult,
    TaricMeasureRisk,
    ValuationBreakdown,
    ValuationResult,
    ValuationStep,
)

DECIDED_AT = datetime(2026, 5, 22, 9, 30, tzinfo=UTC)


def _subject() -> AuditSubject:
    return AuditSubject(
        subject_id="line-001",
        subject_type="declaration_line",
        display_name="Industrial power supply",
        description="AC/DC power supply for industrial control cabinets.",
        declaration_id="decl-001",
        line_id="1",
        product_id="prod-psu",
        taric_code="8504409090",
        origin_country="VN",
    )


def _source_excerpt() -> AuditSourceExcerpt:
    return AuditSourceExcerpt(
        excerpt_id="src-invoice-1",
        source_type="ocr",
        title="Commercial invoice line 1",
        citation="invoice.pdf p.1 line 8",
        excerpt="Industrial AC/DC power supply, FOB Ho Chi Minh City.",
        corpus_version="ocr-fixture-2026.05",
        retrieved_at=DECIDED_AT,
        provenance=(
            AuditEvidenceProvenance(
                provenance_id="prov-invoice-1",
                source_type="ocr",
                source_reference="invoice.pdf",
                page_number=1,
                line_number=8,
                checksum_sha256="a" * 64,
                captured_at=DECIDED_AT,
            ),
        ),
        supports=(
            "fact-description",
            "cls-8504409090",
            "orig-vn-evfta",
            "val-article-70",
            "measure-add-code",
        ),
    )


def _product_fact() -> AuditProductFact:
    return AuditProductFact(
        fact_id="fact-description",
        key="goods.description",
        label="Goods description",
        value="Industrial AC/DC power supply",
        confidence=0.95,
        material=True,
        source_excerpt_ids=("src-invoice-1",),
        provenance_ids=("prov-invoice-1",),
    )


def _classification() -> AuditClassificationReasoning:
    return AuditClassificationReasoning(
        decision_id="cls-8504409090",
        taric_code="8504409090",
        description="Static converters",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Classified under heading 8504 based on conversion function.",
        legal_basis=("GIR 1", "GIR 6"),
        source_excerpt_ids=("src-invoice-1",),
    )


def _origin() -> AuditOriginQualification:
    return AuditOriginQualification(
        decision_id="orig-vn-evfta",
        hs_code="8504409090",
        agreement="EU-Vietnam FTA",
        status="likely_qualifies",
        explanation="BOM and manufacturing facts support the applicable PSR.",
        country_of_origin="VN",
        target_market="EU",
        checks=(
            AuditOriginQualificationCheck(
                check_id="origin-psr",
                label="Product-specific rule",
                status="passed",
                criterion="CTH",
                outcome="Non-originating inputs change tariff heading.",
                source_excerpt_ids=("src-invoice-1",),
                evidence_fact_ids=("fact-description",),
            ),
        ),
        proof_references=("supplier-declaration-2026",),
        source_excerpt_ids=("src-invoice-1",),
    )


def _valuation() -> AuditValuationMethod:
    return AuditValuationMethod(
        decision_id="val-article-70",
        method_code="A",
        method_name="Transaction Value (Article 70)",
        article="UCC Article 70",
        customs_value=Decimal("1040.00"),
        currency="EUR",
        transaction_value=Decimal("1000.00"),
        duty_rate=Decimal("0.027"),
        duty_amount=Decimal("28.08"),
        source_excerpt_ids=("src-invoice-1",),
    )


def _measure() -> AuditTaricMeasureEvidence:
    return AuditTaricMeasureEvidence(
        measure_id="measure-add-code",
        label="Additional TARIC code required",
        taric_code="8504409090",
        measure_type_id=552,
        risk_category="additional_code",
        severity="review_required",
        additional_code="C999",
        review_fields=("additional_taric_code",),
        source_excerpt_ids=("src-invoice-1",),
    )


def _reviewer_decision() -> AuditReviewerDecision:
    approval = ApprovalDecision(
        decision_id="review-cls-1",
        target_id="cls-8504409090",
        target_type=ApprovalTargetType.CLASSIFICATION,
        state=ApprovalState.REVIEWED,
        actor=ApprovalActor(
            actor_id="reviewer:classification",
            role=ReviewerRole.CLASSIFICATION_REVIEWER,
        ),
        reason="Classification rationale and source evidence reviewed.",
        decided_at=DECIDED_AT,
    )
    return AuditReviewerDecision.from_approval_decision(approval)


def _lineage() -> tuple[AuditLineageReference, ...]:
    return (
        AuditLineageReference(
            lineage_id="cls-8504409090",
            domain="classification",
            model_provider="openai",
            model_id="gpt-5-mini",
            prompt_sha="abc123def456",
            content_version="2026-01-01",
            correlation_id="batch-001",
            decided_at=DECIDED_AT,
            source_excerpt_ids=("src-invoice-1",),
        ),
        AuditLineageReference(
            lineage_id="orig-vn-evfta",
            domain="origin",
            parent_lineage_ids=("cls-8504409090",),
            model_provider="anthropic",
            model_id="claude-sonnet-4",
            prompt_sha="def456abc123",
            content_version="EVFTA-2026-01",
            correlation_id="batch-001",
            decided_at=DECIDED_AT,
            source_excerpt_ids=("src-invoice-1",),
        ),
        AuditLineageReference(
            lineage_id="val-article-70",
            domain="valuation",
            model_provider="google",
            model_id="gemini-2.0-flash",
            prompt_sha="789abc123def",
            content_version="2026-01-01",
            correlation_id="batch-001",
            decided_at=DECIDED_AT,
            source_excerpt_ids=("src-invoice-1",),
        ),
    )


def test_audit_evidence_pack_contains_reusable_customs_sections() -> None:
    """The pack preserves facts, sources, decisions, measures, reviews, and lineage."""

    pack = build_audit_evidence_pack(
        subject=_subject(),
        product_facts=(_product_fact(),),
        source_excerpts=(_source_excerpt(),),
        classification=_classification(),
        origin=_origin(),
        valuation=_valuation(),
        taric_measures=(_measure(),),
        reviewer_decisions=(_reviewer_decision(),),
        lineage=_lineage(),
        generated_by="system:test",
        generated_at=DECIDED_AT,
    )
    payload = pack.model_dump(mode="json")

    assert pack.pack_id.startswith("aep-")
    assert payload["schema_version"] == AUDIT_EVIDENCE_PACK_SCHEMA_VERSION
    assert payload["classification"]["taric_code"] == "8504409090"
    assert payload["origin"]["checks"][0]["status"] == "passed"
    assert payload["valuation"]["method_code"] == "A"
    assert payload["taric_measures"][0]["additional_code"] == "C999"
    assert payload["reviewer_decisions"][0]["actor_role"] == "classification_reviewer"
    assert payload["source_excerpts"][0]["legal_weight"] == "document_evidence"
    assert payload["source_excerpts"][0]["corpus_version"] == "ocr-fixture-2026.05"
    assert payload["source_excerpts"][0]["retrieved_at"] == "2026-05-22T09:30:00Z"
    assert pack.decision_ids() == (
        "cls-8504409090",
        "orig-vn-evfta",
        "val-article-70",
        "review-cls-1",
    )
    assert pack.lineage_ids() == (
        "cls-8504409090",
        "orig-vn-evfta",
        "val-article-70",
    )


def test_audit_evidence_pack_id_and_checksum_are_content_stable() -> None:
    """Default pack IDs exclude generation timestamps for reusable evidence matching."""

    first = build_audit_evidence_pack(
        subject=_subject(),
        product_facts=(_product_fact(),),
        source_excerpts=(_source_excerpt(),),
        classification=_classification(),
        origin=_origin(),
        valuation=_valuation(),
        taric_measures=(_measure(),),
        lineage=_lineage(),
        generated_at=datetime(2026, 5, 22, 9, 30, tzinfo=UTC),
    )
    second = build_audit_evidence_pack(
        subject=_subject(),
        product_facts=(_product_fact(),),
        source_excerpts=(_source_excerpt(),),
        classification=_classification(),
        origin=_origin(),
        valuation=_valuation(),
        taric_measures=(_measure(),),
        lineage=_lineage(),
        generated_at=datetime(2026, 5, 22, 10, 0, tzinfo=UTC),
    )

    assert first.pack_id == second.pack_id
    assert first.content_checksum() == second.content_checksum()


def test_audit_evidence_pack_rejects_broken_references_and_duplicate_lineage() -> None:
    """Audit packs fail fast when evidence references cannot be traced."""

    broken_fact = _product_fact().model_copy(update={"source_excerpt_ids": ("missing-source",)})
    with pytest.raises(ValidationError, match="unknown source excerpt id: missing-source"):
        build_audit_evidence_pack(
            subject=_subject(),
            product_facts=(broken_fact,),
            source_excerpts=(_source_excerpt(),),
        )

    lineage = _lineage()[0]
    with pytest.raises(ValidationError, match="duplicate lineage id"):
        AuditEvidencePack(
            pack_id="aep-duplicate-lineage",
            subject=_subject(),
            lineage=(lineage, lineage),
        )


def test_audit_evidence_pack_requires_lineage_for_domain_decisions() -> None:
    """Reusable classification, origin, and valuation sections must carry lineage IDs."""

    source_excerpt = _source_excerpt().model_copy(update={"supports": ("cls-8504409090",)})
    with pytest.raises(ValidationError, match="classification decision cls-8504409090"):
        build_audit_evidence_pack(
            subject=_subject(),
            source_excerpts=(source_excerpt,),
            classification=_classification(),
        )


def test_audit_section_adapters_preserve_existing_result_lineage() -> None:
    """Adapters convert existing core result models without raw dict exchange."""

    classification_result = ClassificationResult(
        decision_id="cls-adapter",
        taric_code="8504409090",
        taric_code_formatted="8504.40.90.90",
        description="Static converters",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Applied GIR 1 and 6.",
        legal_notes_used=["GIR 1", "GIR 6"],
        classification_warnings=[
            ClassificationWarning(
                warning_type="conflicting_bti",
                message="Conflicting persuasive BTI evidence remains unresolved.",
                affected_codes=["8504409090", "8537100000"],
            )
        ],
        alternatives=[
            Alternative(
                code="853710",
                description="Control panels",
                reason_rejected="Product converts power rather than controls circuits.",
            )
        ],
        model_provider="openai",
        model_id="gpt-5-mini",
        prompt_sha="abc123def456",
        taric_version="2026-01-01",
        decided_at=DECIDED_AT,
        correlation_id="session-1",
    )
    origin_result = OriginResult(
        decision_id="orig-adapter",
        hs_code="8504409090",
        agreement="EU-Vietnam FTA",
        status="likely_qualifies",
        analysis_steps={"psr_check": "CTH met by manufacturing records."},
        confidence=ConfidenceLevel.HIGH,
        explanation="The PSR appears satisfied.",
        warnings=["Supplier declaration should be retained in the audit file."],
        model_provider="anthropic",
        model_id="claude-sonnet-4",
        prompt_sha="def456abc123",
        agreement_version="EVFTA-2026-01",
        decided_at=DECIDED_AT,
        correlation_id="session-1",
    )
    valuation_result = ValuationResult(
        decision_id="val-adapter",
        transaction_value=Decimal("1000.00"),
        currency="USD",
        customs_value=Decimal("920.00"),
        valuation_method="Transaction Value (Article 70)",
        exchange_rate_used=Decimal("0.92"),
        breakdown=ValuationBreakdown(
            base_eur=Decimal("920.00"),
            additions_eur=Decimal("0"),
            deductions_eur=Decimal("0"),
            total_eur=Decimal("920.00"),
            steps=[
                ValuationStep(
                    label="Invoice value conversion",
                    category="conversion",
                    original_amount=Decimal("1000.00"),
                    original_currency="USD",
                    eur_amount=Decimal("920.00"),
                    running_total=Decimal("920.00"),
                )
            ],
        ),
        model_provider="google",
        model_id="gemini-2.0-flash",
        prompt_sha="789abc123def",
        taric_version="2026-01-01",
        decided_at=DECIDED_AT,
        correlation_id="session-1",
        notes=["DDP deduction evidence needs reviewer confirmation."],
    )
    measure = AuditTaricMeasureEvidence.from_risk(
        TaricMeasureRisk(
            code="8504409090",
            measure_type_id=103,
            label="Third-country duty",
            risk_category="other",
            severity="info",
            duty_expression="2.7%",
        ),
        measure_id="measure-duty",
    )

    classification = AuditClassificationReasoning.from_result(classification_result)
    origin = AuditOriginQualification.from_result(origin_result)
    valuation = AuditValuationMethod.from_result(valuation_result)
    classification_lineage = AuditLineageReference.from_classification_result(classification_result)
    origin_lineage = AuditLineageReference.from_origin_result(origin_result)
    valuation_lineage = AuditLineageReference.from_valuation_result(valuation_result)

    assert classification.alternatives[0].code == "853710"
    assert origin.checks[0].status == "passed"
    assert valuation.adjustments[0].category == "conversion"
    assert measure.duty_expression == "2.7%"
    assert classification_lineage.lineage_id == "cls-adapter"
    assert origin_lineage.content_version == "EVFTA-2026-01"
    assert valuation_lineage.model_id == "gemini-2.0-flash"
    assert classification.unresolved_warnings == ("Conflicting persuasive BTI evidence remains unresolved.",)
    assert origin.unresolved_warnings == ("Supplier declaration should be retained in the audit file.",)
    assert valuation.unresolved_warnings == ("DDP deduction evidence needs reviewer confirmation.",)
