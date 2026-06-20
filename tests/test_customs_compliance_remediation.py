from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from customs_assistant.batch.classification import BatchClassifier
from customs_assistant.batch.models import (
    BatchJob,
    ConfidenceLevel,
    ItemStatus,
    ProcessedLineItem,
    SupportingDocContext,
)
from customs_assistant.batch.origin import OcrDocumentFields, OriginBatchProcessor
from customs_assistant.batch.valuation import BatchValuator
from customs_assistant.core.countries import normalize_country_code, normalize_country_name
from customs_assistant.core.models import Item, OriginFlowResult, OriginRequest, ValuationInput, ValuationResult
from customs_assistant.core.money import parse_money_amount
from customs_assistant.core.services import ValuationService
from customs_assistant.origin.engine import OriginEngine


class PartnerCountryRecorder:
    """Origin service double that asks once for partner country."""

    def __init__(self) -> None:
        self.requests: list[OriginRequest] = []

    async def determine_origin(self, request: OriginRequest) -> OriginFlowResult:
        """Record requests and request partner country until one is present."""

        self.requests.append(request.model_copy(deep=True))
        if not request.partner_country:
            return OriginFlowResult(
                status="requires_more_info",
                trade_direction="import",
                next_field="partner_country",
                explanation="Need origin country.",
            )
        return OriginFlowResult(
            status="no_agreement",
            trade_direction="import",
            explanation=f"Resolved with {request.partner_country}",
        )


class RecordingValuationService(ValuationService):
    """Valuation service double that records canonical valuation inputs."""

    def __init__(self) -> None:
        self.orchestrator = object()
        self.last_input: ValuationInput | None = None
        self.last_strict_missing_data: bool | None = None
        self.conversions: list[tuple[Decimal, str, str, date]] = []
        self.valuation_method = "Method A - Transaction Value"
        self.finality = "final"
        self.raise_error: str | None = None

    async def calculate(
        self,
        input_data: ValuationInput,
        item_info: Item,
        strict_missing_data: bool = False,
    ) -> ValuationResult:
        """Record the batch input and return a successful valuation."""

        self.last_input = input_data
        self.last_strict_missing_data = strict_missing_data
        if self.raise_error is not None:
            raise ValueError(self.raise_error)
        return ValuationResult(
            transaction_value=input_data.base_price,
            currency="EUR",
            customs_value=input_data.base_price,
            valuation_method=self.valuation_method,
            duty_rate=Decimal("5"),
            duty_amount=Decimal("50"),
            confidence=ConfidenceLevel.HIGH,
            finality=self.finality,
        )

    async def convert_amount(
        self,
        amount: Decimal,
        from_currency: str,
        to_currency: str,
        invoice_date: date,
    ) -> Decimal:
        """Record conversion and return a deterministic test value."""

        self.conversions.append((amount, from_currency, to_currency, invoice_date))
        return Decimal("500")

    def apply_transport_data(self, input_data: ValuationInput, transport_data):
        """Keep compatibility with BatchValuator's optional merge hook."""

        return input_data


def test_country_normalization_supports_iso2_names_and_aliases() -> None:
    assert normalize_country_code("GB - United Kingdom") == "GB"
    assert normalize_country_code("ca") == "CA"
    assert normalize_country_code("United Kingdom") == "GB"
    assert normalize_country_code("UK") == "GB"
    assert normalize_country_code("Япония") == "JP"
    assert normalize_country_code("Канада") == "CA"
    assert normalize_country_code("Обединено кралство") == "GB"
    assert normalize_country_code("Южна Корея") == "KR"
    assert normalize_country_code("САЩ") == "US"
    assert normalize_country_code("Мароко") == "MA"
    assert normalize_country_code("Сърбия") == "RS"
    assert normalize_country_code("Almanya") == "DE"
    assert normalize_country_code("ALMANYA") == "DE"
    assert normalize_country_code("Deutschland") == "DE"
    assert normalize_country_code("Duitsland") == "DE"
    assert normalize_country_code("Allemagne") == "DE"
    assert normalize_country_code("Германия") == "DE"
    assert normalize_country_code("ALMANYA TEXTILE") is None
    assert normalize_country_name("CA") == "Canada"
    assert normalize_country_name("Япония") == "Japan"
    assert normalize_country_name("NO") == "Norway"
    assert normalize_country_name("no") is None
    assert normalize_country_name("in") is None
    assert normalize_country_name("me") is None


def test_origin_agreement_resolution_accepts_iso2_partner_country() -> None:
    engine = OriginEngine()

    assert engine._extract_agreement("GB")[0] == "uk_eu"
    assert engine._extract_agreement("CA")[0] == "ceta"
    assert engine._extract_agreement("JP")[0] == "eu_japan"
    assert engine._extract_agreement("NO")[0] == "eu_switzerland"


def test_origin_agreement_resolution_accepts_localized_partner_country() -> None:
    engine = OriginEngine()

    assert engine._extract_agreement("Япония")[0] == "eu_japan"
    assert engine._extract_agreement("Канада")[0] == "ceta"
    assert engine._extract_agreement("Обединено кралство")[0] == "uk_eu"
    assert engine._extract_agreement("Виетнам")[0] == "evfta"
    assert engine._extract_agreement("Южна Корея")[0] == "eu_korea"
    assert engine._extract_agreement("Сингапур")[0] == "eusfta"
    assert engine._extract_agreement("Турция")[0] == "eu_turkey"
    assert engine._extract_agreement("Швейцария")[0] == "eu_switzerland"
    assert engine._extract_agreement("Мароко")[0] == "pem_2023"
    assert engine._extract_agreement("Сърбия")[0] == "pem_2023"


def test_origin_agreement_resolution_accepts_generic_partner_country() -> None:
    engine = OriginEngine()

    assert engine._extract_agreement("Morocco")[0] == "pem_2023"
    assert engine._extract_agreement("Serbia")[0] == "pem_2023"


@pytest.mark.asyncio
async def test_import_dispatch_country_does_not_fill_origin_partner_country() -> None:
    service = PartnerCountryRecorder()
    processor = OriginBatchProcessor(service)

    result = await processor.process_item(
        ocr_fields=OcrDocumentFields(country_of_dispatch="Turkey"),
        trade_direction="import",
        hs_code="870899",
    )

    assert result.flow_result.status == "requires_more_info"
    assert [request.partner_country for request in service.requests] == [""]


def test_money_parser_handles_european_and_us_decimals_without_guessing_dollar() -> None:
    assert parse_money_amount("EUR 1.234,56").amount == Decimal("1234.56")
    assert parse_money_amount("USD 1,234.56").amount == Decimal("1234.56")
    assert parse_money_amount("1 234,56 EUR").amount == Decimal("1234.56")
    assert parse_money_amount("$1,234.56", default_currency="EUR").currency is None


@pytest.mark.asyncio
async def test_batch_valuation_parses_money_converts_currency_and_uses_strict_mode() -> None:
    service = RecordingValuationService()
    item = ProcessedLineItem(
        line_number=1,
        description="Goods",
        invoice_value=1000.0,
        currency="EUR",
        taric_code="8708990000",
        origin_country="CA",
    )
    job = BatchJob(
        job_id="money-parse",
        trade_direction="import",
        invoice_date=date(2026, 6, 1),
        supporting_context=SupportingDocContext(
            incoterm_mentioned="FOB",
            freight_to_eu_border="USD 1,000.00",
            insurance_cost="EUR 100,50",
        ),
    )

    result = await BatchValuator(service).valuate_item(item, job=job)

    assert result.status != ItemStatus.REQUIRES_INPUT
    assert service.last_input is not None
    assert service.last_input.freight_to_eu_border == Decimal("500")
    assert service.last_input.insurance_cost == Decimal("100.50")
    assert service.last_strict_missing_data is True
    assert service.conversions == [(Decimal("1000.00"), "USD", "EUR", date(2026, 6, 1))]


@pytest.mark.asyncio
async def test_batch_valuation_blocks_ambiguous_money_currency() -> None:
    service = RecordingValuationService()
    item = ProcessedLineItem(
        line_number=1,
        description="Goods",
        invoice_value=1000.0,
        currency="EUR",
        taric_code="8708990000",
        origin_country="CA",
    )
    job = BatchJob(
        job_id="money-block",
        trade_direction="import",
        invoice_date=date(2026, 6, 1),
        supporting_context=SupportingDocContext(
            incoterm_mentioned="FOB",
            freight_to_eu_border="$1,000.00",
        ),
    )

    result = await BatchValuator(service).valuate_item(item, job=job)

    assert result.status == ItemStatus.REQUIRES_INPUT
    assert result.valuation_confidence == ConfidenceLevel.LOW
    assert "freight_to_eu_border_currency" in result.missing_information
    assert service.last_input is None


@pytest.mark.asyncio
async def test_batch_valuation_preserves_specific_strict_missing_fields() -> None:
    service = RecordingValuationService()
    service.raise_error = (
        "BLOCKED: The valuation flow still needs explicit freight cost to the EU border "
        "and insurance cost. Please provide these details before we calculate the customs value."
    )
    item = ProcessedLineItem(
        line_number=1,
        description="Goods",
        invoice_value=1000.0,
        currency="EUR",
        taric_code="8708990000",
        origin_country="CA",
    )
    job = BatchJob(
        job_id="strict-missing",
        trade_direction="import",
        invoice_date=date(2026, 6, 1),
        supporting_context=SupportingDocContext(incoterm_mentioned="FOB"),
    )

    result = await BatchValuator(service).valuate_item(item, job=job)

    assert result.status == ItemStatus.REQUIRES_INPUT
    assert "freight_to_eu_border" in result.missing_information
    assert "insurance_cost" in result.missing_information
    assert "valuation_explicit_costs" not in result.missing_information


def test_batch_valuation_confidence_is_medium_for_final_fallback_methods() -> None:
    service = RecordingValuationService()
    service.valuation_method = "Method B - Identical Goods"

    confidence = BatchValuator(service)._confidence_for_valuation_result(
        ValuationResult(
            transaction_value=Decimal("1000"),
            currency="EUR",
            customs_value=Decimal("1000"),
            valuation_method="Method B - Identical Goods",
            confidence=ConfidenceLevel.HIGH,
            finality="final",
        )
    )

    assert confidence == ConfidenceLevel.MEDIUM


def test_material_fallback_strips_display_prefix() -> None:
    assert BatchClassifier._material_from_context(["Material: aluminium"]) == "aluminium"


def test_low_confidence_classification_marks_origin_review_dependency() -> None:
    item = ProcessedLineItem(
        line_number=1,
        description="Goods",
        classification_confidence=ConfidenceLevel.LOW,
        origin_confidence=ConfidenceLevel.HIGH,
        origin_reasoning="Preferential origin found.",
    )

    BatchClassifier._mark_origin_depends_on_provisional_classification(item)

    assert item.origin_confidence == ConfidenceLevel.MEDIUM
    assert item.origin_review_required is True
    assert item.status == ItemStatus.REQUIRES_INPUT
    assert "low-confidence provisional HS-6" in item.origin_reasoning
