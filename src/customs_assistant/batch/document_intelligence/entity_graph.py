"""Stable cross-document entity, link, conflict, and allocation contracts."""

from __future__ import annotations

import hashlib
import re
from decimal import ROUND_DOWN, Decimal, InvalidOperation
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from customs_assistant.core.observations import ExactCustomsNumber


class _GraphModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class LinkDecision(StrEnum):
    CANDIDATE = "candidate"
    APPROVED = "approved"
    REJECTED = "rejected"


class AllocationDecision(StrEnum):
    APPROVED = "approved"
    NEEDS_REVIEW = "needs_review"


class InvoiceRelationshipDecision(StrEnum):
    """Reviewer decision for two invoice documents in one packet."""

    SAME_TRANSACTION = "same_transaction"
    CREDIT_DEBIT_RELATION = "credit_debit_relation"
    INDEPENDENT_INVOICE = "independent_invoice"


class GraphEntity(_GraphModel):
    """Stable packet entity independent of filenames."""

    entity_id: str
    entity_type: str
    source_document_id: str | None = None
    source_line_id: str | None = None


class EntityLinkObservation(_GraphModel):
    """Content-addressed deterministic or extracted evidence for one graph link."""

    observation_id: str
    source_entity_id: str
    target_entity_id: str
    rule_id: str
    evidence_payload_json: str
    evidence_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def evidence_digest_matches_payload(self) -> Self:
        digest = hashlib.sha256(self.evidence_payload_json.encode()).hexdigest()
        if digest != self.evidence_sha256:
            raise ValueError("link observation evidence digest does not match its stored payload")
        return self


class EntityGraphMigrationAudit(_GraphModel):
    """Durable evidence retained when importing a legacy relationship."""

    link_id: str
    provenance_json: str


class EntityGraphLink(_GraphModel):
    """Candidate or approved relationship between packet entities."""

    link_id: str
    source_entity_id: str
    target_entity_id: str
    link_type: str
    scope: str = "shipment"
    covered_entity_ids: tuple[str, ...] = ()
    observation_ids: tuple[str, ...] = ()
    observations: tuple[EntityLinkObservation, ...] = ()
    confidence: Decimal = Field(ge=0, le=1)
    decision: LinkDecision = LinkDecision.CANDIDATE
    reviewer_command_id: str | None = None
    usable_for: tuple[str, ...] = ()
    shipment_linkage: str = "primary_current_shipment"
    exclusion_reasons: tuple[str, ...] = ()
    migration_source: str | None = None
    classification_code_validated: bool = False

    @model_validator(mode="after")
    def approved_link_has_authority(self) -> Self:
        if self.observations and tuple(item.observation_id for item in self.observations) != self.observation_ids:
            raise ValueError("link observation IDs must match stored observation payloads")
        if any(
            item.source_entity_id != self.source_entity_id or item.target_entity_id != self.target_entity_id
            for item in self.observations
        ):
            raise ValueError("link observation is not bound to the relationship entities")
        if self.decision == LinkDecision.APPROVED and not self.observation_ids and not self.reviewer_command_id:
            raise ValueError("approved link requires evidence or reviewer command")
        return self


class EntityFact(_GraphModel):
    """Comparable entity fact with immutable observation citations."""

    entity_id: str
    field_key: str
    value: str
    observation_ids: tuple[str, ...] = Field(min_length=1)


class EntityConflict(_GraphModel):
    """Material disagreement retained for reviewer resolution."""

    conflict_id: str
    field_key: str
    entity_ids: tuple[str, ...]
    values: tuple[str, ...]
    observation_ids: tuple[str, ...]
    suggested_reviewer_action: str


class EntityGraphMigrationIssue(_GraphModel):
    """Fail-closed issue produced while importing a historical filename link."""

    issue_id: str
    code: str
    severity: str
    filename: str
    message: str


class ChargeAllocation(_GraphModel):
    """Exact amount allocated once to one approved target."""

    allocation_id: str
    charge_entity_id: str
    target_entity_id: str
    amount: ExactCustomsNumber


class ChargeAllocationResult(_GraphModel):
    """Deterministic allocation result or explicit ambiguity."""

    charge_entity_id: str
    decision: AllocationDecision
    allocations: tuple[ChargeAllocation, ...] = ()
    review_reason: str = ""

    @model_validator(mode="after")
    def targets_are_unique(self) -> Self:
        targets = [item.target_entity_id for item in self.allocations]
        if len(targets) != len(set(targets)):
            raise ValueError("charge target cannot be allocated twice")
        return self


class PacketEntityGraph(_GraphModel):
    """Packet-level entity graph with deterministic ordering and validation."""

    schema_version: str = "packet_entity_graph.v1"
    packet_id: str = ""
    tenant_id: str = ""
    revision: int = Field(default=0, ge=0)
    entities: tuple[GraphEntity, ...] = ()
    links: tuple[EntityGraphLink, ...] = ()
    conflicts: tuple[EntityConflict, ...] = ()
    charge_allocations: tuple[ChargeAllocationResult, ...] = ()
    migration_issues: tuple[EntityGraphMigrationIssue, ...] = ()
    migration_audit: tuple[EntityGraphMigrationAudit, ...] = ()

    @model_validator(mode="before")
    @classmethod
    def sort_payload(cls, value: object) -> object:
        if not isinstance(value, dict):
            return value
        payload = dict(value)
        payload["entities"] = sorted(
            payload.get("entities", []),
            key=lambda item: _item_value(item, "entity_id"),
        )
        payload["links"] = sorted(
            payload.get("links", []),
            key=lambda item: _item_value(item, "link_id"),
        )
        payload["conflicts"] = sorted(
            payload.get("conflicts", []),
            key=lambda item: _item_value(item, "conflict_id"),
        )
        return payload

    @model_validator(mode="after")
    def validate_references(self) -> Self:
        entity_ids = [item.entity_id for item in self.entities]
        if len(entity_ids) != len(set(entity_ids)):
            raise ValueError("duplicate entity_id")
        link_ids = [item.link_id for item in self.links]
        if len(link_ids) != len(set(link_ids)):
            raise ValueError("duplicate link_id")
        known = set(entity_ids)
        for link in self.links:
            referenced = {
                link.source_entity_id,
                link.target_entity_id,
                *link.covered_entity_ids,
            }
            unknown = referenced - known
            if unknown:
                raise ValueError(f"unknown entity reference: {sorted(unknown)[0]}")
        return self

    def approved_links(self) -> list[EntityGraphLink]:
        """Return only approved links for downstream domain adapters."""

        return [item for item in self.links if item.decision == LinkDecision.APPROVED]


def review_invoice_relationship(
    link: EntityGraphLink,
    *,
    relationship: InvoiceRelationshipDecision,
    reviewer_command_id: str,
) -> EntityGraphLink:
    """Apply a reversible reviewer decision without discarding link evidence."""

    link_type = {
        InvoiceRelationshipDecision.SAME_TRANSACTION: "represents_same_invoice_transaction",
        InvoiceRelationshipDecision.CREDIT_DEBIT_RELATION: "adjusts_invoice_value",
        InvoiceRelationshipDecision.INDEPENDENT_INVOICE: "independent_invoice",
    }[relationship]
    decision = (
        LinkDecision.REJECTED
        if relationship is InvoiceRelationshipDecision.INDEPENDENT_INVOICE
        else LinkDecision.APPROVED
    )
    return link.model_copy(
        update={
            "link_type": link_type,
            "decision": decision,
            "reviewer_command_id": reviewer_command_id,
            "exclusion_reasons": (
                ("Reviewer confirmed this is an independent invoice.",)
                if relationship is InvoiceRelationshipDecision.INDEPENDENT_INVOICE
                else ()
            ),
        }
    )


def detect_entity_conflicts(facts: list[EntityFact]) -> list[EntityConflict]:
    """Return deterministic conflicts for materially different normalized values."""

    by_field: dict[str, list[EntityFact]] = {}
    for fact in facts:
        by_field.setdefault(fact.field_key, []).append(fact)
    conflicts: list[EntityConflict] = []
    for field_key, field_facts in sorted(by_field.items()):
        normalized = {_normalize_conflict_value(item.value) for item in field_facts}
        if len(normalized) <= 1:
            continue
        ordered = sorted(field_facts, key=lambda item: (item.entity_id, item.value))
        conflicts.append(
            EntityConflict(
                conflict_id=f"conflict:{field_key}",
                field_key=field_key,
                entity_ids=tuple(item.entity_id for item in ordered),
                values=tuple(item.value for item in ordered),
                observation_ids=tuple(
                    sorted({observation for item in ordered for observation in item.observation_ids})
                ),
                suggested_reviewer_action=f"Confirm the authoritative {field_key} and applicable scope.",
            )
        )
    return conflicts


def allocate_charge(
    charge_entity_id: str,
    amount: ExactCustomsNumber,
    target_entity_ids: list[str],
    *,
    weights: dict[str, Decimal] | None = None,
) -> ChargeAllocationResult:
    """Allocate a charge exactly, or require review when the basis is ambiguous."""

    targets = sorted(set(target_entity_ids))
    if amount.value is None or not targets:
        return ChargeAllocationResult(
            charge_entity_id=charge_entity_id,
            decision=AllocationDecision.NEEDS_REVIEW,
            review_reason="charge_or_target_missing",
        )
    if len(targets) > 1 and weights is None:
        return ChargeAllocationResult(
            charge_entity_id=charge_entity_id,
            decision=AllocationDecision.NEEDS_REVIEW,
            review_reason="allocation_basis_missing",
        )
    resolved_weights = weights or {targets[0]: Decimal("1")}
    if set(resolved_weights) != set(targets) or any(value <= 0 for value in resolved_weights.values()):
        return ChargeAllocationResult(
            charge_entity_id=charge_entity_id,
            decision=AllocationDecision.NEEDS_REVIEW,
            review_reason="allocation_weights_invalid",
        )
    total_weight = sum(resolved_weights.values(), Decimal("0"))
    quantum = Decimal("1").scaleb(-(amount.scale or 2))
    remaining = amount.value
    allocations: list[ChargeAllocation] = []
    for index, target in enumerate(targets):
        if index == 0:
            continue
        share = (amount.value * resolved_weights[target] / total_weight).quantize(
            quantum,
            rounding=ROUND_DOWN,
        )
        remaining -= share
        allocations.append(_allocation(charge_entity_id, target, share, amount))
    allocations.insert(0, _allocation(charge_entity_id, targets[0], remaining, amount))
    return ChargeAllocationResult(
        charge_entity_id=charge_entity_id,
        decision=AllocationDecision.APPROVED,
        allocations=tuple(allocations),
    )


def _allocation(
    charge_entity_id: str,
    target: str,
    value: Decimal,
    source: ExactCustomsNumber,
) -> ChargeAllocation:
    exact = ExactCustomsNumber(
        raw_token="[deterministic-allocation]",
        canonical=format(value, "f"),
        value=value,
        currency=source.currency,
        scale=max(-value.as_tuple().exponent, 0),  # type: ignore[operator]
        locale=source.locale,
        rounding_applied=True,
    )
    return ChargeAllocation(
        allocation_id=f"allocation:{charge_entity_id}:{target}",
        charge_entity_id=charge_entity_id,
        target_entity_id=target,
        amount=exact,
    )


def _normalize_conflict_value(value: str) -> str:
    text = value.strip()
    numeric = re.sub(r"[\s,]", "", text)
    try:
        return format(Decimal(numeric), "f")
    except InvalidOperation:
        return " ".join(text.casefold().split())


def _item_value(item: object, key: str) -> str:
    if isinstance(item, dict):
        return str(item.get(key, ""))
    return str(getattr(item, key, ""))
