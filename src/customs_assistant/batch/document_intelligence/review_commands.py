"""Append-only, idempotent packet review commands and deterministic replay."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime  # noqa: TC003 - Pydantic resolves this at runtime.
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from customs_assistant.batch.document_intelligence.entity_graph import (
    InvoiceRelationshipDecision,
)
from customs_assistant.batch.document_intelligence.review_questions import (
    ReviewImpactDomain,  # noqa: TC001 - Pydantic resolves this enum at runtime.
)
from customs_assistant.core.observations import ExactCustomsNumber  # noqa: TC001


class _ReviewModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ReviewCommandType(StrEnum):
    CONFIRM_DOCUMENT = "confirm_document"
    RECLASSIFY_DOCUMENT = "reclassify_document"
    SPLIT_SEGMENT = "split_segment"
    MERGE_SEGMENTS = "merge_segments"
    ADD_GOODS_ROW = "add_goods_row"
    EDIT_GOODS_ROW = "edit_goods_row"
    DELETE_GOODS_ROW = "delete_goods_row"
    REORDER_GOODS_ROW = "reorder_goods_row"
    REOPEN_GOODS_ROW = "reopen_goods_row"
    PROMOTE_CANDIDATE = "promote_candidate"
    REJECT_CANDIDATE = "reject_candidate"
    CORRECT_FACT = "correct_fact"
    APPROVE_DOMAIN = "approve_domain"
    REOPEN_DOMAIN = "reopen_domain"
    RESOLVE_ISSUE = "resolve_issue"
    DISMISS_ISSUE = "dismiss_issue"
    APPROVE_LINK = "approve_link"
    REJECT_LINK = "reject_link"
    REOPEN_LINK = "reopen_link"
    SET_INVOICE_RELATIONSHIP = "set_invoice_relationship"
    APPROVE_ALLOCATION = "approve_allocation"


class ReviewedGoodsRow(_ReviewModel):
    """Structured reviewer row that is never serialized back into OCR text."""

    line_id: str
    description: str
    quantity: ExactCustomsNumber | None = None
    unit: str | None = None
    unit_price: ExactCustomsNumber | None = None
    line_value: ExactCustomsNumber | None = None
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    origin_country: str | None = None
    observation_ids: tuple[str, ...] = ()


class PacketReviewCommand(_ReviewModel):
    """One attributable, revision-aware reviewer action."""

    schema_version: str = "packet_review_command.v1"
    command_id: str
    idempotency_key: str
    command_type: ReviewCommandType
    actor_id: str
    occurred_at: datetime
    expected_revision: int = Field(ge=0)
    reason: str = Field(min_length=1)
    target_id: str
    before_value: str | None = None
    after_value: str | None = None
    goods_row: ReviewedGoodsRow | None = None
    observation_ids: tuple[str, ...] = ()
    invalidated_domains: tuple[ReviewImpactDomain, ...] = ()

    @model_validator(mode="after")
    def validate_payload(self) -> Self:
        row_commands = {
            ReviewCommandType.ADD_GOODS_ROW,
            ReviewCommandType.EDIT_GOODS_ROW,
            ReviewCommandType.REOPEN_GOODS_ROW,
        }
        if self.command_type in row_commands and self.goods_row is None:
            raise ValueError("goods row command requires structured goods_row")
        if self.goods_row is not None and self.goods_row.line_id != self.target_id:
            raise ValueError("goods_row line_id must match target_id")
        if self.command_type == ReviewCommandType.CORRECT_FACT and self.after_value is None:
            raise ValueError("fact correction requires after_value")
        if self.command_type == ReviewCommandType.SET_INVOICE_RELATIONSHIP and self.after_value not in {
            item.value for item in InvoiceRelationshipDecision
        }:
            raise ValueError("invoice relationship command requires a supported decision")
        if self.command_type == ReviewCommandType.RESOLVE_ISSUE:
            if self.before_value is None or self.after_value is None:
                raise ValueError("issue resolution requires before_value and after_value")
            if not self.observation_ids:
                raise ValueError("issue resolution requires evidence observation_ids")
            if not self.invalidated_domains:
                raise ValueError("issue resolution requires invalidated_domains")
        return self

    def payload_sha256(self) -> str:
        """Return deterministic command hash for idempotency comparison."""

        return _sha256(self.model_dump(mode="json"))


class PacketReviewProjection(_ReviewModel):
    """Deterministically materialized reviewed packet state."""

    revision: int
    values: dict[str, str] = Field(default_factory=dict)
    goods_rows: dict[str, ReviewedGoodsRow] = Field(default_factory=dict)
    goods_order: tuple[str, ...] = ()
    source_command_ids: list[str] = Field(default_factory=list)
    projection_sha256: str


class ReviewRevisionConflict(RuntimeError):
    """Raised when a command was based on a stale packet revision."""

    def __init__(self, expected_revision: int, current_revision: int) -> None:
        super().__init__(f"stale review revision: expected {expected_revision}, current {current_revision}")
        self.expected_revision = expected_revision
        self.current_revision = current_revision


class PacketReviewCommandLog(_ReviewModel):
    """Immutable append-only command log over one source artifact."""

    schema_version: str = "packet_review_command_log.v1"
    base_artifact_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    commands: tuple[PacketReviewCommand, ...] = ()

    @property
    def revision(self) -> int:
        return len(self.commands)

    @model_validator(mode="after")
    def validate_unique_commands(self) -> Self:
        command_ids = [item.command_id for item in self.commands]
        if len(command_ids) != len(set(command_ids)):
            raise ValueError("duplicate command_id")
        idempotency_keys = [item.idempotency_key for item in self.commands]
        if len(idempotency_keys) != len(set(idempotency_keys)):
            raise ValueError("duplicate idempotency_key")
        for revision, command in enumerate(self.commands):
            if command.expected_revision != revision:
                raise ValueError("command revisions must form an append-only sequence")
        return self

    def append(self, command: PacketReviewCommand) -> Self:
        """Append once, return same log for an identical retry, or conflict."""

        for existing in self.commands:
            if existing.idempotency_key != command.idempotency_key:
                continue
            if existing.payload_sha256() == command.payload_sha256():
                return self
            raise ValueError("idempotency key was reused with a different payload")
        if command.expected_revision != self.revision:
            raise ReviewRevisionConflict(command.expected_revision, self.revision)
        return PacketReviewCommandLog(
            base_artifact_sha256=self.base_artifact_sha256,
            commands=(*self.commands, command),
        )

    def materialize(self) -> PacketReviewProjection:
        """Replay commands without reading or mutating source OCR artifacts."""

        values: dict[str, str] = {}
        goods_rows: dict[str, ReviewedGoodsRow] = {}
        goods_order: list[str] = []
        command_ids: list[str] = []
        for command in self.commands:
            command_ids.append(command.command_id)
            if command.command_type in {
                ReviewCommandType.ADD_GOODS_ROW,
                ReviewCommandType.EDIT_GOODS_ROW,
                ReviewCommandType.REOPEN_GOODS_ROW,
            }:
                if command.goods_row is not None:
                    goods_rows[command.target_id] = command.goods_row
                    if command.target_id not in goods_order:
                        goods_order.append(command.target_id)
                continue
            if command.command_type == ReviewCommandType.DELETE_GOODS_ROW:
                goods_rows.pop(command.target_id, None)
                goods_order = [item for item in goods_order if item != command.target_id]
                continue
            if command.command_type == ReviewCommandType.REORDER_GOODS_ROW:
                goods_order = _reorder(goods_order, command.target_id, command.after_value)
                continue
            if command.after_value is not None:
                values[command.target_id] = command.after_value
        payload: dict[str, object] = {
            "base_artifact_sha256": self.base_artifact_sha256,
            "revision": self.revision,
            "values": dict(sorted(values.items())),
            "goods_rows": {key: goods_rows[key].model_dump(mode="json") for key in sorted(goods_rows)},
            "goods_order": goods_order,
            "source_command_ids": command_ids,
        }
        return PacketReviewProjection(
            revision=self.revision,
            values=dict(sorted(values.items())),
            goods_rows={key: goods_rows[key] for key in sorted(goods_rows)},
            goods_order=tuple(goods_order),
            source_command_ids=command_ids,
            projection_sha256=_sha256(payload),
        )


def _reorder(order: list[str], target_id: str, position: str | None) -> list[str]:
    if target_id not in order or position is None:
        return order
    try:
        index = max(0, min(int(position), len(order) - 1))
    except ValueError:
        return order
    updated = [item for item in order if item != target_id]
    updated.insert(index, target_id)
    return updated


def _sha256(payload: dict[str, object]) -> str:
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()
