"""Reproduce labelled valuation amount and Bulgarian chat finality issues.

Run:
    python tests/reproductions/repro_chat_valuation_labelled_amounts.py
"""

from __future__ import annotations

import asyncio
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from customs_assistant.batch.models import BatchJob, ItemStatus, ProcessedLineItem  # noqa: E402
from customs_assistant.batch.valuation import BatchValuator  # noqa: E402
from customs_assistant.core.conversation import ConversationHandler  # noqa: E402
from customs_assistant.core.models import (  # noqa: E402
    ClassificationResult,
    ConfidenceLevel,
    InvoiceAnalysis,
    Item,
    SessionStage,
    SessionState,
    ValuationResult,
    ValuationSubStage,
)


def _run(coro):
    """Run an async coroutine for script-style reproduction."""

    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _classification() -> ClassificationResult:
    """Return a stable classification fixture."""

    return ClassificationResult(
        taric_code="8471300000",
        taric_code_formatted="8471.30.00.00",
        description="Laptop computer",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Fixture classification.",
    )


def _valuation_result(
    amount: Decimal = Decimal("18000"),
    *,
    finality: str = "final",
    missing_information: list[str] | None = None,
    calculation_blockers: list[str] | None = None,
) -> ValuationResult:
    """Return a stable valuation result."""

    return ValuationResult(
        transaction_value=amount,
        currency="EUR",
        customs_value=amount,
        valuation_method="Transaction Value (Article 70)",
        duty_rate=Decimal("0"),
        duty_amount=Decimal("0"),
        total_landed_cost=amount,
        confidence=ConfidenceLevel.HIGH,
        finality=finality,
        missing_information=missing_information or [],
        calculation_blockers=calculation_blockers or [],
    )


def _conversation_handler(orchestrator: MagicMock | None = None) -> ConversationHandler:
    """Return a chat handler with mocked services."""

    def _final_response(session: SessionState, *_args, **_kwargs) -> object:
        return SimpleNamespace(
            stage=SessionStage.COMPLETE,
            message="Final valuation.",
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            valuation=session.valuation,
            needs_input=False,
        )

    return ConversationHandler(
        classifier=SimpleNamespace(),
        ecj_search=SimpleNamespace(),
        origin_engine=SimpleNamespace(),
        valuation_orchestrator=orchestrator or MagicMock(),
        context_extractor=SimpleNamespace(extract_context=lambda *_args, **_kwargs: None),
        response_formatter=SimpleNamespace(build_final_response=_final_response),
    )


def test_bg_invoice_value_and_fca_are_stored() -> None:
    """Bulgarian invoice-value aliases should populate value and Incoterm."""

    handler = _conversation_handler()
    analysis = InvoiceAnalysis(
        currency=None,
        invoice_date="2026-05-26",
        missing_fields=["base_price", "currency", "incoterm"],
        confidence=ConfidenceLevel.LOW,
    )

    updated, changed = handler._merge_invoice_analysis_correction(
        analysis,
        "Стойност по фактурата 18000 EUR, Incoterm FCA Hamburg.",
    )

    assert "invoice_value" in changed
    assert "currency" in changed
    assert "incoterm" in changed
    assert updated.base_price == 18000
    assert updated.currency == "EUR"
    assert updated.incoterm == "FCA"


def test_bg_labelled_freight_and_insurance_do_not_replace_invoice_value() -> None:
    """Labelled additions should not overwrite an existing invoice value."""

    handler = _conversation_handler()
    analysis = InvoiceAnalysis(
        base_price=18000,
        currency="EUR",
        invoice_date="2026-05-26",
        incoterm="FCA",
        missing_fields=["freight_to_eu_border", "insurance_cost"],
        confidence=ConfidenceLevel.MEDIUM,
    )

    updated, changed = handler._merge_invoice_analysis_correction(
        analysis,
        "Транспорт до границата на ЕС 400 EUR. Застраховка 90 EUR.",
    )

    assert "invoice_value" not in changed
    assert "freight" in changed
    assert "insurance" in changed
    assert updated.base_price == 18000
    assert updated.detected_additions["transport_to_border"] == 400
    assert updated.detected_additions["insurance"] == 90


def test_labelled_assists_royalties_and_freight_amount_stay_out_of_invoice_value() -> None:
    """Other labelled Article 71 amounts should not become invoice value."""

    handler = _conversation_handler()
    analysis = InvoiceAnalysis(
        base_price=18000,
        currency="EUR",
        invoice_date="2026-05-26",
        incoterm="FCA",
        confidence=ConfidenceLevel.MEDIUM,
    )

    updated, changed = handler._merge_invoice_analysis_correction(
        analysis,
        "Freight amount 400 EUR. Buyer assists 250 EUR. Royalties 125 EUR.",
    )

    assert "invoice_value" not in changed
    assert "freight" in changed
    assert "assists" in changed
    assert "royalties" in changed
    assert updated.base_price == 18000
    assert updated.detected_additions["transport_to_border"] == 400
    assert updated.detected_additions["assists"] == 250
    assert updated.detected_additions["royalties"] == 125


def test_invoice_value_label_does_not_attach_to_prior_freight_amount() -> None:
    """Invoice value labels should bind to their own amount clause."""

    handler = _conversation_handler()
    analysis = InvoiceAnalysis(
        base_price=None,
        currency=None,
        invoice_date="2026-05-26",
        incoterm="FCA",
        missing_fields=["base_price", "currency", "freight_to_eu_border"],
        confidence=ConfidenceLevel.LOW,
    )

    updated, changed = handler._merge_invoice_analysis_correction(
        analysis,
        "Freight amount 400 EUR. Invoice value 18000 EUR.",
    )

    assert "invoice_value" in changed
    assert "freight" in changed
    assert updated.base_price == 18000
    assert updated.currency == "EUR"
    assert updated.detected_additions["transport_to_border"] == 400


def test_bg_invoice_date_only_does_not_replace_invoice_value() -> None:
    """Date-only corrections should not parse their numbers as invoice value."""

    handler = _conversation_handler()
    analysis = InvoiceAnalysis(
        base_price=18000,
        currency="EUR",
        invoice_date=None,
        incoterm="FCA",
        missing_fields=["invoice_date"],
        confidence=ConfidenceLevel.MEDIUM,
    )

    updated, changed = handler._merge_invoice_analysis_correction(
        analysis,
        "Дата на фактурата 24 май 2026.",
    )

    assert "invoice_value" not in changed
    assert "invoice_date" in changed
    assert updated.base_price == 18000
    assert updated.invoice_date == "2026-05-24"


def test_bare_bg_origin_reply_recalculates_and_keeps_named_place_blocker() -> None:
    """A bare country reply should update origin and continue to other blockers."""

    orchestrator = MagicMock()
    orchestrator._try_parse_date.return_value = None
    orchestrator._create_valuation_input.return_value = None
    orchestrator.calculate = AsyncMock(
        return_value=_valuation_result(
            finality="requires_input",
            missing_information=["incoterm_named_place"],
            calculation_blockers=[
                "CIF/CIP term detected but named place could not be determined. Confirm the named place.",
            ],
        )
    )
    session = SessionState(
        session_id="bg-origin-recalc",
        language="bg",
        stage=SessionStage.VALUATION,
        valuation_substage=ValuationSubStage.ASK_ORIGIN_COUNTRY,
        classification=_classification(),
        item=Item(description="Laptop computer", taric_code="8471300000", language="bg"),
        invoice_analysis=InvoiceAnalysis(
            base_price=18000,
            currency="EUR",
            invoice_date="2026-05-26",
            incoterm="CIF",
            confidence=ConfidenceLevel.MEDIUM,
        ),
    )

    response = _run(_conversation_handler(orchestrator).handle_valuation(session, "Япония"))

    assert session.item is not None
    assert session.item.country_of_origin == "JP"
    assert orchestrator.calculate.await_count == 1
    assert response.needs_input is True
    assert "мястото" in response.input_prompt.casefold()
    assert "произход" not in response.input_prompt.casefold()


def test_cif_named_place_blocker_asks_specific_next_question() -> None:
    """CIF/CIP without named place should ask specifically for that place."""

    handler = _conversation_handler()
    result = _valuation_result(
        finality="requires_input",
        missing_information=["incoterm_named_place"],
        calculation_blockers=[
            "CIF/CIP term detected but named place could not be determined. Confirm the named place.",
        ],
    )

    prompt = handler._valuation_result_prompt(
        result,
        "en",
        detail_text="incoterm_named_place",
    )

    assert "destination port or place" in prompt
    assert "country of origin" not in prompt.casefold()


class _NamedPlaceBlockerOrchestrator:
    """Minimal batch valuation engine that requires shipment Incoterm place."""

    async def calculate(
        self,
        input_data,
        item_info,
        strict_missing_data: bool = False,
    ) -> ValuationResult:
        """Raise the same strict blocker for every line."""

        raise ValueError(
            "BLOCKED: The valuation flow still needs explicit incoterm_named_place. "
            "Please provide the shipment Incoterm named place."
        )

    def apply_transport_data(self, val_input, transport):
        """Keep compatibility with BatchValuator's optional merge hook."""

        return val_input


def test_batch_named_place_blocker_is_consolidated_to_one_shipment_prompt() -> None:
    """Repeated line blockers should collapse to one shipment-level prompt."""

    job = BatchJob(
        job_id="batch-named-place",
        invoice_date=date(2026, 5, 26),
        items=[
            ProcessedLineItem(
                line_number=1,
                description="Laptop computer",
                taric_code="8471300000",
                origin_country="JP",
                invoice_value=1000,
                currency="EUR",
                incoterm="CIF",
            ),
            ProcessedLineItem(
                line_number=2,
                description="Laptop accessory",
                taric_code="8473308000",
                origin_country="JP",
                invoice_value=200,
                currency="EUR",
                incoterm="CIF",
            ),
        ],
    )
    valuator = BatchValuator(_NamedPlaceBlockerOrchestrator())

    first = _run(valuator.valuate_item(job.items[0], job=job))
    second = _run(valuator.valuate_item(job.items[1], job=job))

    assert first.status == ItemStatus.REQUIRES_INPUT
    assert second.status == ItemStatus.REQUIRES_INPUT
    all_missing = [field for item in job.items for field in item.missing_information]
    assert all_missing.count("shipment_incoterm_named_place") == 1
    assert "incoterm_named_place" not in all_missing


def test_chat_valuation_uses_labelled_freight_and_insurance_in_canonical_input() -> None:
    """Labelled CHAT additions should reach strict valuation without re-prompting."""

    captured_inputs = []
    orchestrator = MagicMock()
    orchestrator._try_parse_date.side_effect = lambda value: date.fromisoformat(str(value))

    async def _calculate(input_data, *_args, **_kwargs) -> ValuationResult:
        captured_inputs.append(input_data)
        return _valuation_result(Decimal("18490"))

    orchestrator.calculate = AsyncMock(side_effect=_calculate)
    session = SessionState(
        session_id="chat-labelled-costs",
        language="en",
        stage=SessionStage.VALUATION,
        classification=_classification(),
        item=Item(
            description="Laptop computer",
            taric_code="8471300000",
            country_of_origin="JP",
        ),
        invoice_analysis=InvoiceAnalysis(
            base_price=18000,
            currency="EUR",
            invoice_date="2026-05-26",
            incoterm="FCA",
            detected_additions={
                "transport_to_border": 400,
                "insurance": 90,
            },
            confidence=ConfidenceLevel.MEDIUM,
        ),
    )

    response = _run(_conversation_handler(orchestrator).handle_valuation(session, "calculate"))

    assert response.needs_input is False
    assert captured_inputs
    assert captured_inputs[0].freight_to_eu_border == Decimal("400")
    assert captured_inputs[0].insurance_cost == Decimal("90")
    assert captured_inputs[0].additions.transport_to_border == Decimal("0")
    assert captured_inputs[0].additions.insurance == Decimal("0")
    assert session.conversation_context.freight_to_eu_border == Decimal("400")
    assert session.conversation_context.insurance_cost == Decimal("90")


def main() -> None:
    """Run all reproduction assertions."""

    test_bg_invoice_value_and_fca_are_stored()
    test_bg_labelled_freight_and_insurance_do_not_replace_invoice_value()
    test_labelled_assists_royalties_and_freight_amount_stay_out_of_invoice_value()
    test_invoice_value_label_does_not_attach_to_prior_freight_amount()
    test_bg_invoice_date_only_does_not_replace_invoice_value()
    test_bare_bg_origin_reply_recalculates_and_keeps_named_place_blocker()
    test_cif_named_place_blocker_asks_specific_next_question()
    test_batch_named_place_blocker_is_consolidated_to_one_shipment_prompt()
    test_chat_valuation_uses_labelled_freight_and_insurance_in_canonical_input()


if __name__ == "__main__":
    main()
