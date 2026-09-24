"""Append-only, idempotent packet review commands and deterministic replay."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime  # noqa: TC003 - Pydantic resolves this at runtime.
from enum import StrEnum
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from customs_assistant.batch.document_intelligence.entity_graph import (
    InvoiceRelationshipDecision,
)
from customs_assistant.batch.document_intelligence.review_questions import (
    ReviewImpactDomain,  # noqa: TC001 - Pydantic resolves this enum at runtime.
)
from customs_assistant.batch.document_intelligence.models import FieldValueOrigin
from customs_assistant.core.observations import ExactCustomsNumber  # noqa: TC001


class _ReviewModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ConfirmationReviewDecision(_ReviewModel):
    """Audited interpretation of a proposed fact, without valuation approval."""

    status: Literal["confirmed", "rejected"]
    value: str
    reason: str = Field(min_length=3, max_length=500)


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
    LINK_GOODS_ROW_SOURCE = "link_goods_row_source"
    PROMOTE_CANDIDATE = "promote_candidate"
    REJECT_CANDIDATE = "reject_candidate"
    ACCEPT_CANDIDATE_FIELD = "accept_candidate_field"
    EDIT_CANDIDATE_FIELD = "edit_candidate_field"
    SPLIT_CANDIDATE = "split_candidate"
    JOIN_ROW_FRAGMENTS = "join_row_fragments"
    MARK_NOT_FOUND = "mark_not_found"
    CORRECT_FACT = "correct_fact"
    MARK_ORIGIN_UNKNOWN = "mark_origin_unknown"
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
    unit_price_unit: str | None = None
    unit_price_origin: FieldValueOrigin = FieldValueOrigin.PRINTED
    line_value: ExactCustomsNumber | None = None
    line_value_origin: FieldValueOrigin = FieldValueOrigin.PRINTED
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    origin_country: str | None = None
    package_count: str | None = None
    net_mass: str | None = None
    gross_mass: str | None = None
    cleared_fields: tuple[Literal["package_count", "net_mass", "gross_mass"], ...] = ()
    observation_ids: tuple[str, ...] = ()

    @model_validator(mode="after")
    def validate_cleared_fields(self) -> Self:
        """Keep explicit optional-field clears distinct from absent source facts."""

        if len(self.cleared_fields) != len(set(self.cleared_fields)):
            raise ValueError("cleared_fields must be unique")
        for field_name in self.cleared_fields:
            if getattr(self, field_name) is not None:
                raise ValueError(f"cleared field {field_name} must not retain a value")
        return self


class ReviewCommandSourceReference(_ReviewModel):
    """Exact source coordinates reviewed for one command."""

    document_id: str = Field(min_length=1)
    segment_id: str = ""
    page_number: int | None = Field(default=None, ge=1)
    table_id: str | None = None
    row_number: int | None = Field(default=None, ge=1)
    line_number: int | None = Field(default=None, ge=1)
    character_span: tuple[int, int] | None = None
    observation_ids: tuple[str, ...] = ()

    @model_validator(mode="after")
    def validate_span(self) -> Self:
        if self.page_number is None or not any(
            (
                self.row_number is not None,
                self.line_number is not None,
                self.character_span is not None,
            )
        ):
            raise ValueError("source reference requires an exact page and row, line, or span")
        if self.character_span is not None:
            start, end = self.character_span
            if start < 0 or end <= start:
                raise ValueError("source character_span must be a non-empty ordered range")
        if len(self.observation_ids) != len(set(self.observation_ids)):
            raise ValueError("source reference observation_ids must be unique")
        return self


class PacketReviewCommand(_ReviewModel):
    """One attributable, revision-aware reviewer action."""

    schema_version: Literal[
        "packet_review_command.v1",
        "packet_review_command.v2",
    ] = "packet_review_command.v1"
    command_id: str = Field(min_length=1)
    idempotency_key: str = Field(min_length=1)
    command_type: ReviewCommandType
    actor_id: str = Field(min_length=1)
    occurred_at: datetime
    expected_revision: int = Field(ge=0)
    reason: str = Field(min_length=1)
    target_id: str = Field(min_length=1)
    field_key: str | None = None
    affected_ids: tuple[str, ...] = ()
    related_target_ids: tuple[str, ...] = ()
    before_value: str | None = None
    after_value: str | None = None
    goods_row: ReviewedGoodsRow | None = None
    goods_rows: tuple[ReviewedGoodsRow, ...] = ()
    observation_ids: tuple[str, ...] = ()
    source_references: tuple[ReviewCommandSourceReference, ...] = ()
    manual_entry: bool = False
    invalidated_domains: tuple[ReviewImpactDomain, ...] = ()

    @model_validator(mode="after")
    def validate_payload(self) -> Self:
        if self.occurred_at.tzinfo is None or self.occurred_at.utcoffset() is None:
            raise ValueError("review command timestamp must be timezone-aware")
        row_commands = {
            ReviewCommandType.ADD_GOODS_ROW,
            ReviewCommandType.EDIT_GOODS_ROW,
            ReviewCommandType.REOPEN_GOODS_ROW,
            ReviewCommandType.PROMOTE_CANDIDATE,
        }
        if self.command_type in row_commands and self.goods_row is None:
            raise ValueError("goods row command requires structured goods_row")
        if self.goods_row is not None and self.goods_row.line_id != self.target_id:
            raise ValueError("goods_row line_id must match target_id")
        if self.command_type is ReviewCommandType.LINK_GOODS_ROW_SOURCE and (
            not self.observation_ids or not self.source_references
        ):
            raise ValueError(
                "goods row source link requires observations and exact source references"
            )
        candidate_field_commands = {
            ReviewCommandType.ACCEPT_CANDIDATE_FIELD,
            ReviewCommandType.EDIT_CANDIDATE_FIELD,
            ReviewCommandType.MARK_NOT_FOUND,
        }
        if self.command_type in candidate_field_commands and not self.field_key:
            raise ValueError("candidate field command requires field_key")
        if (
            self.command_type
            in {
                ReviewCommandType.ACCEPT_CANDIDATE_FIELD,
                ReviewCommandType.EDIT_CANDIDATE_FIELD,
            }
            and self.after_value is None
        ):
            raise ValueError("candidate field command requires after_value")
        if self.command_type is ReviewCommandType.SPLIT_CANDIDATE and len(self.goods_rows) < 2:
            raise ValueError("split candidate command requires at least two output rows")
        if self.command_type is ReviewCommandType.JOIN_ROW_FRAGMENTS and (
            len(self.goods_rows) != 1 or not self.related_target_ids
        ):
            raise ValueError("join fragments command requires related targets and one output row")
        candidate_commands = candidate_field_commands | {
            ReviewCommandType.PROMOTE_CANDIDATE,
            ReviewCommandType.REJECT_CANDIDATE,
            ReviewCommandType.SPLIT_CANDIDATE,
            ReviewCommandType.JOIN_ROW_FRAGMENTS,
            ReviewCommandType.ADD_GOODS_ROW,
        }
        if self.schema_version == "packet_review_command.v2" and self.command_type in candidate_commands:
            if not self.affected_ids or self.target_id not in self.affected_ids:
                raise ValueError("candidate review command requires explicit affected_ids")
            if not self.source_references and not self.manual_entry:
                raise ValueError("candidate review command requires source references or manual-entry status")
        if len(self.affected_ids) != len(set(self.affected_ids)):
            raise ValueError("affected_ids must be unique")
        if len(self.related_target_ids) != len(set(self.related_target_ids)):
            raise ValueError("related_target_ids must be unique")
        if any(not item for item in (*self.affected_ids, *self.related_target_ids)):
            raise ValueError("affected and related target IDs must be non-empty")
        if self.command_type == ReviewCommandType.CORRECT_FACT and self.after_value is None:
            raise ValueError("fact correction requires after_value")
        if self.command_type is ReviewCommandType.MARK_ORIGIN_UNKNOWN and (
            self.target_id != "country.origin_country"
            or self.field_key != "country.origin_country"
            or self.after_value is not None
        ):
            raise ValueError("origin unknown command requires the packet origin field and no country")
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
    not_found_keys: tuple[str, ...] = ()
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
        not_found_keys: set[str] = set()
        command_ids: list[str] = []
        for command in self.commands:
            command_ids.append(command.command_id)
            if command.command_type is ReviewCommandType.LINK_GOODS_ROW_SOURCE:
                existing_row = goods_rows.get(command.target_id)
                if existing_row is not None:
                    goods_rows[command.target_id] = existing_row.model_copy(
                        update={"observation_ids": tuple(command.observation_ids)}
                    )
                continue
            if command.command_type in {
                ReviewCommandType.ADD_GOODS_ROW,
                ReviewCommandType.EDIT_GOODS_ROW,
                ReviewCommandType.REOPEN_GOODS_ROW,
                ReviewCommandType.PROMOTE_CANDIDATE,
            }:
                if command.goods_row is not None:
                    goods_rows[command.target_id] = command.goods_row
                    if command.target_id not in goods_order:
                        goods_order.append(command.target_id)
                continue
            if command.command_type is ReviewCommandType.REJECT_CANDIDATE:
                goods_rows.pop(command.target_id, None)
                goods_order = [item for item in goods_order if item != command.target_id]
                continue
            if command.command_type is ReviewCommandType.SPLIT_CANDIDATE:
                goods_rows.pop(command.target_id, None)
                goods_order = [item for item in goods_order if item != command.target_id]
                for row in command.goods_rows:
                    goods_rows[row.line_id] = row
                    if row.line_id not in goods_order:
                        goods_order.append(row.line_id)
                continue
            if command.command_type is ReviewCommandType.JOIN_ROW_FRAGMENTS:
                remove_ids = {command.target_id, *command.related_target_ids}
                goods_rows = {key: value for key, value in goods_rows.items() if key not in remove_ids}
                goods_order = [item for item in goods_order if item not in remove_ids]
                row = command.goods_rows[0]
                goods_rows[row.line_id] = row
                goods_order.append(row.line_id)
                continue
            if command.command_type in {
                ReviewCommandType.ACCEPT_CANDIDATE_FIELD,
                ReviewCommandType.EDIT_CANDIDATE_FIELD,
            }:
                values[_candidate_field_key(command)] = command.after_value or ""
                continue
            if command.command_type is ReviewCommandType.MARK_NOT_FOUND:
                not_found_keys.add(_candidate_field_key(command))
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
            "not_found_keys": sorted(not_found_keys),
            "source_command_ids": command_ids,
        }
        return PacketReviewProjection(
            revision=self.revision,
            values=dict(sorted(values.items())),
            goods_rows={key: goods_rows[key] for key in sorted(goods_rows)},
            goods_order=tuple(goods_order),
            not_found_keys=tuple(sorted(not_found_keys)),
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


def _candidate_field_key(command: PacketReviewCommand) -> str:
    """Return the stable reviewed-value key for a candidate field command."""

    return f"line_items[{command.target_id}].{command.field_key or ''}"


def _sha256(payload: dict[str, object]) -> str:
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()
