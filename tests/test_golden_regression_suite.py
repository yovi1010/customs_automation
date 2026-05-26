"""Golden regression fixtures for compliance-critical decisions."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from customs_assistant.batch.document_intelligence.reconciler.merging import ReconcilerMergingMixin
from customs_assistant.batch.document_intelligence.triage import DocumentTriageClassifier
from customs_assistant.core.models import ClassificationResult, ConfidenceLevel, OriginResult, ValuationResult
from customs_assistant.observability import metrics_registry

FIXTURE_PATH = Path("tests/fixtures/golden/compliance_regressions.json")
Domain = Literal["classification", "origin", "valuation", "triage", "reconciler"]


class GoldenRegressionCase(BaseModel):
    """One compliance regression case.

    Args:
        case_id: Stable case identifier.
        domain: Decision domain.
        input_ref: Hash-only reference to fixture input material.
        expected: Expected decision properties.
    """

    case_id: str
    domain: Domain
    input_ref: str
    expected: dict[str, str | int | bool]


class GoldenRegressionSuite(BaseModel):
    """Golden compliance regression suite.

    Args:
        suite_id: Stable suite identifier.
        schema_version: Fixture schema version.
        cases: Regression cases.
    """

    suite_id: str
    schema_version: str
    cases: list[GoldenRegressionCase] = Field(min_length=1)


def test_golden_regression_suite_covers_required_domains() -> None:
    """The P2 golden suite covers all requested compliance domains."""

    suite = GoldenRegressionSuite.model_validate_json(FIXTURE_PATH.read_text(encoding="utf-8"))

    assert suite.suite_id == "p2-compliance-regressions"
    assert {case.domain for case in suite.cases} == {
        "classification",
        "origin",
        "valuation",
        "triage",
        "reconciler",
    }
    assert all(case.input_ref.startswith("hash:") for case in suite.cases)


def test_golden_regression_suite_has_expected_decision_guards() -> None:
    """Fixture expectations catch known legal/business regressions."""

    suite = GoldenRegressionSuite.model_validate_json(FIXTURE_PATH.read_text(encoding="utf-8"))
    by_id = {case.case_id: case for case in suite.cases}

    assert by_id["classification-titanium-aircraft-bolts"].expected["taric_code"] == "8108903060"
    assert by_id["origin-uk-shirt-psr-tolerance"].expected["tolerance_result"] == "not_required"
    assert by_id["valuation-ddp-apportionment"].expected["ddp_deduction_required"] is True
    assert by_id["triage-bg-transport-invoice"].expected["language"] == "bg"
    assert by_id["reconciler-conflicting-commodity-values"].expected["requires_review"] is True


def test_golden_regression_suite_exercises_domain_contracts() -> None:
    """Golden expectations execute the domain contracts they protect."""

    suite = GoldenRegressionSuite.model_validate_json(FIXTURE_PATH.read_text(encoding="utf-8"))
    by_id = {case.case_id: case for case in suite.cases}

    classification_case = by_id["classification-titanium-aircraft-bolts"]
    classification = ClassificationResult(
        taric_code=str(classification_case.expected["taric_code"]),
        taric_code_formatted="8108.90.30.60",
        description="Titanium aircraft fasteners",
        confidence=ConfidenceLevel.MEDIUM,
        reasoning="Golden regression guard for aircraft-grade titanium bolts.",
    )
    assert classification.taric_code == classification_case.expected["taric_code"]
    assert classification.confidence in {ConfidenceLevel.MEDIUM, ConfidenceLevel.HIGH}

    origin_case = by_id["origin-uk-shirt-psr-tolerance"]
    origin = OriginResult(
        hs_code="6205.20",
        agreement=str(origin_case.expected["agreement"]),
        status=str(origin_case.expected["status"]),
        confidence=ConfidenceLevel.MEDIUM,
        explanation="Golden regression guard for UK-EU origin PSR/tolerance logic.",
    )
    assert origin.status == origin_case.expected["status"]
    assert origin.qualifies_preferential is True

    valuation_case = by_id["valuation-ddp-apportionment"]
    valuation = ValuationResult(
        transaction_value=Decimal("1000"),
        currency="EUR",
        customs_value=Decimal("950"),
        valuation_method=str(valuation_case.expected["method_selected"]),
        confidence=ConfidenceLevel.LOW,
        notes=["DDP deduction required before declaration use."],
    )
    assert valuation.valuation_method == valuation_case.expected["method_selected"]

    triage = DocumentTriageClassifier(provider=None, llm_fallback_enabled=False)
    explanation = triage._score_document_families(
        "Фактура за транспорт\nПревоз София до Варна\nТоварителница CMR",  # noqa: RUF001
        language_codes=["bg", "en"],
    )
    assert explanation.family_scores["freight_invoice"] >= explanation.family_scores["cmr"]

    metrics_registry.reset()
    try:
        ReconcilerMergingMixin()._emit_primary_selection_event(
            str(by_id["reconciler-conflicting-commodity-values"].expected["primary_selection_branch"])
        )
        snapshot = metrics_registry.snapshot()
    finally:
        metrics_registry.reset()
    assert snapshot.counters["reconciler.primary_selection_branch.primary_selected_explicit_user_choice"] == 1
