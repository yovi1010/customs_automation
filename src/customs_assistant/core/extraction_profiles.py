"""Versioned extraction deployment profiles and append-only activation audit."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

if TYPE_CHECKING:
    from collections.abc import Mapping


class _FrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ExtractionDeploymentProfile(_FrozenModel):
    """One immutable, completely versioned extraction deployment profile."""

    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    version: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:+/-]{0,127}$")
    evidence_pack_version: str = Field(min_length=1, max_length=128)
    prompt_version: str = Field(min_length=1, max_length=128)
    parser_version: str = Field(min_length=1, max_length=128)
    fusion_version: str = Field(min_length=1, max_length=128)
    coverage_version: str = Field(min_length=1, max_length=128)
    repair_policy_version: str = Field(min_length=1, max_length=128)
    llm_provider: str | None = None
    llm_model: str | None = None

    @model_validator(mode="after")
    def validate_llm_selection(self) -> Self:
        """Require profile model identity to be complete when it overrides config."""

        if (self.llm_provider is None) != (self.llm_model is None):
            raise ValueError("llm_provider and llm_model must be configured together")
        return self

    def canonical_sha256(self) -> str:
        """Return a stable digest binding the profile name to all components."""

        payload = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


LEGACY_EXTRACTION_PROFILE = ExtractionDeploymentProfile(
    name="legacy",
    version="legacy.v1",
    evidence_pack_version="legacy-text-window.v1",
    prompt_version="document-object-extraction.v3",
    parser_version="schema-parser.v2",
    fusion_version="legacy-fusion.v1",
    coverage_version="invoice-coverage.v2",
    repair_policy_version="targeted-repair.v1",
)
CANDIDATE_R3_EXTRACTION_PROFILE = ExtractionDeploymentProfile(
    name="candidate_r3",
    version="candidate_r3.profile.v1",
    evidence_pack_version="layout-evidence-pack.v1",
    prompt_version="document-object-extraction.v3",
    parser_version="candidate-response.v1",
    fusion_version="candidate-fusion.v1",
    coverage_version="invoice-coverage.v2",
    repair_policy_version="targeted-repair.v1",
)
MISTRAL_LUNA_V1_EXTRACTION_PROFILE = ExtractionDeploymentProfile(
    name="mistral_luna_v1",
    version="mistral_luna_v1.profile.v1",
    evidence_pack_version="layout-evidence-pack.v1",
    prompt_version="document-object-extraction.v4",
    parser_version="candidate-response.v1",
    fusion_version="candidate-fusion.v1",
    coverage_version="invoice-coverage.v2",
    repair_policy_version="targeted-repair.v1",
    llm_provider="openai",
    llm_model="gpt-6-luna",
)
EXTRACTION_PROFILE_REGISTRY: Mapping[str, ExtractionDeploymentProfile] = MappingProxyType(
    {
        profile.name: profile
        for profile in (
            LEGACY_EXTRACTION_PROFILE,
            CANDIDATE_R3_EXTRACTION_PROFILE,
            MISTRAL_LUNA_V1_EXTRACTION_PROFILE,
        )
    }
)


def resolve_extraction_profile(name: str) -> ExtractionDeploymentProfile:
    """Resolve a configured profile name without falling back silently."""

    try:
        return EXTRACTION_PROFILE_REGISTRY[name]
    except KeyError as exc:
        raise ValueError(f"unknown extraction profile: {name}") from exc


class ExtractionPromotionEvidence(_FrozenModel):
    """Redacted evidence required to activate one extraction profile."""

    evaluation_status: Literal["approved", "rejected", "insufficient_evidence"]
    evaluation_report_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    sample_count: int = Field(ge=0)
    global_gates_passed: bool
    supported_family_gates_passed: bool
    new_failure_clusters_reviewed: bool
    unknown_critical_failure_count: int = Field(ge=0)
    rollback_profile_version: str | None = None
    rollback_profile_readable_until: AwareDatetime | None = None
    product_owner_cost_exception: bool = False


class ExtractionProfileActivationEvent(_FrozenModel):
    """One attributable append-only activation or rollback event."""

    schema_version: Literal["extraction_profile_activation.v1"] = "extraction_profile_activation.v1"
    sequence: int = Field(ge=1)
    action: Literal["activate", "rollback"]
    profile_name: str
    profile_version: str
    profile_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    prior_profile_name: str
    prior_profile_version: str
    evaluation_report_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    actor_id: str = Field(min_length=1, max_length=128)
    occurred_at: AwareDatetime
    shadow_enabled: Literal[False] = False
    sample_count: int = Field(ge=0)
    global_gates_passed: bool
    supported_family_gates_passed: bool
    new_failure_clusters_reviewed: bool
    unknown_critical_failure_count: int = Field(ge=0)
    product_owner_cost_exception: bool
    rollback_profile_readable_until: AwareDatetime
    event_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    def canonical_sha256(self) -> str:
        """Return the digest of every event field except the stored digest."""

        payload = self.model_dump(mode="json", exclude={"event_sha256"})
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @model_validator(mode="after")
    def validate_event_sha256(self) -> Self:
        """Reject altered append-only event payloads when they are read."""

        if self.event_sha256 != self.canonical_sha256():
            raise ValueError("activation event hash does not match its payload")
        return self


class ExtractionProfileActivationStore:
    """SQLite-backed append-only profile activation history."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS extraction_profile_events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_sha256 TEXT NOT NULL UNIQUE,
                    event_json TEXT NOT NULL
                )
                """
            )
            connection.executescript(
                """
                CREATE TRIGGER IF NOT EXISTS extraction_profile_events_no_update
                BEFORE UPDATE ON extraction_profile_events
                BEGIN
                    SELECT RAISE(ABORT, 'activation events are append-only');
                END;
                CREATE TRIGGER IF NOT EXISTS extraction_profile_events_no_delete
                BEFORE DELETE ON extraction_profile_events
                BEGIN
                    SELECT RAISE(ABORT, 'activation events are append-only');
                END;
                """
            )

    def activate(
        self,
        *,
        profile_name: str,
        evidence: ExtractionPromotionEvidence,
        actor_id: str,
        occurred_at: datetime,
        action: Literal["activate", "rollback"] = "activate",
    ) -> ExtractionProfileActivationEvent:
        """Validate promotion evidence and atomically append one event."""

        profile = resolve_extraction_profile(profile_name)
        prior = self.active_event()
        prior_profile = (
            resolve_extraction_profile(prior.profile_name) if prior is not None else LEGACY_EXTRACTION_PROFILE
        )
        blockers = promotion_blockers(
            profile=profile,
            prior_profile=prior_profile,
            evidence=evidence,
            occurred_at=occurred_at,
            action=action,
        )
        if blockers:
            raise ValueError("profile activation blocked: " + ", ".join(blockers))
        sequence = (prior.sequence + 1) if prior is not None else 1
        payload = {
            "schema_version": "extraction_profile_activation.v1",
            "sequence": sequence,
            "action": action,
            "profile_name": profile.name,
            "profile_version": profile.version,
            "profile_sha256": profile.canonical_sha256(),
            "prior_profile_name": prior_profile.name,
            "prior_profile_version": prior_profile.version,
            "evaluation_report_sha256": evidence.evaluation_report_sha256,
            "actor_id": actor_id,
            "occurred_at": occurred_at.astimezone(UTC),
            "shadow_enabled": False,
            "sample_count": evidence.sample_count,
            "global_gates_passed": evidence.global_gates_passed,
            "supported_family_gates_passed": evidence.supported_family_gates_passed,
            "new_failure_clusters_reviewed": evidence.new_failure_clusters_reviewed,
            "unknown_critical_failure_count": evidence.unknown_critical_failure_count,
            "product_owner_cost_exception": evidence.product_owner_cost_exception,
            "rollback_profile_readable_until": evidence.rollback_profile_readable_until,
        }
        provisional = ExtractionProfileActivationEvent.model_construct(
            **payload,
            event_sha256="0" * 64,
        )
        event = ExtractionProfileActivationEvent.model_validate(
            {
                **payload,
                "event_sha256": provisional.canonical_sha256(),
            }
        )
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            latest = connection.execute("SELECT COALESCE(MAX(sequence), 0) FROM extraction_profile_events").fetchone()[
                0
            ]
            if latest != sequence - 1:
                raise RuntimeError("activation history changed; retry with current evidence")
            connection.execute(
                "INSERT INTO extraction_profile_events(event_sha256, event_json) VALUES (?, ?)",
                (event.event_sha256, event.model_dump_json()),
            )
        return event

    def rollback(
        self,
        *,
        evidence: ExtractionPromotionEvidence,
        actor_id: str,
        occurred_at: datetime,
    ) -> ExtractionProfileActivationEvent:
        """Select the exact prior profile and disable shadow in one operation."""

        active = self.active_event()
        if active is None:
            raise ValueError("no activation exists to roll back")
        return self.activate(
            profile_name=active.prior_profile_name,
            evidence=evidence,
            actor_id=actor_id,
            occurred_at=occurred_at,
            action="rollback",
        )

    def active_event(self) -> ExtractionProfileActivationEvent | None:
        """Return the latest activation pointer."""

        events = self.events()
        return events[-1] if events else None

    def events(self) -> tuple[ExtractionProfileActivationEvent, ...]:
        """Return the immutable activation history in append order."""

        with self._connect() as connection:
            rows = connection.execute("SELECT event_json FROM extraction_profile_events ORDER BY sequence").fetchall()
        events = tuple(ExtractionProfileActivationEvent.model_validate_json(row[0]) for row in rows)
        if [event.sequence for event in events] != list(range(1, len(events) + 1)):
            raise ValueError("activation history sequence is not contiguous")
        return events

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.execute("PRAGMA journal_mode=WAL")
        return connection


def promotion_blockers(
    *,
    profile: ExtractionDeploymentProfile,
    prior_profile: ExtractionDeploymentProfile,
    evidence: ExtractionPromotionEvidence,
    occurred_at: datetime,
    action: Literal["activate", "rollback"] = "activate",
) -> tuple[str, ...]:
    """Return stable fail-closed profile activation blockers."""

    blockers: list[str] = []
    if profile.version == prior_profile.version:
        blockers.append("profile_already_active")
    if evidence.rollback_profile_version != prior_profile.version:
        blockers.append("missing_rollback_pointer")
    readable_until = evidence.rollback_profile_readable_until
    if readable_until is None or readable_until < occurred_at.astimezone(UTC) + timedelta(days=90):
        blockers.append("rollback_compatibility_window")
    if action == "activate":
        if evidence.evaluation_status != "approved":
            blockers.append("protected_evaluation_not_approved")
        if evidence.sample_count < 50:
            blockers.append("insufficient_sample_size")
        if not evidence.global_gates_passed:
            blockers.append("global_gates")
        if not evidence.supported_family_gates_passed:
            blockers.append("supported_family_gates")
        if not evidence.new_failure_clusters_reviewed:
            blockers.append("failure_clusters_not_reviewed")
        if evidence.unknown_critical_failure_count:
            blockers.append("unknown_critical_failure")
    return tuple(sorted(set(blockers)))


__all__ = [
    "CANDIDATE_R3_EXTRACTION_PROFILE",
    "EXTRACTION_PROFILE_REGISTRY",
    "LEGACY_EXTRACTION_PROFILE",
    "MISTRAL_LUNA_V1_EXTRACTION_PROFILE",
    "ExtractionDeploymentProfile",
    "ExtractionProfileActivationEvent",
    "ExtractionProfileActivationStore",
    "ExtractionPromotionEvidence",
    "promotion_blockers",
    "resolve_extraction_profile",
]
