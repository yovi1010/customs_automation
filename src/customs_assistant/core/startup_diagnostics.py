"""Startup diagnostics for optional declaration-readiness assets."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar

from pydantic import BaseModel, Field, field_validator, model_validator

from customs_assistant.core.config import (
    CustomsConfig,
    DeploymentEnvironment,
    LLMProvider,
    ModelConfig,
    get_config,
    llm_provider_credentials_configured,
    resolve_deployment_environment,
)
from customs_assistant.core.content.validation import validate_content_bundle
from customs_assistant.misv.bg415a.xsd_validator import compile_bg415a_schema
from customs_assistant.misv.release_manifest import (
    REQUIRED_MISV_RELEASE_ARTIFACT_FAMILIES,
    ArtifactAvailability,
    load_misv_release_manifest,
    verify_misv_release_manifest,
)
from customs_assistant.observability.models import HealthStatus

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable


class StartupComponent(StrEnum):
    """Startup components reported by readiness diagnostics."""

    PRODUCT_MASTER = "product_master"
    ORIGIN_INDEX = "origin_index"
    ORIGIN_VECTOR_INDEX = "origin_index"
    OCR = "ocr"
    LLM = "llm"
    TARIC_CONTENT = "taric_content"
    REGULATORY_CONTENT = "taric_content"
    SCHEMA_RELEASE = "schema_release"

    # Retained for compatibility with callers that inspect these optional
    # assets directly. They are not production-readiness capabilities.
    ECJ_LOCAL_INDEX = "ecj_local_index"
    BTI_DUCKDB = "bti_duckdb"


PRODUCTION_READINESS_COMPONENTS = (
    StartupComponent.PRODUCT_MASTER,
    StartupComponent.ORIGIN_INDEX,
    StartupComponent.OCR,
    StartupComponent.LLM,
    StartupComponent.TARIC_CONTENT,
    StartupComponent.SCHEMA_RELEASE,
)

_ORIGIN_BASELINE_TABLES = (
    "trade_agreements",
    "agreement_aliases",
    "agreement_articles",
    "origin_psr_rules",
    "origin_core_rules",
    "origin_content_chunks",
    "origin_content_chunks_fts",
)
_ORIGIN_REQUIRED_COLUMNS = {
    "trade_agreements": {"slug", "display_name", "coverage_status"},
    "agreement_aliases": {"alias", "agreement_slug"},
    "agreement_articles": {"agreement_slug", "article_number", "text"},
    "origin_psr_rules": {"agreement_slug", "hs_range", "rule_text", "is_ex_rule"},
    "origin_core_rules": {"agreement_slug", "rule_type", "text"},
    "origin_content_chunks": {
        "chunk_id",
        "agreement_slug",
        "content_type",
        "text",
        "checksum",
    },
    "origin_content_chunks_fts": {
        "chunk_id",
        "agreement_slug",
        "content_type",
        "text",
    },
}
_TARIC_BASELINE_TABLES = (
    "content_manifest",
    "source_documents",
    "nomenclature_nodes",
    "taric_measures",
)
_TARIC_REQUIRED_COLUMNS = {
    "content_manifest": {"corpus_version", "schema_version"},
    "source_documents": {"id", "url_or_path", "title"},
    "nomenclature_nodes": {"code", "description", "declarable"},
    "taric_measures": {
        "code",
        "origin_country",
        "additional_code",
        "valid_from",
        "duty_expression",
        "quota_metadata",
        "restriction_metadata",
    },
}
_PUBLIC_VERSION_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:+,-]{0,127}$")
_PRODUCT_MASTER_REQUIRED_COLUMNS = {
    "product_id",
    "display_name",
    "description",
    "status",
    "payload_json",
    "payload_checksum",
}

_LLM_PROVIDER_MODULES = {
    LLMProvider.OPENAI: "openai",
    LLMProvider.DEEPSEEK: "openai",
    LLMProvider.ANTHROPIC: "anthropic",
    LLMProvider.GOOGLE: "google.genai",
    LLMProvider.NVIDIA: "httpx",
    LLMProvider.OLLAMA: "ollama",
}


class ProductionReadinessMode(StrEnum):
    """Reviewer-facing runtime readiness modes."""

    DEVELOPER = "developer"
    DEGRADED_REVIEW = "degraded_review"
    PRODUCTION_READY = "production_ready"


class RuntimeReadinessFreshness(StrEnum):
    """Freshness of the public runtime-readiness report."""

    CURRENT = "current"
    STALE = "stale"


class StartupComponentStatus(StrEnum):
    """Readiness status for a startup component."""

    AVAILABLE = "available"
    MISSING = "missing"
    CONFIGURED_MISSING = "configured_missing"
    EMPTY = "empty"
    WARNING = "warning"
    ERROR = "error"


class StartupDiagnosticSeverity(StrEnum):
    """Operator impact severity for startup diagnostics."""

    OPTIONAL = "optional"
    DEGRADED = "degraded"
    BLOCKING = "blocking"


class StartupDiagnosticItem(BaseModel):
    """One startup diagnostic item.

    Args:
        component: Component being checked.
        status: Component readiness status.
        severity: Operator impact of this component status.
        required: Whether this component is configured as required.
        path: Local artifact path, when relevant.
        message: Operator-facing summary.
        version: Corpus or index version, when known.
        row_count: Row or record count, when known.
    """

    component: StartupComponent
    status: StartupComponentStatus
    severity: StartupDiagnosticSeverity = StartupDiagnosticSeverity.OPTIONAL
    required: bool = False
    path: str | None = None
    message: str
    version: str | None = None
    row_count: int | None = None

    @model_validator(mode="after")
    def _derive_severity(self) -> "StartupDiagnosticItem":
        """Derive operator severity from requiredness and component status.

        Returns:
            Diagnostic item with an explicit severity value.
        """

        if self.status is StartupComponentStatus.AVAILABLE:
            self.severity = StartupDiagnosticSeverity.OPTIONAL
        elif self.required:
            self.severity = StartupDiagnosticSeverity.BLOCKING
        else:
            self.severity = StartupDiagnosticSeverity.DEGRADED
        return self

    @property
    def blocking(self) -> bool:
        """Return whether this item should block a required startup.

        Returns:
            True when the item is required and not available.
        """

        return self.severity is StartupDiagnosticSeverity.BLOCKING


class StartupDiagnosticsReport(BaseModel):
    """Startup diagnostics for declaration-generator optional dependencies.

    Args:
        generated_at: UTC timestamp for the report.
        overall_status: Aggregate health status.
        items: Component diagnostics.
    """

    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC).replace(microsecond=0))
    overall_status: HealthStatus
    items: tuple[StartupDiagnosticItem, ...] = Field(default_factory=tuple)

    def messages(self) -> tuple[str, ...]:
        """Return compact log/report lines.

        Returns:
            Tuple of human-readable diagnostic lines.
        """

        return tuple(
            f"{item.component.value}: {item.status.value} [{item.severity.value}] - {item.message}"
            for item in self.items
        )


class PublicStartupDiagnosticItem(BaseModel):
    """Content-safe public status for one production capability."""

    component: StartupComponent
    status: StartupComponentStatus
    severity: StartupDiagnosticSeverity
    required: bool
    version: str | None = None
    row_count: int | None = Field(default=None, ge=0)

    @field_validator("version", mode="before")
    @classmethod
    def _content_safe_version(cls, value: object) -> str | None:
        """Drop version values that could encode paths or free text."""

        return _safe_public_version(value if isinstance(value, str) else None)


class ProductionReadinessReport(BaseModel):
    """Content-safe deployment readiness contract for health and reviewer UI."""

    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC).replace(microsecond=0))
    last_checked_at: datetime | None = None
    environment: DeploymentEnvironment
    mode: ProductionReadinessMode
    production_ready: bool
    review_available: bool = True
    freshness: RuntimeReadinessFreshness = RuntimeReadinessFreshness.CURRENT
    refresh_failed_at: datetime | None = None
    refresh_error_class: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z][A-Za-z0-9_]{0,63}$",
    )
    components: tuple[PublicStartupDiagnosticItem, ...] = Field(default_factory=tuple)
    degraded_components: tuple[StartupComponent, ...] = Field(default_factory=tuple)

    @model_validator(mode="after")
    def _derive_refresh_state(self) -> ProductionReadinessReport:
        """Keep freshness timestamps and production finality internally consistent."""

        if self.last_checked_at is None:
            self.last_checked_at = self.generated_at
        if self.freshness is RuntimeReadinessFreshness.STALE:
            self.production_ready = False
            if self.mode is ProductionReadinessMode.PRODUCTION_READY:
                self.mode = ProductionReadinessMode.DEGRADED_REVIEW
        return self

    def stale_after_failure(
        self,
        *,
        failed_at: datetime,
        error_class: str,
    ) -> ProductionReadinessReport:
        """Return a fail-closed stale copy retaining the last successful check."""

        return ProductionReadinessReport.model_validate(
            {
                **self.model_dump(),
                "freshness": RuntimeReadinessFreshness.STALE,
                "refresh_failed_at": failed_at,
                "refresh_error_class": error_class,
                "production_ready": False,
            }
        )


_ReadinessResultT = TypeVar("_ReadinessResultT")


def _run_async_builder_sync(
    builder: Callable[[], Awaitable[_ReadinessResultT]],
) -> _ReadinessResultT:
    """Resolve an async builder from sync code without leaking a coroutine."""

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(builder())
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="readiness-sync") as executor:
        return executor.submit(lambda: asyncio.run(builder())).result()


async def build_startup_diagnostics(
    *,
    config: CustomsConfig | None = None,
    required_components: set[StartupComponent] | None = None,
    active_schema_release_manifest_path: str | Path | None = None,
) -> StartupDiagnosticsReport:
    """Build startup diagnostics without failing optional components.

    Args:
        config: Optional config override for tests.
        required_components: Components that should block startup readiness if
            missing.
        active_schema_release_manifest_path: Optional explicit read-only path
            to the active authoritative MISV release manifest.

    Returns:
        Startup diagnostics report.
    """

    resolved_config = config or get_config()
    required = required_components or set()
    items = await asyncio.gather(
        _product_master_item(resolved_config, required),
        _origin_index_item(resolved_config, required),
        _ocr_item(resolved_config, required),
        _llm_item(resolved_config, required),
        _taric_content_item(resolved_config, required),
        _schema_release_item(
            resolved_config,
            required,
            active_schema_release_manifest_path=active_schema_release_manifest_path,
        ),
    )
    overall = (
        HealthStatus.FAILING
        if any(item.blocking for item in items)
        else HealthStatus.DEGRADED
        if any(item.status is not StartupComponentStatus.AVAILABLE for item in items)
        else HealthStatus.OK
    )
    return StartupDiagnosticsReport(overall_status=overall, items=tuple(items))


def build_startup_diagnostics_sync(
    *,
    config: CustomsConfig | None = None,
    required_components: set[StartupComponent] | None = None,
    active_schema_release_manifest_path: str | Path | None = None,
) -> StartupDiagnosticsReport:
    """Build startup diagnostics from synchronous startup code.

    Args:
        config: Optional config override for tests.
        required_components: Components that should block startup readiness if
            missing.
        active_schema_release_manifest_path: Optional explicit read-only path
            to the active authoritative MISV release manifest.

    Returns:
        Startup diagnostics report.

    Notes:
        When a caller already owns an event loop, the async builder runs in a
        bounded compatibility thread so no coroutine crosses the sync boundary.
    """

    return _run_async_builder_sync(
        lambda: build_startup_diagnostics(
            config=config,
            required_components=required_components,
            active_schema_release_manifest_path=active_schema_release_manifest_path,
        )
    )


async def build_production_readiness(
    *,
    config: CustomsConfig | None = None,
    environment: str | DeploymentEnvironment | None = None,
    active_schema_release_manifest_path: str | Path | None = None,
) -> ProductionReadinessReport:
    """Build the public six-capability deployment readiness report.

    Args:
        config: Optional configuration override for tests.
        environment: Explicit deployment environment or ``CUSTOMS_ENV``.
        active_schema_release_manifest_path: Optional explicit read-only path
            to the active authoritative MISV release manifest.

    Returns:
        Content-safe readiness report with no paths or raw provider errors.
    """

    resolved_environment = resolve_deployment_environment(environment)
    required = set(PRODUCTION_READINESS_COMPONENTS)
    diagnostics = await build_startup_diagnostics(
        config=config,
        required_components=required,
        active_schema_release_manifest_path=active_schema_release_manifest_path,
    )
    public_components = tuple(
        PublicStartupDiagnosticItem(
            component=item.component,
            status=item.status,
            severity=item.severity,
            required=True,
            version=_safe_public_version(item.version),
            row_count=item.row_count,
        )
        for item in diagnostics.items
    )
    degraded = tuple(
        item.component
        for item in public_components
        if item.status is not StartupComponentStatus.AVAILABLE
    )
    if resolved_environment is DeploymentEnvironment.DEVELOPMENT:
        mode = ProductionReadinessMode.DEVELOPER
    elif resolved_environment is DeploymentEnvironment.PRODUCTION and not degraded:
        mode = ProductionReadinessMode.PRODUCTION_READY
    else:
        mode = ProductionReadinessMode.DEGRADED_REVIEW
    return ProductionReadinessReport(
        generated_at=diagnostics.generated_at,
        last_checked_at=diagnostics.generated_at,
        environment=resolved_environment,
        mode=mode,
        production_ready=mode is ProductionReadinessMode.PRODUCTION_READY,
        components=public_components,
        degraded_components=degraded,
    )


def build_production_readiness_sync(
    *,
    config: CustomsConfig | None = None,
    environment: str | DeploymentEnvironment | None = None,
    active_schema_release_manifest_path: str | Path | None = None,
) -> ProductionReadinessReport:
    """Build deployment readiness from synchronous startup code."""

    return _run_async_builder_sync(
        lambda: build_production_readiness(
            config=config,
            environment=environment,
            active_schema_release_manifest_path=active_schema_release_manifest_path,
        )
    )


async def _product_master_item(
    config: CustomsConfig,
    required: set[StartupComponent],
) -> StartupDiagnosticItem:
    path = Path(config.product_master_db_path)
    return await asyncio.to_thread(
        _inspect_product_master,
        path,
        StartupComponent.PRODUCT_MASTER in required,
    )


def _inspect_product_master(path: Path, required: bool) -> StartupDiagnosticItem:
    if not path.exists():
        return StartupDiagnosticItem(
            component=StartupComponent.PRODUCT_MASTER,
            status=StartupComponentStatus.MISSING,
            required=required,
            path=str(path),
            message="Product master database is not present; repeat-product reuse remains disabled.",
        )
    try:
        with sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True) as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='product_master_records'"
            ).fetchone()
            if not row or int(row[0]) == 0:
                return StartupDiagnosticItem(
                    component=StartupComponent.PRODUCT_MASTER,
                    status=StartupComponentStatus.EMPTY,
                    required=required,
                    path=str(path),
                    message="Product master database exists but has no product_master_records table.",
                )
            columns = {
                str(column[1])
                for column in conn.execute(
                    "PRAGMA table_info('product_master_records')"
                ).fetchall()
            }
            if not _PRODUCT_MASTER_REQUIRED_COLUMNS.issubset(columns):
                return StartupDiagnosticItem(
                    component=StartupComponent.PRODUCT_MASTER,
                    status=StartupComponentStatus.ERROR,
                    required=required,
                    path=str(path),
                    message="Product master database schema is incomplete.",
                )
            count = int(conn.execute("SELECT COUNT(*) FROM product_master_records").fetchone()[0])
    except sqlite3.Error as exc:
        return StartupDiagnosticItem(
            component=StartupComponent.PRODUCT_MASTER,
            status=StartupComponentStatus.ERROR,
            required=required,
            path=str(path),
            message=f"Product master database is not readable: {exc}",
        )
    return StartupDiagnosticItem(
        component=StartupComponent.PRODUCT_MASTER,
        status=StartupComponentStatus.AVAILABLE,
        required=required,
        path=str(path),
        message="Product master database is readable.",
        row_count=count,
    )


async def _taric_content_item(
    config: CustomsConfig,
    required: set[StartupComponent],
) -> StartupDiagnosticItem:
    return await asyncio.to_thread(
        _inspect_taric_content,
        config,
        StartupComponent.TARIC_CONTENT in required,
    )


def _inspect_taric_content(config: CustomsConfig, required: bool) -> StartupDiagnosticItem:
    db_path = Path(config.regulatory_content_db_path)
    manifest_path = Path(config.regulatory_content_manifest_path)
    if not db_path.exists() or not manifest_path.exists():
        return StartupDiagnosticItem(
            component=StartupComponent.TARIC_CONTENT,
            status=StartupComponentStatus.MISSING,
            required=required,
            path=str(db_path),
            message="TARIC content database or manifest is missing.",
        )
    try:
        diagnostics = validate_content_bundle(
            db_path,
            manifest_path,
            minimum_table_counts={table: 1 for table in _TARIC_BASELINE_TABLES},
        )
        with sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True) as conn:
            columns = {
                table: {
                    str(row[1])
                    for row in conn.execute(f"PRAGMA table_info('{table}')").fetchall()
                }
                for table in _TARIC_BASELINE_TABLES
            }
    except Exception:
        return StartupDiagnosticItem(
            component=StartupComponent.TARIC_CONTENT,
            status=StartupComponentStatus.ERROR,
            required=required,
            path=str(db_path),
            message="TARIC content validation failed.",
        )
    measure_count = diagnostics.taric_measure_coverage.total_measure_count
    table_checks_ok = all(check.ok for check in diagnostics.table_checks)
    manifest_readable = bool(diagnostics.corpus_version or diagnostics.schema_version)
    schema_complete = all(
        required_columns.issubset(columns.get(table, set()))
        for table, required_columns in _TARIC_REQUIRED_COLUMNS.items()
    )
    if not table_checks_ok or not manifest_readable or not schema_complete:
        status = StartupComponentStatus.ERROR
        message = "TARIC content failed integrity validation."
    elif measure_count <= 0 or diagnostics.taric_measure_coverage.code_count <= 0:
        status = StartupComponentStatus.EMPTY
        message = "TARIC content contains no measures."
    else:
        status = StartupComponentStatus.AVAILABLE
        message = "TARIC content database passed integrity validation."
    return StartupDiagnosticItem(
        component=StartupComponent.TARIC_CONTENT,
        status=status,
        required=required,
        path=str(db_path),
        message=message,
        version=diagnostics.corpus_version,
        row_count=measure_count,
    )


async def _origin_index_item(
    config: CustomsConfig,
    required: set[StartupComponent],
) -> StartupDiagnosticItem:
    return await asyncio.to_thread(
        _inspect_origin_index,
        Path(config.regulatory_content_db_path),
        Path(config.regulatory_content_manifest_path),
        StartupComponent.ORIGIN_INDEX in required,
    )


def _inspect_origin_index(
    db_path: Path,
    manifest_path: Path,
    required: bool,
) -> StartupDiagnosticItem:
    if not db_path.exists():
        return StartupDiagnosticItem(
            component=StartupComponent.ORIGIN_INDEX,
            status=StartupComponentStatus.MISSING,
            required=required,
            path=str(db_path),
            message="Origin SQLite/FTS index is missing.",
        )
    try:
        diagnostics = validate_content_bundle(
            db_path,
            manifest_path,
            minimum_table_counts={table: 1 for table in _ORIGIN_BASELINE_TABLES},
        )
        counts = diagnostics.row_counts
        checks = {check.table: check for check in diagnostics.table_checks}
        with sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True) as conn:
            fts_sql_row = conn.execute(
                "SELECT sql FROM sqlite_master WHERE name='origin_content_chunks_fts'"
            ).fetchone()
            columns = {
                table: {
                    str(row[1])
                    for row in conn.execute(f"PRAGMA table_info('{table}')").fetchall()
                }
                for table in _ORIGIN_BASELINE_TABLES
            }
    except (OSError, sqlite3.Error):
        return StartupDiagnosticItem(
            component=StartupComponent.ORIGIN_INDEX,
            status=StartupComponentStatus.ERROR,
            required=required,
            path=str(db_path),
            message="Origin SQLite/FTS index is not readable.",
        )
    if set(checks) != set(_ORIGIN_BASELINE_TABLES) or any(not check.ok for check in checks.values()):
        return StartupDiagnosticItem(
            component=StartupComponent.ORIGIN_INDEX,
            status=StartupComponentStatus.MISSING,
            required=required,
            path=str(db_path),
            message="Origin exact-rule or SQLite/FTS baseline tables are missing.",
        )
    if any(
        not required_columns.issubset(columns.get(table, set()))
        for table, required_columns in _ORIGIN_REQUIRED_COLUMNS.items()
    ):
        return StartupDiagnosticItem(
            component=StartupComponent.ORIGIN_INDEX,
            status=StartupComponentStatus.ERROR,
            required=required,
            path=str(db_path),
            message="Origin exact-rule or SQLite/FTS schema is incomplete.",
        )
    chunk_count = counts.get("origin_content_chunks", 0)
    fts_count = counts.get("origin_content_chunks_fts", 0)
    fts_sql = str(fts_sql_row[0] or "").casefold() if fts_sql_row else ""
    is_fts5 = "virtual table" in fts_sql and "fts5" in fts_sql
    if chunk_count <= 0 or fts_count != chunk_count or not is_fts5:
        return StartupDiagnosticItem(
            component=StartupComponent.ORIGIN_INDEX,
            status=StartupComponentStatus.EMPTY,
            required=required,
            path=str(db_path),
            message="Origin SQLite/FTS index is empty or incomplete.",
            version="sqlite_fts",
            row_count=chunk_count,
        )
    return StartupDiagnosticItem(
        component=StartupComponent.ORIGIN_INDEX,
        status=StartupComponentStatus.AVAILABLE,
        required=required,
        path=str(db_path),
        message="Origin SQLite/FTS index is populated.",
        version="sqlite_fts",
        row_count=chunk_count,
    )


async def _ocr_item(
    config: CustomsConfig,
    required: set[StartupComponent],
) -> StartupDiagnosticItem:
    return _inspect_ocr(config, StartupComponent.OCR in required)


def _inspect_ocr(config: CustomsConfig, required: bool) -> StartupDiagnosticItem:
    provider = config.ocr_primary_provider.strip().casefold()
    if provider not in {"mistral", "mistral_ocr"}:
        return StartupDiagnosticItem(
            component=StartupComponent.OCR,
            status=StartupComponentStatus.ERROR,
            required=required,
            message="Configured OCR provider is unsupported by the production readiness probe.",
            version=config.ocr_provider_config_version,
        )
    if not _module_available("mistralai"):
        return StartupDiagnosticItem(
            component=StartupComponent.OCR,
            status=StartupComponentStatus.MISSING,
            required=required,
            message="OCR provider SDK is not installed.",
            version=config.ocr_provider_config_version,
        )
    if not (config.mistral_api_key or "").strip():
        return StartupDiagnosticItem(
            component=StartupComponent.OCR,
            status=StartupComponentStatus.MISSING,
            required=required,
            message="OCR provider credentials are not configured.",
            version=config.ocr_provider_config_version,
        )
    if config.ocr_fallback_enabled:
        fallback = (config.ocr_fallback_provider or "").strip().casefold()
        return StartupDiagnosticItem(
            component=StartupComponent.OCR,
            status=(
                StartupComponentStatus.CONFIGURED_MISSING
                if not fallback
                else StartupComponentStatus.WARNING
            ),
            required=required,
            message=(
                "OCR fallback is enabled without a configured provider."
                if not fallback
                else "Configured OCR fallback has no production provider wiring."
            ),
            version=config.ocr_provider_config_version,
        )
    return StartupDiagnosticItem(
        component=StartupComponent.OCR,
        status=StartupComponentStatus.AVAILABLE,
        required=required,
        message="OCR provider configuration is present; reachability is checked at runtime.",
        version=config.ocr_provider_config_version,
    )


async def _llm_item(
    config: CustomsConfig,
    required: set[StartupComponent],
) -> StartupDiagnosticItem:
    return _inspect_llm(config, StartupComponent.LLM in required)


def _inspect_llm(config: CustomsConfig, required: bool) -> StartupDiagnosticItem:
    providers = tuple(
        sorted(
            {model.provider for model in _enabled_llm_model_configs(config)},
            key=lambda provider: provider.value,
        )
    )
    version = ",".join(provider.value for provider in providers)
    mock_override = os.getenv("CUSTOMS_USE_MOCK_LLM", "").casefold() in {"1", "true", "yes"}
    if mock_override or any(provider in {LLMProvider.MOCK, LLMProvider.OLLAMA} for provider in providers):
        return StartupDiagnosticItem(
            component=StartupComponent.LLM,
            status=StartupComponentStatus.WARNING,
            required=required,
            message="LLM tasks are configured for a non-production provider path.",
            version=version,
        )
    if any(
        not _module_available(_LLM_PROVIDER_MODULES[provider])
        for provider in providers
        if provider in _LLM_PROVIDER_MODULES
    ):
        return StartupDiagnosticItem(
            component=StartupComponent.LLM,
            status=StartupComponentStatus.MISSING,
            required=required,
            message="One or more enabled LLM provider SDKs are not installed.",
            version=version,
        )
    if any(
        not llm_provider_credentials_configured(
            provider,
            nvidia_api_key=config.nvidia_api_key,
        )
        for provider in providers
    ):
        return StartupDiagnosticItem(
            component=StartupComponent.LLM,
            status=StartupComponentStatus.MISSING,
            required=required,
            message="One or more enabled LLM providers have no configured credentials.",
            version=version,
        )
    return StartupDiagnosticItem(
        component=StartupComponent.LLM,
        status=StartupComponentStatus.AVAILABLE,
        required=required,
        message="Enabled LLM provider configuration is present; reachability is checked at runtime.",
        version=version,
    )


def _enabled_llm_model_configs(config: CustomsConfig) -> tuple[ModelConfig, ...]:
    """Return every model configuration reachable in the current runtime."""

    enabled = [config.global_llm, config.classification, config.origin, config.valuation]
    if config.ecj_search_mode.value == "llm":
        enabled.append(config.ecj_search)
    if config.semantic_packet_reviewer_enabled:
        enabled.append(config.semantic_packet_reviewer)
    return tuple(enabled)


def _module_available(module_name: str) -> bool:
    """Return whether an optional provider module is importable without importing it."""

    try:
        return importlib.util.find_spec(module_name) is not None
    except (ImportError, ModuleNotFoundError, ValueError):
        return False


def _safe_public_version(value: str | None) -> str | None:
    """Return only compact developer-owned version labels for public output."""

    if value is None:
        return None
    normalized = value.strip()
    return normalized if _PUBLIC_VERSION_PATTERN.fullmatch(normalized) else None


async def _schema_release_item(
    config: CustomsConfig,
    required: set[StartupComponent],
    *,
    active_schema_release_manifest_path: str | Path | None,
) -> StartupDiagnosticItem:
    configured_path = active_schema_release_manifest_path or config.active_misv_release_manifest_path
    is_explicitly_active = configured_path is not None
    path = (
        Path(configured_path)
        if configured_path is not None
        else Path(__file__).parents[1] / "misv" / "schemas" / "misv_5_07" / "release_manifest.json"
    )
    return await asyncio.to_thread(
        _inspect_schema_release,
        path,
        StartupComponent.SCHEMA_RELEASE in required,
        is_explicitly_active,
    )


def _inspect_schema_release(
    manifest_path: Path,
    required: bool,
    is_explicitly_active: bool,
) -> StartupDiagnosticItem:
    if not manifest_path.exists():
        return StartupDiagnosticItem(
            component=StartupComponent.SCHEMA_RELEASE,
            status=StartupComponentStatus.MISSING,
            required=required,
            path=str(manifest_path),
            message="MISV schema release manifest is missing.",
        )
    try:
        manifest = load_misv_release_manifest(manifest_path)
        verification = verify_misv_release_manifest(
            manifest,
            artifact_root=manifest_path.parent,
        )
    except Exception:
        return StartupDiagnosticItem(
            component=StartupComponent.SCHEMA_RELEASE,
            status=StartupComponentStatus.ERROR,
            required=required,
            path=str(manifest_path),
            message="MISV schema release manifest validation failed.",
        )
    root_schema_ids = REQUIRED_MISV_RELEASE_ARTIFACT_FAMILIES["root_xsd"]
    root_artifact = next(
        (
            artifact
            for artifact in manifest.artifacts
            if artifact.artifact_id in root_schema_ids
            and artifact.availability is ArtifactAvailability.AVAILABLE
        ),
        None,
    )
    schema_compiled = False
    if verification.valid and root_artifact is not None and root_artifact.relative_path:
        root_path = manifest_path.parent / root_artifact.relative_path
        schema_compiled = compile_bg415a_schema(
            schema_dir=root_path.parent,
            root_schema=root_path.name,
        ).compiled
    root_schema_available = root_artifact is not None
    is_ready = (
        is_explicitly_active
        and verification.valid
        and root_schema_available
        and schema_compiled
        and manifest.authority_status == "authoritative_verified"
        and manifest.effective_date_status == "verified"
        and manifest.specialist_approval_status == "approved"
    )
    return StartupDiagnosticItem(
        component=StartupComponent.SCHEMA_RELEASE,
        status=(StartupComponentStatus.AVAILABLE if is_ready else StartupComponentStatus.WARNING),
        required=required,
        path=str(manifest_path),
        message=(
            "Active authoritative MISV schema release passed local verification."
            if is_ready
            else "MISV schema release is local, inactive, or not authoritatively verified."
        ),
        version=manifest.release_id,
    )


async def _ecj_local_index_item(
    config: CustomsConfig,
    required: set[StartupComponent],
) -> StartupDiagnosticItem:
    data_dir = Path(config.data_path) / "ecj_index"
    return await asyncio.to_thread(
        _inspect_ecj_local_index,
        data_dir,
        StartupComponent.ECJ_LOCAL_INDEX in required,
    )


def _inspect_ecj_local_index(data_dir: Path, required: bool) -> StartupDiagnosticItem:
    index_path = data_dir / "ecj_cases.json"
    embeddings_path = data_dir / "ecj_embeddings.npy"
    metadata_path = data_dir / "ecj_metadata.json"
    if not index_path.exists() or not embeddings_path.exists():
        return StartupDiagnosticItem(
            component=StartupComponent.ECJ_LOCAL_INDEX,
            status=StartupComponentStatus.MISSING,
            required=required,
            path=str(data_dir),
            message="ECJ local index artifacts are missing; runtime can fall back to configured ECJ search mode.",
        )
    try:
        cases = json.loads(index_path.read_text(encoding="utf-8"))
        metadata = json.loads(metadata_path.read_text(encoding="utf-8")) if metadata_path.exists() else {}
    except (OSError, json.JSONDecodeError) as exc:
        return StartupDiagnosticItem(
            component=StartupComponent.ECJ_LOCAL_INDEX,
            status=StartupComponentStatus.ERROR,
            required=required,
            path=str(data_dir),
            message=f"ECJ local index artifacts are not readable: {exc}",
        )
    if not isinstance(cases, list) or not cases:
        return StartupDiagnosticItem(
            component=StartupComponent.ECJ_LOCAL_INDEX,
            status=StartupComponentStatus.EMPTY,
            required=required,
            path=str(data_dir),
            message="ECJ local index exists but contains no cases.",
            row_count=0,
        )
    return StartupDiagnosticItem(
        component=StartupComponent.ECJ_LOCAL_INDEX,
        status=StartupComponentStatus.AVAILABLE,
        required=required,
        path=str(data_dir),
        message="ECJ local index is populated.",
        version=_optional_text(metadata.get("embedding_model")),
        row_count=len(cases),
    )


async def _bti_duckdb_item(
    config: CustomsConfig,
    required: set[StartupComponent],
) -> StartupDiagnosticItem:
    candidate_paths = [
        Path("data") / "bti.duckdb",
        Path(config.data_path) / "bti.duckdb",
    ]
    return await asyncio.to_thread(
        _inspect_bti_duckdb,
        candidate_paths,
        StartupComponent.BTI_DUCKDB in required,
    )


def _inspect_bti_duckdb(
    candidate_paths: list[Path],
    required: bool,
) -> StartupDiagnosticItem:
    path = next((candidate for candidate in candidate_paths if candidate.exists()), candidate_paths[0])
    if not path.exists():
        return StartupDiagnosticItem(
            component=StartupComponent.BTI_DUCKDB,
            status=StartupComponentStatus.MISSING,
            required=required,
            path=str(path),
            message="BTI DuckDB is missing; precedent retrieval can still use captured manifests or live fallbacks.",
        )
    try:
        import duckdb

        conn = duckdb.connect(str(path), read_only=True)
        try:
            table_exists = bool(
                conn.execute(
                    "SELECT COUNT(*) FROM information_schema.tables WHERE table_name = 'bti'"
                ).fetchone()[0]
            )
            row_count = int(conn.execute("SELECT COUNT(*) FROM bti").fetchone()[0]) if table_exists else 0
        finally:
            conn.close()
    except Exception as exc:
        return StartupDiagnosticItem(
            component=StartupComponent.BTI_DUCKDB,
            status=StartupComponentStatus.ERROR,
            required=required,
            path=str(path),
            message=f"BTI DuckDB is not reachable: {exc}",
        )
    if row_count == 0:
        return StartupDiagnosticItem(
            component=StartupComponent.BTI_DUCKDB,
            status=StartupComponentStatus.EMPTY,
            required=required,
            path=str(path),
            message="BTI DuckDB is reachable but has no bti rows.",
            row_count=0,
        )
    return StartupDiagnosticItem(
        component=StartupComponent.BTI_DUCKDB,
        status=StartupComponentStatus.AVAILABLE,
        required=required,
        path=str(path),
        message="BTI DuckDB is reachable.",
        row_count=row_count,
    )


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
