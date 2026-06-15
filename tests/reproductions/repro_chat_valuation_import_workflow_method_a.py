"""Reproduce import workflow context not satisfying Method A sale-for-export."""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "src"
for path in (ROOT_DIR, SRC_DIR):
    path_text = str(path)
    if path_text not in sys.path:
        sys.path.insert(0, path_text)

from customs_assistant.core.conversation import ConversationHandler
from customs_assistant.core.models import (
    ConfidenceLevel,
    ConversationContext,
    InvoiceAnalysis,
    Item,
    SessionStage,
    SessionState,
)


def test_import_workflow_confirms_method_a_sale_for_export() -> None:
    """Import workflow context should satisfy the Method A sale-for-export fact."""

    handler = ConversationHandler(
        classifier=MagicMock(),
        ecj_search=MagicMock(),
        origin_engine=MagicMock(),
        valuation_orchestrator=MagicMock(),
        context_extractor=MagicMock(),
        response_formatter=MagicMock(),
    )
    session = SessionState(
        session_id="import-workflow",
        stage=SessionStage.VALUATION,
        item=Item(
            description="Test goods",
            taric_code="8507600018",
            country_of_origin="JP",
        ),
        invoice_analysis=InvoiceAnalysis(
            base_price=10000,
            currency="EUR",
            invoice_date="2026-06-12",
            incoterm="CIF",
            confidence=ConfidenceLevel.HIGH,
        ),
        conversation_context=ConversationContext(
            trade_direction="import",
            freight_to_eu_border=Decimal("500"),
            insurance_cost=Decimal("123"),
        ),
    )

    val_input = handler._build_val_input_with_conditions(session)

    assert session.conversation_context.sale_for_export_to_eu_confirmed is True
    assert val_input.method_a_eligibility is not None
    assert val_input.method_a_eligibility.sale_for_export_to_eu_confirmed is True


if __name__ == "__main__":
    test_import_workflow_confirms_method_a_sale_for_export()
