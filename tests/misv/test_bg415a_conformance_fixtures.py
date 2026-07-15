from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from customs_assistant.misv.bg415a.business_rules import (
    REQUIRED_BG415A_RULE_FAMILIES,
    CodeListSnapshot,
    ConformanceStatus,
    evaluate_bg415a_business_rules,
)
from customs_assistant.misv.bg415a.models import Bg415ADraftDeclaration
from customs_assistant.misv.release_manifest import PromotionGateReport
from tests.misv.test_bg415a_models import _synthetic_declaration_payload

CORPUS_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "bg415a" / "conformance_fixture_corpus.json"
NOW = datetime(2026, 7, 15, tzinfo=UTC)


def _currency_codes() -> CodeListSnapshot:
    return CodeListSnapshot.build(
        list_id="currency",
        version="synthetic-2026-07",
        retrieved_at=NOW - timedelta(hours=1),
        valid_until=NOW + timedelta(days=1),
        values=frozenset({"EUR"}),
        source_reference="synthetic offline currency fixture",
    )


def test_retained_accepted_and_rejected_cases_match_actual_local_rule_results() -> None:
    corpus = json.loads(CORPUS_PATH.read_text(encoding="utf-8"))

    assert corpus["fixture_kind"] == "synthetic"
    assert corpus["contains_customer_data"] is False
    assert "not Bulgarian Customs acceptance" in corpus["scope"]
    assert {case["expected_outcome"] for case in corpus["cases"]} == {"accepted", "rejected"}

    for case in corpus["cases"]:
        declaration = Bg415ADraftDeclaration.model_validate(_synthetic_declaration_payload())
        mutation = case["mutation"]
        if mutation is not None:
            assert mutation["field_path"] == "DECHEA.total_amount_invoiced"
            declaration = declaration.model_copy(
                update={
                    "dechea": declaration.dechea.model_copy(
                        update={"total_amount_invoiced": mutation["value"]}
                    )
                }
            )
        results = evaluate_bg415a_business_rules(
            declaration,
            currency_codes=_currency_codes(),
            evaluated_at=NOW,
        )
        failed = sorted(
            result.rule_id for result in results if result.status is ConformanceStatus.FAILED
        )
        assert failed == case["expected_failed_rule_ids"]
        assert any(result.status is ConformanceStatus.NOT_CHECKED for result in results)


def test_fixture_gate_is_bound_to_the_retained_corpus_bytes() -> None:
    payload = CORPUS_PATH.read_bytes()
    corpus = json.loads(payload)
    accepted = sum(case["expected_outcome"] == "accepted" for case in corpus["cases"])
    rejected = sum(case["expected_outcome"] == "rejected" for case in corpus["cases"])

    report = PromotionGateReport(
        gate_id="fixtures",
        manifest_sha256="a" * 64,
        runner_id="bg415a-local-conformance-fixture-runner",
        runner_version="v1",
        checked_at=NOW,
        checked_count=len(corpus["cases"]),
        failed_count=0,
        blocking_not_checked_count=0,
        accepted_fixture_count=accepted,
        rejected_fixture_count=rejected,
        fixture_corpus_id=corpus["fixture_id"],
        fixture_corpus_sha256=hashlib.sha256(payload).hexdigest(),
        passed=True,
    )

    assert report.accepted_fixture_count == 1
    assert report.rejected_fixture_count == 1
    assert report.covered_rule_families == ()
    assert REQUIRED_BG415A_RULE_FAMILIES
