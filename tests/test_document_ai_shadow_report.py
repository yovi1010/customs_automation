from __future__ import annotations

from customs_assistant.testing.document_ai_eval import (
    ShadowObservation,
    build_shadow_report,
    render_evaluation_report_json,
)


def test_shadow_report_is_deterministic_redacted_and_never_changes_decision() -> None:
    observations = [
        ShadowObservation(
            failure_id="fail-002",
            document_family="commercial_invoice",
            template_cohort="scan",
            production_decision="needs_review",
            candidate_decision="ready",
            raw_text="ACME Ltd invoice 123 customer@example.com",
        ),
        ShadowObservation(
            failure_id="fail-001",
            document_family="packing_list",
            template_cohort="digital",
            production_decision="ready",
            candidate_decision="blocked",
            raw_text="Sensitive payload",
        ),
    ]

    first = build_shadow_report(observations)
    second = build_shadow_report(list(reversed(observations)))

    assert render_evaluation_report_json(first) == render_evaluation_report_json(second)
    payload = render_evaluation_report_json(first)
    assert "ACME" not in payload
    assert "customer@example.com" not in payload
    assert [item.production_decision for item in first.observations] == ["ready", "needs_review"]
    assert all(item.disposition == "needs_review" for item in first.observations)
