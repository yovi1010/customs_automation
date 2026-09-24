from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from customs_assistant.batch.document_intelligence import (
    DocumentBundle,
    DocumentObjectExtractionAgent,
)
from customs_assistant.batch.document_intelligence.extraction_shadow import (
    ExtractionShadowStore,
)
from customs_assistant.batch.document_intelligence.review_state import (
    initialize_packet_review_state,
)
from customs_assistant.core.config import CustomsConfig, reset_config, set_config
from customs_assistant.core.extraction_profiles import (
    CANDIDATE_R3_EXTRACTION_PROFILE,
    LEGACY_EXTRACTION_PROFILE,
    MISTRAL_LUNA_V1_EXTRACTION_PROFILE,
    ExtractionProfileActivationStore,
    ExtractionPromotionEvidence,
)
from customs_assistant.testing.document_ai_eval import (
    EvaluationEvidence,
    EvaluationReport,
    LiveEvalMetadata,
    PromotionPolicy,
    build_extraction_promotion_evidence,
    evaluate_report_thresholds,
)

NOW = datetime(2026, 7, 17, 12, tzinfo=UTC)


def _evidence(**updates: object) -> ExtractionPromotionEvidence:
    payload: dict[str, object] = {
        "evaluation_status": "approved",
        "evaluation_report_sha256": "a" * 64,
        "sample_count": 500,
        "global_gates_passed": True,
        "supported_family_gates_passed": True,
        "new_failure_clusters_reviewed": True,
        "unknown_critical_failure_count": 0,
        "rollback_profile_version": LEGACY_EXTRACTION_PROFILE.version,
        "rollback_profile_readable_until": NOW + timedelta(days=91),
    }
    payload.update(updates)
    return ExtractionPromotionEvidence.model_validate(payload)


@pytest.mark.asyncio
async def test_profile_binds_every_extraction_component_and_active_trace(tmp_path) -> None:
    config = CustomsConfig(
        extraction_profile="candidate_r3",
        extraction_shadow_enabled=False,
        batch_job_repository_path=str(tmp_path / "jobs.sqlite"),
        batch_file_repository_path=str(tmp_path / "files.sqlite"),
    )
    set_config(config)
    try:
        profile = config.active_extraction_profile
        assert profile == CANDIDATE_R3_EXTRACTION_PROFILE
        assert {
            profile.evidence_pack_version,
            profile.prompt_version,
            profile.parser_version,
            profile.fusion_version,
            profile.coverage_version,
            profile.repair_policy_version,
        }
        bundle = await DocumentObjectExtractionAgent(enabled=False).enrich_bundle(
            ocr_text="synthetic input",
            filename="synthetic.txt",
            base_bundle=DocumentBundle(),
        )
        assert bundle.extraction_run_traces[-1].extraction_profile_version == profile.version
    finally:
        reset_config()


def test_activation_is_fail_closed_and_append_only(tmp_path) -> None:
    store = ExtractionProfileActivationStore(tmp_path / "activation.sqlite")
    with pytest.raises(ValueError, match="insufficient_sample_size"):
        store.activate(
            profile_name="candidate_r3",
            evidence=_evidence(sample_count=0),
            actor_id="engineering-owner",
            occurred_at=NOW,
        )
    with pytest.raises(ValueError, match="unknown_critical_failure"):
        store.activate(
            profile_name="candidate_r3",
            evidence=_evidence(unknown_critical_failure_count=1),
            actor_id="engineering-owner",
            occurred_at=NOW,
        )
    with pytest.raises(ValueError, match="missing_rollback_pointer"):
        store.activate(
            profile_name="candidate_r3",
            evidence=_evidence(rollback_profile_version=None),
            actor_id="engineering-owner",
            occurred_at=NOW,
        )

    event = store.activate(
        profile_name="candidate_r3",
        evidence=_evidence(),
        actor_id="engineering-owner",
        occurred_at=NOW,
    )

    assert event.profile_version == CANDIDATE_R3_EXTRACTION_PROFILE.version
    assert event.prior_profile_version == LEGACY_EXTRACTION_PROFILE.version
    assert event.shadow_enabled is False
    assert store.events() == (event,)
    altered_payload = event.model_dump(mode="json")
    altered_payload["actor_id"] = "different-actor"
    with pytest.raises(ValueError, match="event hash"):
        type(event).model_validate(altered_payload)
    with (
        sqlite3.connect(store.path) as connection,
        pytest.raises(
            sqlite3.IntegrityError,
            match="append-only",
        ),
    ):
        connection.execute(
            "UPDATE extraction_profile_events SET event_json = ? WHERE sequence = 1",
            ("{}",),
        )


def test_two_packet_evidence_cannot_activate_mistral_luna_profile(tmp_path) -> None:
    store = ExtractionProfileActivationStore(tmp_path / "activation.sqlite")

    with pytest.raises(ValueError, match="insufficient_sample_size"):
        store.activate(
            profile_name=MISTRAL_LUNA_V1_EXTRACTION_PROFILE.name,
            evidence=_evidence(sample_count=2),
            actor_id="engineering-owner",
            occurred_at=NOW,
        )

    assert store.events() == ()


def test_promotion_decision_cannot_be_reused_for_another_report() -> None:
    metadata = LiveEvalMetadata(
        provider="provider",
        model="model",
        prompt_version="prompt-v1",
        parser_version="parser-v1",
        config_version="config-v1",
        code_version="code-v1",
        corpus_version="corpus-v1",
    )
    report = EvaluationReport(
        metadata=metadata,
        rollback_metadata=metadata,
        evidence=EvaluationEvidence(
            evaluation_kind="golden",
            population="synthetic_golden",
            prediction_source="runtime_workflow",
            evaluated_packet_count=1,
            required_packet_count=1,
            evaluated_required_packet_count=1,
        ),
        sample_count=1,
        metrics={},
        cohorts=[],
    )
    decision = evaluate_report_thresholds(report, PromotionPolicy())
    altered_report = report.model_copy(update={"sample_count": 2})

    with pytest.raises(ValueError, match="exact evaluation report"):
        build_extraction_promotion_evidence(
            report=altered_report,
            decision=decision,
            new_failure_clusters_reviewed=True,
            rollback_profile_version=LEGACY_EXTRACTION_PROFILE.version,
            rollback_profile_readable_until=NOW + timedelta(days=91),
        )


@pytest.mark.asyncio
async def test_integrated_shadow_never_enters_authoritative_bundle(tmp_path) -> None:
    shadow_path = tmp_path / "shadow.sqlite"
    config = CustomsConfig(
        extraction_profile="legacy",
        extraction_shadow_enabled=True,
        extraction_shadow_sample_percent=100,
        extraction_shadow_store_path=str(shadow_path),
        batch_job_repository_path=str(tmp_path / "jobs.sqlite"),
        batch_file_repository_path=str(tmp_path / "files.sqlite"),
    )
    set_config(config)
    base = DocumentBundle()
    before = base.model_dump(mode="json")
    try:
        active = await DocumentObjectExtractionAgent(enabled=False).enrich_bundle(
            ocr_text="synthetic shadow input",
            filename="synthetic.txt",
            base_bundle=base,
        )
    finally:
        reset_config()

    assert base.model_dump(mode="json") == before
    assert len(active.extraction_run_traces) == 1
    assert active.extraction_run_traces[0].extraction_profile_version == LEGACY_EXTRACTION_PROFILE.version
    ledger, _ = initialize_packet_review_state(
        packet_id="packet-1",
        owner_id="owner-1",
        bundle=active,
        created_at=NOW,
    )
    assert ledger.current_snapshot.schema_versions["extraction_profile"] == LEGACY_EXTRACTION_PROFILE.version
    reports = ExtractionShadowStore(shadow_path).reports()
    assert len(reports) == 1
    assert reports[0].candidate_profile_version == CANDIDATE_R3_EXTRACTION_PROFILE.version
