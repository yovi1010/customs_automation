"""Tests for batch TARIC enrichment provider injection and group status flow."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from customs_assistant.batch import decision_pipeline as pipeline_module
from customs_assistant.batch.decision_pipeline import BatchDecisionPipeline
from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationCandidate,
    DeclarationClassificationCandidateSource,
    DeclarationClassificationWorkbench,
    DocumentCodeCandidateExpansion,
    approve_declaration_classification,
    classify_declaration_line,
)
from customs_assistant.batch.declaration_group_classification import (
    DeclarationGroupTaricDownstreamStatus,
    build_group_taric_enrichment_statuses,
)
from customs_assistant.batch.declaration_line_grouping import (
    DeclarationClassificationCandidateGroup,
    group_declaration_lines_for_review,
)
from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine, normalize_declaration_lines
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactCategory,
    TechnicalAnalysisRow,
)
from customs_assistant.batch.duty_treatment import EU_TR_CUSTOMS_UNION_ATR
from customs_assistant.batch.models import BatchJob
from customs_assistant.batch.taric_enrichment import (
    DeclarationTaricEnrichment,
    DeclarationTaricLineContext,
    enrich_approved_declaration_taric_lines,
    enrich_declaration_taric_line,
)
from customs_assistant.core.duty_service import (
    DutyResult,
    TaricDutyLookupOutcome,
    TaricDutyMeasure,
    TaricDutyService,
)
from customs_assistant.core.models import (
    ClassificationResult,
    ConfidenceLevel,
    EvidenceProvenance,
    TaricMeasureRisk,
    ValuationResult,
)
from customs_assistant.core.regulatory_context import TaricRegulatoryContext
from tests.batch_set1_helpers import (
    FakeClassifier,
    hostalen_classification_result,
    hostalen_document_bundle,
)


class FakeExpansionProvider:
    """Document-code expansion fake used instead of live TARIC."""

    async def expand(
        self,
        code: str,
        *,
        language: str | None = None,
        reference_date: date | None = None,
    ) -> list[DocumentCodeCandidateExpansion]:
        """Expand only the synthetic SET_1 8-digit CN code."""

        _ = language, reference_date
        if code != "39012090":
            return []
        return [
            DocumentCodeCandidateExpansion(
                source_code=code,
                taric_code="3901209000",
                description="Synthetic polyethylene, specific gravity >= 0.94",
                source_document="Bill_of_Landing.pdf",
                confidence=0.9,
            )
        ]


class HistoricalPhosphoricExpansionProvider:
    """Synthetic dated corpus containing the SET_8 historical TARIC child."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, date | None]] = []

    async def expand(
        self,
        code: str,
        *,
        language: str | None = None,
        reference_date: date | None = None,
    ) -> list[DocumentCodeCandidateExpansion]:
        """Resolve the historical child only for its legal effective date."""

        _ = language, reference_date
        self.calls.append((code, reference_date))
        if code != "28092000" or reference_date != date(2020, 10, 2):
            return []
        return [
            DocumentCodeCandidateExpansion(
                source_code=code,
                taric_code="2809200010",
                description="Synthetic historical phosphoric acid TARIC child",
                source_document="commercial_invoice.pdf",
                confidence=0.95,
            )
        ]


class CurrentOnlyExpansionProvider:
    """Synthetic current-only corpus that cannot answer historical lookups."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, date | None]] = []

    async def expand(
        self,
        code: str,
        *,
        language: str | None = None,
        reference_date: date | None = None,
    ) -> list[DocumentCodeCandidateExpansion]:
        """Record the dated lookup and return no historical candidates."""

        _ = language, reference_date
        self.calls.append((code, reference_date))
        return []


class FakeTaricRiskProvider:
    """Fake TARIC provider that records calls and returns synthetic duty data."""

    def __init__(self, *, measure_risks: list[TaricMeasureRisk] | None = None) -> None:
        self.calls: list[tuple[str, str]] = []
        self.reference_dates: list[date | str | None] = []
        self.measure_risks = measure_risks or []

    async def get_duty_rate_with_warnings(
        self,
        taric_code: str,
        origin_country: str,
        *,
        reference_date: date | str | None = None,
    ) -> DutyResult:
        """Return synthetic TARIC duty and measure risks."""

        self.calls.append((taric_code, origin_country))
        self.reference_dates.append(reference_date)
        return DutyResult(rate=6.5, measure_risks=list(self.measure_risks))


class CustomsUnionTaricProvider:
    """Synthetic official A.TR customs-union measure for duty resolution."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def get_duty_rate_with_warnings(
        self,
        taric_code: str,
        origin_country: str,
        *,
        reference_date: date | str | None = None,
    ) -> DutyResult:
        """Return a dated zero-rate customs-union measure for Türkiye."""

        self.calls.append((taric_code, origin_country))
        assert reference_date == date(2024, 2, 9)
        measure = TaricDutyMeasure(
            measure_type_id=106,
            description="Customs Union Duty",
            duty_rate=0.0,
            regulation_id="D0142/96",
            valid_from="2024-01-01",
        )
        return DutyResult(
            rate=0.0,
            selected_measure=measure,
            lookup_outcome=TaricDutyLookupOutcome.SUCCESSFUL_DETERMINATION,
            source="synthetic_taric_fixture",
            source_version="2024-02-09",
        )


class Set8ConditionalTaricProvider:
    """Synthetic SET_8 measure set with base duty and conditional suspension."""

    async def get_duty_rate_with_warnings(
        self,
        taric_code: str,
        origin_country: str,
        *,
        reference_date: date | str | None = None,
    ) -> DutyResult:
        assert (taric_code, origin_country, reference_date) == (
            "2809200010",
            "CN",
            date(2020, 10, 2),
        )
        base = TaricDutyMeasure(
            measure_type_id=103,
            description="Third country duty",
            duty_rate=5.5,
            valid_from="2020-01-01",
        )
        suspension = TaricDutyMeasure(
            measure_type_id=112,
            description="Autonomous tariff suspension for phosphoric acid",
            duty_rate=0.0,
            valid_from="2020-01-01",
            footnotes=("Phosphoric acid containing not less than 85% by weight",),
            conditions=("product_scope_confirmed",),
        )
        evaluation = TaricDutyService().evaluate_duty_measures(
            [base, suspension],
            origin_country=origin_country,
            reference_date=reference_date,
        )
        return DutyResult(
            rate=None,
            base_rate=evaluation.base_rate,
            effective_rate=None,
            measure_evaluation=evaluation,
            reviewer_questions=list(evaluation.reviewer_questions),
            lookup_outcome=evaluation.lookup_outcome,
            measure_risks=[
                TaricMeasureRisk(
                    code=taric_code,
                    measure_type_id=112,
                    label="Autonomous tariff suspension",
                    risk_category="suspension",
                    severity="review_required",
                )
            ],
            source="synthetic_taric_fixture",
            source_version="set8-2020-10-02",
            source_retrieved_at=datetime(2020, 10, 2, 12, tzinfo=UTC),
        )


class FailingTaricRiskProvider:
    """Fake TARIC provider that simulates provider failure."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.reference_dates: list[date | str | None] = []

    async def get_duty_rate_with_warnings(
        self,
        taric_code: str,
        origin_country: str,
        *,
        reference_date: date | str | None = None,
    ) -> DutyResult:
        """Raise after recording the attempted synthetic lookup."""

        self.calls.append((taric_code, origin_country))
        self.reference_dates.append(reference_date)
        raise OSError("synthetic TARIC provider unavailable")


class DateRequiredTaricRiskProvider:
    """Provider fake that requires an explicit historical effective date."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, date | str | None]] = []

    async def get_duty_rate_with_warnings(
        self,
        taric_code: str,
        origin_country: str,
        *,
        reference_date: date | str | None = None,
    ) -> DutyResult:
        """Record the date-bearing request and return a synthetic result."""

        if reference_date is None:
            raise AssertionError("historical TARIC lookup requires reference_date")
        self.calls.append((taric_code, origin_country, reference_date))
        return DutyResult(rate=0.0)


class OverrideDateTaricDutyService(TaricDutyService):
    """TaricDutyService override fake used to verify date propagation."""

    def __init__(self) -> None:
        super().__init__()
        self.reference_dates: list[date | str | None] = []

    async def get_duty_rate(
        self,
        taric_code: str,
        origin_country: str,
        reference_date: date | str | None = None,
    ) -> float | None:
        """Record the effective date on the legacy override branch."""

        _ = taric_code, origin_country
        self.reference_dates.append(reference_date)
        return 5.5

    async def _fetch_regulatory_warnings(
        self,
        taric_code: str,
        origin_country: str,
        language: str | None = None,
        reference_date: date | str | None = None,
    ) -> list[object]:
        _ = taric_code, origin_country, language, reference_date
        return []

    async def _fetch_duty_expression(
        self,
        taric_code: str,
        origin_country: str,
        reference_date: date | str | None = None,
    ) -> None:
        _ = taric_code, origin_country, reference_date
        return None


class FakeValuationProvider:
    """Declaration valuation fake used instead of live duty/FX services."""

    async def calculate(self, valuation_input: object, item_info: object) -> ValuationResult:
        """Return a deterministic Method A valuation result."""

        _ = item_info
        customs_value = Decimal(str(valuation_input.base_price))
        return ValuationResult(
            transaction_value=customs_value,
            currency=str(valuation_input.currency),
            customs_value=customs_value,
            valuation_method="Method A - Transaction Value",
            confidence=ConfidenceLevel.HIGH,
            finality="final",
            duty_rate=Decimal("0"),
            duty_amount=Decimal("0"),
            total_landed_cost=customs_value,
        )


class NoDutyValuationProvider:
    """Valuation fake that returns customs value but no duty rate."""

    async def calculate(self, valuation_input: object, item_info: object) -> ValuationResult:
        """Return a deterministic valuation result with unresolved duty."""

        _ = item_info
        customs_value = Decimal(str(valuation_input.base_price))
        return ValuationResult(
            transaction_value=customs_value,
            currency=str(valuation_input.currency),
            customs_value=customs_value,
            valuation_method="Method A - Transaction Value",
            confidence=ConfidenceLevel.HIGH,
            finality="final",
            duty_rate=None,
            duty_amount=None,
            total_landed_cost=customs_value,
        )


@pytest.mark.asyncio
async def test_taric_enrichment_forwards_effective_date_to_provider() -> None:
    """The effective date in line context must reach the outgoing provider call."""

    provider = DateRequiredTaricRiskProvider()
    effective_date = date(2020, 10, 2)

    enrichment = await enrich_declaration_taric_line(
        DeclarationTaricLineContext(
            line_id="set8-phosphoric-acid",
            taric_code="2809200010",
            origin_country="CN",
            reference_date=effective_date,
            destination_country="BG",
            customs_procedure="4000",
            preference="none",
        ),
        duty_service=provider,
    )

    assert provider.calls == [("2809200010", "CN", effective_date)]
    assert enrichment.mfn_duty_rate == 0.0
    assert enrichment.regulatory_context.audit_key == "2020-10-02/CN/BG/4000/none"


@pytest.mark.asyncio
async def test_taric_discovery_runs_before_applicability_is_complete() -> None:
    """Missing procedure blocks the rate, not dated measure discovery."""

    provider = DateRequiredTaricRiskProvider()
    enrichment = await enrich_declaration_taric_line(
        DeclarationTaricLineContext(
            line_id="set8-missing-procedure",
            taric_code="2809200010",
            origin_country="CN",
            reference_date=date(2020, 10, 2),
            destination_country="BG",
            preference="none",
        ),
        duty_service=provider,
    )

    assert provider.calls == [("2809200010", "CN", date(2020, 10, 2))]
    assert enrichment.discovery_status == "checked"
    assert enrichment.applicability_status == "needs_review"
    assert enrichment.status == "not_checked"
    assert enrichment.mfn_duty_rate is None
    assert enrichment.blocking_action_count == 1
    assert "customs procedure" in enrichment.failure_reason


@pytest.mark.asyncio
async def test_grouped_lines_cache_historical_measure_discovery_once() -> None:
    """Identical grouped rows reuse one code/date/origin/destination discovery call."""

    line, approved = await _approved_line_and_workbench()
    second_line = line.model_copy(
        update={
            "line_id": "decl-line-second",
            "source_line_id": "goods-second",
            "quantity": 2,
            "value": "200.00",
        },
        deep=True,
    )
    second_workbench = approved.model_copy(
        update={
            "line_id": second_line.line_id,
            "source_line_id": second_line.source_line_id,
        },
        deep=True,
    )
    provider = FakeTaricRiskProvider()

    enrichments = await enrich_approved_declaration_taric_lines(
        [line, second_line],
        [approved, second_workbench],
        duty_service=provider,
        reference_date=date(2020, 10, 2),
        destination_country="BG",
        customs_procedure="4000",
        preference="none",
    )

    assert provider.calls == [("3901209000", "DE")]
    assert len(enrichments) == 2
    assert all(enrichment.discovery_status == "checked" for enrichment in enrichments)
    assert all(enrichment.applicability_status == "resolved" for enrichment in enrichments)


@pytest.mark.asyncio
async def test_set8_coa_supports_suspension_threshold_but_requires_reviewer() -> None:
    """85.19% COA evidence exposes the 0% candidate without finalizing it."""

    enrichment = await enrich_declaration_taric_line(
        DeclarationTaricLineContext(
            line_id="set8-phosphoric-row-1",
            taric_code="2809200010",
            origin_country="CN",
            reference_date=date(2020, 10, 2),
            destination_country="BG",
            customs_procedure="4000",
            preference="none",
            description="Phosphoric acid 85% technical grade",
            technical_analysis_rows=[
                TechnicalAnalysisRow(
                    product_description="Phosphoric acid 85% technical grade",
                    analyte="Acid content",
                    result="85.19",
                    unit="%",
                    lot_batch_number="PA-2020-10-02",
                    source_provenance=[
                        EvidenceProvenance(
                            source_document="certificate_of_analysis.pdf",
                            source_type="certificate_of_analysis",
                            field_path="technical.analysis_rows[1]",
                            page_number=1,
                            table_id="coa-results",
                            row_number=1,
                        )
                    ],
                )
            ],
        ),
        duty_service=Set8ConditionalTaricProvider(),
    )

    assert enrichment.discovery_status == "checked"
    assert enrichment.applicability_status == "needs_review"
    assert enrichment.status == "not_checked"
    assert enrichment.base_duty_rate == 5.5
    assert enrichment.conditional_duty_rates == [0.0]
    assert enrichment.effective_duty_rate is None
    assert enrichment.mfn_duty_rate is None
    assert enrichment.component_statuses.primary_measure_discovery.status == "checked"
    assert enrichment.component_statuses.measure_conditions.status == "conditional"
    assert enrichment.component_statuses.duty_expression.status == "not_checked"
    assert enrichment.component_statuses.ntm.status == "conditional"
    assert enrichment.component_statuses.calculation.status == "not_checked"
    assert enrichment.component_statuses.primary_measure_discovery.source == "synthetic_taric_fixture"
    assert enrichment.component_statuses.primary_measure_discovery.source_version == "set8-2020-10-02"
    assert enrichment.component_statuses.primary_measure_discovery.source_retrieved_at is not None
    assert len(enrichment.condition_evidence) == 1
    evidence = enrichment.condition_evidence[0]
    assert evidence.status == "needs_review"
    assert evidence.matched_attributes == ["product_identity", "concentration"]
    assert evidence.source_references[0].source_document == "certificate_of_analysis.pdf"
    assert "reviewer must confirm" in evidence.reason


def test_legacy_checked_enrichment_without_context_is_downgraded() -> None:
    """Persisted legacy success records cannot remain checked without legal context."""

    enrichment = DeclarationTaricEnrichment(
        line_id="legacy-line",
        taric_code="2809200010",
        origin_country="CN",
    )

    assert enrichment.status == "not_checked"
    assert enrichment.blocking_action_count == 1
    assert "persisted audit record" in enrichment.failure_reason


@pytest.mark.asyncio
async def test_taric_duty_service_override_receives_reference_date() -> None:
    """Custom duty-rate overrides must not silently fall back to current date."""

    service = OverrideDateTaricDutyService()
    effective_date = date(2020, 10, 2)

    result = await service.get_duty_rate_with_warnings(
        "2809200010",
        "CN",
        reference_date=effective_date,
    )

    assert service.reference_dates == [effective_date]
    assert result.rate == 5.5


@pytest.mark.asyncio
async def test_historical_phosphoric_code_uses_dated_declarable_child() -> None:
    """SET_8 date/CN context must promote historical TARIC child 2809200010."""

    provider = HistoricalPhosphoricExpansionProvider()
    effective_date = date(2020, 10, 2)
    line = NormalizedDeclarationLine(
        line_id="set8-phosphoric-acid",
        source_line_id="set8-invoice-line-1",
        description="Phosphoric acid",
        hs_code="28092000",
        origin_country="CN",
    )
    result = ClassificationResult(
        taric_code="2809200000",
        taric_code_formatted="2809.20.00.00",
        description="Generic phosphoric acid candidate",
        confidence=ConfidenceLevel.HIGH,
        confidence_reasoning="Synthetic generic model result.",
        reasoning="The product is phosphoric acid under heading 2809.",
    )

    workbench = await classify_declaration_line(
        line,
        classifier=FakeClassifier(result),
        document_code_expansion_provider=provider,
        regulatory_context=TaricRegulatoryContext(
            effective_date=effective_date,
            origin_country="CN",
            destination_country="BG",
            customs_procedure="4000",
            preference="none",
        ),
    )

    assert provider.calls == [("28092000", effective_date)]
    assert next(candidate.taric_code for candidate in workbench.candidates if candidate.selected) == (
        "2809200010"
    )
    assert workbench.regulatory_context.audit_key == "2020-10-02/CN/BG/4000/none"
    assert "historical_nomenclature_not_checked" not in {
        action.action_id for action in workbench.review_actions
    }


@pytest.mark.asyncio
async def test_current_only_corpus_blocks_historical_generic_candidate() -> None:
    """A current-only corpus must not silently approve a historical generic code."""

    provider = CurrentOnlyExpansionProvider()
    effective_date = date(2020, 10, 2)
    line = NormalizedDeclarationLine(
        line_id="set8-current-only-corpus",
        source_line_id="set8-invoice-line-1",
        description="Phosphoric acid",
        hs_code="28092000",
        origin_country="CN",
    )
    result = ClassificationResult(
        taric_code="2809200000",
        taric_code_formatted="2809.20.00.00",
        description="Current generic candidate",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Generic heading-level result from a current-only corpus.",
    )

    workbench = await classify_declaration_line(
        line,
        classifier=FakeClassifier(result),
        document_code_expansion_provider=provider,
        regulatory_context=TaricRegulatoryContext(
            effective_date=effective_date,
            origin_country="CN",
            destination_country="BG",
            customs_procedure="4000",
            preference="none",
        ),
    )

    assert provider.calls == [("28092000", effective_date)]
    action = next(
        action
        for action in workbench.review_actions
        if action.action_id == "historical_nomenclature_not_checked"
    )
    assert action.blocking is True
    assert workbench.can_advance_to_taric_enrichment is False


@pytest.mark.asyncio
async def test_fake_provider_enriches_approved_line_context() -> None:
    """Approved declaration classification lines call the injected TARIC provider."""

    line, approved = await _approved_line_and_workbench()
    provider = FakeTaricRiskProvider()

    enrichments = await enrich_approved_declaration_taric_lines(
        [line],
        [approved],
        duty_service=provider,
        reference_date="2024-02-09",
        destination_country="BG",
        customs_procedure="4000",
        preference="none",
    )

    assert provider.calls == [("3901209000", "DE")]
    assert len(enrichments) == 1
    assert enrichments[0].line_id == line.line_id
    assert enrichments[0].taric_code == "3901209000"
    assert enrichments[0].origin_country == "DE"
    assert enrichments[0].mfn_duty_rate == 6.5
    assert "MFN duty 6.5%" in enrichments[0].regulatory_summary


@pytest.mark.asyncio
async def test_unapproved_classification_is_skipped_without_provider_call() -> None:
    """Pending or blocked classification workbenches are explicit not-checked paths."""

    line, pending = await _pending_line_and_workbench()
    provider = FakeTaricRiskProvider()

    enrichments = await enrich_approved_declaration_taric_lines(
        [line],
        [pending],
        duty_service=provider,
    )
    groups = group_declaration_lines_for_review([line], [pending])
    statuses = build_group_taric_enrichment_statuses(groups, enrichments)

    assert provider.calls == []
    assert enrichments == []
    assert statuses[0].status is DeclarationGroupTaricDownstreamStatus.NOT_CHECKED
    assert statuses[0].missing_line_ids == [line.line_id]


@pytest.mark.asyncio
async def test_provisional_enrichment_runs_for_pending_selected_candidate() -> None:
    """Pending classification can be enriched as review-only TARIC state."""

    line, pending = await _pending_line_and_workbench()
    provider = FakeTaricRiskProvider()

    enrichments = await enrich_approved_declaration_taric_lines(
        [line],
        [pending],
        duty_service=provider,
        reference_date="2024-02-09",
        destination_country="BG",
        customs_procedure="4000",
        preference="none",
        include_provisional=True,
    )
    groups = group_declaration_lines_for_review([line], [pending])
    statuses = build_group_taric_enrichment_statuses(groups, enrichments)

    assert provider.calls == [("3901209000", "DE")]
    assert len(enrichments) == 1
    assert enrichments[0].status == "provisional_not_approved"
    assert enrichments[0].review_actions[0].category == "taric_enrichment_provisional"
    assert enrichments[0].review_actions[0].blocking is False
    assert enrichments[0].alternative_candidate_codes
    assert statuses[0].status is DeclarationGroupTaricDownstreamStatus.NEEDS_REVIEW


@pytest.mark.asyncio
async def test_provisional_enrichment_does_not_fallback_from_selected_8_digit_code() -> None:
    """Selected non-declarable codes must not enrich a different 10-digit candidate."""

    line = NormalizedDeclarationLine(
        line_id="decl-line-soap",
        source_line_id="goods-soap",
        description="Soap Noodles 80/20",
        hs_code="34012030",
        origin_country="TR",
    )
    workbench = DeclarationClassificationWorkbench(
        line_id=line.line_id,
        source_line_id=line.source_line_id,
        description=line.description,
        origin_country="TR",
        source_hs_code=line.hs_code,
        candidates=[
            DeclarationClassificationCandidate(
                rank=1,
                taric_code="34012030",
                description="Document-supplied non-declarable code",
                source=DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED,
                reasoning="Printed on a supporting transport document.",
                selected=True,
            ),
            DeclarationClassificationCandidate(
                rank=2,
                taric_code="3401190000",
                description="Soap in bars, cakes, moulded pieces or shapes",
                source=DeclarationClassificationCandidateSource.MODEL_ALTERNATIVE,
                reasoning="Alternative candidate, not selected.",
            ),
        ],
        confidence=ConfidenceLevel.MEDIUM,
    )
    provider = FakeTaricRiskProvider()

    enrichments = await enrich_approved_declaration_taric_lines(
        [line],
        [workbench],
        duty_service=provider,
        include_provisional=True,
    )

    assert provider.calls == []
    assert len(enrichments) == 1
    assert enrichments[0].status == "not_checked"
    assert enrichments[0].lookup_outcome is TaricDutyLookupOutcome.PRECONDITION_FAILURE
    assert enrichments[0].alternative_candidate_codes == ["3401190000"]
    assert any(action.field_key == "taric_code" for action in enrichments[0].review_actions)


@pytest.mark.asyncio
async def test_enrichment_does_not_fallback_to_unselected_ten_digit_candidate() -> None:
    """An available 10-digit alternative is never a substitute for a selection."""

    line = NormalizedDeclarationLine(
        line_id="decl-line-unselected",
        source_line_id="goods-unselected",
        description="Synthetic soap product",
        hs_code="34012030",
        origin_country="TR",
    )
    workbench = DeclarationClassificationWorkbench(
        line_id=line.line_id,
        source_line_id=line.source_line_id,
        description=line.description,
        candidates=[
            DeclarationClassificationCandidate(
                rank=1,
                taric_code="3401190000",
                description="Unselected alternative",
                source=DeclarationClassificationCandidateSource.MODEL_ALTERNATIVE,
                selected=False,
            )
        ],
        confidence=ConfidenceLevel.MEDIUM,
    )
    provider = FakeTaricRiskProvider()

    enrichments = await enrich_approved_declaration_taric_lines(
        [line],
        [workbench],
        duty_service=provider,
        include_provisional=True,
    )

    assert provider.calls == []
    assert enrichments == []


@pytest.mark.asyncio
async def test_provider_failure_becomes_needs_review_not_success() -> None:
    """Provider failure is represented as reviewable TARIC state, not a clean check."""

    line, approved = await _approved_line_and_workbench()
    provider = FailingTaricRiskProvider()

    enrichments = await enrich_approved_declaration_taric_lines(
        [line],
        [approved],
        duty_service=provider,
        reference_date="2024-02-09",
        destination_country="BG",
        customs_procedure="4000",
        preference="none",
    )
    groups = group_declaration_lines_for_review([line], [approved])
    statuses = build_group_taric_enrichment_statuses(groups, enrichments)

    assert provider.calls == [("3901209000", "DE")]
    assert len(enrichments) == 1
    assert enrichments[0].review_actions[0].category == "taric_enrichment_failure"
    assert enrichments[0].review_actions[0].blocking is True
    assert enrichments[0].status == "lookup_failed"
    assert enrichments[0].component_statuses.primary_measure_discovery.status == "failed"
    assert enrichments[0].component_statuses.duty_expression.status == "failed"
    assert enrichments[0].component_statuses.calculation.status == "not_checked"
    assert enrichments[0].failure_reason
    assert "not checked" in enrichments[0].regulatory_summary
    assert statuses[0].status is DeclarationGroupTaricDownstreamStatus.BLOCKED
    assert statuses[0].review_required is True


@pytest.mark.asyncio
async def test_pipeline_uses_atr_treatment_country_without_overwriting_product_origin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The decision pipeline exposes group TARIC/NTM status from line enrichments."""

    base_bundle = hostalen_document_bundle()
    countries = base_bundle.declaration_facts.countries.model_copy(
        update={
            "dispatch_country": DeclarationFact(
                key="country.dispatch_country",
                category=DeclarationFactCategory.COUNTRY,
                value="Türkiye",
            )
        },
        deep=True,
    )
    bundle = base_bundle.model_copy(
        update={
            "declaration_facts": base_bundle.declaration_facts.model_copy(
                update={"countries": countries},
                deep=True,
            )
        },
        deep=True,
    )
    lines = _normalized_lines(bundle)
    approved = await _approved_workbench_for_line(lines[0])
    provider = FakeTaricRiskProvider()

    async def fake_classify_declaration_line_groups(
        supplied_groups: list[DeclarationClassificationCandidateGroup],
        *,
        classifier: object | None = None,
        document_code_expansion_provider: object | None = None,
        regulatory_context: TaricRegulatoryContext | None = None,
        language: str = "en",
        packet_lines: object | None = None,
        document_bundle: DocumentBundle | None = None,
        snapshot_id: str | None = None,
        snapshot_sha256: str | None = None,
    ) -> list[DeclarationClassificationWorkbench]:
        """Return the approved synthetic workbench in pipeline line order."""

        _ = classifier, document_code_expansion_provider, regulatory_context, language, packet_lines
        assert [line.line_id for group in supplied_groups for line in group.lines] == [approved.line_id]
        return [approved]

    monkeypatch.setattr(
        pipeline_module,
        "classify_declaration_line_groups",
        fake_classify_declaration_line_groups,
    )

    job = BatchJob(
        job_id="taric-enrichment-pipeline",
        document_bundle=bundle,
        regulatory_context=TaricRegulatoryContext(
            effective_date=date(2024, 2, 9),
            destination_country="BG",
            customs_procedure="4000",
            preference="none",
        ),
    )
    result = await BatchDecisionPipeline(default_taric_risk_provider=provider).run(
        job=job,
        document_bundle=bundle,
        valuation_provider=FakeValuationProvider(),
    )

    assert provider.calls == [("3901209000", "TR")]
    assert job.regulatory_context.audit_key == "2024-02-09/DE/BG/4000/none"
    assert [enrichment.line_id for enrichment in result.taric_enrichments] == [approved.line_id]
    assert result.taric_enrichments[0].origin_country == "DE"
    assert result.taric_enrichments[0].duty_treatment_country == "TR"
    assert len(result.group_taric_statuses) == 1
    status = result.group_taric_statuses[0]
    assert status.status is DeclarationGroupTaricDownstreamStatus.CHECKED_NO_ISSUES
    assert status.line_enrichments == result.taric_enrichments
    assert job.declaration_group_taric_statuses == result.group_taric_statuses
    assert result.synthesis.line_summaries[0].regulatory_summary.startswith("MFN duty 6.5%")


@pytest.mark.asyncio
async def test_pipeline_resolves_official_atr_customs_union_measure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A selected type-106 measure resolves the A.TR duty treatment."""

    base_bundle = hostalen_document_bundle()
    countries = base_bundle.declaration_facts.countries.model_copy(
        update={
            "dispatch_country": DeclarationFact(
                key="country.dispatch_country",
                category=DeclarationFactCategory.COUNTRY,
                value="Türkiye",
            )
        },
        deep=True,
    )
    bundle = base_bundle.model_copy(
        update={
            "declaration_facts": base_bundle.declaration_facts.model_copy(
                update={"countries": countries},
                deep=True,
            )
        },
        deep=True,
    )
    lines = _normalized_lines(bundle)
    approved = await _approved_workbench_for_line(lines[0])
    provider = CustomsUnionTaricProvider()

    async def fake_classify_declaration_line_groups(
        supplied_groups: list[DeclarationClassificationCandidateGroup],
        *,
        classifier: object | None = None,
        document_code_expansion_provider: object | None = None,
        regulatory_context: TaricRegulatoryContext | None = None,
        language: str = "en",
        packet_lines: object | None = None,
        document_bundle: DocumentBundle | None = None,
        snapshot_id: str | None = None,
        snapshot_sha256: str | None = None,
    ) -> list[DeclarationClassificationWorkbench]:
        """Return the reviewed classification without a live provider."""

        _ = classifier, document_code_expansion_provider, regulatory_context, language, packet_lines
        assert [line.line_id for group in supplied_groups for line in group.lines] == [approved.line_id]
        return [approved]

    monkeypatch.setattr(
        pipeline_module,
        "classify_declaration_line_groups",
        fake_classify_declaration_line_groups,
    )

    result = await BatchDecisionPipeline(default_taric_risk_provider=provider).run(
        job=BatchJob(
            job_id="taric-atr-customs-union",
            document_bundle=bundle,
            regulatory_context=TaricRegulatoryContext(
                effective_date=date(2024, 2, 9),
                destination_country="BG",
                customs_procedure="4000",
                preference="none",
            ),
        ),
        document_bundle=bundle,
        valuation_provider=NoDutyValuationProvider(),
    )

    item = result.processed_items[0]

    assert provider.calls == [("3901209000", "TR")]
    assert result.taric_enrichments[0].selected_measure_type_id == 106
    assert item.origin_country == "DE"
    assert item.duty_rate == 0.0
    assert item.duty_amount == 0.0
    assert item.duty_treatment_basis == EU_TR_CUSTOMS_UNION_ATR
    assert item.duty_treatment_review_required is False


@pytest.mark.asyncio
async def test_pipeline_backfills_item_duty_rate_from_taric_enrichment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The reviewed line item should display the duty rate returned by TARIC enrichment."""

    bundle = hostalen_document_bundle()
    lines = _normalized_lines(bundle)
    approved = await _approved_workbench_for_line(lines[0])
    provider = FakeTaricRiskProvider()

    async def fake_classify_declaration_line_groups(
        supplied_groups: list[DeclarationClassificationCandidateGroup],
        *,
        classifier: object | None = None,
        document_code_expansion_provider: object | None = None,
        regulatory_context: TaricRegulatoryContext | None = None,
        language: str = "en",
        packet_lines: object | None = None,
        document_bundle: DocumentBundle | None = None,
        snapshot_id: str | None = None,
        snapshot_sha256: str | None = None,
    ) -> list[DeclarationClassificationWorkbench]:
        """Return the approved synthetic workbench in pipeline line order."""

        _ = classifier, document_code_expansion_provider, regulatory_context, language, packet_lines
        assert [line.line_id for group in supplied_groups for line in group.lines] == [approved.line_id]
        return [approved]

    monkeypatch.setattr(
        pipeline_module,
        "classify_declaration_line_groups",
        fake_classify_declaration_line_groups,
    )

    result = await BatchDecisionPipeline(default_taric_risk_provider=provider).run(
        job=BatchJob(
                job_id="taric-duty-backfill",
                document_bundle=bundle,
                regulatory_effective_date=date(2024, 2, 9),
                customs_procedure="4000",
            preference_claim="none",
        ),
        document_bundle=bundle,
        valuation_provider=NoDutyValuationProvider(),
    )

    item = result.processed_items[0]

    assert provider.calls == [("3901209000", "DE")]
    assert item.duty_rate == 6.5
    assert item.duty_amount == pytest.approx(float(item.customs_value or 0) * 0.065)
    assert "MFN duty rate from TARIC enrichment: 6.5%." in (item.duty_breakdown or "")


@pytest.mark.asyncio
async def test_pipeline_provider_failure_keeps_taric_completeness_not_checked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed TARIC lookup must not complete the TARIC completeness gate."""

    bundle = hostalen_document_bundle()
    lines = _normalized_lines(bundle)
    approved = await _approved_workbench_for_line(lines[0])
    provider = FailingTaricRiskProvider()

    async def fake_classify_declaration_line_groups(
        supplied_groups: list[DeclarationClassificationCandidateGroup],
        *,
        classifier: object | None = None,
        document_code_expansion_provider: object | None = None,
        regulatory_context: TaricRegulatoryContext | None = None,
        language: str = "en",
        packet_lines: object | None = None,
        document_bundle: DocumentBundle | None = None,
        snapshot_id: str | None = None,
        snapshot_sha256: str | None = None,
    ) -> list[DeclarationClassificationWorkbench]:
        """Return the approved synthetic workbench in pipeline line order."""

        _ = classifier, document_code_expansion_provider, regulatory_context, language, packet_lines
        assert [line.line_id for group in supplied_groups for line in group.lines] == [approved.line_id]
        return [approved]

    monkeypatch.setattr(
        pipeline_module,
        "classify_declaration_line_groups",
        fake_classify_declaration_line_groups,
    )

    result = await BatchDecisionPipeline(default_taric_risk_provider=provider).run(
        job=BatchJob(
                job_id="taric-failure-pipeline",
                document_bundle=bundle,
                regulatory_effective_date=date(2024, 2, 9),
                customs_procedure="4000",
            preference_claim="none",
        ),
        document_bundle=bundle,
        valuation_provider=FakeValuationProvider(),
    )

    assert result.group_taric_statuses[0].status is DeclarationGroupTaricDownstreamStatus.BLOCKED
    taric_field = next(
        field
        for field in result.completeness_resolution.lines[0].fields
        if field.field_key == "taric.enrichment"
    )
    assert taric_field.status.value == "not_checked"
    assert taric_field.blocking is True
    assert "not checked" in taric_field.reason


async def _pending_line_and_workbench() -> tuple[
    NormalizedDeclarationLine,
    DeclarationClassificationWorkbench,
]:
    line = _normalized_lines(hostalen_document_bundle())[0]
    workbench = await classify_declaration_line(
        line,
        classifier=FakeClassifier(hostalen_classification_result()),
        document_code_expansion_provider=FakeExpansionProvider(),
    )
    return line, workbench


async def _approved_line_and_workbench() -> tuple[
    NormalizedDeclarationLine,
    DeclarationClassificationWorkbench,
]:
    line, workbench = await _pending_line_and_workbench()
    return line, approve_declaration_classification(
        workbench,
        selected_taric_code="3901209000",
        reviewer="taric-enrichment-test",
        notes="Synthetic approval for TARIC enrichment.",
    )


async def _approved_workbench_for_line(
    line: NormalizedDeclarationLine,
) -> DeclarationClassificationWorkbench:
    workbench = await classify_declaration_line(
        line,
        classifier=FakeClassifier(hostalen_classification_result()),
        document_code_expansion_provider=FakeExpansionProvider(),
    )
    return approve_declaration_classification(
        workbench,
        selected_taric_code="3901209000",
        reviewer="taric-enrichment-test",
        notes="Synthetic group approval for TARIC enrichment.",
    )


def _normalized_lines(bundle: object) -> list[NormalizedDeclarationLine]:
    source_document_types = {
        document.filename: document.document_type
        for document in getattr(bundle, "documents")
    }
    return normalize_declaration_lines(
        getattr(bundle, "declaration_facts"),
        source_document_types=source_document_types,
        primary_goods_document=getattr(bundle, "primary_goods_document"),
        document_links=getattr(bundle, "document_links"),
    ).lines
