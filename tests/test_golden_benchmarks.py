"""Tests for the deterministic golden customs benchmark suite."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from customs_assistant.core.benchmarks import (
    ClassificationCandidateExpectation,
    ClassificationExpectation,
    GoldenBenchmarkSet,
    load_golden_benchmark_set,
    select_benchmark_scenarios,
    summarize_benchmark_set,
)

FIXTURE_PATH = Path("src/customs_assistant/data/benchmarks/golden_customs_v1.json")


def test_default_golden_benchmark_loads_and_summarizes() -> None:
    """The packaged benchmark fixture loads through the async harness."""

    benchmark = asyncio.run(load_golden_benchmark_set())
    report = summarize_benchmark_set(benchmark)

    assert benchmark.benchmark_id == "golden-customs-v1"
    assert benchmark.schema_version == "1.0"
    assert report.scenario_count == 4
    assert report.domain_coverage == [
        "classification",
        "origin",
        "valuation",
        "risk",
        "audit",
    ]
    assert report.classification_candidate_count == 8
    assert report.valuation_methods == ["transaction_value"]
    assert {
        "add_cvd",
        "licence",
        "origin_evidence",
        "proof",
        "quota",
        "valuation_adjustment",
    } <= set(report.risk_categories)


def test_golden_fixture_schema_covers_expected_contracts() -> None:
    """The JSON fixture has stable IDs and complete cross-domain expectations."""

    benchmark = GoldenBenchmarkSet.model_validate_json(FIXTURE_PATH.read_text(encoding="utf-8"))
    scenario_ids = [scenario.scenario_id for scenario in benchmark.scenarios]

    assert len(scenario_ids) == len(set(scenario_ids))
    assert scenario_ids == [
        "steel-rebar-china-add-cvd",
        "cotton-shirt-eu-uk-origin",
        "battery-pack-korea-fob",
        "frozen-beef-brazil-quota-proof",
    ]

    for scenario in benchmark.scenarios:
        assert scenario.product.invoice_value > Decimal("0")
        assert scenario.documents
        assert all(document.fields for document in scenario.documents)
        assert all(
            candidate.code.isdigit() and len(candidate.code) == 10
            for candidate in scenario.expected_classification.candidates
        )
        assert scenario.expected_origin.evidence_refs
        assert scenario.expected_valuation.adjustments
        assert scenario.expected_risk_flags
        assert {expectation.domain for expectation in scenario.audit_expectations} >= {
            "classification",
            "origin",
            "valuation",
        }


def test_benchmark_scenario_selector_filters_by_tag_and_domain() -> None:
    """The harness can select deterministic subsets for future benchmark runners."""

    benchmark = GoldenBenchmarkSet.model_validate_json(FIXTURE_PATH.read_text(encoding="utf-8"))

    origin_scenarios = select_benchmark_scenarios(
        benchmark,
        tags={"preferential-origin"},
        domains={"origin", "audit"},
    )
    risk_and_valuation_scenarios = select_benchmark_scenarios(
        benchmark,
        domains={"risk", "valuation"},
    )

    assert [scenario.scenario_id for scenario in origin_scenarios] == [
        "cotton-shirt-eu-uk-origin",
    ]
    assert len(risk_and_valuation_scenarios) == 4


def test_benchmark_contract_rejects_invalid_codes_and_duplicate_ranks() -> None:
    """Schema validation catches unstable classification expectations."""

    with pytest.raises(ValidationError, match="6, 8, or 10 digits"):
        ClassificationCandidateExpectation(
            rank=1,
            code="7214",
            description="Invalid short code",
            confidence="low",
            rationale="Benchmark candidates must be stable customs codes.",
        )

    candidate = ClassificationCandidateExpectation(
        rank=1,
        code="7214200000",
        description="Bars and rods of iron or non-alloy steel",
        confidence="medium",
        rationale="Primary candidate.",
    )
    duplicate_rank = ClassificationCandidateExpectation(
        rank=1,
        code="7214993900",
        description="Other bars and rods of iron or non-alloy steel",
        confidence="low",
        rationale="Fallback candidate.",
    )

    with pytest.raises(ValidationError, match="ranks must be unique"):
        ClassificationExpectation(candidates=[candidate, duplicate_rank])
