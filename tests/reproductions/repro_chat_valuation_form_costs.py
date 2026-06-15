"""Reproduce Chat-Valuation form costs being treated as missing."""

from customs_assistant.core.conversation import ConversationHandler
from customs_assistant.core.fact_builders import ValuationCanonicalFacts
from customs_assistant.core.models import ConfidenceLevel, InvoiceAnalysis
from customs_assistant.valuation.orchestrator import ValuationOrchestrator


def test_form_submitted_costs_satisfy_strict_valuation_inputs() -> None:
    """Form-labelled freight and insurance should satisfy strict cost checks."""

    handler = ConversationHandler(
        classifier=None,
        ecj_search=None,
        origin_engine=None,
        valuation_orchestrator=None,
        context_extractor=None,
        response_formatter=None,
    )
    analysis = InvoiceAnalysis(
        base_price=None,
        currency=None,
        invoice_date=None,
        incoterm=None,
        missing_fields=[
            "invoice value",
            "currency",
            "invoice date",
            "incoterm",
            "quantity",
        ],
        confidence=ConfidenceLevel.MEDIUM,
    )

    updated, changed_fields = handler._merge_invoice_analysis_correction(
        analysis,
        (
            "Стойност по фактура: 10000 EUR. Транспорт: 500 EUR. "
            "Застраховка: 123 EUR. Incoterm: CIF, Пристанище: Варна. "
            "Дата на фактура: 14/06/2026. Количество: 5. "
            "Мерна единица: бройки. Продажба: wholesale."
        ),
    )

    assert {"invoice_value", "freight", "insurance"}.issubset(changed_fields)
    val_input = ValuationCanonicalFacts.from_invoice_analysis(updated).to_input()

    assert ValuationOrchestrator._missing_explicit_costs(val_input) == []


def test_bg_structural_prompt_localizes_cost_blocker() -> None:
    """Freight/insurance blockers must not leak English into Bulgarian chat."""

    handler = ConversationHandler(
        classifier=None,
        ecj_search=None,
        origin_engine=None,
        valuation_orchestrator=None,
        context_extractor=None,
        response_formatter=None,
    )

    prompt = handler._valuation_structural_prompt(
        ValueError(
            "BLOCKED: The valuation flow still needs explicit freight cost to the EU border "
            "and insurance cost. Please provide these details before we calculate the customs value."
        ),
        "bg",
    )

    assert "freight cost to the EU border" not in prompt
    assert "insurance cost" not in prompt
    assert "customs value" not in prompt
    assert "транспорт до границата на ЕС" in prompt
    assert "застраховката" in prompt


if __name__ == "__main__":
    test_form_submitted_costs_satisfy_strict_valuation_inputs()
    test_bg_structural_prompt_localizes_cost_blocker()
