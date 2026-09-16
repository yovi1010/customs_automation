"""Typed, safe outcomes for expected downstream decision-domain failures."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field


class DomainInputUnavailableError(ValueError):
    """Signal that one decision domain lacks a safely reviewable input."""


class DecisionDomain(StrEnum):
    """Decision domains that can finish in a partial reviewable outcome."""

    CLASSIFICATION = "classification"
    ORIGIN = "origin"
    VALUATION = "valuation"
    TARIC_ENRICHMENT = "taric_enrichment"
    REGULATORY = "regulatory"


class DomainFailureOutcome(BaseModel):
    """Safe, snapshot-bound record of one expected domain failure.

    The record deliberately retains no provider exception text, request payload,
    or source-document content. Callers supply a stable code and safe message.
    ``group_id`` identifies one independently recoverable declaration group when
    the failure is narrower than an entire decision domain.
    """

    domain: DecisionDomain
    code: str = Field(min_length=1)
    retryable: bool
    safe_message: str = Field(min_length=1)
    stage: str = Field(min_length=1)
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    source_snapshot_id: str | None = None
    source_snapshot_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    group_id: str | None = None
    affected_line_ids: list[str] = Field(default_factory=list)
    provider: Literal["google", "openai", "anthropic", "mistral", "http"] | None = None
    http_status: int | None = Field(default=None, ge=400, le=599)
