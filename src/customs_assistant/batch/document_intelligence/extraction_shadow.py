"""Isolated, redacted extraction shadow execution and comparison storage."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from asyncio import to_thread
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from time import perf_counter
from typing import TYPE_CHECKING, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from customs_assistant.core.extraction_profiles import ExtractionDeploymentProfile


_StateT = TypeVar("_StateT", bound=BaseModel)


class _ShadowModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ExtractionShadowCounts(_ShadowModel):
    """Value-free counts for one active or candidate extraction result."""

    document_count: int = Field(ge=0)
    field_count: int = Field(ge=0)
    row_count: int = Field(ge=0)
    covered_key_count: int = Field(ge=0)
    issue_count: int = Field(ge=0)
    terminal_status: (
        Literal[
            "complete",
            "needs_review",
            "blocked",
            "failed",
            "not_checked",
        ]
        | None
    ) = None


class ExtractionShadowComparison(_ShadowModel):
    """PII-safe comparison that is never an authoritative packet artifact."""

    schema_version: Literal["extraction_shadow.v1"] = "extraction_shadow.v1"
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    active_profile_version: str
    candidate_profile_version: str
    active_counts: ExtractionShadowCounts
    candidate_counts: ExtractionShadowCounts | None = None
    active_latency_ms: int | None = Field(default=None, ge=0)
    candidate_latency_ms: int | None = Field(default=None, ge=0)
    active_cost_usd: Decimal | None = Field(default=None, ge=0)
    candidate_cost_usd: Decimal | None = Field(default=None, ge=0)
    latency_limit_ms: int = Field(ge=1)
    maximum_cost_increase_ratio: float = Field(ge=0.0)
    cost_status: Literal["checked", "not_checked"]
    status: Literal["complete", "needs_review"]
    reason_codes: tuple[str, ...] = ()
    disposition: Literal["needs_review"] = "needs_review"


class ExtractionShadowResult(_ShadowModel):
    """Optional candidate wrapper carrying safe provider cost metadata."""

    state: BaseModel = Field(exclude=True, repr=False)
    provider_cost_usd: Decimal | None = Field(default=None, ge=0)


class ExtractionShadowStore:
    """Durable once-per-content/profile shadow reservation and report store."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS extraction_shadow_runs (
                    content_sha256 TEXT NOT NULL,
                    candidate_profile_version TEXT NOT NULL,
                    report_json TEXT,
                    PRIMARY KEY (content_sha256, candidate_profile_version)
                )
                """
            )

    def reserve_once(self, *, content_sha256: str, candidate_profile_version: str) -> bool:
        """Atomically reserve one shadow attempt; failed attempts are not retried."""

        try:
            with self._connect() as connection:
                connection.execute(
                    """
                    INSERT INTO extraction_shadow_runs(
                        content_sha256, candidate_profile_version, report_json
                    ) VALUES (?, ?, NULL)
                    """,
                    (content_sha256, candidate_profile_version),
                )
        except sqlite3.IntegrityError:
            return False
        return True

    def record(self, report: ExtractionShadowComparison) -> None:
        """Attach one redacted terminal report to its existing reservation."""

        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE extraction_shadow_runs
                SET report_json = ?
                WHERE content_sha256 = ? AND candidate_profile_version = ?
                    AND report_json IS NULL
                """,
                (
                    report.model_dump_json(),
                    report.content_sha256,
                    report.candidate_profile_version,
                ),
            )
        if cursor.rowcount != 1:
            raise ValueError("shadow report reservation is missing or already terminal")

    def reports(self) -> tuple[ExtractionShadowComparison, ...]:
        """Return terminal redacted reports in deterministic identity order."""

        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT report_json FROM extraction_shadow_runs
                WHERE report_json IS NOT NULL
                ORDER BY content_sha256, candidate_profile_version
                """
            ).fetchall()
        return tuple(ExtractionShadowComparison.model_validate_json(row[0]) for row in rows)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.execute("PRAGMA journal_mode=WAL")
        return connection


async def run_extraction_shadow(
    *,
    active_state: _StateT,
    candidate_input_state: _StateT | None = None,
    content_sha256: str,
    active_profile: ExtractionDeploymentProfile,
    candidate_profile: ExtractionDeploymentProfile,
    candidate_runner: Callable[[_StateT], Awaitable[BaseModel | ExtractionShadowResult]],
    store: ExtractionShadowStore,
    sample_percent: int,
    active_latency_ms: int | None = None,
    active_cost_usd: Decimal | None = None,
    maximum_latency_p95_ms: int = 15_000,
    maximum_latency_increase_ratio: float = 0.20,
    maximum_cost_increase_ratio: float = 0.25,
) -> ExtractionShadowComparison | None:
    """Run one sampled candidate against a deep copy and discard its state."""

    _validate_sha256(content_sha256)
    if not 0 <= sample_percent <= 100:
        raise ValueError("sample_percent must be between 0 and 100")
    if not _sample_selected(content_sha256, sample_percent):
        return None
    reserved = await to_thread(
        store.reserve_once,
        content_sha256=content_sha256,
        candidate_profile_version=candidate_profile.version,
    )
    if not reserved:
        return None

    active_payload_before = _canonical_model_json(active_state)
    active_counts = extraction_shadow_counts(active_state)
    started = perf_counter()
    candidate_counts: ExtractionShadowCounts | None = None
    candidate_cost: Decimal | None = None
    reasons: list[str] = []
    try:
        candidate_output = await candidate_runner(
            deepcopy(candidate_input_state if candidate_input_state is not None else active_state)
        )
        if isinstance(candidate_output, ExtractionShadowResult):
            candidate_state = candidate_output.state
            candidate_cost = candidate_output.provider_cost_usd
        else:
            candidate_state = candidate_output
        candidate_counts = extraction_shadow_counts(candidate_state)
        if candidate_counts.terminal_status == "failed":
            reasons.append("candidate_profile_failed")
        elif candidate_counts.terminal_status in {"blocked", "needs_review"}:
            reasons.append("candidate_requires_review")
        elif candidate_counts.terminal_status == "not_checked":
            reasons.append("candidate_not_checked")
    except Exception:
        reasons.append("candidate_profile_failed")
    candidate_latency_ms = max(0, int((perf_counter() - started) * 1_000))

    if _canonical_model_json(active_state) != active_payload_before:
        raise RuntimeError("shadow runner mutated authoritative state")
    allowed_latency = max(
        maximum_latency_p95_ms,
        int((active_latency_ms or 0) * (1 + maximum_latency_increase_ratio)),
    )
    if candidate_latency_ms > allowed_latency:
        reasons.append("latency_limit_exceeded")
    if (
        active_cost_usd is not None
        and active_cost_usd > 0
        and candidate_cost is not None
        and candidate_cost > active_cost_usd * Decimal(str(1 + maximum_cost_increase_ratio))
    ):
        reasons.append("cost_limit_exceeded")
    cost_status: Literal["checked", "not_checked"] = (
        "checked" if active_cost_usd is not None and candidate_cost is not None else "not_checked"
    )
    if cost_status == "not_checked":
        reasons.append("cost_not_checked")
    report = ExtractionShadowComparison(
        content_sha256=content_sha256,
        active_profile_version=active_profile.version,
        candidate_profile_version=candidate_profile.version,
        active_counts=active_counts,
        candidate_counts=candidate_counts,
        active_latency_ms=active_latency_ms,
        candidate_latency_ms=candidate_latency_ms,
        active_cost_usd=active_cost_usd,
        candidate_cost_usd=candidate_cost,
        latency_limit_ms=allowed_latency,
        maximum_cost_increase_ratio=maximum_cost_increase_ratio,
        cost_status=cost_status,
        status="needs_review" if reasons else "complete",
        reason_codes=tuple(sorted(set(reasons))),
    )
    await to_thread(store.record, report)
    return report


def extraction_shadow_counts(state: BaseModel) -> ExtractionShadowCounts:
    """Project common packet extraction structures into safe aggregate counts."""

    documents = _sequence(getattr(state, "documents", ()))
    schema_results = _sequence(getattr(state, "schema_extraction_results", ()))
    fields = sum(
        len(_sequence(getattr(result, "fields", ()))) + len(_sequence(getattr(result, "totals", ())))
        for result in schema_results
    )
    schema_rows = sum(len(_sequence(getattr(result, "line_items", ()))) for result in schema_results)
    goods_rows = len(_sequence(getattr(state, "goods_candidates", ())))
    covered_keys = 0
    schema_issue_count = 0
    for result in schema_results:
        coverage = getattr(result, "coverage", None)
        covered_keys += len(_sequence(getattr(coverage, "covered_keys", ())))
        schema_issue_count += len(_sequence(getattr(result, "validation_issues", ())))
        schema_issue_count += len(_sequence(getattr(coverage, "issues", ())))
    packet_issues = len(_sequence(getattr(state, "review_messages", ())))
    traces = _sequence(getattr(state, "extraction_run_traces", ()))
    terminal_status = str(getattr(traces[-1], "terminal_status", "")) or None if traces else None
    return ExtractionShadowCounts(
        document_count=len(documents),
        field_count=fields,
        row_count=max(schema_rows, goods_rows),
        covered_key_count=covered_keys,
        issue_count=schema_issue_count + packet_issues,
        terminal_status=terminal_status,
    )


def content_sha256(text: str) -> str:
    """Return a stable content identity without retaining the input."""

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sample_selected(value: str, percent: int) -> bool:
    if percent == 0:
        return False
    if percent == 100:
        return True
    return int(value[:8], 16) % 100 < percent


def _validate_sha256(value: str) -> None:
    if len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
        raise ValueError("content_sha256 must be a lowercase SHA-256 digest")


def _canonical_model_json(value: BaseModel) -> str:
    return json.dumps(value.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))


def _sequence(value: object) -> list[object]:
    if isinstance(value, list | tuple):
        return list(value)
    return []


__all__ = [
    "ExtractionShadowComparison",
    "ExtractionShadowCounts",
    "ExtractionShadowResult",
    "ExtractionShadowStore",
    "content_sha256",
    "extraction_shadow_counts",
    "run_extraction_shadow",
]
