"""UI surface tests for SPR-039 valuation cascade review rendering."""

from datetime import date
from decimal import Decimal

from fasthtml.core import to_xml

from app.pages.batch.fasthtml_routes import ItemDetailPanel
from app.pages.chat.fasthtml_routes import ValuationState
from customs_assistant.batch.models import ProcessedLineItem
from customs_assistant.core.models import ValuationResult
from customs_assistant.valuation.cascade_review import build_valuation_cascade_review
from customs_assistant.valuation.models import ValuationInput


def _review_payload() -> dict[str, object]:
    """Return a serialized cascade review payload for UI tests."""
    val_input = ValuationInput(
        base_price=Decimal("1000.00"),
        currency="EUR",
        invoice_date=date(2026, 5, 1),
        incoterm="DDP",
    )
    val_input.ddp_deduction_pending = True
    result = ValuationResult(
        transaction_value=Decimal("0"),
        currency="EUR",
        customs_value=Decimal("0"),
        valuation_method="Requires More Information",
        next_required_method="D",
        fallback_reason="Methods A, B, and C did not produce a result. Method D requires resale data.",
    )
    return build_valuation_cascade_review(val_input, result).model_dump(mode="python")


def test_chat_valuation_state_renders_cascade_review_surface() -> None:
    """Chat valuation panel renders the Article 70-74 cascade review."""
    html = to_xml(
        ValuationState(
            {
                "valuation": {
                    "valuation_method": "Requires More Information",
                    "next_required_method": "D",
                    "customs_value": 0.0,
                    "duty_rate": None,
                    "duty_amount": None,
                    "breakdown": {"steps": []},
                    "cascade_review": _review_payload(),
                },
            }
        )
    ).lower()

    assert "ucc article 70-74 cascade" in html
    assert "method d - deductive value" in html
    assert "manual method d/e/f inputs" in html
    assert "incoterm logic" in html
    assert "related-party check" in html


def test_batch_detail_panel_renders_cascade_review_surface() -> None:
    """Batch item detail panel renders the valuation cascade review contract."""
    item = ProcessedLineItem(
        line_number=1,
        description="Review item",
        invoice_value=1000.0,
        currency="EUR",
        taric_code="8471300000",
        origin_country="CN",
        valuation_method_used="Requires More Information",
        valuation_cascade_review=_review_payload(),
    )

    html = to_xml(ItemDetailPanel("job-1", 0, item)).lower()

    assert "ucc article 70-74 cascade" in html
    assert "method d - deductive value" in html
    assert "manual method d/e/f inputs" in html
    assert "ddp may include eu duties and taxes" in html
