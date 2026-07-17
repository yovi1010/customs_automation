"""No-network acceptance coverage for the protected packet live runner."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from customs_assistant.batch.document_intelligence import (
    DocumentBundle,
    DocumentRole,
    DocumentType,
    ExtractionRunStatus,
    ExtractionRunTrace,
    ExtractionStage,
)
from customs_assistant.batch.models import (
    BatchJob,
    JobStatus,
    ProcessedLineItem,
    ProviderStageIdentity,
)
from tests.regression import packet_runner
from tests.regression.packet_runner import (
    LiveExecutionSource,
    LivePopulation,
    LiveStageTelemetry,
    PacketDocumentFixture,
    PacketLiveRawMap,
    PacketPageFixture,
    PacketRegressionManifest,
    PacketRunMode,
    PacketTriageGroupFixture,
    SafeErrorCategory,
    _assert_required_live_stages,
    _build_live_evaluation_report,
    _live_packet_processor,
    _live_stage_accumulators,
    _LiveStageAccumulator,
    _load_live_raw_map,
    _main_async,
    _MeasuredTaricProvider,
    _protected_metrics,
    _resolved_cli_mode,
    live_failure_payload,
    run_packet_regression,
    run_packet_regression_report,
)
from tools.run_set8_desktop_regression import (
    DesktopProviderIdentity,
    DesktopRegressionReport,
    _assert_protected_live,
    _cleanup_retained_reports,
    _primary_invoice_id,
    _provider_identities,
    _safe_directories,
)


def _manifest(packet_id: str = "SYNTHETIC-LIVE") -> PacketRegressionManifest:
    return PacketRegressionManifest(
        packet_id=packet_id,
        documents=[
            PacketDocumentFixture(
                file_id=1,
                filename="synthetic-primary.pdf",
                is_primary=True,
                pages=[PacketPageFixture(page_number=1, text="SYNTHETIC INVOICE")],
                triage_groups=[
                    PacketTriageGroupFixture(
                        document_type="commercial_invoice",
                        role="primary_goods_invoice",
                        page_range=[1],
                    )
                ],
            )
        ],
        classifications=[],
        valuations=[],
    )


def _write_raw_map(
    tmp_path: Path,
    manifest: PacketRegressionManifest,
    *,
    population: str = "approved_redacted_live",
    digest: str | None = None,
    raw_path: Path | None = None,
) -> tuple[Path, Path]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    raw = raw_path or (tmp_path / "protected.pdf")
    raw.write_bytes(b"%PDF synthetic protected live bytes")
    path = tmp_path / "packet-live-map.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": "packet_live_map.v1",
                "packet_id": manifest.packet_id,
                "corpus_version": "synthetic-test-v1",
                "population": population,
                "ocr_cost_per_page_usd": "0.001",
                "documents": [
                    {
                        "file_id": 1,
                        "path": str(raw.resolve()),
                        "sha256": digest or hashlib.sha256(raw.read_bytes()).hexdigest(),
                    }
                ],
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    return path, raw


def _runtime_stage(stage: str) -> LiveStageTelemetry:
    return LiveStageTelemetry(
        stage=stage,
        execution_source=LiveExecutionSource.RUNTIME,
        provider="runtime-provider",
        model="runtime-model",
        version="runtime-v1",
        adapter_invocation_count=1,
        provider_call_count=1,
        success_count=1,
        error_count=0,
        latency_total_ms=1,
        latency_p95_ms=1,
        cost_basis="not_available",
    )


def test_external_raw_map_requires_hash_existing_file_and_approved_population(
    tmp_path: Path,
) -> None:
    manifest = _manifest()
    map_path, raw_path = _write_raw_map(tmp_path, manifest)

    raw_map, paths = _load_live_raw_map(
        map_path,
        manifest,
        mode=PacketRunMode.PROTECTED_LIVE,
    )
    assert raw_map.population is LivePopulation.APPROVED_REDACTED_LIVE
    assert paths == {1: raw_path.resolve()}

    wrong_map, _ = _write_raw_map(
        tmp_path / "wrong",
        manifest,
        digest="0" * 64,
    )
    with pytest.raises(ValueError, match="checksum"):
        _load_live_raw_map(
            wrong_map,
            manifest,
            mode=PacketRunMode.PROTECTED_LIVE,
        )

    missing_map, missing_raw = _write_raw_map(tmp_path / "missing", manifest)
    missing_raw.unlink()
    with pytest.raises(ValueError, match="is missing"):
        _load_live_raw_map(
            missing_map,
            manifest,
            mode=PacketRunMode.PROTECTED_LIVE,
        )

    pilot_map, _ = _write_raw_map(
        tmp_path / "pilot",
        manifest,
        population="authorized_private_pilot",
    )
    with pytest.raises(ValueError, match="approved_redacted_live"):
        _load_live_raw_map(
            pilot_map,
            manifest,
            mode=PacketRunMode.PROTECTED_LIVE,
        )


def test_raw_map_and_documents_inside_repository_are_rejected() -> None:
    manifest = _manifest()

    with pytest.raises(ValueError, match="outside the Git worktree"):
        _load_live_raw_map(
            Path(__file__),
            manifest,
            mode=PacketRunMode.SHADOW_LIVE,
        )


def test_live_branch_never_calls_fixture_cache_or_replay_processor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest = _manifest()
    packet_dir = tmp_path / "packet"
    packet_dir.mkdir()
    (packet_dir / "manifest.json").write_text(
        manifest.model_dump_json(indent=2),
        encoding="utf-8",
    )
    (packet_dir / "expected_snapshot.json").write_text("{}", encoding="utf-8")
    map_path, _ = _write_raw_map(tmp_path / "map", manifest)
    monkeypatch.setenv(packet_runner.LIVE_PROVIDER_ENV_VAR, "1")
    monkeypatch.delenv("CUSTOMS_USE_MOCK_LLM", raising=False)

    async def live_sentinel(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("live branch reached")

    def forbidden(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("replay path must not run")

    monkeypatch.setattr(packet_runner, "_live_fixture_caches", live_sentinel)
    monkeypatch.setattr(packet_runner, "_fixture_caches", forbidden)
    monkeypatch.setattr(packet_runner, "_packet_processor", forbidden)

    with pytest.raises(RuntimeError, match="live branch reached"):
        asyncio.run(
            run_packet_regression(
                packet_dir,
                mode=PacketRunMode.PROTECTED_LIVE,
                raw_path_map=map_path,
            )
        )


def test_snapshot_comparison_api_rejects_live_modes_before_execution() -> None:
    with pytest.raises(ValueError, match="replay-only"):
        asyncio.run(
            run_packet_regression_report(
                "not-used",
                mode=PacketRunMode.SHADOW_LIVE,
            )
        )


def test_live_cli_rejects_snapshot_artifacts_before_execution() -> None:
    args = argparse.Namespace(
        mode=PacketRunMode.SHADOW_LIVE.value,
        live=False,
        live_provider=False,
        write_snapshot=True,
        comparison_report=False,
    )

    with pytest.raises(ValueError, match="cannot write or emit"):
        asyncio.run(_main_async(args))


def test_required_stage_ledger_rejects_replay_mock_and_replay_job_identity() -> None:
    stages = tuple(_runtime_stage(stage) for stage in packet_runner.REQUIRED_LIVE_STAGES)
    job = BatchJob(job_id="synthetic", status=JobStatus.PROCESSING)
    _assert_required_live_stages(stages, job)

    replayed = list(stages)
    replayed[0] = replayed[0].model_copy(
        update={"execution_source": LiveExecutionSource.REPLAY}
    )
    with pytest.raises(RuntimeError, match="replay execution"):
        _assert_required_live_stages(tuple(replayed), job)

    skipped = list(stages)
    skipped[0] = skipped[0].model_copy(
        update={"adapter_invocation_count": 0, "success_count": 0}
    )
    with pytest.raises(RuntimeError, match="was not exercised"):
        _assert_required_live_stages(tuple(skipped), job)

    job.provider_report = [
        ProviderStageIdentity(
            stage="classification",
            provider="offline_replay",
            model="packet-regression",
        )
    ]
    with pytest.raises(RuntimeError, match="replay identity"):
        _assert_required_live_stages(stages, job)


def test_origin_identity_names_actual_runtime_adapter() -> None:
    stage = _live_stage_accumulators()["origin"].to_telemetry()

    assert stage.provider == "DeclarationOriginWorkflow"
    assert stage.model == "content-repository-psr-adapter"
    assert stage.provider_call_count_scope == "not_applicable"


def test_live_processor_measures_context_llm_and_origin_workflow_boundaries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    stages = packet_runner._live_stage_accumulators()
    processor = _live_packet_processor(stages)

    assert (
        processor.assistant.classifier.context_engine._llm_provider
        is processor.assistant.classifier.llm
    )
    result = asyncio.run(
        processor.decision_pipeline._determine_origin_preferences(
            [],
            job=BatchJob(job_id="no-agreement", status=JobStatus.PROCESSING),
            bundle=object(),
            rule_provider=None,
        )
    )

    assert result == []
    assert stages["origin"].adapter_invocation_count == 1


def test_taric_partial_fallback_is_recorded_as_provider_error() -> None:
    class FallbackTaric:
        async def get_duty_rate_with_warnings(
            self,
            _taric_code: str,
            _origin_country: str,
            *,
            reference_date: object = None,
        ) -> SimpleNamespace:
            _ = reference_date
            return SimpleNamespace(fallbacks=[object()], lookup_outcome=None)

    stage = _LiveStageAccumulator(
        stage="taric",
        provider="TaricDutyService",
        model="eu-taric-measures",
        version="v1",
        provider_call_count_scope="adapter_boundary",
    )
    provider = _MeasuredTaricProvider(FallbackTaric(), stage)

    asyncio.run(provider.get_duty_rate_with_warnings("1234567890", "DE"))
    telemetry = stage.to_telemetry()

    assert telemetry.adapter_invocation_count == 1
    assert telemetry.provider_call_count == 1
    assert telemetry.provider_call_count_scope == "adapter_boundary"
    assert telemetry.error_count == 1
    assert telemetry.error_category is SafeErrorCategory.PROVIDER


def test_error_telemetry_never_serializes_exception_or_document_content() -> None:
    stage = _LiveStageAccumulator(
        stage="ocr",
        provider="runtime-provider",
        model="runtime-model",
        version="runtime-v1",
    )

    async def fail() -> str:
        raise RuntimeError(
            "SECRET COMPANY / C:/private/customer.pdf / amount 999999.00"
        )

    with pytest.raises(RuntimeError):
        asyncio.run(stage.measure(fail))
    payload = stage.to_telemetry().model_dump_json()

    assert stage.error_category is SafeErrorCategory.PROVIDER
    assert "SECRET COMPANY" not in payload
    assert "customer.pdf" not in payload
    assert "999999.00" not in payload

    failure_payload = json.dumps(
        live_failure_payload(PacketRunMode.PROTECTED_LIVE, RuntimeError(payload))
    )
    assert "SECRET COMPANY" not in failure_payload
    assert "customer.pdf" not in failure_payload
    assert "999999.00" not in failure_payload
    assert '"error_category": "provider"' in failure_payload


def test_protected_metrics_use_exact_denominators_and_never_hide_silent_loss() -> None:
    expected = {
        "normalized_declaration_lines": [
            {"line_id": "line-1", "value": "60.00 EUR", "currency": "EUR"},
            {"line_id": "line-2", "value": "40.00 EUR", "currency": "EUR"},
            {"line_id": "line-3", "value": "10.00 EUR", "currency": "EUR"},
        ],
        "selected_taric": [
            {"line_id": "line-1", "taric_code": "1234567890"},
            {"line_id": "line-2", "taric_code": "1234567890"},
        ],
    }
    actual = {
        "normalized_declaration_lines": [
            {"line_id": "line-1", "value": "60.00 EUR", "currency": "EUR"},
            {"line_id": "line-2", "value": "40.00 EUR", "currency": "EUR"},
        ],
        "selected_taric": [
            {"line_id": "line-1", "taric_code": "1234567890"},
            {"line_id": "line-2", "taric_code": "1234567890"},
        ],
        "taric_enrichment_state": [
            {
                "line_id": "line-1",
                "taric_code": "1234567890",
                "status": "checked",
                "effective_duty_rate": 0,
            },
            {
                "line_id": "line-2",
                "taric_code": "1234567890",
                "status": "not_checked",
                "effective_duty_rate": None,
            },
        ],
        "valuation_worksheet": {
            "total_customs_value_declaration_currency": "100.00",
            "lines": [
                {"declaration_currency_output": {"customs_value": "60.00"}},
                {"declaration_currency_output": {"customs_value": "40.00"}},
            ],
        },
        "canonical_readiness": {"status": "ready"},
    }
    job = BatchJob(
        job_id="metric-job",
        status=JobStatus.COMPLETE,
        items=[
            ProcessedLineItem(
                line_number=1,
                description="Synthetic line 1",
                taric_code="1234567890",
                origin_country="DE",
                invoice_value=60,
                currency="EUR",
                customs_value=60,
                duty_amount=0,
            ),
            ProcessedLineItem(
                line_number=2,
                description="Synthetic line 2",
                taric_code="1234567890",
                origin_country="DE",
                invoice_value=40,
                currency="EUR",
                customs_value=40,
                duty_amount=0,
            ),
        ],
    )

    metrics, critical = _protected_metrics(actual, expected, job)

    assert metrics["line_item_recall"].numerator == 2
    assert metrics["line_item_recall"].denominator == 3
    assert metrics["exact_money_currency_match"].value == 2 / 3
    assert metrics["taric_code_accuracy"].value == 1.0
    assert metrics["rate_retrieval_coverage"].value == 0.5
    assert metrics["valuation_reconciliation"].value == 1.0
    assert metrics["ui_backend_agreement"].value == 1.0
    assert critical == 3


def test_rate_coverage_counts_expected_lines_missing_from_actual_state() -> None:
    expected = {
        "normalized_declaration_lines": [
            {"line_id": "line-1"},
            {"line_id": "line-2"},
        ],
        "selected_taric": [
            {"line_id": "line-1", "taric_code": "1234567890"},
            {"line_id": "line-2", "taric_code": "1234567890"},
        ],
    }
    actual = {
        "normalized_declaration_lines": [
            {"line_id": "line-1"},
            {"line_id": "line-2"},
        ],
        "taric_enrichment_state": [
            {
                "line_id": "line-1",
                "taric_code": "1234567890",
                "status": "checked",
                "effective_duty_rate": 0,
            }
        ],
        "canonical_readiness": {"status": "needs_review"},
    }

    metrics, _ = _protected_metrics(
        actual,
        expected,
        BatchJob(job_id="rate-denominator", status=JobStatus.COMPLETE),
    )

    assert metrics["rate_retrieval_coverage"].numerator == 1
    assert metrics["rate_retrieval_coverage"].denominator == 2


def test_live_report_is_content_free_and_shadow_is_never_promotable() -> None:
    manifest = _manifest(packet_id="SECRET-COMPANY-PACKET")
    raw_map = PacketLiveRawMap(
        packet_id=manifest.packet_id,
        corpus_version="SECRET-COMPANY-CORPUS-v1",
        population=LivePopulation.AUTHORIZED_PRIVATE_PILOT,
        documents=[
            {
                "file_id": 1,
                "path": "C:/private/SECRET-COMPANY.pdf",
                "sha256": "1" * 64,
            }
        ],
    )
    actual = {
        "normalized_declaration_lines": [],
        "canonical_readiness": {"status": "blocked"},
    }
    report = _build_live_evaluation_report(
        manifest,
        mode=PacketRunMode.SHADOW_LIVE,
        raw_map=raw_map,
        stage_telemetry=tuple(
            _runtime_stage(stage) for stage in packet_runner.REQUIRED_LIVE_STAGES
        ),
        actual=actual,
        expected={"normalized_declaration_lines": []},
        job=BatchJob(job_id="secret", status=JobStatus.BLOCKED_BEFORE_DECISION),
    )
    payload = report.model_dump_json()

    assert report.can_promote is False
    assert "SECRET-COMPANY" not in payload
    assert "SECRET-COMPANY-CORPUS" not in payload
    assert "C:/private" not in payload


def test_live_report_references_persisted_extraction_runs_without_content() -> None:
    manifest = _manifest(packet_id="PRIVATE-PACKET-NAME")
    raw_map = PacketLiveRawMap(
        packet_id=manifest.packet_id,
        corpus_version="PRIVATE-CORPUS-NAME",
        population=LivePopulation.AUTHORIZED_PRIVATE_PILOT,
        documents=[
            {
                "file_id": 1,
                "path": "C:/private/customer-invoice.pdf",
                "sha256": "3" * 64,
            }
        ],
    )
    trace = ExtractionRunTrace(
        run_id="extract-opaque-001",
        document_id="doc-opaque-001",
        schema_document_type=DocumentType.COMMERCIAL_INVOICE,
        schema_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        prompt_version="document-object-extraction.v1",
        extractor_version="document-object-agent.v1",
        terminal_status=ExtractionRunStatus.NEEDS_REVIEW,
        first_failing_stage=ExtractionStage.VALIDATION,
    )
    job = BatchJob(
        job_id="protected-report",
        status=JobStatus.BLOCKED_BEFORE_DECISION,
        document_bundle=DocumentBundle(
            bundle_id="bundle-opaque-001",
            extraction_run_traces=[trace],
        ),
    )

    report = _build_live_evaluation_report(
        manifest,
        mode=PacketRunMode.SHADOW_LIVE,
        raw_map=raw_map,
        stage_telemetry=tuple(
            _runtime_stage(stage) for stage in packet_runner.REQUIRED_LIVE_STAGES
        ),
        actual={
            "normalized_declaration_lines": [],
            "canonical_readiness": {"status": "blocked"},
        },
        expected={"normalized_declaration_lines": []},
        job=job,
    )

    assert [reference.model_dump() for reference in report.extraction_run_refs] == [
        {
            "run_id": trace.run_id,
            "document_id": trace.document_id,
            "schema_document_type": DocumentType.COMMERCIAL_INVOICE,
            "terminal_status": ExtractionRunStatus.NEEDS_REVIEW,
            "first_failing_stage": ExtractionStage.VALIDATION,
            "prompt_version": "document-object-extraction.v1",
            "extractor_version": "document-object-agent.v1",
        }
    ]
    payload = report.model_dump_json()
    assert "PRIVATE-PACKET-NAME" not in payload
    assert "PRIVATE-CORPUS-NAME" not in payload
    assert "customer-invoice.pdf" not in payload


def test_protected_report_promotes_only_when_every_metric_is_exact() -> None:
    manifest = _manifest()
    raw_map = PacketLiveRawMap(
        packet_id=manifest.packet_id,
        corpus_version="approved-v1",
        population=LivePopulation.APPROVED_REDACTED_LIVE,
        documents=[
            {"file_id": 1, "path": "C:/private/approved.pdf", "sha256": "2" * 64}
        ],
        ocr_cost_per_page_usd="0.001",
    )
    expected = {
        "normalized_declaration_lines": [
            {
                "line_id": "line-1",
                "source_line_id": "invoice-line-1",
                "description": "Synthetic goods",
                "quantity": "10",
                "unit": "KG",
                "value": "100.00 EUR",
                "currency": "EUR",
            }
        ],
        "selected_taric": [
            {"line_id": "line-1", "taric_code": "1234567890"}
        ],
        "taric_enrichment_state": [
            {"line_id": "line-1", "effective_duty_rate": 0}
        ],
        "origin_result": [
            {
                "line_id": "line-1",
                "taric_code": "1234567890",
                "source_country": "DE",
                "destination_market": "BG",
                "status": "final",
                "non_preferential_origin_country": "DE",
                "finality": "final",
                "country_of_origin_status": "present",
            }
        ],
    }
    actual = {
        **expected,
        "taric_enrichment_state": [
            {
                "line_id": "line-1",
                "taric_code": "1234567890",
                "status": "checked",
                "effective_duty_rate": 0,
            }
        ],
        "valuation_worksheet": {
            "total_customs_value_declaration_currency": "100.00",
            "lines": [
                {"declaration_currency_output": {"customs_value": "100.00"}}
            ],
        },
        "canonical_readiness": {"status": "ready"},
    }
    job = BatchJob(
        job_id="promotion",
        status=JobStatus.COMPLETE,
        items=[
            ProcessedLineItem(
                line_number=1,
                description="Synthetic goods",
                taric_code="1234567890",
                origin_country="DE",
                invoice_value=100,
                currency="EUR",
                customs_value=100,
                duty_amount=0,
            )
        ],
    )

    report = _build_live_evaluation_report(
        manifest,
        mode=PacketRunMode.PROTECTED_LIVE,
        raw_map=raw_map,
        stage_telemetry=tuple(
            _runtime_stage(stage) for stage in packet_runner.REQUIRED_LIVE_STAGES
        ),
        actual=actual,
        expected=expected,
        job=job,
    )

    assert report.critical_silent_error_count == 0
    assert report.can_promote is True
    assert all(metric.value == 1.0 for metric in report.metrics.values())


def test_protected_metrics_reject_wrong_taric_rate_and_ordinal_only_match() -> None:
    expected = {
        "normalized_declaration_lines": [
            {
                "line_id": "decl-line-001",
                "source_line_id": "invoice-line-7",
                "description": "Correct goods",
                "quantity": 5,
                "unit": "KG",
                "value": "1,000.00 EUR",
                "currency": "EUR",
            }
        ],
        "selected_taric": [
            {"line_id": "decl-line-001", "taric_code": "1234567890"}
        ],
        "taric_enrichment_state": [
            {"line_id": "decl-line-001", "effective_duty_rate": "6.5"}
        ],
    }
    actual = {
        "normalized_declaration_lines": [
            {
                "line_id": "decl-line-001",
                "source_line_id": "different-source",
                "description": "Wrong goods",
                "quantity": 5,
                "unit": "KG",
                "value": "1000.0 EUR",
                "currency": "EUR",
            }
        ],
        "selected_taric": [
            {"line_id": "decl-line-001", "taric_code": "9999999999"}
        ],
        "taric_enrichment_state": [
            {
                "line_id": "decl-line-001",
                "taric_code": "9999999999",
                "status": "checked",
                "effective_duty_rate": "0",
            }
        ],
        "canonical_readiness": {"status": "ready"},
    }

    metrics, critical = _protected_metrics(
        actual,
        expected,
        BatchJob(job_id="wrong-legal-result", status=JobStatus.COMPLETE),
    )

    assert metrics["line_item_recall"].value == 0.0
    assert metrics["taric_code_accuracy"].value == 0.0
    assert metrics["duty_rate_accuracy"].value == 0.0
    assert critical > 0


def test_exact_money_metric_compares_decimal_amount_and_currency() -> None:
    expected = {
        "normalized_declaration_lines": [
            {
                "line_id": "line-1",
                "description": "Equivalent amount",
                "value": "20,250.00 EUR",
                "currency": "EUR",
            },
            {
                "line_id": "line-2",
                "description": "European thousands separator",
                "value": "20250.00 EUR",
                "currency": "EUR",
            },
        ]
    }
    actual = {
        "normalized_declaration_lines": [
            {
                "line_id": "other-ordinal",
                "description": "Equivalent amount",
                "value": "20250.0 EUR",
                "currency": "EUR",
            },
            {
                "line_id": "different-ordinal",
                "description": "European thousands separator",
                "value": "20.250 EUR",
                "currency": "EUR",
            },
        ],
        "canonical_readiness": {"status": "needs_review"},
    }

    metrics, _ = _protected_metrics(
        actual,
        expected,
        BatchJob(job_id="money-format", status=JobStatus.COMPLETE),
    )

    assert metrics["line_item_recall"].value == 1.0
    assert metrics["exact_money_currency_match"].value == 1.0


def test_exact_money_metric_preserves_three_decimal_currency_scale() -> None:
    expected = {
        "normalized_declaration_lines": [
            {
                "line_id": "line-1",
                "description": "KWD goods",
                "value": "1234 KWD",
                "currency": "KWD",
            }
        ]
    }
    actual = {
        "normalized_declaration_lines": [
            {
                "line_id": "line-9",
                "description": "KWD goods",
                "value": "1.234 KWD",
                "currency": "KWD",
            }
        ],
        "canonical_readiness": {"status": "ready"},
    }

    metrics, critical = _protected_metrics(
        actual,
        expected,
        BatchJob(job_id="kwd-scale", status=JobStatus.COMPLETE),
    )

    assert metrics["line_item_recall"].value == 1.0
    assert metrics["exact_money_currency_match"].value == 0.0
    assert critical > 0


def test_cli_modes_are_explicit_and_live_alias_is_unambiguous() -> None:
    base = {
        "mode": "replay",
        "live": False,
        "live_provider": False,
    }
    assert _resolved_cli_mode(argparse.Namespace(**base)) is PacketRunMode.REPLAY
    assert _resolved_cli_mode(
        argparse.Namespace(**{**base, "mode": "shadow-live"})
    ) is PacketRunMode.SHADOW_LIVE
    assert _resolved_cli_mode(
        argparse.Namespace(**{**base, "live": True})
    ) is PacketRunMode.PROTECTED_LIVE
    with pytest.raises(ValueError, match="cannot be combined"):
        _resolved_cli_mode(
            argparse.Namespace(**{**base, "mode": "shadow-live", "live": True})
        )


def test_desktop_runner_selects_primary_only_through_unambiguous_invoice_label() -> None:
    assert _primary_invoice_id(
        [(1, "SET8 Commercial Invoice.pdf"), (2, "SET8 Freight Invoice.pdf")]
    ) == 1
    with pytest.raises(ValueError, match="exactly one"):
        _primary_invoice_id([(1, "invoice-a.pdf"), (2, "invoice-b.pdf")])


def test_desktop_live_gate_rejects_any_mocked_required_stage() -> None:
    identities = {
        stage: DesktopProviderIdentity(
            provider="runtime-provider",
            model="runtime-model",
        )
        for stage in packet_runner.REQUIRED_LIVE_STAGES
    }
    identities["extraction"] = DesktopProviderIdentity(
        provider="mock-provider",
        model="fixture-model",
    )

    with pytest.raises(RuntimeError, match="extraction"):
        _assert_protected_live(identities)


def test_desktop_report_preserves_content_free_provider_versions() -> None:
    identities = _provider_identities(
        {
            "provider_report": [
                {
                    "stage": "extraction",
                    "provider": "runtime-provider",
                    "model": "runtime-model",
                    "prompt_versions": ["prompt-v3"],
                    "extractor_versions": ["extractor-v3"],
                    "terminal_status": "complete",
                }
            ]
        }
    )

    assert identities["extraction"] == DesktopProviderIdentity(
        provider="runtime-provider",
        model="runtime-model",
        prompt_versions=("prompt-v3",),
        extractor_versions=("extractor-v3",),
        terminal_status="complete",
    )


def test_desktop_report_directory_is_separate_and_retention_is_content_safe(
    tmp_path: Path,
) -> None:
    packet_dir = tmp_path / "packet"
    output_dir = tmp_path / "reports"
    packet_dir.mkdir()
    raw = packet_dir / "customer-invoice.pdf"
    raw.write_bytes(b"raw private bytes")
    packet, output = _safe_directories(packet_dir, output_dir)
    with pytest.raises(ValueError, match="separate"):
        _safe_directories(packet, packet / "reports")

    expired_report = output / "expired.desktop-regression.json"
    expired_screenshot = output / "expired.png"
    unrelated = output / "raw-customer-copy.pdf"
    for path in (expired_report, expired_screenshot, unrelated):
        path.write_text("synthetic", encoding="utf-8")
        os.utime(path, (1, 1))
    _cleanup_retained_reports(output, retention_days=30)

    assert not expired_report.exists()
    assert not expired_screenshot.exists()
    assert unrelated.exists()
    assert raw.read_bytes() == b"raw private bytes"


def test_desktop_report_serializes_only_redacted_metadata() -> None:
    report = DesktopRegressionReport(
        run_id="opaque-run-id",
        mode="protected_replay",
        created_at="2026-07-17T00:00:00Z",
        retention_days=30,
        document_count=9,
        job_status="complete",
        stages={"upload": "complete"},
        provider_identities={
            "ocr": DesktopProviderIdentity(provider="provider", model="model")
        },
        screenshot_names=("opaque-run-id-primary-selected.png",),
    )

    payload = report.model_dump_json()
    assert "customer" not in payload.casefold()
    assert "packet-dir" not in payload
    assert ".pdf" not in payload


def test_desktop_evaluation_metadata_route_is_owner_scoped_and_content_free() -> None:
    from starlette.testclient import TestClient

    from app.main import app, batch_processor
    from tests.batch_session_scope import bind_job_to_client

    batch_processor.clear_jobs()
    job = BatchJob(
        job_id="desktop-evaluation",
        status=JobStatus.COMPLETE,
        provider_report=[
            ProviderStageIdentity(
                stage="extraction",
                provider="runtime-provider",
                model="runtime-model",
                prompt_versions=["prompt-v3"],
                extractor_versions=["extractor-v3"],
            )
        ],
    )
    with TestClient(app) as client:
        batch_processor.jobs[job.job_id] = bind_job_to_client(client, job)
        response = client.get(f"/batch/evaluation-metadata/{job.job_id}")
        missing = client.get("/batch/evaluation-metadata/not-owned")

    assert response.status_code == 200
    assert response.json()["provider_report"] == [
        {
            "stage": "extraction",
            "provider": "runtime-provider",
            "model": "runtime-model",
            "prompt_versions": ["prompt-v3"],
            "extractor_versions": ["extractor-v3"],
            "terminal_status": None,
        }
    ]
    assert "description" not in response.text
    assert "document" not in response.text
    assert missing.status_code == 404


@pytest.mark.integration
@pytest.mark.live_packet_regression
@pytest.mark.skipif(
    not (
        os.getenv(packet_runner.LIVE_LLM_REGRESSION_ENV_VAR) == "1"
        and os.getenv("CUSTOMS_PROTECTED_PACKET_DIR")
        and os.getenv("CUSTOMS_PROTECTED_PACKET_RAW_MAP")
    ),
    reason="approved protected packet paths and explicit live gate are required",
)
def test_protected_live_packet_uses_only_runtime_stages() -> None:
    """Exercise one approved external corpus packet when explicitly authorized."""

    result = asyncio.run(
        run_packet_regression(
            os.environ["CUSTOMS_PROTECTED_PACKET_DIR"],
            mode=PacketRunMode.PROTECTED_LIVE,
            raw_path_map=os.environ["CUSTOMS_PROTECTED_PACKET_RAW_MAP"],
        )
    )

    assert result.snapshot == {}
    assert result.live_report is not None
    assert {stage.stage for stage in result.stage_telemetry} == set(
        packet_runner.REQUIRED_LIVE_STAGES
    )
    assert all(
        stage.execution_source is LiveExecutionSource.RUNTIME
        for stage in result.stage_telemetry
    )
