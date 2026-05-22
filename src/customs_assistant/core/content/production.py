"""Production content build orchestration for TARIC current-state inputs."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from customs_assistant.core.content.builder import build_content_bundle
from customs_assistant.core.content.taric_baseline import (
    TaricBaselineRelationshipSummary,  # noqa: TC001 - Pydantic resolves this at runtime.
)
from customs_assistant.core.content.taric_delta_replay import (
    TaricDailyDeltaReplayResult,
    TaricDeltaReplayIssue,
    TaricDeltaReplaySourceSummary,
    replay_taric_daily_deltas,
)
from customs_assistant.core.content.taric_measures import (  # noqa: TC001 - Pydantic runtime type.
    TaricMeasureImportReport,
)
from customs_assistant.core.content.validation import (
    ContentBundleDiagnostics,
    validate_content_bundle,
)

OFFICIAL_MEASURES_RELATIVE_PATH = Path("taric_measures") / "official_measures.json"


class ProductionOfficialMeasuresPayload(BaseModel):
    """Canonical official TARIC measures payload emitted for gold ingestion.

    Args:
        source_family: Stable content source family consumed by the bundle builder.
        normalized_at: UTC timestamp when replay output was serialized.
        source_files: Baseline and daily delta source files used for replay.
        replay_source_family: Source family reported by the current-state replay.
        records: Normalized TARIC measure records ready for bundle ingestion.
    """

    source_family: Literal["taric_official_measures"] = "taric_official_measures"
    normalized_at: datetime
    source_files: list[str] = Field(default_factory=list)
    replay_source_family: str
    records: list[dict[str, object]] = Field(default_factory=list)


class ProductionTaricStateReplayDiagnostics(BaseModel):
    """Diagnostics for a production TARIC current-state replay.

    Args:
        official_measures_path: Path where ``official_measures.json`` was written.
        normalized_at: UTC timestamp when replay output was serialized.
        source_files: Baseline and daily delta source files used for replay.
        baseline: Baseline package summary.
        daily_sources: Daily delta package summaries in replay order.
        current_table_row_counts: Row counts in the replayed current state.
        relationship_summary: Join diagnostics for replayed measure relationships.
        measure_report: Normalization quality report for emitted records.
        action_counts: Applied publication-action counters.
        issues: Non-fatal replay issues.
    """

    official_measures_path: str
    normalized_at: datetime
    source_files: list[str] = Field(default_factory=list)
    baseline: TaricDeltaReplaySourceSummary
    daily_sources: list[TaricDeltaReplaySourceSummary] = Field(default_factory=list)
    current_table_row_counts: dict[str, int] = Field(default_factory=dict)
    relationship_summary: TaricBaselineRelationshipSummary
    measure_report: TaricMeasureImportReport
    action_counts: dict[str, int] = Field(default_factory=dict)
    issues: list[TaricDeltaReplayIssue] = Field(default_factory=list)


class ProductionContentBuildResult(BaseModel):
    """Result of building production regulatory content.

    Args:
        db_path: Built SQLite content bundle path.
        manifest_path: Built content manifest path.
        diagnostics_path: Diagnostics path when written.
        official_measures_path: TARIC measure output path when replay was run.
        taric_state_replay: TARIC replay diagnostics when replay was run.
        diagnostics: Content bundle validation diagnostics.
    """

    db_path: str
    manifest_path: str
    diagnostics_path: str | None = None
    official_measures_path: str | None = None
    taric_state_replay: ProductionTaricStateReplayDiagnostics | None = None
    diagnostics: ContentBundleDiagnostics

    @property
    def ok(self) -> bool:
        """Return whether the built content bundle passed validation.

        Returns:
            True when content bundle validation passed.
        """

        return self.diagnostics.ok

    def diagnostics_payload(self) -> dict[str, object]:
        """Return the JSON diagnostics payload for production builds.

        Returns:
            Content validation diagnostics enriched with TARIC replay diagnostics
            when the build was sourced from a baseline plus daily deltas.
        """

        payload = self.diagnostics.model_dump(mode="json")
        payload["ok"] = self.diagnostics.ok
        if self.taric_state_replay is not None:
            payload["taric_state_replay"] = self.taric_state_replay.model_dump(mode="json")
        return payload


def default_official_measures_path(data_dir: str | Path) -> Path:
    """Return the default official TARIC measures path under a data directory.

    Args:
        data_dir: Source data directory used by content ingestion.

    Returns:
        Default ``taric_measures/official_measures.json`` path.
    """

    return Path(data_dir) / OFFICIAL_MEASURES_RELATIVE_PATH


def rebuild_production_content(
    *,
    data_dir: str | Path,
    output_dir: str | Path,
    corpus_version: str | None = None,
    diagnostics_path: str | Path | None = None,
    taric_baseline_path: str | Path | None = None,
    taric_daily_delta_paths: list[str | Path] | None = None,
    official_measures_path: str | Path | None = None,
    skip_source_checks: bool = False,
    origin_vector_index_path: str | Path | None = None,
    origin_vector_index_checksum: str | None = None,
    origin_vector_index_version: str | None = None,
) -> ProductionContentBuildResult:
    """Rebuild production content, optionally from replayed TARIC state.

    Args:
        data_dir: Source data directory containing silver/gold content inputs.
        output_dir: Destination directory for ``content.db`` and ``manifest.json``.
        corpus_version: Optional explicit corpus version.
        diagnostics_path: Optional path for production diagnostics JSON.
        taric_baseline_path: Optional full TARIC baseline ZIP, directory, or workbook.
        taric_daily_delta_paths: Daily publication packages to replay chronologically.
        official_measures_path: Destination for emitted ``official_measures.json``.
        skip_source_checks: Whether to skip manifest checksum validation.
        origin_vector_index_path: Optional Chroma vector-index path for the manifest.
        origin_vector_index_checksum: Optional checksum for the Chroma vector index.
        origin_vector_index_version: Optional vector-index version label.

    Returns:
        Production build result with content and TARIC replay diagnostics.

    Raises:
        ValueError: If daily deltas are provided without a baseline.
    """

    resolved_data_dir = Path(data_dir)
    taric_state_replay: ProductionTaricStateReplayDiagnostics | None = None
    if taric_daily_delta_paths and taric_baseline_path is None:
        raise ValueError("taric_daily_delta_paths require taric_baseline_path")
    if taric_baseline_path is not None:
        taric_state_replay = replay_taric_state_to_official_measures(
            baseline_path=taric_baseline_path,
            daily_delta_paths=taric_daily_delta_paths or [],
            output_path=official_measures_path or default_official_measures_path(resolved_data_dir),
        )

    db_path, manifest_path = build_content_bundle(
        output_dir=output_dir,
        legacy_data_dir=resolved_data_dir,
        corpus_version=corpus_version,
        origin_vector_index_path=origin_vector_index_path,
        origin_vector_index_checksum=origin_vector_index_checksum,
        origin_vector_index_version=origin_vector_index_version,
    )
    diagnostics = validate_content_bundle(
        db_path=db_path,
        manifest_path=manifest_path,
        data_dir=None if skip_source_checks else resolved_data_dir,
    )

    result = ProductionContentBuildResult(
        db_path=str(db_path),
        manifest_path=str(manifest_path),
        diagnostics_path=str(diagnostics_path) if diagnostics_path is not None else None,
        official_measures_path=(
            taric_state_replay.official_measures_path if taric_state_replay is not None else None
        ),
        taric_state_replay=taric_state_replay,
        diagnostics=diagnostics,
    )
    if diagnostics_path is not None:
        write_production_diagnostics(result, Path(diagnostics_path))
    return result


def replay_taric_state_to_official_measures(
    *,
    baseline_path: str | Path,
    daily_delta_paths: list[str | Path],
    output_path: str | Path,
) -> ProductionTaricStateReplayDiagnostics:
    """Replay TARIC state and write ``official_measures.json``.

    Args:
        baseline_path: Full TARIC baseline ZIP, directory, or workbook.
        daily_delta_paths: Daily publication ZIPs, directories, or workbooks.
        output_path: Destination current-state official measures JSON file.

    Returns:
        Replay diagnostics for the emitted official measures artifact.
    """

    baseline = Path(baseline_path)
    deltas = [Path(path) for path in daily_delta_paths]
    result = replay_taric_daily_deltas(baseline, deltas)
    normalized_at = datetime.now(UTC)
    source_files = [str(baseline), *(str(path) for path in deltas)]

    payload = ProductionOfficialMeasuresPayload(
        normalized_at=normalized_at,
        source_files=source_files,
        replay_source_family=result.source_family,
        records=result.records,
    )
    resolved_output_path = Path(output_path)
    resolved_output_path.parent.mkdir(parents=True, exist_ok=True)
    resolved_output_path.write_text(
        json.dumps(payload.model_dump(mode="json"), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return _taric_state_replay_diagnostics(
        result=result,
        official_measures_path=resolved_output_path,
        normalized_at=normalized_at,
        source_files=source_files,
    )


def write_production_diagnostics(
    result: ProductionContentBuildResult,
    diagnostics_path: Path,
) -> None:
    """Write production content diagnostics JSON.

    Args:
        result: Production content build result.
        diagnostics_path: Destination diagnostics path.

    Returns:
        None.
    """

    diagnostics_path.parent.mkdir(parents=True, exist_ok=True)
    diagnostics_path.write_text(
        json.dumps(result.diagnostics_payload(), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _taric_state_replay_diagnostics(
    *,
    result: TaricDailyDeltaReplayResult,
    official_measures_path: Path,
    normalized_at: datetime,
    source_files: list[str],
) -> ProductionTaricStateReplayDiagnostics:
    return ProductionTaricStateReplayDiagnostics(
        official_measures_path=str(official_measures_path),
        normalized_at=normalized_at,
        source_files=source_files,
        baseline=result.baseline,
        daily_sources=result.daily_sources,
        current_table_row_counts={
            summary.table_id: summary.row_count
            for summary in result.current_state.table_summaries
        },
        relationship_summary=result.current_state.relationship_summary,
        measure_report=result.report,
        action_counts=result.action_counts,
        issues=result.issues,
    )
