"""Startup diagnostics for optional declaration-readiness assets."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, Field, model_validator

from customs_assistant.core.config import CustomsConfig, get_config
from customs_assistant.observability.models import HealthStatus


class StartupComponent(StrEnum):
    """Startup components reported by readiness diagnostics."""

    PRODUCT_MASTER = "product_master"
    ORIGIN_VECTOR_INDEX = "origin_vector_index"
    ECJ_LOCAL_INDEX = "ecj_local_index"
    BTI_DUCKDB = "bti_duckdb"
    REGULATORY_CONTENT = "regulatory_content"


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


async def build_startup_diagnostics(
    *,
    config: CustomsConfig | None = None,
    required_components: set[StartupComponent] | None = None,
) -> StartupDiagnosticsReport:
    """Build startup diagnostics without failing optional components.

    Args:
        config: Optional config override for tests.
        required_components: Components that should block startup readiness if
            missing.

    Returns:
        Startup diagnostics report.
    """

    resolved_config = config or get_config()
    required = required_components or set()
    items = await asyncio.gather(
        _product_master_item(resolved_config, required),
        _regulatory_content_item(resolved_config, required),
        _origin_vector_item(resolved_config, required),
        _ecj_local_index_item(resolved_config, required),
        _bti_duckdb_item(resolved_config, required),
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
) -> StartupDiagnosticsReport:
    """Build startup diagnostics from synchronous startup code.

    Args:
        config: Optional config override for tests.
        required_components: Components that should block startup readiness if
            missing.

    Returns:
        Startup diagnostics report.

    Raises:
        RuntimeError: If called while an event loop is already running.
    """

    return asyncio.run(
        build_startup_diagnostics(
            config=config,
            required_components=required_components,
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
        with sqlite3.connect(path) as conn:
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


async def _regulatory_content_item(
    config: CustomsConfig,
    required: set[StartupComponent],
) -> StartupDiagnosticItem:
    manifest_path = Path(config.regulatory_content_manifest_path)
    return await asyncio.to_thread(
        _inspect_regulatory_manifest,
        manifest_path,
        StartupComponent.REGULATORY_CONTENT in required,
    )


def _inspect_regulatory_manifest(path: Path, required: bool) -> StartupDiagnosticItem:
    if not path.exists():
        return StartupDiagnosticItem(
            component=StartupComponent.REGULATORY_CONTENT,
            status=StartupComponentStatus.MISSING,
            required=required,
            path=str(path),
            message="Regulatory content manifest is missing.",
        )
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return StartupDiagnosticItem(
            component=StartupComponent.REGULATORY_CONTENT,
            status=StartupComponentStatus.ERROR,
            required=required,
            path=str(path),
            message=f"Regulatory content manifest is not readable: {exc}",
        )
    version = str(payload.get("corpus_version") or payload.get("schema_version") or "unknown")
    row_count = _optional_int(payload.get("taric_measure_count"))
    return StartupDiagnosticItem(
        component=StartupComponent.REGULATORY_CONTENT,
        status=StartupComponentStatus.AVAILABLE,
        required=required,
        path=str(path),
        message=f"Regulatory content manifest loaded at version {version}.",
        version=version,
        row_count=row_count,
    )


async def _origin_vector_item(
    config: CustomsConfig,
    required: set[StartupComponent],
) -> StartupDiagnosticItem:
    manifest_path = Path(config.regulatory_content_manifest_path)
    return await asyncio.to_thread(
        _inspect_origin_vector,
        manifest_path,
        StartupComponent.ORIGIN_VECTOR_INDEX in required,
    )


def _inspect_origin_vector(manifest_path: Path, required: bool) -> StartupDiagnosticItem:
    if not manifest_path.exists():
        return StartupDiagnosticItem(
            component=StartupComponent.ORIGIN_VECTOR_INDEX,
            status=StartupComponentStatus.MISSING,
            required=required,
            path=str(manifest_path),
            message="Origin vector index cannot be checked because the content manifest is missing.",
        )
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return StartupDiagnosticItem(
            component=StartupComponent.ORIGIN_VECTOR_INDEX,
            status=StartupComponentStatus.ERROR,
            required=required,
            path=str(manifest_path),
            message=f"Origin vector index manifest fields are not readable: {exc}",
        )
    configured_path = _optional_text(payload.get("origin_vector_index_path"))
    version = _optional_text(payload.get("origin_vector_index_version"))
    if configured_path is None:
        return StartupDiagnosticItem(
            component=StartupComponent.ORIGIN_VECTOR_INDEX,
            status=StartupComponentStatus.MISSING,
            required=required,
            path=None,
            message="Origin vector index is not configured; exact rules and FTS retrieval remain enabled.",
            version=version,
        )
    resolved_path = Path(configured_path)
    if not resolved_path.is_absolute():
        resolved_path = manifest_path.parent / resolved_path
    if not resolved_path.exists():
        return StartupDiagnosticItem(
            component=StartupComponent.ORIGIN_VECTOR_INDEX,
            status=StartupComponentStatus.CONFIGURED_MISSING,
            required=required,
            path=str(resolved_path),
            message="Origin vector index is configured but missing on disk.",
            version=version,
        )
    return StartupDiagnosticItem(
        component=StartupComponent.ORIGIN_VECTOR_INDEX,
        status=StartupComponentStatus.AVAILABLE,
        required=required,
        path=str(resolved_path),
        message="Origin vector index is configured and present.",
        version=version,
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
