from __future__ import annotations

from customs_assistant.misv.bg415a.workbook_catalog import (
    bundled_bg415a_workbook_catalog_path,
    load_bg415a_workbook_catalog,
    workbook_coverage_sha256,
)


def test_official_bg415a_workbook_inventory_cannot_be_mistaken_for_full_coverage() -> None:
    catalog = load_bg415a_workbook_catalog(bundled_bg415a_workbook_catalog_path())

    assert catalog.worksheet_entry_count == 358
    assert catalog.referenced_rule_count == 150
    assert len(catalog.referenced_rules) == 150
    assert catalog.defined_rule_count == 238
    assert catalog.cl_nl_reference_count == 41
    assert catalog.pseudo_list_ids == ("RATES",)
    assert catalog.raw_optionality_counts.cyrillic_optional == 12
    assert catalog.normalized_optionality_counts.optional == 81
    assert catalog.implemented_catalog.entry_count == 63
    assert catalog.implemented_catalog.workbook_row_count == 61
    assert catalog.implemented_catalog.referenced_rule_count == 57
    assert catalog.is_full_workbook_coverage is False
    assert workbook_coverage_sha256(catalog)


def test_undefined_official_rule_remains_explicit_and_blocking() -> None:
    catalog = load_bg415a_workbook_catalog(bundled_bg415a_workbook_catalog_path())
    by_id = {rule.rule_id: rule for rule in catalog.referenced_rules}

    assert by_id["RBG010"].source_rows == (267,)
    assert by_id["RBG010"].definition_row is None
    assert by_id["RBG010"].coverage_status == "source_missing"
    assert all(rule.coverage_status != "implemented" for rule in catalog.referenced_rules)
    assert any(anomaly.code == "undefined_rule_rbg010" for anomaly in catalog.anomalies)
    assert catalog.current_code_list_status == "not_checked"
