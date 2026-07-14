from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from customs_assistant.misv.bg415a.business_rules import (
    CodeListSnapshot,
    ConformanceStatus,
    evaluate_bg415a_business_rules,
)
from customs_assistant.misv.bg415a.models import Bg415ADraftDeclaration
from tests.misv.test_bg415a_models import _synthetic_declaration_payload

NOW = datetime(2026, 7, 12, tzinfo=UTC)


def _declaration() -> Bg415ADraftDeclaration:
    return Bg415ADraftDeclaration.model_validate(_synthetic_declaration_payload())


def _codes(*, values: frozenset[str] = frozenset({"EUR"}), stale: bool = False) -> CodeListSnapshot:
    return CodeListSnapshot.build(
        list_id="currency",
        version="synthetic-2026-07",
        retrieved_at=NOW - timedelta(days=1),
        valid_until=NOW - timedelta(seconds=1) if stale else NOW + timedelta(days=1),
        values=values,
        source_reference="synthetic approved currency snapshot",
    )


def test_rules_are_stable_and_cite_sources() -> None:
    results = evaluate_bg415a_business_rules(_declaration(), currency_codes=_codes(), evaluated_at=NOW)

    assert [result.rule_id for result in results] == sorted(result.rule_id for result in results)
    assert all(result.source_reference for result in results)
    by_id = {result.rule_id: result for result in results}
    for rule_id, clause in (
        ("BG415A.BR.TOTAL_ITEMS.001", "LC-ITEM-COUNT-001"),
        ("BG415A.BR.GROSS_MASS.001", "LC-GROSS-MASS-001"),
        ("BG415A.BR.NET_MASS.001", "LC-NET-MASS-001"),
        ("BG415A.BR.TOTAL_PACKAGES.001", "LC-PACKAGE-COUNT-001"),
        ("BG415A.BR.INVOICE_TOTAL.001", "LC-INVOICE-TOTAL-001"),
        ("BG415A.BR.NET_LE_GROSS.001", "LC-NET-GROSS-001"),
    ):
        assert by_id[rule_id].status is ConformanceStatus.PASSED
        assert by_id[rule_id].source_reference.endswith(f"clause {clause}")
    assert (
        next(result for result in results if result.rule_id == "BG415A.BR.CURRENCY.001").status
        is ConformanceStatus.PASSED
    )
    assert (
        next(result for result in results if result.rule_id == "BG415A.BR.DOCUMENT_CODE.001").status
        is ConformanceStatus.NOT_CHECKED
    )


def test_total_rule_fails_deterministically() -> None:
    declaration = _declaration()
    changed = declaration.model_copy(
        update={"dechea": declaration.dechea.model_copy(update={"total_amount_invoiced": "999.00"})}
    )

    results = evaluate_bg415a_business_rules(changed, currency_codes=_codes(), evaluated_at=NOW)

    assert (
        next(result for result in results if result.rule_id == "BG415A.BR.INVOICE_TOTAL.001").status
        is ConformanceStatus.FAILED
    )


def test_mass_rules_fail_deterministically() -> None:
    declaration = _declaration()
    first = declaration.goods_shipment.goods_items[0]
    bad_first = first.model_copy(
        update={"measures": first.measures.model_copy(update={"net_mass_kg": Decimal("9999.00")})}
    )
    shipment = declaration.goods_shipment.model_copy(
        update={"goods_items": (bad_first, *declaration.goods_shipment.goods_items[1:])}
    )
    changed = declaration.model_copy(
        update={
            "dechea": declaration.dechea.model_copy(
                update={
                    "total_gross_mass_kg": Decimal("1.00"),
                    "total_net_mass_kg": Decimal("1.00"),
                    "total_number_of_items": 99,
                    "total_packages": 99,
                }
            ),
            "goods_shipment": shipment,
        }
    )

    results = evaluate_bg415a_business_rules(changed, currency_codes=_codes(), evaluated_at=NOW)
    by_id = {result.rule_id: result for result in results}

    assert by_id["BG415A.BR.GROSS_MASS.001"].status is ConformanceStatus.FAILED
    assert by_id["BG415A.BR.NET_MASS.001"].status is ConformanceStatus.FAILED
    assert by_id["BG415A.BR.NET_LE_GROSS.001"].status is ConformanceStatus.FAILED
    assert by_id["BG415A.BR.TOTAL_PACKAGES.001"].status is ConformanceStatus.FAILED
    assert by_id["BG415A.BR.TOTAL_ITEMS.001"].status is ConformanceStatus.FAILED


def test_unavailable_authoritative_families_never_pass() -> None:
    results = evaluate_bg415a_business_rules(_declaration(), currency_codes=None, evaluated_at=NOW)

    assert (
        next(result for result in results if result.rule_id == "BG415A.BR.CURRENCY.001").status
        is ConformanceStatus.NOT_CHECKED
    )
    assert all(
        result.status is ConformanceStatus.NOT_CHECKED
        for result in results
        if result.rule_id.startswith(("BG415A.BR.GUARANTEE", "BG415A.BR.AUTHORIZATION", "BG415A.BR.TARIC_NTM"))
    )
