"""Reproduce SET_1 document-bundle TARIC/origin/valuation regressions."""

from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal
from pathlib import Path
import sys

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "src"
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(SRC_DIR))

from customs_assistant.batch.declaration_classification import DocumentCodeCandidateExpansion
from customs_assistant.batch.declaration_lines import normalize_declaration_lines
from customs_assistant.batch.decision_pipeline import BatchDecisionPipeline
from customs_assistant.batch.document_intelligence import (
    CountryDeclarationFacts,
    DeclarationFact,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationSourceAnchor,
    DocumentType,
    GoodsDeclarationFacts,
)
from customs_assistant.batch.document_intelligence.reconciler.coordinator import (
    DocumentReconciler,
)
from customs_assistant.batch.models import BatchJob
from customs_assistant.core.duty_service import DutyResult
from customs_assistant.core.models import ClassificationResult, ConfidenceLevel, Item
from customs_assistant.valuation.calculator import ValuationCalculator
from customs_assistant.valuation.models import ValuationInput
from customs_assistant.valuation.orchestrator import ValuationOrchestrator

from tests.batch_set1_helpers import hostalen_document_bundle


class GenericPolyethyleneClassifier:
    """Return the generic same-HS code observed in the live SET_1 run."""

    async def classify(self, item: Item) -> ClassificationResult:
        """Return a deterministic generic 3901200000 result."""

        return ClassificationResult(
            taric_code="3901200000",
            taric_code_formatted="3901.20.00.00",
            description="Polymers of ethylene, specific gravity >= 0.94",
            confidence=ConfidenceLevel.MEDIUM,
            reasoning="Guardrail corrected pipe wording to primary-form polyethylene but kept a generic code.",
            selection_decision_source="chapter39_primary_form_guardrail",
        )


class Set1ExpansionProvider:
    """Expand SET_1's document CN to the true TARIC code."""

    async def expand(
        self,
        code: str,
        *,
        language: str | None = None,
    ) -> list[DocumentCodeCandidateExpansion]:
        """Return the expected SET_1 expansion."""

        _ = language
        if code != "39012090":
            return []
        return [
            DocumentCodeCandidateExpansion(
                source_code=code,
                taric_code="3901209000",
                description="Polyethylene having a specific gravity of 0.94 or more, other",
                source_document="some_helper_custom_doc.pdf",
                confidence=0.95,
            )
        ]


class FixedCurrencyService:
    """Deterministic currency service."""

    async def get_rate(self, currency: str, invoice_date: date) -> Decimal:
        """Return a fixed EUR parity rate."""

        _ = (currency, invoice_date)
        return Decimal("1")

    async def to_eur(self, amount: Decimal, currency: str, invoice_date: date) -> Decimal:
        """Return the amount unchanged."""

        _ = (currency, invoice_date)
        return amount


class EmptyHistoricalRepository:
    """Historical lookup fake."""

    async def find_identical(self, criteria: object) -> object | None:
        """Return no identical goods."""

        _ = criteria
        return None

    async def find_similar(self, criteria: object) -> object | None:
        """Return no similar goods."""

        _ = criteria
        return None


class FixedDutyService:
    """Duty lookup fake that proves duty lookup was reached."""

    def __init__(self) -> None:
        """Initialize call capture."""

        self.calls: list[tuple[str, str]] = []

    async def get_duty_rate_with_warnings(
        self,
        taric_code: str,
        origin_country: str,
        language: str | None = None,
    ) -> DutyResult:
        """Return a deterministic duty result."""

        _ = language
        self.calls.append((taric_code, origin_country))
        return DutyResult(rate=6.5)


class NoopValuationProvider:
    """Avoid live valuation dependencies in the pipeline reproduction."""

    async def calculate(self, valuation_input: object, item_info: object) -> object:
        """Return a minimal deterministic valuation result."""

        _ = item_info
        from customs_assistant.core.models import ValuationResult

        value = Decimal(str(getattr(valuation_input, "base_price")))
        return ValuationResult(
            transaction_value=value,
            currency=str(getattr(valuation_input, "currency")),
            customs_value=value,
            valuation_method="Method A - Transaction Value",
            confidence=ConfidenceLevel.HIGH,
            finality="final",
            duty_rate=Decimal("0"),
            duty_amount=Decimal("0"),
            total_landed_cost=value,
        )


async def _assert_document_expansion_beats_generic_code() -> None:
    bundle = hostalen_document_bundle()
    result = await BatchDecisionPipeline().run(
        job=BatchJob(job_id="repro-set1-generic-code"),
        document_bundle=bundle,
        classifier=GenericPolyethyleneClassifier(),
        document_code_expansion_provider=Set1ExpansionProvider(),
        valuation_provider=NoopValuationProvider(),
    )
    selected = result.processed_items[0].taric_code
    assert selected == "3901209000", f"expected document-expanded TARIC, got {selected}"


def _assert_certificate_origin_beats_movement_origin() -> None:
    bundle = hostalen_document_bundle()
    original_line = bundle.declaration_facts.goods.lines[0]
    movement_origin = DeclarationFact(
        key="goods.origin_country",
        category=DeclarationFactCategory.COUNTRY,
        value="Turkey",
        confidence=0.9,
        anchors=[
            DeclarationSourceAnchor(
                source_document="A_TR.pdf",
                source_type=DocumentType.ATR_MOVEMENT_CERTIFICATE.value,
                field_path="goods.origin_country",
                excerpt="A.TR movement certificate",
                confidence=0.9,
            )
        ],
    )
    certificate_origin = DeclarationFact(
        key="country.origin_country",
        category=DeclarationFactCategory.COUNTRY,
        value="European Union (Germany)",
        confidence=0.95,
        anchors=[
            DeclarationSourceAnchor(
                source_document="certificat_origin.pdf",
                source_type=DocumentType.CERTIFICATE_OF_ORIGIN.value,
                field_path="country.origin_country",
                excerpt="Country of Origin: European Union (Germany)",
                confidence=0.95,
            )
        ],
    )
    facts = bundle.declaration_facts.model_copy(
        update={
            "goods": GoodsDeclarationFacts(
                lines=[
                    original_line.model_copy(
                        update={"origin_country": movement_origin},
                        deep=True,
                    )
                ]
            ),
            "countries": CountryDeclarationFacts(origin_country=certificate_origin),
        },
        deep=True,
    )
    normalization = normalize_declaration_lines(
        facts,
        source_document_types={
            document.filename: document.document_type
            for document in bundle.documents
        },
        primary_goods_document=bundle.primary_goods_document,
    )
    origin = normalization.lines[0].origin_country
    assert origin == "DE", f"expected certificate origin DE, got {origin}"


def _assert_bilingual_origin_label_tail_is_not_origin() -> None:
    bundle = hostalen_document_bundle()
    original_line = bundle.declaration_facts.goods.lines[0]
    extracted_value = DocumentReconciler()._extract_country_line_value(
        "Country of Origin - Pays d'origine: Germany",
        (
            "country of origin",
            "declared origin",
            "claimed origin",
            "preferential origin",
            "origin country",
            "pays d'origine",
            "pays d origine",
        ),
    )
    certificate_origin = DeclarationFact(
        key="country.origin_country",
        category=DeclarationFactCategory.COUNTRY,
        value=extracted_value,
        confidence=0.95,
        anchors=[
            DeclarationSourceAnchor(
                source_document="certificat_origin.pdf",
                source_type=DocumentType.CERTIFICATE_OF_ORIGIN.value,
                field_path="country.origin_country",
                excerpt="Country of Origin - Pays d'origine: Germany",
                confidence=0.95,
            )
        ],
    )
    facts = bundle.declaration_facts.model_copy(
        update={
            "goods": GoodsDeclarationFacts(
                lines=[
                    original_line.model_copy(
                        update={"origin_country": None},
                        deep=True,
                    )
                ]
            ),
            "countries": CountryDeclarationFacts(origin_country=certificate_origin),
        },
        deep=True,
    )
    normalization = normalize_declaration_lines(
        facts,
        source_document_types={
            document.filename: document.document_type
            for document in bundle.documents
        },
        primary_goods_document=bundle.primary_goods_document,
    )
    origin = normalization.lines[0].origin_country
    assert extracted_value != "Pays d", f"label fragment survived extraction: {extracted_value}"
    assert origin == "DE", f"expected normalized origin DE, got {origin}"


async def _assert_strict_method_a_still_fetches_duty() -> None:
    duty_service = FixedDutyService()
    orchestrator = ValuationOrchestrator(
        calculator=ValuationCalculator(currency_service=FixedCurrencyService()),
        historical_repo=EmptyHistoricalRepository(),
        duty_service=duty_service,
        llm_provider=object(),
    )
    val_input = ValuationInput(
        base_price=Decimal("25712.50"),
        currency="EUR",
        invoice_date=date(2024, 2, 9),
        incoterm="DAP",
        incoterm_named_place="Sofia",
        valuation_execution_mode="batch_filing",
    )
    result = await orchestrator.calculate(
        val_input,
        Item(
            description="PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
            taric_code="3901209000",
            country_of_origin="DE",
        ),
    )
    assert duty_service.calls == [("3901209000", "DE")]
    assert result.customs_value == Decimal("25712.50")
    assert result.duty_rate == Decimal("6.5")
    assert result.finality == "requires_input"


async def main() -> None:
    """Run all reproductions."""

    await _assert_document_expansion_beats_generic_code()
    _assert_certificate_origin_beats_movement_origin()
    _assert_bilingual_origin_label_tail_is_not_origin()
    await _assert_strict_method_a_still_fetches_duty()


def test_batch_document_taric_origin_valuation_reproduction() -> None:
    """Run SET_1 document-bundle reproductions under pytest."""

    asyncio.run(main())


if __name__ == "__main__":
    asyncio.run(main())
