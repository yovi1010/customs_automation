"""Stable contracts for reviewer-owned domain confirmations."""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 - Pydantic resolves this public contract at runtime.
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class DomainConfirmationDomain(StrEnum):
    """Independently confirmable declaration decision domains."""

    CLASSIFICATION = "classification"
    ORIGIN = "origin"
    VALUATION = "valuation"


class DomainConfirmationBlocker(BaseModel):
    """One deterministic, safe-to-display domain confirmation blocker."""

    reason_code: str = Field(min_length=1)
    message: str = Field(min_length=1)


class DomainConfirmationRecord(BaseModel):
    """Append-only reviewer confirmation bound to one exact decision input."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["domain_confirmation.v1"] = "domain_confirmation.v1"
    confirmation_id: str = Field(min_length=1)
    idempotency_key: str = Field(min_length=1)
    domain: DomainConfirmationDomain
    line_id: str = Field(min_length=1)
    group_id: str | None = None
    source_snapshot_id: str = Field(min_length=1)
    source_snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    decision_id: str = Field(min_length=1)
    actor_id: str = Field(min_length=1)
    created_at: datetime
    reviewer_comment: str | None = Field(default=None, max_length=2000)
    invalidated_at: datetime | None = None
    invalidation_reason: str | None = Field(default=None, max_length=500)

    @field_validator("reviewer_comment", "invalidation_reason")
    @classmethod
    def _strip_optional_text(cls, value: str | None) -> str | None:
        """Normalize optional reviewer text without changing its meaning."""

        return value.strip() if value and value.strip() else None


class DomainConfirmationAction(BaseModel):
    """Current UI/action projection for one reviewer confirmation domain."""

    model_config = ConfigDict(extra="forbid")

    domain: DomainConfirmationDomain
    label: str
    line_id: str
    group_id: str | None = None
    source_snapshot_id: str | None = None
    source_snapshot_sha256: str | None = Field(
        default=None,
        pattern=r"^[0-9a-f]{64}$",
    )
    decision_id: str | None = None
    allowed: bool = False
    confirmed: bool = False
    blockers: list[DomainConfirmationBlocker] = Field(default_factory=list)
    review_reasons: list[str] = Field(default_factory=list)
    confirmation: DomainConfirmationRecord | None = None


class DeclarationApprovalAction(BaseModel):
    """Aggregate declaration approval action kept separate from confirmations."""

    label: str = "Approve for declaration"
    allowed: bool = False
    blockers: list[DomainConfirmationBlocker] = Field(default_factory=list)


class DomainConfirmationPanelState(BaseModel):
    """All confirmation controls for one exact Customs Decisions table row."""

    model_config = ConfigDict(extra="forbid")

    line_id: str
    actions: list[DomainConfirmationAction] = Field(default_factory=list)
    declaration_approval: DeclarationApprovalAction


class DomainConfirmationRequest(BaseModel):
    """Reviewer request that must match the displayed decision lineage exactly."""

    model_config = ConfigDict(extra="forbid")

    domain: DomainConfirmationDomain
    line_id: str = Field(min_length=1)
    source_snapshot_id: str = Field(min_length=1)
    source_snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    decision_id: str = Field(min_length=1)
    reviewer_comment: str | None = Field(default=None, max_length=2000)

    @field_validator("reviewer_comment")
    @classmethod
    def _strip_reviewer_comment(cls, value: str | None) -> str | None:
        """Normalize optional reviewer text without logging it."""

        return value.strip() if value and value.strip() else None


class DomainConfirmationResult(BaseModel):
    """Outcome of recording one domain confirmation request."""

    model_config = ConfigDict(extra="forbid")

    accepted: bool
    idempotent: bool = False
    confirmation: DomainConfirmationRecord | None = None
    blockers: list[DomainConfirmationBlocker] = Field(default_factory=list)
