"""Reproduce valuation lineage stamping with mock item attributes.

Before the fix, ``ValuationOrchestrator._stamp_result`` passed implicit
``MagicMock`` item attributes into ``compute_decision_id``. The core lineage
hasher correctly rejected those arbitrary objects, crashing otherwise valid
valuation tests.
"""

from datetime import date
from decimal import Decimal
from pathlib import Path
import sys
from unittest.mock import MagicMock

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from customs_assistant.core.models import ValuationResult  # noqa: E402
from customs_assistant.valuation.models import ValuationInput  # noqa: E402
from customs_assistant.valuation.orchestrator import ValuationOrchestrator  # noqa: E402


def test_valuation_stamp_sanitizes_mock_item_info() -> None:
    """Valuation lineage should ignore mock-only item attributes."""
    orchestrator = ValuationOrchestrator.__new__(ValuationOrchestrator)
    orchestrator._model_provider = "mock"
    orchestrator._model_id = "mock-model"
    orchestrator._prompt_sha = "abc123def456"
    orchestrator._taric_version = "2026-01-01"

    result = ValuationResult(
        transaction_value=Decimal("100.00"),
        currency="EUR",
        customs_value=Decimal("100.00"),
        valuation_method="Transaction Value",
    )
    val_input = ValuationInput(
        base_price=Decimal("100.00"),
        currency="EUR",
        invoice_date=date(2026, 5, 18),
    )
    item_info = MagicMock()
    item_info.taric_code = "1234567890"

    orchestrator._stamp_result(result, val_input, item_info)

    assert result.decision_id.startswith("valuation-")


if __name__ == "__main__":
    test_valuation_stamp_sanitizes_mock_item_info()
