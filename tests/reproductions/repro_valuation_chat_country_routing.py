"""Reproduce valuation chat country replies being mistaken for Incoterm places.

Run:
    python tests/reproductions/repro_valuation_chat_country_routing.py
"""

from unittest.mock import MagicMock

from customs_assistant.core.conversation import ConversationHandler
from customs_assistant.core.models import (
    ConfidenceLevel,
    InvoiceAnalysis,
    Item,
    SessionStage,
    SessionState,
    ValuationSubStage,
)


def main() -> None:
    """Assert a bare Bulgarian country reply routes to country_of_origin."""

    handler = ConversationHandler(
        classifier=MagicMock(),
        ecj_search=MagicMock(),
        origin_engine=MagicMock(),
        valuation_orchestrator=MagicMock(),
        context_extractor=MagicMock(),
        response_formatter=MagicMock(),
    )
    analysis = InvoiceAnalysis(
        base_price=9100,
        currency="CAD",
        invoice_date="2019-06-11",
        incoterm="CIF",
        confidence=ConfidenceLevel.HIGH,
    )
    session = SessionState(
        session_id="repro-valuation-country-routing",
        language="bg",
        stage=SessionStage.VALUATION,
        valuation_substage=ValuationSubStage.ASK_ORIGIN_COUNTRY,
        item=Item(description="Battery", taric_code="8507600015", language="bg"),
        invoice_analysis=analysis,
    )

    updated, changed = handler._merge_invoice_analysis_correction(analysis, "В Канада")

    assert changed == []
    assert updated.incoterm_named_place is None
    assert handler._apply_valuation_country_reply(session, "В Канада") is True
    assert session.item is not None
    assert session.item.country_of_origin == "CA"


if __name__ == "__main__":
    main()
