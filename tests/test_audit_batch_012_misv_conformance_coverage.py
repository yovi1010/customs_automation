"""Regressions for AUDIT-BATCH-012 MISV conformance coverage."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from customs_assistant.misv.bg415a.business_rules import (
    REQUIRED_BG415A_RULE_FAMILIES,
    CodeListSnapshot,
    ConformanceStatus,
    evaluate_bg415a_business_rules,
)
from customs_assistant.misv.bg415a.models import Bg415ADraftDeclaration
from customs_assistant.misv.release_manifest import (
    ArtifactAvailability,
    MisvArtifactRecord,
    MisvReleaseManifest,
    PromotionGateReport,
    evaluate_release_promotion,
)
from tests.misv.test_bg415a_models import _synthetic_declaration_payload
from tests.misv.test_misv_release_manifest import _manifest, _promotion_evidence

NOW = datetime(2026, 7, 13, tzinfo=UTC)


def _codes() -> CodeListSnapshot:
    return CodeListSnapshot.build(
        list_id="currency",
        version="synthetic-2026-07",
        retrieved_at=NOW - timedelta(hours=1),
        valid_until=NOW + timedelta(days=1),
        values=frozenset({"EUR"}),
        source_reference="synthetic offline currency list",
    )


def test_referenced_release_artifact_requires_fingerprint_and_retention() -> None:
    """Externally retained artifacts remain exact, inspectable references."""

    artifact = MisvArtifactRecord(
        artifact_id="business-rules-workbook",
        availability=ArtifactAvailability.REFERENCED,
        sha256="a" * 64,
        source_status="inspected",
        external_reference="retention://misv/5.07/EO_Messages_5.07.xlsx",
        retention_policy_id="customs-release-evidence-v1",
        retention_status="approved",
    )

    assert artifact.relative_path is None
    assert artifact.external_reference.startswith("retention://")
    assert artifact.retention_status == "approved"


def test_release_promotion_rejects_missing_misv_evidence_despite_green_gates() -> None:
    """Passing synthetic runners cannot override missing authoritative artifacts."""

    manifest = MisvReleaseManifest.model_validate(
        {
            **_manifest("a" * 64),
            "authority_status": "authoritative_verified",
            "specialist_approval_status": "approved",
        }
    )

    decision = evaluate_release_promotion(
        manifest,
        _promotion_evidence(manifest),
    )

    assert decision.can_activate is False
    assert "required_artifacts" in decision.failed_gates
    assert "retention" in decision.failed_gates


def test_promotion_gate_requires_both_fixture_outcomes_and_full_rule_inventory() -> None:
    """A green label cannot hide missing national fixtures or rule families."""

    base = {
        "manifest_sha256": "a" * 64,
        "runner_id": "synthetic-runner",
        "runner_version": "v1",
        "checked_at": NOW,
        "failed_count": 0,
        "blocking_not_checked_count": 0,
        "passed": True,
    }
    with pytest.raises(ValueError, match="pass state"):
        PromotionGateReport(
            **base,
            gate_id="fixtures",
            checked_count=1,
            accepted_fixture_count=1,
            rejected_fixture_count=0,
            fixture_corpus_id="synthetic-incomplete-corpus",
            fixture_corpus_sha256="b" * 64,
        )
    with pytest.raises(ValueError, match="pass state"):
        PromotionGateReport(
            **base,
            gate_id="conformance",
            checked_count=len(REQUIRED_BG415A_RULE_FAMILIES) - 1,
            covered_rule_families=REQUIRED_BG415A_RULE_FAMILIES[:-1],
        )


def test_net_mass_and_package_totals_are_checked() -> None:
    """All header totals represented by the model reconcile to goods items."""

    declaration = Bg415ADraftDeclaration.model_validate(_synthetic_declaration_payload())
    passing = {
        result.rule_id: result
        for result in evaluate_bg415a_business_rules(
            declaration,
            currency_codes=_codes(),
            evaluated_at=NOW,
        )
    }

    assert passing["BG415A.BR.NET_MASS.001"].status is ConformanceStatus.PASSED
    assert passing["BG415A.BR.TOTAL_PACKAGES.001"].status is ConformanceStatus.PASSED

    changed = declaration.model_copy(
        update={
            "dechea": declaration.dechea.model_copy(
                update={
                    "total_net_mass_kg": "1.00",
                    "total_packages": 999,
                }
            )
        }
    )
    failing = {
        result.rule_id: result
        for result in evaluate_bg415a_business_rules(
            changed,
            currency_codes=_codes(),
            evaluated_at=NOW,
        )
    }

    assert failing["BG415A.BR.NET_MASS.001"].status is ConformanceStatus.FAILED
    assert failing["BG415A.BR.TOTAL_PACKAGES.001"].status is ConformanceStatus.FAILED


def test_required_national_rule_families_never_disappear_from_report() -> None:
    """Unsupported national rules remain explicit blocking not-checked results."""

    declaration = Bg415ADraftDeclaration.model_validate(_synthetic_declaration_payload())
    results = evaluate_bg415a_business_rules(
        declaration,
        currency_codes=_codes(),
        evaluated_at=NOW,
    )
    by_family = {result.rule_id.removeprefix("BG415A.BR.").rsplit(".", 1)[0]: result for result in results}

    assert set(REQUIRED_BG415A_RULE_FAMILIES) <= set(by_family)
    for family in (
        "SUPPLEMENTARY_UNIT",
        "DOCUMENT_CODE",
        "PROCEDURE_PREFERENCE",
        "GUARANTEE",
        "AUTHORIZATION",
        "TARIC_NTM_CURRENTNESS",
        "PARTY_IDENTIFIER",
        "CUSTOMS_OFFICE",
    ):
        assert by_family[family].status is ConformanceStatus.NOT_CHECKED
        assert "approved" in by_family[family].reviewer_action.casefold()


def test_bg415a_ui_states_xsd_valid_is_not_customs_acceptance() -> None:
    """The operator surface states the exact local-XSD trust boundary."""

    source = (Path(__file__).resolve().parents[1] / "app" / "main.py").read_text(encoding="utf-8")

    assert (
        "Local XSD validation checks XML structure only; it does not mean Bulgarian Customs accepted the declaration."
    ) in source
