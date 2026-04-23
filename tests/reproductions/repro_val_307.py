"""
Reproduction script for VAL-307: Clean Up Scaling Language in Audit Trail.

Before fix: _convert_historical_result emits scaling language or
references adjustment_factor in result notes. After fix: it emits
quantity comparison notes referencing UCC IA Art. 141, and
adjustment_factor is removed from MethodBResult/MethodCResult.
"""
from decimal import Decimal
from datetime import date
from unittest.mock import MagicMock
import dataclasses

from customs_assistant.valuation.historical_goods_models import (
    HistoricalGoodRecord, MethodBResult, MethodCResult,
)
from customs_assistant.valuation.orchestrator import ValuationOrchestrator
from customs_assistant.core.models import ValuationResult


def make_orchestrator():
    calc = MagicMock()
    curr_svc = MagicMock()
    calc.currency_service = curr_svc
    return ValuationOrchestrator(calculator=calc)


def test_no_adjustment_factor_on_models():
    """adjustment_factor field must NOT exist on MethodBResult/MethodCResult."""
    b_fields = [f.name for f in dataclasses.fields(MethodBResult)]
    c_fields = [f.name for f in dataclasses.fields(MethodCResult)]
    assert "adjustment_factor" not in b_fields, "adjustment_factor must be removed from MethodBResult"
    assert "adjustment_factor" not in c_fields, "adjustment_factor must be removed from MethodCResult"
    print("PASS: adjustment_factor removed from models")


def test_quantity_match_note():
    """When query qty/unit matches historical exactly, emit Quantity match note."""
    orch = make_orchestrator()
    record = HistoricalGoodRecord(
        taric_code="1234567890",
        description="Widget",
        country_of_origin="CN",
        quantity=Decimal("100"),
        unit="kg",
        customs_value_eur=Decimal("500"),
    )
    result = MethodBResult(matched_record=record, adjusted_value_eur=Decimal("500"))
    val_result = orch._convert_historical_result(
        result, "EUR", date.today(),
        query_qty=Decimal("100"), query_unit="kg",
    )
    notes_str = " ".join(val_result.notes)
    assert "Quantity match: 100 kg" in notes_str, f"Expected quantity match note, got: {val_result.notes}"
    assert "UCC IA Art. 141" not in notes_str, "Quantity match should NOT reference Art. 141"
    assert "Scaled by" not in notes_str, "Scaling language must be removed"
    print("PASS: quantity match note emitted correctly")


def test_quantity_mismatch_note():
    """When query qty differs from historical, emit comparison note with Art. 141."""
    orch = make_orchestrator()
    record = HistoricalGoodRecord(
        taric_code="1234567890",
        description="Widget",
        country_of_origin="CN",
        quantity=Decimal("200"),
        unit="kg",
        customs_value_eur=Decimal("1000"),
    )
    result = MethodCResult(matched_record=record, adjusted_value_eur=Decimal("1000"))
    val_result = orch._convert_historical_result(
        result, "EUR", date.today(),
        query_qty=Decimal("50"), query_unit="kg",
    )
    notes_str = " ".join(val_result.notes)
    assert "Quantity comparison: query=50 kg, historical=200 kg" in notes_str, \
        f"Expected quantity comparison note, got: {val_result.notes}"
    assert "UCC IA Art. 141" in notes_str, "Mismatch must reference UCC IA Art. 141"
    assert "No automatic price adjustment applied" in notes_str
    assert "Scaled by" not in notes_str, "Scaling language must be removed"
    print("PASS: quantity comparison note with Art. 141 emitted correctly")


def test_unit_mismatch_note():
    """When units differ, emit comparison note with Art. 141 even if quantities match."""
    orch = make_orchestrator()
    record = HistoricalGoodRecord(
        taric_code="1234567890",
        description="Widget",
        country_of_origin="CN",
        quantity=Decimal("100"),
        unit="tonnes",
        customs_value_eur=Decimal("5000"),
    )
    result = MethodBResult(matched_record=record, adjusted_value_eur=Decimal("5000"))
    val_result = orch._convert_historical_result(
        result, "EUR", date.today(),
        query_qty=Decimal("100"), query_unit="kg",
    )
    notes_str = " ".join(val_result.notes)
    assert "UCC IA Art. 141" in notes_str, "Different units should trigger comparison note"
    print("PASS: unit mismatch triggers comparison note")


def test_no_scaling_language_in_notes():
    """Ensure no Scaled by or adjustment_factor appears anywhere in notes."""
    orch = make_orchestrator()
    record = HistoricalGoodRecord(
        taric_code="1234567890",
        description="Widget",
        country_of_origin="CN",
        quantity=Decimal("100"),
        unit="kg",
        customs_value_eur=Decimal("500"),
    )
    result = MethodBResult(
        matched_record=record,
        adjusted_value_eur=Decimal("500"),
        quantity_mismatch_warning="Warning: quantities differ",
    )
    val_result = orch._convert_historical_result(
        result, "EUR", date.today(),
        query_qty=Decimal("50"), query_unit="kg",
    )
    for note in val_result.notes:
        assert "Scaled by" not in note, f"Found scaling language in note: {note}"
        assert "adjustment_factor" not in note, f"Found adjustment_factor reference in note: {note}"
    print("PASS: no scaling language found in any note")


if __name__ == "__main__":
    test_no_adjustment_factor_on_models()
    test_quantity_match_note()
    test_quantity_mismatch_note()
    test_unit_mismatch_note()
    test_no_scaling_language_in_notes()
    print("\nAll VAL-307 reproduction tests passed!")