"""Deterministic golden benchmark contracts for customs scenarios."""

from __future__ import annotations

import asyncio
import json
from decimal import Decimal
from importlib import resources
from typing import TYPE_CHECKING, Literal, Self, TypeAlias

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

if TYPE_CHECKING:
    from pathlib import Path

BenchmarkDomain: TypeAlias = Literal["classification", "origin", "valuation", "risk", "audit"]
BenchmarkMode: TypeAlias = Literal["chat", "batch", "document"]
BenchmarkDocumentType: TypeAlias = Literal[
    "invoice",
    "packing_list",
    "bill_of_materials",
    "origin_proof",
    "transport",
    "technical_sheet",
    "certificate",
]
BenchmarkConfidence: TypeAlias = Literal["high", "medium", "low"]
OriginExpectationStatus: TypeAlias = Literal[
    "requires_more_info",
    "likely_qualifies",
    "likely_does_not_qualify",
    "non_preferential_only",
]
ValuationExpectationMethod: TypeAlias = Literal[
    "transaction_value",
    "identical_goods",
    "similar_goods",
    "deductive",
    "computed",
    "fallback_review",
]
ValuationAdjustmentType: TypeAlias = Literal[
    "included",
    "addition",
    "deduction",
    "excluded",
    "conversion",
    "fallback_trigger",
]
RiskExpectationCategory: TypeAlias = Literal[
    "add_cvd",
    "quota",
    "restriction",
    "licence",
    "proof",
    "origin_evidence",
    "valuation_adjustment",
    "manual_review",
    "other",
]
RiskExpectationSeverity: TypeAlias = Literal["info", "warning", "review_required", "blocked"]

DEFAULT_GOLDEN_BENCHMARK_RESOURCE = "data/benchmarks/golden_customs_v1.json"
_DOMAIN_ORDER: tuple[BenchmarkDomain, ...] = ("classification", "origin", "valuation", "risk", "audit")


class _BenchmarkModel(BaseModel):
    """Base model that keeps the benchmark schema closed and deterministic."""

    model_config = ConfigDict(extra="forbid")


class BenchmarkDocumentField(_BenchmarkModel):
    """Expected field extracted from a benchmark document.

    Args:
        key: Stable field key, such as ``invoice.incoterm`` or ``origin.proof_type``.
        value: Expected text value captured in the fixture document.
        source_ref: Human-readable document, page, table, or section reference.
        material: Whether the field affects a customs decision path.

    Returns:
        A validated document field expectation.

    Raises:
        pydantic.ValidationError: If required field metadata is missing.
    """

    key: str = Field(min_length=1)
    value: str = Field(min_length=1)
    source_ref: str = Field(min_length=1)
    material: bool = False


class BenchmarkDocument(_BenchmarkModel):
    """Representative document fixture used by a benchmark scenario.

    Args:
        document_id: Stable identifier within the scenario.
        document_type: Type of customs or commercial document represented.
        file_name: Logical fixture file name, not necessarily a committed binary.
        summary: Short non-sensitive description of the document.
        fields: Structured expected fields present in the document.

    Returns:
        A validated benchmark document fixture.

    Raises:
        pydantic.ValidationError: If the document has no fields or invalid metadata.
    """

    document_id: str = Field(min_length=1)
    document_type: BenchmarkDocumentType
    file_name: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    fields: list[BenchmarkDocumentField] = Field(default_factory=list, min_length=1)


class BenchmarkProductInput(_BenchmarkModel):
    """Normalized product and commercial context for a benchmark scenario.

    Args:
        description: Product description a user or document would provide.
        materials: Material or component facts relevant to classification/origin.
        intended_use: Use context relevant to classification or controls.
        origin_country: Country of origin or claimed origin.
        dispatch_country: Country from which goods are shipped.
        import_market: Destination customs market.
        invoice_value: Commercial invoice value.
        currency: ISO currency code for the invoice value.
        quantity: Commercial quantity.
        unit: Unit of measure.
        incoterm: Declared Incoterm.
        context_notes: Additional deterministic context for future harness runners.

    Returns:
        A validated product benchmark input.

    Raises:
        pydantic.ValidationError: If monetary, quantity, or country fields are invalid.
    """

    description: str = Field(min_length=1)
    materials: list[str] = Field(default_factory=list)
    intended_use: str = ""
    origin_country: str = Field(min_length=2, max_length=2)
    dispatch_country: str = Field(min_length=2, max_length=2)
    import_market: str = Field(min_length=2)
    invoice_value: Decimal = Field(gt=Decimal("0"))
    currency: str = Field(min_length=3, max_length=3)
    quantity: Decimal = Field(gt=Decimal("0"))
    unit: str = Field(min_length=1)
    incoterm: str = Field(min_length=3, max_length=3)
    context_notes: list[str] = Field(default_factory=list)

    @field_validator("origin_country", "dispatch_country", "currency", "incoterm")
    @classmethod
    def _uppercase_codes(cls, value: str) -> str:
        """Normalize short country, currency, and Incoterm codes.

        Args:
            value: User-provided code value.

        Returns:
            Uppercase code value.

        Raises:
            pydantic.ValidationError: If Pydantic rejects the field constraints.
        """

        return value.upper()


class ClassificationCandidateExpectation(_BenchmarkModel):
    """Expected classification candidate for a benchmark product.

    Args:
        rank: Stable candidate rank, starting at 1.
        code: Expected HS/CN/TARIC candidate code.
        description: Human-readable code description.
        confidence: Expected confidence bucket for deterministic evaluation.
        rationale: Short reason the candidate belongs in the expected set.

    Returns:
        A validated classification candidate expectation.

    Raises:
        pydantic.ValidationError: If the rank or code format is invalid.
    """

    rank: int = Field(ge=1)
    code: str
    description: str = Field(min_length=1)
    confidence: BenchmarkConfidence
    rationale: str = Field(min_length=1)

    @field_validator("code")
    @classmethod
    def _validate_code(cls, value: str) -> str:
        """Validate and normalize HS/CN/TARIC candidate codes.

        Args:
            value: Code supplied by the fixture.

        Returns:
            Digit-only code value.

        Raises:
            ValueError: If the code is not a 6, 8, or 10 digit customs code.
        """

        normalized = value.replace(".", "").strip()
        if not normalized.isdigit() or len(normalized) not in {6, 8, 10}:
            raise ValueError("classification candidate code must be 6, 8, or 10 digits")
        return normalized


class ClassificationExpectation(_BenchmarkModel):
    """Classification expectations for a benchmark scenario.

    Args:
        candidates: Ranked expected classification candidates.
        required_legal_notes: Legal notes or interpretive sources expected in an audit trail.
        ambiguity_drivers: Facts that should keep low-confidence cases explainable.

    Returns:
        A validated classification expectation.

    Raises:
        pydantic.ValidationError: If candidates have duplicate ranks or codes.
    """

    candidates: list[ClassificationCandidateExpectation] = Field(min_length=1)
    required_legal_notes: list[str] = Field(default_factory=list)
    ambiguity_drivers: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_unique_candidates(self) -> Self:
        """Ensure classification candidates are stable and unambiguous.

        Args:
            self: Candidate expectation being validated.

        Returns:
            The validated expectation.

        Raises:
            ValueError: If candidate ranks or codes are duplicated.
        """

        ranks = [candidate.rank for candidate in self.candidates]
        codes = [candidate.code for candidate in self.candidates]
        if len(ranks) != len(set(ranks)):
            raise ValueError("classification candidate ranks must be unique")
        if len(codes) != len(set(codes)):
            raise ValueError("classification candidate codes must be unique")
        if sorted(ranks) != list(range(1, len(ranks) + 1)):
            raise ValueError("classification candidate ranks must start at 1 and be contiguous")
        return self


class OriginOutcomeExpectation(_BenchmarkModel):
    """Preferential or non-preferential origin expectation.

    Args:
        status: Expected origin status for the scenario.
        agreement: Agreement, scheme, or non-preferential route expected.
        rule: Product-specific or statutory origin rule expected in output.
        required_documents: Documents needed to support the outcome.
        missing_evidence: Evidence gaps expected to trigger review.
        evidence_refs: Document references supporting the outcome.
        confidence: Expected confidence bucket.
        explanation: Short explanation of the expected path.

    Returns:
        A validated origin outcome expectation.

    Raises:
        pydantic.ValidationError: If the status or supporting fields are invalid.
    """

    status: OriginExpectationStatus
    agreement: str = Field(min_length=1)
    rule: str = Field(min_length=1)
    required_documents: list[str] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    confidence: BenchmarkConfidence
    explanation: str = Field(min_length=1)


class ValuationAdjustmentExpectation(_BenchmarkModel):
    """Expected valuation path step or adjustment.

    Args:
        adjustment_type: Kind of valuation step expected.
        label: User-facing step label.
        amount: Expected amount when deterministic and material.
        currency: Currency for the amount when supplied.
        reason: Why the adjustment is included in the benchmark.

    Returns:
        A validated valuation step expectation.

    Raises:
        pydantic.ValidationError: If amount or currency metadata is invalid.
    """

    adjustment_type: ValuationAdjustmentType
    label: str = Field(min_length=1)
    amount: Decimal | None = None
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    reason: str = Field(min_length=1)

    @field_validator("currency")
    @classmethod
    def _uppercase_currency(cls, value: str | None) -> str | None:
        """Normalize optional currency codes.

        Args:
            value: Currency code supplied for an adjustment.

        Returns:
            Uppercase currency code, or ``None`` when no amount is supplied.

        Raises:
            pydantic.ValidationError: If Pydantic rejects the field constraints.
        """

        return value.upper() if value is not None else None


class ValuationOutcomeExpectation(_BenchmarkModel):
    """Expected customs valuation method and path.

    Args:
        method: Expected UCC valuation method bucket.
        method_label: Human-readable method label expected in audit output.
        declared_incoterm: Incoterm driving the adjustment logic.
        customs_value_basis: Short explanation of the customs value basis.
        adjustments: Expected deterministic inclusions, additions, deductions, or review triggers.
        fallback_triggers: Conditions that should push the item away from Article 70.
        manual_review_required: Whether the valuation path should require human review.

    Returns:
        A validated valuation outcome expectation.

    Raises:
        pydantic.ValidationError: If method metadata or adjustments are invalid.
    """

    method: ValuationExpectationMethod
    method_label: str = Field(min_length=1)
    declared_incoterm: str = Field(min_length=3, max_length=3)
    customs_value_basis: str = Field(min_length=1)
    adjustments: list[ValuationAdjustmentExpectation] = Field(default_factory=list)
    fallback_triggers: list[str] = Field(default_factory=list)
    manual_review_required: bool = False

    @field_validator("declared_incoterm")
    @classmethod
    def _uppercase_incoterm(cls, value: str) -> str:
        """Normalize Incoterm codes.

        Args:
            value: Incoterm supplied by the fixture.

        Returns:
            Uppercase Incoterm code.

        Raises:
            pydantic.ValidationError: If Pydantic rejects the field constraints.
        """

        return value.upper()


class RiskFlagExpectation(_BenchmarkModel):
    """Expected customs risk or review flag.

    Args:
        category: Stable risk bucket.
        severity: Expected reviewer-facing severity.
        label: Human-readable risk label.
        required_review_fields: Review fields expected before approval.
        evidence_refs: Document references or source anchors supporting the flag.

    Returns:
        A validated risk flag expectation.

    Raises:
        pydantic.ValidationError: If risk metadata is invalid.
    """

    category: RiskExpectationCategory
    severity: RiskExpectationSeverity
    label: str = Field(min_length=1)
    required_review_fields: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)


class AuditOutputExpectation(_BenchmarkModel):
    """Expected audit output contract for a benchmark domain.

    Args:
        domain: Decision domain covered by this audit expectation.
        decision_id_prefix: Stable decision-id prefix expected from deterministic fixtures.
        required_lineage_fields: Lineage fields that must be present in output.
        required_evidence_refs: Evidence references expected in the audit trail.
        expected_output_fields: Output fields that future runners should compare.
        notes: Human-readable audit expectation notes.

    Returns:
        A validated audit output expectation.

    Raises:
        pydantic.ValidationError: If required audit fields are missing.
    """

    domain: BenchmarkDomain
    decision_id_prefix: str = Field(min_length=1)
    required_lineage_fields: list[str] = Field(default_factory=list, min_length=1)
    required_evidence_refs: list[str] = Field(default_factory=list)
    expected_output_fields: list[str] = Field(default_factory=list, min_length=1)
    notes: str = ""


class GoldenBenchmarkScenario(_BenchmarkModel):
    """One deterministic customs benchmark scenario.

    Args:
        scenario_id: Stable scenario identifier.
        title: Human-readable scenario title.
        mode: Primary product flow the scenario represents.
        tags: Searchable scenario tags.
        product: Product and commercial inputs.
        documents: Representative documents used by the scenario.
        expected_classification: Expected classification candidate set.
        expected_origin: Expected origin outcome.
        expected_valuation: Expected valuation path.
        expected_risk_flags: Expected regulatory, evidence, or valuation risk flags.
        audit_expectations: Expected audit output contracts.

    Returns:
        A validated benchmark scenario.

    Raises:
        pydantic.ValidationError: If the scenario contract is incomplete.
    """

    scenario_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    mode: BenchmarkMode
    tags: list[str] = Field(default_factory=list, min_length=1)
    product: BenchmarkProductInput
    documents: list[BenchmarkDocument] = Field(min_length=1)
    expected_classification: ClassificationExpectation
    expected_origin: OriginOutcomeExpectation
    expected_valuation: ValuationOutcomeExpectation
    expected_risk_flags: list[RiskFlagExpectation] = Field(default_factory=list, min_length=1)
    audit_expectations: list[AuditOutputExpectation] = Field(default_factory=list, min_length=1)

    @model_validator(mode="after")
    def _validate_audit_domains(self) -> Self:
        """Ensure each scenario carries audit expectations for core domains.

        Args:
            self: Scenario being validated.

        Returns:
            The validated scenario.

        Raises:
            ValueError: If classification, origin, or valuation audit expectations are missing.
        """

        audit_domains = {expectation.domain for expectation in self.audit_expectations}
        required_domains: set[BenchmarkDomain] = {"classification", "origin", "valuation"}
        missing_domains = required_domains - audit_domains
        if missing_domains:
            missing = ", ".join(sorted(missing_domains))
            raise ValueError(f"scenario audit expectations missing domains: {missing}")
        return self


class BenchmarkCoverageReport(_BenchmarkModel):
    """Summary of deterministic coverage provided by a benchmark set.

    Args:
        benchmark_id: Stable benchmark identifier.
        version: Benchmark fixture version.
        schema_version: Benchmark schema version.
        scenario_count: Number of scenarios in the set.
        domain_coverage: Decision domains covered by the set.
        classification_candidate_count: Total expected classification candidates.
        valuation_methods: Valuation methods represented by the set.
        risk_categories: Risk categories represented by the set.
        audit_domains: Audit domains represented by the set.
        tags: Scenario tags represented by the set.

    Returns:
        A validated benchmark coverage summary.

    Raises:
        pydantic.ValidationError: If summary metadata is invalid.
    """

    benchmark_id: str
    version: str
    schema_version: str
    scenario_count: int = Field(ge=0)
    domain_coverage: list[BenchmarkDomain] = Field(default_factory=list)
    classification_candidate_count: int = Field(ge=0)
    valuation_methods: list[ValuationExpectationMethod] = Field(default_factory=list)
    risk_categories: list[RiskExpectationCategory] = Field(default_factory=list)
    audit_domains: list[BenchmarkDomain] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)


class GoldenBenchmarkSet(_BenchmarkModel):
    """Versioned set of deterministic customs benchmark scenarios.

    Args:
        benchmark_id: Stable benchmark-set identifier.
        schema_version: Schema version for the benchmark contract.
        version: Content version for the scenario fixture.
        description: Human-readable benchmark purpose.
        scenarios: Deterministic scenario expectations.

    Returns:
        A validated golden benchmark set.

    Raises:
        pydantic.ValidationError: If scenario identifiers are duplicated or invalid.
    """

    benchmark_id: str = Field(min_length=1)
    schema_version: str = Field(min_length=1)
    version: str = Field(min_length=1)
    description: str = Field(min_length=1)
    scenarios: list[GoldenBenchmarkScenario] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_unique_scenarios(self) -> Self:
        """Ensure scenario IDs are unique within a benchmark version.

        Args:
            self: Benchmark set being validated.

        Returns:
            The validated benchmark set.

        Raises:
            ValueError: If duplicate scenario IDs are found.
        """

        scenario_ids = [scenario.scenario_id for scenario in self.scenarios]
        if len(scenario_ids) != len(set(scenario_ids)):
            raise ValueError("benchmark scenario IDs must be unique")
        return self


async def load_golden_benchmark_set(path: Path | None = None) -> GoldenBenchmarkSet:
    """Load and validate a deterministic golden benchmark set.

    Args:
        path: Optional filesystem path to a benchmark JSON file. When omitted,
            the package default ``golden_customs_v1`` fixture is loaded.

    Returns:
        Validated golden benchmark set.

    Raises:
        json.JSONDecodeError: If the benchmark JSON cannot be decoded.
        pydantic.ValidationError: If the decoded payload violates the schema.
    """

    text = await asyncio.to_thread(_read_benchmark_text, path)
    payload: object = json.loads(text)
    return GoldenBenchmarkSet.model_validate(payload)


def summarize_benchmark_set(benchmark: GoldenBenchmarkSet) -> BenchmarkCoverageReport:
    """Build a deterministic coverage summary for a benchmark set.

    Args:
        benchmark: Validated benchmark set.

    Returns:
        Coverage report with represented domains, valuation methods, risk categories, and tags.

    Raises:
        pydantic.ValidationError: If the generated summary violates the summary contract.
    """

    domain_coverage: set[BenchmarkDomain] = set()
    risk_categories: set[RiskExpectationCategory] = set()
    audit_domains: set[BenchmarkDomain] = set()
    valuation_methods: set[ValuationExpectationMethod] = set()
    tags: set[str] = set()
    classification_candidate_count = 0

    for scenario in benchmark.scenarios:
        domain_coverage.update(_scenario_domains(scenario))
        classification_candidate_count += len(scenario.expected_classification.candidates)
        valuation_methods.add(scenario.expected_valuation.method)
        tags.update(scenario.tags)
        risk_categories.update(risk.category for risk in scenario.expected_risk_flags)
        audit_domains.update(expectation.domain for expectation in scenario.audit_expectations)

    return BenchmarkCoverageReport(
        benchmark_id=benchmark.benchmark_id,
        version=benchmark.version,
        schema_version=benchmark.schema_version,
        scenario_count=len(benchmark.scenarios),
        domain_coverage=[domain for domain in _DOMAIN_ORDER if domain in domain_coverage],
        classification_candidate_count=classification_candidate_count,
        valuation_methods=sorted(valuation_methods),
        risk_categories=sorted(risk_categories),
        audit_domains=[domain for domain in _DOMAIN_ORDER if domain in audit_domains],
        tags=sorted(tags),
    )


def select_benchmark_scenarios(
    benchmark: GoldenBenchmarkSet,
    *,
    tags: set[str] | None = None,
    domains: set[BenchmarkDomain] | None = None,
) -> list[GoldenBenchmarkScenario]:
    """Select scenarios matching deterministic tag and domain filters.

    Args:
        benchmark: Validated benchmark set to search.
        tags: Optional tag set. A scenario matches when it has at least one tag.
        domains: Optional domain set. A scenario matches when it covers every requested domain.

    Returns:
        Scenarios matching the requested filters, preserving fixture order.

    Raises:
        None.
    """

    selected: list[GoldenBenchmarkScenario] = []
    for scenario in benchmark.scenarios:
        if tags is not None and not set(scenario.tags).intersection(tags):
            continue
        if domains is not None and not domains.issubset(_scenario_domains(scenario)):
            continue
        selected.append(scenario)
    return selected


def _read_benchmark_text(path: Path | None) -> str:
    if path is not None:
        return path.read_text(encoding="utf-8")
    resource = resources.files("customs_assistant").joinpath(DEFAULT_GOLDEN_BENCHMARK_RESOURCE)
    return resource.read_text(encoding="utf-8")


def _scenario_domains(scenario: GoldenBenchmarkScenario) -> set[BenchmarkDomain]:
    domains: set[BenchmarkDomain] = {"classification", "origin", "valuation"}
    if scenario.expected_risk_flags:
        domains.add("risk")
    if scenario.audit_expectations:
        domains.add("audit")
    return domains
