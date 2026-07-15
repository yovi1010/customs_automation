from __future__ import annotations

import pytest

from customs_assistant.misv.bg415a.business_rules import (
    BusinessRuleResult,
    ConformanceStatus,
    RuleSeverity,
    build_bg415a_conformance_report,
)


def _result(rule_id: str, status: ConformanceStatus, severity: RuleSeverity) -> BusinessRuleResult:
    return BusinessRuleResult(
        rule_id=rule_id,
        status=status,
        severity=severity,
        field_path="draft_scope",
        source_reference="synthetic source",
        message="PII-safe result",
        reviewer_action="Review the pinned evidence.",
    )


def test_report_accounts_for_results_and_blocks_unchecked_policy() -> None:
    report = build_bg415a_conformance_report(
        misv_release_id="misv-5.07-local-xsd",
        release_manifest_sha256="b" * 64,
        declaration_snapshot_sha256="a" * 64,
        xml_sha256="c" * 64,
        rule_set_version="bg415a-rules.v1",
        rule_coverage_sha256_value="e" * 64,
        enrichment_snapshot_sha256={"currency": "d" * 64},
        results=(
            _result("rule.pass", ConformanceStatus.PASSED, RuleSeverity.BLOCKING),
            _result("rule.fail", ConformanceStatus.FAILED, RuleSeverity.REVIEW),
            _result("rule.unchecked", ConformanceStatus.NOT_CHECKED, RuleSeverity.BLOCKING),
        ),
    )

    assert (report.checked_count, report.passed_count, report.failed_count, report.not_checked_count) == (2, 1, 1, 1)
    assert report.approval_blocked is True
    assert report.can_submit is False
    assert report.operator_notice == "Unsigned local review draft—not submitted/not accepted."
    assert "supplier" not in report.model_dump_json().lower()

    with pytest.raises(ValueError, match="accounting"):
        report.model_copy(update={"approval_blocked": False}).__class__.model_validate(
            {**report.model_dump(), "approval_blocked": False}
        )
