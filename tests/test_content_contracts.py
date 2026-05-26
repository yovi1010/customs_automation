"""Tests for shared customs content and workflow contracts."""

from datetime import date, datetime
from decimal import Decimal

from customs_assistant.core.models import (
    AdditionalCodeRequirement,
    AgreementCoverageReport,
    Citation,
    ClassificationResult,
    ConfidenceLevel,
    ContentQualityIssue,
    ContentQualityReport,
    LicenceOrRestrictionRequirement,
    OriginEvidence,
    OriginEvidenceBundle,
    OriginRequest,
    OriginResult,
    QuotaExposure,
    RegulatoryWarning,
    TaricMeasureRisk,
    ValuationResult,
)


def test_taric_measure_risk_contract_groups_review_requirements() -> None:
    """TARIC risk contracts carry ADD/CVD, quota, licence, and citation details."""
    citation = Citation(
        source_type="taric_measure",
        title="Anti-dumping duty",
        citation="OJ L 2026/123",
        url_or_path="https://example.test/measure",
    )
    risk = TaricMeasureRisk(
        code="7213911000",
        measure_type_id=552,
        label="Anti-dumping duty",
        risk_category="add_cvd",
        severity="review_required",
        additional_code=AdditionalCodeRequirement(
            required=True,
            additional_code_type="A",
            additional_code="999",
            manufacturer_name="Example Steel Co.",
            evidence_status="needs_review",
            citation=citation,
        ),
        quota=QuotaExposure(exposed=False),
        licence_or_restriction=LicenceOrRestrictionRequirement(required=False),
        review_fields=["manufacturer", "additional_taric_code", "manual_signoff"],
        citations=[citation],
    )

    assert risk.additional_code is not None
    assert risk.additional_code.required is True
    assert risk.additional_code.manufacturer_name == "Example Steel Co."
    assert risk.review_fields == [
        "manufacturer",
        "additional_taric_code",
        "manual_signoff",
    ]
    assert risk.citations[0].citation == "OJ L 2026/123"


def test_citation_legal_weight_and_corpus_metadata_validate() -> None:
    """CA-P1-018: Citation model carries legal weight and corpus metadata."""

    citation = Citation(
        source_type="ucc_regulation",
        title="Union Customs Code Article 70",
        citation="Article 70",
        corpus_version="regulatory-2026-05-01",
        retrieved_at=datetime(2026, 5, 1, 12, 0),
        valid_from=date(2016, 5, 1),
    )

    assert citation.legal_weight == "binding_law"
    assert citation.corpus_version == "regulatory-2026-05-01"
    assert citation.retrieved_at == datetime(2026, 5, 1, 12, 0)
    assert citation.valid_from == date(2016, 5, 1)


def test_citation_source_type_maps_to_non_authority_weight() -> None:
    """CA-P1-018: Model similarity sources are explicitly tentative."""

    citation = Citation(
        source_type="model_similarity",
        title="Similarity match",
        citation="neighbor-1",
    )

    assert citation.legal_weight == "llm_inferred"


def test_regulatory_warning_converts_to_measure_risk_contract() -> None:
    """Legacy warnings expose a stable risk contract for new UI/export work."""
    warning = RegulatoryWarning(
        measure_type_id=122,
        label="Tariff-rate quota",
        risk_category="quota",
        severity="review_required",
        quota_order_number="09.1234",
        licence_required=True,
        document_code="L001",
        document_description="Import licence AGRIM",
        review_fields=["quota_claimed", "proof_or_licence_present", "manual_signoff"],
        regulation_oj_ref="OJ L 2026/456",
        metadata={
            "quota_balance": "100000.50",
            "quota_unit": "KGM",
            "regulation_id": "R2026/456",
        },
    )

    risk = warning.to_measure_risk()

    assert risk.risk_category == "quota"
    assert risk.regulation_id == "R2026/456"
    assert risk.quota is not None
    assert risk.quota.order_number == "09.1234"
    assert risk.quota.balance == Decimal("100000.50")
    assert risk.quota.unit == "KGM"
    assert risk.quota.licence_required is True
    assert risk.licence_or_restriction is not None
    assert risk.licence_or_restriction.requirement_type == "licence"
    assert risk.licence_or_restriction.document_code == "L001"
    assert risk.review_fields == [
        "quota_claimed",
        "proof_or_licence_present",
        "manual_signoff",
    ]
    assert risk.citations[0].citation == "OJ L 2026/456"


def test_add_cvd_warning_converts_additional_code_details() -> None:
    """ADD/CVD warning metadata populates manufacturer and additional-code review."""
    warning = RegulatoryWarning(
        measure_type_id=552,
        label="Anti-dumping duty",
        risk_category="add_cvd",
        severity="review_required",
        manufacturer_required=True,
        additional_code_required=True,
        additional_code="A999",
        regulation_oj_ref="OJ L 2026/123",
        metadata={
            "additional_code_type_id": "A",
            "additional_code_description": "Example Steel Co. Ltd",
            "manufacturer_name": "Example Steel Co. Ltd",
            "regulation_id": "R2026/123",
        },
    )

    risk = warning.to_measure_risk()

    assert risk.regulation_id == "R2026/123"
    assert risk.additional_code is not None
    assert risk.additional_code.additional_code_type == "A"
    assert risk.additional_code.additional_code == "A999"
    assert risk.additional_code.description == "Example Steel Co. Ltd"
    assert risk.additional_code.manufacturer_name == "Example Steel Co. Ltd"
    assert risk.additional_code.evidence_status == "needs_review"


def test_origin_evidence_bundle_contract_attaches_to_request_and_result() -> None:
    """Origin requests/results can carry proof, BOM, and coverage contracts."""
    evidence = OriginEvidenceBundle(
        proofs=[
            OriginEvidence(
                evidence_type="statement_on_origin",
                status="present",
                value="Statement on origin printed on invoice",
                document_reference="invoice.pdf p.1",
            )
        ],
        bom_components=[
            OriginEvidence(
                evidence_type="bom_component",
                status="missing",
                component_description="Fabric shell",
                hs_code="5407",
            )
        ],
        missing_evidence=["bom_components", "direct_transport"],
        review_required=True,
    )
    coverage = AgreementCoverageReport(
        agreement_slug="fixture_eu_example",
        status="partial",
        missing_categories=["direct_transport"],
        article_count=4,
        psr_rule_count=10,
        core_rule_count=3,
        content_manifest_version="fixture-v1",
    )

    request = OriginRequest(
        trade_direction="import",
        hs_code="620130",
        partner_country="GB",
        evidence=evidence,
    )
    result = OriginResult(
        hs_code="620130",
        agreement="fixture_eu_example",
        confidence=ConfidenceLevel.LOW,
        explanation="BOM and transport evidence still need review.",
        evidence=evidence,
        agreement_coverage=coverage,
    )

    assert request.evidence is not None
    assert request.evidence.review_required is True
    assert result.evidence is not None
    assert result.evidence.missing_evidence == ["bom_components", "direct_transport"]
    assert result.agreement_coverage is not None
    assert result.agreement_coverage.status == "partial"


def test_result_models_accept_shared_measure_risks() -> None:
    """Classification and valuation results share the same TARIC risk shape."""
    risk = TaricMeasureRisk(
        code="1701991000",
        measure_type_id=122,
        label="Tariff-rate quota",
        risk_category="quota",
        quota=QuotaExposure(
            exposed=True,
            order_number="09.1234",
            balance=Decimal("100000"),
            unit="KGM",
        ),
    )

    classification = ClassificationResult(
        taric_code="1701991000",
        taric_code_formatted="1701.99.10.00",
        description="Sugar",
        confidence=ConfidenceLevel.MEDIUM,
        reasoning="Quota exposure should be reviewed.",
        measure_risks=[risk],
    )
    valuation = ValuationResult(
        transaction_value=Decimal("1000"),
        currency="EUR",
        customs_value=Decimal("1000"),
        measure_risks=[risk],
    )

    assert classification.measure_risks[0].quota is not None
    assert classification.measure_risks[0].quota.order_number == "09.1234"
    assert valuation.measure_risks[0].risk_category == "quota"


def test_content_quality_report_counts_blocking_issues() -> None:
    """Content quality reports expose blocking issue counts for CI gates."""
    report = ContentQualityReport(
        source_family="taric_measures",
        corpus_version="fixture-v1",
        total_records=5,
        valid_records=3,
        invalid_records=1,
        warning_count=1,
        counts={"missing_oj": 1},
        issues=[
            ContentQualityIssue(
                severity="blocked",
                source_family="taric_measures",
                source_key="official_measures.json",
                code="7213911000",
                message="Missing duty expression",
            )
        ],
    )

    assert report.blocking_issue_count == 2
    assert report.counts["missing_oj"] == 1
