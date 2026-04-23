"""
VAL-107: Warn on Method F Matches When Query Origin is Unknown

Reproduction test: verifies that _append_origin_mismatch_warning emits a
warning when item_info.country_of_origin is None, instead of silently
skipping because the guard clause 'if item_origin and record_origin'
evaluates to False.
"""

from decimal import Decimal
from unittest.mock import MagicMock

from customs_assistant.valuation.orchestrator import ValuationOrchestrator
from customs_assistant.core.models import ValuationResult, Item


def _make_orchestrator():
    """Create a bare orchestrator for testing internal helpers."""
    orch = ValuationOrchestrator.__new__(ValuationOrchestrator)
    return orch


def _make_item(origin=None):
    """Item with None country_of_origin (the problematic case)."""
    item = MagicMock()
    item.taric_code = "1234567890"
    item.country_of_origin = origin
    item.description = "Test widget"
    return item


def _make_record(origin="CN"):
    """Historical record with a known origin."""
    record = MagicMock()
    record.country_of_origin = origin
    return record


def test_origin_mismatch_warning_when_item_origin_is_none():
    """
    BEFORE FIX: _append_origin_mismatch_warning silently returned with
    no warning when item_origin was None (guard evaluated to False).

    AFTER FIX: a warning is appended about unknown origin and audit risk.
    """
    orch = _make_orchestrator()
    result = ValuationResult(
        transaction_value=Decimal("0"),
        currency="EUR",
        customs_value=Decimal("1000"),
        valuation_method="Method F - Flexible Identical Goods",
        notes=[],
    )
    item = _make_item(origin=None)
    record = _make_record(origin="CN")

    orch._append_origin_mismatch_warning(result, record, item)

    assert any(
        "unknown" in note.lower() and "audit risk" in note.lower()
        for note in result.notes
    ), f"Expected warning about unknown origin, got: {result.notes}"


def test_origin_mismatch_warning_when_origins_differ():
    """
    Existing behaviour (cross-origin mismatch) must still work.
    """
    orch = _make_orchestrator()
    result = ValuationResult(
        transaction_value=Decimal("0"),
        currency="EUR",
        customs_value=Decimal("1000"),
        valuation_method="Method F - Flexible Identical Goods",
        notes=[],
    )
    item = _make_item(origin="US")
    record = _make_record(origin="CN")

    orch._append_origin_mismatch_warning(result, record, item)

    assert any(
        "different country of origin" in note.lower()
        for note in result.notes
    ), f"Expected cross-origin warning, got: {result.notes}"


def test_no_warning_when_origins_match():
    """
    No warning needed when origins are the same and both known.
    """
    orch = _make_orchestrator()
    result = ValuationResult(
        transaction_value=Decimal("0"),
        currency="EUR",
        customs_value=Decimal("1000"),
        valuation_method="Method F - Flexible Identical Goods",
        notes=[],
    )
    item = _make_item(origin="CN")
    record = _make_record(origin="CN")

    orch._append_origin_mismatch_warning(result, record, item)

    assert len(result.notes) == 0, f"Expected no warnings, got: {result.notes}"