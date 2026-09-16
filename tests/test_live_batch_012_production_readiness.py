"""LIVE-BATCH-012 production dependency readiness regressions."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from customs_assistant.core.config import (
    DEVELOPMENT_SESSION_SECRET,
    CustomsConfig,
    DeploymentEnvironment,
    ECJSearchMode,
    LLMProvider,
    ModelConfig,
    resolve_deployment_environment,
    validate_session_secret,
)
from customs_assistant.core.startup_diagnostics import (
    PRODUCTION_READINESS_COMPONENTS,
    ProductionReadinessMode,
    RuntimeReadinessFreshness,
    StartupComponent,
    StartupComponentStatus,
    StartupDiagnosticItem,
    StartupDiagnosticsReport,
    _inspect_llm,
    _inspect_ocr,
    _inspect_origin_index,
    _inspect_product_master,
    _inspect_schema_release,
    _inspect_taric_content,
    build_production_readiness,
    build_production_readiness_sync,
)
from customs_assistant.observability.models import HealthStatus


def test_protected_environments_reject_missing_blank_and_development_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Protected modes must never accept the known development fallback."""

    monkeypatch.delenv("SESSION_SECRET", raising=False)
    for environment in ("prod", "production", "demo", "beta"):
        for secret in (None, "", "   ", DEVELOPMENT_SESSION_SECRET):
            with pytest.raises(ValueError, match="SESSION_SECRET"):
                validate_session_secret(environment, secret)

    assert resolve_deployment_environment("production") is DeploymentEnvironment.PRODUCTION
    assert validate_session_secret("prod", "production-secret-value") == "production-secret-value"


def test_development_mode_preserves_explicit_or_fallback_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Development remains usable without weakening protected environments."""

    monkeypatch.delenv("SESSION_SECRET", raising=False)
    assert validate_session_secret("dev", None) == DEVELOPMENT_SESSION_SECRET
    assert validate_session_secret("development", "local-override") == "local-override"
    with pytest.raises(ValueError, match="CUSTOMS_ENV"):
        resolve_deployment_environment("prd-typo")


@pytest.mark.asyncio
async def test_sync_production_readiness_builder_works_inside_running_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The sync compatibility wrapper resolves safely from async callers."""

    expected = _diagnostics_with_statuses({})

    async def available_diagnostics(**_kwargs: object) -> StartupDiagnosticsReport:
        return expected

    monkeypatch.setattr(
        "customs_assistant.core.startup_diagnostics.build_startup_diagnostics",
        available_diagnostics,
    )

    report = build_production_readiness_sync(environment="prod")

    assert report.freshness is RuntimeReadinessFreshness.CURRENT
    assert report.last_checked_at == expected.generated_at


@pytest.mark.asyncio
async def test_public_readiness_contract_has_exact_six_components_and_three_modes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The public contract is stable and derives all three deployment modes."""

    available = _diagnostics_with_statuses({})

    async def available_diagnostics(**_kwargs: object) -> StartupDiagnosticsReport:
        return available

    monkeypatch.setattr(
        "customs_assistant.core.startup_diagnostics.build_startup_diagnostics",
        available_diagnostics,
    )
    developer = await build_production_readiness(environment="dev")
    production = await build_production_readiness(environment="prod")

    assert developer.mode is ProductionReadinessMode.DEVELOPER
    assert developer.production_ready is False
    assert production.mode is ProductionReadinessMode.PRODUCTION_READY
    assert production.production_ready is True
    assert tuple(item.component for item in production.components) == PRODUCTION_READINESS_COMPONENTS
    assert {item.component.value for item in production.components} == {
        "product_master",
        "origin_index",
        "ocr",
        "llm",
        "taric_content",
        "schema_release",
    }

    degraded_diagnostics = _diagnostics_with_statuses(
        {StartupComponent.SCHEMA_RELEASE: StartupComponentStatus.WARNING}
    )

    async def degraded_builder(**_kwargs: object) -> StartupDiagnosticsReport:
        return degraded_diagnostics

    monkeypatch.setattr(
        "customs_assistant.core.startup_diagnostics.build_startup_diagnostics",
        degraded_builder,
    )
    degraded = await build_production_readiness(environment="prod")
    assert degraded.mode is ProductionReadinessMode.DEGRADED_REVIEW
    assert degraded.degraded_components == (StartupComponent.SCHEMA_RELEASE,)


@pytest.mark.asyncio
async def test_public_readiness_dto_excludes_internal_paths_messages_and_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Public health JSON must not expose paths or raw diagnostic details."""

    marker = "SYNTHETIC_SECRET_MARKER"
    diagnostics = _diagnostics_with_statuses(
        {},
        path=f"C:/Users/customer/{marker}",
        message=marker,
        version=f"C:/private/{marker}",
    )

    async def fake_builder(**_kwargs: object) -> StartupDiagnosticsReport:
        return diagnostics

    monkeypatch.setattr(
        "customs_assistant.core.startup_diagnostics.build_startup_diagnostics",
        fake_builder,
    )
    report = await build_production_readiness(environment="prod")
    payload = report.model_dump_json()

    assert marker not in payload
    assert "C:/Users" not in payload
    assert '"path"' not in payload
    assert '"message"' not in payload
    assert '"version":"C:' not in payload


def test_missing_ocr_and_llm_credentials_are_reported_without_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Configuration probes fail closed without constructing provider clients."""

    for key in (
        "MISTRAL_API_KEY",
        "OPENAI_API_KEY",
        "CUSTOMS_USE_MOCK_LLM",
    ):
        monkeypatch.delenv(key, raising=False)
    openai = ModelConfig(provider=LLMProvider.OPENAI, model="fixture-model")
    config = CustomsConfig(
        classification=openai,
        origin=openai,
        valuation=openai,
        mistral_api_key=None,
    )

    assert _inspect_ocr(config, required=True).status is StartupComponentStatus.MISSING
    assert _inspect_llm(config, required=True).status is StartupComponentStatus.MISSING


def test_product_master_table_with_wrong_schema_is_not_available(tmp_path: Path) -> None:
    """A same-named but unusable table must not make product reuse healthy."""

    db_path = tmp_path / "product_master.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE product_master_records(id INTEGER PRIMARY KEY)")

    item = _inspect_product_master(db_path, required=True)

    assert item.status is StartupComponentStatus.ERROR


def test_taric_manifest_without_valid_database_is_not_available(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A manifest alone must not make invalid TARIC runtime content healthy."""

    content_dir = tmp_path / "regulatory_content"
    content_dir.mkdir()
    db_path = content_dir / "content.db"
    db_path.write_bytes(b"not-a-sqlite-database")
    manifest_path = content_dir / "manifest.json"
    manifest_path.write_text(
        json.dumps({"corpus_version": "fixture", "source_checksums": {}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("CUSTOMS_REGULATORY_CONTENT_DB", str(db_path))
    monkeypatch.setenv("CUSTOMS_REGULATORY_CONTENT_MANIFEST", str(manifest_path))

    item = _inspect_taric_content(CustomsConfig(data_path=str(tmp_path)), required=True)
    assert item.status is StartupComponentStatus.ERROR


def test_taric_readiness_is_independent_of_optional_origin_vector(tmp_path: Path) -> None:
    """An absent optional vector sidecar must not degrade valid TARIC content."""

    content_dir = tmp_path / "regulatory_content"
    content_dir.mkdir()
    db_path = content_dir / "content.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE content_manifest(corpus_version TEXT, schema_version TEXT)")
        conn.execute("INSERT INTO content_manifest VALUES('fixture-v1', 'fixture-schema')")
        conn.execute("CREATE TABLE source_documents(id INTEGER, url_or_path TEXT, title TEXT)")
        conn.execute("INSERT INTO source_documents VALUES(1, 'synthetic', 'Synthetic source')")
        conn.execute(
            "CREATE TABLE nomenclature_nodes("
            "code TEXT, description TEXT, declarable INTEGER)"
        )
        conn.execute("INSERT INTO nomenclature_nodes VALUES('1234567890', 'Fixture', 1)")
        conn.execute(
            "CREATE TABLE taric_measures("
            "code TEXT, origin_country TEXT, additional_code TEXT, valid_from TEXT, "
            "duty_expression TEXT, quota_metadata TEXT, restriction_metadata TEXT)"
        )
        conn.execute(
            "INSERT INTO taric_measures("
            "code, duty_expression, quota_metadata, restriction_metadata) "
            "VALUES('1234567890', '0%', '{}', '{}')"
        )
    manifest_path = content_dir / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "corpus_version": "fixture-v1",
                "origin_vector_index_path": "missing-optional-vector",
            }
        ),
        encoding="utf-8",
    )

    item = _inspect_taric_content(CustomsConfig(data_path=str(tmp_path)), required=True)

    assert item.status is StartupComponentStatus.AVAILABLE
    assert item.row_count == 1


def test_origin_sqlite_fts_baseline_is_ready_without_optional_vector(tmp_path: Path) -> None:
    """Mandatory origin FTS is healthy even when the optional vector sidecar is absent."""

    db_path = tmp_path / "content.db"
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text("{}", encoding="utf-8")
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "CREATE TABLE trade_agreements("
            "slug TEXT, display_name TEXT, coverage_status TEXT)"
        )
        conn.execute("INSERT INTO trade_agreements VALUES('fixture', 'Fixture', 'full')")
        conn.execute("CREATE TABLE agreement_aliases(alias TEXT, agreement_slug TEXT)")
        conn.execute("INSERT INTO agreement_aliases VALUES('fixture', 'fixture')")
        conn.execute(
            "CREATE TABLE agreement_articles("
            "agreement_slug TEXT, article_number TEXT, text TEXT)"
        )
        conn.execute("INSERT INTO agreement_articles VALUES('fixture', '1', 'rule')")
        conn.execute(
            "CREATE TABLE origin_psr_rules("
            "agreement_slug TEXT, hs_range TEXT, rule_text TEXT, is_ex_rule INTEGER)"
        )
        conn.execute("INSERT INTO origin_psr_rules VALUES('fixture', '01', 'rule', 0)")
        conn.execute(
            "CREATE TABLE origin_core_rules(agreement_slug TEXT, rule_type TEXT, text TEXT)"
        )
        conn.execute(
            "INSERT INTO origin_core_rules VALUES('fixture', 'proof_requirements', 'rule')"
        )
        conn.execute(
            "CREATE TABLE origin_content_chunks("
            "chunk_id TEXT, agreement_slug TEXT, content_type TEXT, text TEXT, checksum TEXT)"
        )
        conn.execute(
            "CREATE VIRTUAL TABLE origin_content_chunks_fts USING fts5("
            "chunk_id UNINDEXED, agreement_slug UNINDEXED, content_type UNINDEXED, text)"
        )
        conn.execute(
            "INSERT INTO origin_content_chunks "
            "VALUES('chunk-1', 'fixture', 'rule', 'synthetic origin rule', 'checksum')"
        )
        conn.execute(
            "INSERT INTO origin_content_chunks_fts "
            "VALUES('chunk-1', 'fixture', 'rule', 'synthetic origin rule')"
        )

    item = _inspect_origin_index(db_path, manifest_path, required=True)
    assert item.status is StartupComponentStatus.AVAILABLE
    assert item.row_count == 1


def test_origin_chunks_alone_do_not_false_green(tmp_path: Path) -> None:
    """Chunk/FTS tables cannot hide missing exact agreement and rule indexes."""

    db_path = tmp_path / "content.db"
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text("{}", encoding="utf-8")
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE origin_content_chunks(id INTEGER PRIMARY KEY, content TEXT)")
        conn.execute(
            "CREATE VIRTUAL TABLE origin_content_chunks_fts USING fts5(content, content='origin_content_chunks')"
        )
        conn.execute("INSERT INTO origin_content_chunks(content) VALUES('synthetic origin rule')")
        conn.execute("INSERT INTO origin_content_chunks_fts(rowid, content) VALUES(1, 'synthetic origin rule')")

    item = _inspect_origin_index(db_path, manifest_path, required=True)
    assert item.status is not StartupComponentStatus.AVAILABLE


def test_ocr_sdk_and_unwired_fallback_cannot_false_green(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Credentials alone are insufficient when SDK or fallback wiring is absent."""

    config = CustomsConfig(mistral_api_key="synthetic-key")
    monkeypatch.setattr(
        "customs_assistant.core.startup_diagnostics._module_available",
        lambda _module: False,
    )
    assert _inspect_ocr(config, required=True).status is StartupComponentStatus.MISSING

    monkeypatch.setattr(
        "customs_assistant.core.startup_diagnostics._module_available",
        lambda _module: True,
    )
    fallback_config = config.model_copy(
        update={
            "ocr_fallback_enabled": True,
            "ocr_fallback_provider": "azure_document_intelligence",
        }
    )
    assert _inspect_ocr(fallback_config, required=True).status is StartupComponentStatus.WARNING


def test_llm_sdk_and_all_enabled_model_configs_are_checked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Optional enabled ECJ and semantic models participate in readiness."""

    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-openai")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "synthetic-anthropic")
    monkeypatch.setenv("GOOGLE_API_KEY", "synthetic-google")
    monkeypatch.delenv("CUSTOMS_USE_MOCK_LLM", raising=False)
    openai = ModelConfig(provider=LLMProvider.OPENAI, model="fixture-openai")
    config = CustomsConfig(
        classification=openai,
        origin=openai,
        valuation=openai,
        ecj_search_mode=ECJSearchMode.LLM,
        ecj_search=ModelConfig(provider=LLMProvider.ANTHROPIC, model="fixture-anthropic"),
        semantic_packet_reviewer_enabled=True,
        semantic_packet_reviewer=ModelConfig(provider=LLMProvider.GOOGLE, model="fixture-google"),
    )
    monkeypatch.setattr(
        "customs_assistant.core.startup_diagnostics._module_available",
        lambda module: module != "google.genai",
    )

    item = _inspect_llm(config, required=True)
    assert item.status is StartupComponentStatus.MISSING
    assert item.version == "anthropic,google,openai"


def test_llm_readiness_includes_global_no_config_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BATCH no-config extraction calls must participate in LLM readiness."""

    monkeypatch.setenv("CUSTOMS_LLM_PROVIDER", "google")
    monkeypatch.setenv("CUSTOMS_LLM_MODEL", "fixture-global-google")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-openai")
    for name in (
        "GOOGLE_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_GENAI_USE_VERTEXAI",
        "GOOGLE_CLOUD_PROJECT",
        "GOOGLE_CLOUD_LOCATION",
        "CUSTOMS_USE_MOCK_LLM",
    ):
        monkeypatch.delenv(name, raising=False)
    openai = ModelConfig(provider=LLMProvider.OPENAI, model="fixture-openai")
    config = CustomsConfig(
        classification=openai,
        origin=openai,
        valuation=openai,
    )
    monkeypatch.setattr(
        "customs_assistant.core.startup_diagnostics._module_available",
        lambda _module: True,
    )

    item = _inspect_llm(config, required=True)

    assert config.global_llm.provider is LLMProvider.GOOGLE
    assert item.status is StartupComponentStatus.MISSING
    assert item.version == "google,openai"


def test_whitespace_only_llm_credentials_are_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Whitespace credentials must not satisfy production readiness."""

    monkeypatch.setenv("CUSTOMS_LLM_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "   ")
    monkeypatch.delenv("CUSTOMS_USE_MOCK_LLM", raising=False)
    monkeypatch.setattr(
        "customs_assistant.core.startup_diagnostics._module_available",
        lambda _module: True,
    )

    item = _inspect_llm(CustomsConfig(), required=True)

    assert item.status is StartupComponentStatus.MISSING


def test_no_config_llm_factory_uses_typed_global_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Runtime and readiness must resolve the same no-config provider."""

    from customs_assistant.core import llm_providers

    global_model = ModelConfig(provider=LLMProvider.GOOGLE, model="fixture-global-google")
    config = CustomsConfig(global_llm=global_model)
    sentinel = object()
    captured: dict[str, str | None] = {}

    def fake_google_provider(*, model: str | None = None) -> object:
        captured["model"] = model
        return sentinel

    monkeypatch.delenv("CUSTOMS_USE_MOCK_LLM", raising=False)
    monkeypatch.setattr(llm_providers, "get_config", lambda: config)
    monkeypatch.setattr(llm_providers, "GoogleProvider", fake_google_provider)
    monkeypatch.setattr(llm_providers, "_clients", {})

    provider = llm_providers.get_llm_provider()

    assert getattr(provider, "_inner", provider) is sentinel
    assert captured == {"model": "fixture-global-google"}


def test_global_nvidia_model_preserves_selector_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The generic OpenAI default must still resolve to the NVIDIA selector."""

    from customs_assistant.core import llm_providers

    monkeypatch.setenv("CUSTOMS_LLM_PROVIDER", "nvidia")
    monkeypatch.setenv("CUSTOMS_LLM_MODEL", "gpt-5-mini")
    monkeypatch.setenv("CUSTOMS_NVIDIA_MODEL", "google/gemma-3-27b-it")
    monkeypatch.delenv("CUSTOMS_USE_MOCK_LLM", raising=False)
    config = CustomsConfig()
    sentinel = object()
    captured: dict[str, str | None] = {}

    def fake_nvidia_provider(*, model: str | None = None) -> object:
        captured["model"] = model
        return sentinel

    monkeypatch.setattr(llm_providers, "get_config", lambda: config)
    monkeypatch.setattr(llm_providers, "NvidiaProvider", fake_nvidia_provider)
    monkeypatch.setattr(llm_providers, "_clients", {})

    provider = llm_providers.get_llm_provider()

    assert config.global_llm.provider is LLMProvider.NVIDIA
    assert config.global_llm.model == "google/gemma-3-27b-it"
    assert getattr(provider, "_inner", provider) is sentinel
    assert captured == {"model": "google/gemma-3-27b-it"}


def test_schema_release_requires_authority_and_compilable_root_xsd(
    tmp_path: Path,
) -> None:
    """Local-unverified schemas never imply an authoritative active release."""

    from customs_assistant.core import startup_diagnostics

    bundled_path = (
        Path(startup_diagnostics.__file__).parents[1]
        / "misv"
        / "schemas"
        / "misv_5_07"
        / "release_manifest.json"
    )
    bundled = _inspect_schema_release(bundled_path, required=True, is_explicitly_active=False)
    assert bundled.status is StartupComponentStatus.WARNING

    xsd = tmp_path / "BG415A.xsd"
    xsd.write_text(
        '<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"/>',
        encoding="utf-8",
    )
    manifest_path = tmp_path / "release_manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "release_id": "authoritative-fixture",
                "misv_version": "fixture",
                "effective_date": "2026-07-14",
                "effective_date_status": "verified",
                "inspected_at": datetime.now(UTC).isoformat(),
                "source_reference": "synthetic authoritative fixture",
                "source_channel": "synthetic",
                "archive_filename": "fixture.zip",
                "archive_sha256": "0" * 64,
                "authority_status": "authoritative_verified",
                "storage_rights_status": "approved_subset",
                "specialist_approval_status": "approved",
                "artifacts": [
                    {
                        "artifact_id": "xsd-bg415a",
                        "relative_path": "BG415A.xsd",
                        "availability": "available",
                        "sha256": hashlib.sha256(xsd.read_bytes()).hexdigest(),
                        "source_status": "inspected",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    active = _inspect_schema_release(manifest_path, required=True, is_explicitly_active=True)
    assert active.status is StartupComponentStatus.AVAILABLE

    xsd.write_text("<schema/>", encoding="utf-8")
    manifest_payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest_payload["artifacts"][0]["sha256"] = hashlib.sha256(xsd.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest_payload), encoding="utf-8")

    invalid = _inspect_schema_release(manifest_path, required=True, is_explicitly_active=True)
    assert invalid.status is not StartupComponentStatus.AVAILABLE


def _diagnostics_with_statuses(
    statuses: dict[StartupComponent, StartupComponentStatus],
    *,
    path: str | None = None,
    message: str = "synthetic diagnostic",
    version: str | None = None,
) -> StartupDiagnosticsReport:
    items = tuple(
        StartupDiagnosticItem(
            component=component,
            status=statuses.get(component, StartupComponentStatus.AVAILABLE),
            required=True,
            path=path,
            message=message,
            version=version,
        )
        for component in PRODUCTION_READINESS_COMPONENTS
    )
    return StartupDiagnosticsReport(
        generated_at=datetime(2026, 7, 14, tzinfo=UTC),
        overall_status=(
            HealthStatus.DEGRADED
            if any(item.status is not StartupComponentStatus.AVAILABLE for item in items)
            else HealthStatus.OK
        ),
        items=items,
    )
