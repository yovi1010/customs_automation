"""Stable cross-document entity, link, conflict, and allocation contracts."""

from __future__ import annotations

import hashlib
from decimal import ROUND_DOWN, Decimal, InvalidOperation
from enum import StrEnum
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from customs_assistant.batch.document_intelligence.conflicts import normalize_conflict_value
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


class GraphEntityType(StrEnum):
    """Typed transaction evidence entity roles."""

    DOCUMENT = "document"
    TRANSPORT_DOCUMENT = "transport_document"
    TRANSACTION = "transaction"
    INVOICE = "invoice"
    DECLARATION = "declaration"
    VEHICLE = "vehicle"
    CONTAINER = "container"
    ORDER = "order"
    LOT = "lot"
    LINE = "line"
    CHARGE = "charge"
    PRODUCT_GRADE = "product_grade"


class GraphEntity(_GraphModel):
    """Stable packet entity independent of filenames."""

    entity_id: str
    entity_type: GraphEntityType
    source_document_id: str | None = None
    source_line_id: str | None = None
    observation_ids: tuple[str, ...] = ()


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
    reviewer_command_ids: tuple[str, ...] = ()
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
        if (
            self.reviewer_command_id
            and self.reviewer_command_ids
            and self.reviewer_command_id != self.reviewer_command_ids[-1]
        ):
            raise ValueError("reviewer_command_id must match latest command history entry")
        return self


class EntityFact(_GraphModel):
    """Comparable entity fact with immutable observation citations."""

    entity_id: str
    field_key: str
    value: str
    observation_ids: tuple[str, ...] = Field(min_length=1)


class EntityConflictCandidate(_GraphModel):
    """One conflicting candidate bound to its entity and source observations."""

    value: str
    entity_id: str
    observation_ids: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="before")
    @classmethod
    def sort_observation_ids(cls, value: object) -> object:
        if not isinstance(value, dict):
            return value
        payload = dict(value)
        payload["observation_ids"] = sorted(set(payload.get("observation_ids", [])))
        return payload


class EntityConflict(_GraphModel):
    """Material disagreement retained for reviewer resolution."""

    conflict_id: str
    field_key: str
    entity_ids: tuple[str, ...]
    values: tuple[str, ...]
    observation_ids: tuple[str, ...]
    suggested_reviewer_action: str
    candidates: tuple[EntityConflictCandidate, ...] = ()
    affected_entity_ids: tuple[str, ...] = ()
    resolved: bool = False
    selected_value: str | None = None
    reviewer_command_id: str | None = None

    @model_validator(mode="before")
    @classmethod
    def sort_affected_entity_ids(cls, value: object) -> object:
        """Canonicalize downstream shipment and line scope."""

        if not isinstance(value, dict):
            return value
        payload = dict(value)
        payload["affected_entity_ids"] = sorted(set(payload.get("affected_entity_ids", ())))
        return payload

    @model_validator(mode="after")
    def resolution_is_attributable(self) -> Self:
        if self.candidates:
            legacy_pairs = sorted(zip(self.entity_ids, self.values, strict=True))
            candidate_pairs = sorted((item.entity_id, item.value) for item in self.candidates)
            if candidate_pairs != legacy_pairs:
                raise ValueError("conflict candidates must match preserved entity/value pairs")
            candidate_observations = {
                observation_id for item in self.candidates for observation_id in item.observation_ids
            }
            if candidate_observations != set(self.observation_ids):
                raise ValueError("conflict candidates must match preserved observation union")
        if self.selected_value is not None and self.selected_value not in self.values:
            raise ValueError("selected conflict value must be a preserved candidate")
        if self.resolved and (self.selected_value is None or not self.reviewer_command_id):
            raise ValueError("resolved conflict requires selected value and reviewer command")
        if not self.resolved and (self.selected_value is not None or self.reviewer_command_id):
            raise ValueError("conflict resolution metadata requires resolved=true")
        return self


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
    field_key: str = "valuation.charge"
    source_amount: ExactCustomsNumber | None = None
    observation_ids: tuple[str, ...] = ()
    reviewer_command_id: str | None = None
    allocations: tuple[ChargeAllocation, ...] = ()
    candidate_allocations: tuple[ChargeAllocation, ...] = ()
    review_reason: str = ""

    @model_validator(mode="before")
    @classmethod
    def sort_allocations(cls, value: object) -> object:
        if not isinstance(value, dict):
            return value
        payload = dict(value)
        payload["allocations"] = sorted(
            payload.get("allocations", []),
            key=lambda item: _item_value(item, "allocation_id"),
        )
        payload["candidate_allocations"] = sorted(
            payload.get("candidate_allocations", []),
            key=lambda item: _item_value(item, "allocation_id"),
        )
        payload["observation_ids"] = sorted(set(payload.get("observation_ids", [])))
        return payload

    @model_validator(mode="after")
    def allocation_is_internally_consistent(self) -> Self:
        targets = [item.target_entity_id for item in self.allocations]
        if len(targets) != len(set(targets)):
            raise ValueError("charge target cannot be allocated twice")
        allocation_ids = [item.allocation_id for item in self.allocations]
        if len(allocation_ids) != len(set(allocation_ids)):
            raise ValueError("duplicate charge allocation_id")
        if any(item.charge_entity_id != self.charge_entity_id for item in self.allocations):
            raise ValueError("allocation charge does not match allocation result")
        candidate_ids = [item.allocation_id for item in self.candidate_allocations]
        if len(candidate_ids) != len(set(candidate_ids)):
            raise ValueError("duplicate candidate charge allocation_id")
        if any(item.charge_entity_id != self.charge_entity_id for item in self.candidate_allocations):
            raise ValueError("candidate allocation charge does not match allocation result")
        if self.decision is AllocationDecision.NEEDS_REVIEW:
            if self.allocations:
                raise ValueError("review-required allocation cannot carry authoritative allocations")
            return self
        if self.candidate_allocations:
            raise ValueError("approved allocation cannot carry unreviewed candidate allocations")
        if (
            self.source_amount is None
            or self.source_amount.value is None
            or self.source_amount.ambiguous
            or self.source_amount.requires_review
            or self.source_amount.currency_mismatch
        ):
            raise ValueError("approved allocation requires an exact source amount")
        if not self.allocations:
            raise ValueError("approved allocation requires at least one allocation")
        if not self.observation_ids and not self.reviewer_command_id:
            raise ValueError("approved allocation requires evidence or reviewer command")
        if self.source_amount.value is not None:
            values = [item.amount.value for item in self.allocations]
            if any(
                item.amount.value is None
                or item.amount.ambiguous
                or item.amount.requires_review
                or item.amount.currency_mismatch
                for item in self.allocations
            ):
                raise ValueError("approved allocation amount must be exact")
            total = sum((value for value in values if value is not None), Decimal("0"))
            if total != self.source_amount.value:
                raise ValueError("allocation total does not match source amount")
            if any(item.amount.currency != self.source_amount.currency for item in self.allocations):
                raise ValueError("allocation currency does not match source amount")
        return self


class PacketEntityGraph(_GraphModel):
    """Packet-level entity graph with deterministic ordering and validation."""

    schema_version: Literal["packet_entity_graph.v1", "packet_entity_graph.v2"] = "packet_entity_graph.v2"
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
        version = payload.get("schema_version", "packet_entity_graph.v2")
        if version == "packet_entity_graph.v1" and payload.get("charge_allocations"):
            payload = _migrate_v1_charge_allocations(payload)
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
        payload["charge_allocations"] = sorted(
            payload.get("charge_allocations", []),
            key=lambda item: (
                _item_value(item, "charge_entity_id"),
                _item_value(item, "field_key"),
            ),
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
        conflict_ids = [item.conflict_id for item in self.conflicts]
        if len(conflict_ids) != len(set(conflict_ids)):
            raise ValueError("duplicate conflict_id")
        entities_by_id = {item.entity_id: item for item in self.entities}
        known = set(entities_by_id)
        for link in self.links:
            referenced = {
                link.source_entity_id,
                link.target_entity_id,
                *link.covered_entity_ids,
            }
            unknown = referenced - known
            if unknown:
                raise ValueError(f"unknown entity reference: {sorted(unknown)[0]}")
        for conflict in self.conflicts:
            unknown = set(conflict.entity_ids) - known
            if unknown:
                raise ValueError(f"unknown conflict entity reference: {sorted(unknown)[0]}")
            unknown_affected = set(conflict.affected_entity_ids) - known
            if unknown_affected:
                raise ValueError("unknown conflict affected entity: " + sorted(unknown_affected)[0])
        charge_ids = [item.charge_entity_id for item in self.charge_allocations]
        if len(charge_ids) != len(set(charge_ids)):
            raise ValueError("charge cannot have multiple allocation results")
        allocation_ids: list[str] = []
        allowed_targets = {
            GraphEntityType.TRANSACTION,
            GraphEntityType.INVOICE,
            GraphEntityType.LINE,
        }
        for result in self.charge_allocations:
            charge = entities_by_id.get(result.charge_entity_id)
            if charge is None:
                raise ValueError(f"unknown allocation charge: {result.charge_entity_id}")
            if charge.entity_type is not GraphEntityType.CHARGE:
                raise ValueError("allocation source must be a charge entity")
            for allocation in result.allocations:
                target = entities_by_id.get(allocation.target_entity_id)
                if target is None:
                    raise ValueError(f"unknown allocation target: {allocation.target_entity_id}")
                if target.entity_type not in allowed_targets:
                    raise ValueError(f"unsupported allocation target: {allocation.target_entity_id}")
                allocation_ids.append(allocation.allocation_id)
        if len(allocation_ids) != len(set(allocation_ids)):
            raise ValueError("duplicate allocation_id in packet graph")
        return self

    def approved_links(self) -> list[EntityGraphLink]:
        """Return only approved links for downstream domain adapters."""

        return [item for item in self.links if item.decision == LinkDecision.APPROVED]


class TransactionEvidenceScope(_GraphModel):
    """Approved and ambiguous evidence projected to one selected transaction."""

    transaction_entity_id: str
    consumable_entity_ids: tuple[str, ...] = ()
    ambiguous_link_ids: tuple[str, ...] = ()
    unconsumed_document_entity_ids: tuple[str, ...] = ()

    @property
    def ready(self) -> bool:
        """Return whether dependent values may consume this evidence scope."""

        return not self.ambiguous_link_ids


class TransactionNumericTotal(_GraphModel):
    """Exact numeric total from facts linked to one transaction."""

    transaction_entity_id: str
    field_key: str
    total: Decimal
    consumed_entity_ids: tuple[str, ...] = ()
    observation_ids: tuple[str, ...] = ()


def build_transaction_evidence_scope(
    graph: PacketEntityGraph,
    transaction_entity_id: str,
) -> TransactionEvidenceScope:
    """Project approved graph evidence and unresolved associations to a transaction."""

    entities_by_id = {item.entity_id: item for item in graph.entities}
    transaction = entities_by_id.get(transaction_entity_id)
    if transaction is None or transaction.entity_type is not GraphEntityType.TRANSACTION:
        raise ValueError("selected transaction entity is missing or has the wrong type")

    consumable = {transaction_entity_id}
    approved = graph.approved_links()
    changed = True
    while changed:
        changed = False
        for link in approved:
            endpoints = {link.source_entity_id, link.target_entity_id, *link.covered_entity_ids}
            if endpoints & consumable and not endpoints <= consumable:
                consumable.update(endpoints)
                changed = True

    ambiguous = sorted(
        link.link_id
        for link in graph.links
        if link.decision is LinkDecision.CANDIDATE
        and {link.source_entity_id, link.target_entity_id, *link.covered_entity_ids} & consumable
    )
    unconsumed_documents = sorted(
        entity.entity_id
        for entity in graph.entities
        if entity.entity_type in {GraphEntityType.DOCUMENT, GraphEntityType.TRANSPORT_DOCUMENT}
        and entity.entity_id not in consumable
    )
    return TransactionEvidenceScope(
        transaction_entity_id=transaction_entity_id,
        consumable_entity_ids=tuple(sorted(consumable)),
        ambiguous_link_ids=tuple(ambiguous),
        unconsumed_document_entity_ids=tuple(unconsumed_documents),
    )


def sum_transaction_numeric_facts(
    graph: PacketEntityGraph,
    transaction_entity_id: str,
    facts: list[EntityFact],
    *,
    field_key: str,
) -> TransactionNumericTotal:
    """Sum only numeric facts linked through approved edges to a transaction."""

    scope = build_transaction_evidence_scope(graph, transaction_entity_id)
    if not scope.ready:
        raise ValueError("ambiguous entity associations block dependent values")
    selected = sorted(
        (fact for fact in facts if fact.field_key == field_key and fact.entity_id in scope.consumable_entity_ids),
        key=lambda item: (item.entity_id, item.value, item.observation_ids),
    )
    total = Decimal("0")
    for fact in selected:
        try:
            total += Decimal(fact.value.replace(",", ""))
        except InvalidOperation as exc:
            raise ValueError(f"non-numeric scoped fact: {fact.entity_id}") from exc
    return TransactionNumericTotal(
        transaction_entity_id=transaction_entity_id,
        field_key=field_key,
        total=total,
        consumed_entity_ids=tuple(sorted({item.entity_id for item in selected})),
        observation_ids=tuple(sorted({observation for item in selected for observation in item.observation_ids})),
    )


def detect_transaction_scoped_conflicts(
    graph: PacketEntityGraph,
    transaction_entity_id: str,
    facts: list[EntityFact],
) -> list[EntityConflict]:
    """Detect scoped same-entity and cross-document fact disagreements."""

    scope = build_transaction_evidence_scope(graph, transaction_entity_id)
    scoped = [fact for fact in facts if fact.entity_id in scope.consumable_entity_ids]
    grouped: dict[tuple[str, str], list[EntityFact]] = {}
    for fact in scoped:
        grouped.setdefault((fact.entity_id, fact.field_key), []).append(fact)
    conflicts = [
        conflict for _, entity_facts in sorted(grouped.items()) for conflict in detect_entity_conflicts(entity_facts)
    ]
    entity_types = {item.entity_id: item.entity_type for item in graph.entities}
    document_types = {
        GraphEntityType.DOCUMENT,
        GraphEntityType.TRANSPORT_DOCUMENT,
        GraphEntityType.INVOICE,
        GraphEntityType.DECLARATION,
    }
    cross_document: dict[str, list[EntityFact]] = {}
    for fact in scoped:
        if entity_types.get(fact.entity_id) in document_types:
            cross_document.setdefault(fact.field_key, []).append(fact)
    conflicts.extend(
        conflict
        for _, field_facts in sorted(cross_document.items())
        if len({item.entity_id for item in field_facts}) > 1
        for conflict in detect_entity_conflicts(field_facts)
    )
    affected_entity_ids = tuple(
        sorted(
            entity_id
            for entity_id in scope.consumable_entity_ids
            if entity_types.get(entity_id) in {GraphEntityType.TRANSACTION, GraphEntityType.LINE}
        )
    )
    return [
        conflict.model_copy(update={"affected_entity_ids": affected_entity_ids})
        for conflict in sorted(
            {
                (
                    item.field_key,
                    item.entity_ids,
                    item.values,
                    item.observation_ids,
                ): item
                for item in conflicts
            }.values(),
            key=lambda item: item.conflict_id,
        )
    ]


def review_entity_link(
    link: EntityGraphLink,
    *,
    decision: LinkDecision,
    reviewer_command_id: str,
) -> EntityGraphLink:
    """Apply a reversible link decision while preserving command history."""

    if not reviewer_command_id.strip():
        raise ValueError("reviewer command ID is required")
    prior_history = link.reviewer_command_ids or ((link.reviewer_command_id,) if link.reviewer_command_id else ())
    history = (*prior_history, reviewer_command_id)
    return link.model_copy(
        update={
            "decision": decision,
            "reviewer_command_id": reviewer_command_id,
            "reviewer_command_ids": history,
            "exclusion_reasons": (
                ("Reviewer rejected this transaction association.",) if decision is LinkDecision.REJECTED else ()
            ),
        }
    )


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
    prior_history = link.reviewer_command_ids or ((link.reviewer_command_id,) if link.reviewer_command_id else ())
    return link.model_copy(
        update={
            "link_type": link_type,
            "decision": decision,
            "reviewer_command_id": reviewer_command_id,
            "reviewer_command_ids": (*prior_history, reviewer_command_id),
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
        normalized = {_conflict_comparison_key(field_key, item.value) for item in field_facts}
        if len(normalized) <= 1:
            continue
        ordered = sorted(field_facts, key=lambda item: (item.entity_id, item.value))
        entity_key = "\x1f".join(item.entity_id for item in ordered)
        scope_digest = hashlib.sha256(entity_key.encode("utf-8")).hexdigest()[:16]
        conflicts.append(
            EntityConflict(
                conflict_id=f"conflict:{field_key}:{scope_digest}",
                field_key=field_key,
                entity_ids=tuple(item.entity_id for item in ordered),
                values=tuple(item.value for item in ordered),
                observation_ids=tuple(
                    sorted({observation for item in ordered for observation in item.observation_ids})
                ),
                suggested_reviewer_action=f"Confirm the authoritative {field_key} and applicable scope.",
                candidates=tuple(
                    EntityConflictCandidate(
                        value=item.value,
                        entity_id=item.entity_id,
                        observation_ids=tuple(sorted(set(item.observation_ids))),
                    )
                    for item in ordered
                ),
            )
        )
    return conflicts


def allocate_charge(
    charge_entity_id: str,
    amount: ExactCustomsNumber,
    target_entity_ids: list[str],
    *,
    weights: dict[str, Decimal] | None = None,
    field_key: str = "valuation.charge",
    observation_ids: tuple[str, ...] = (),
    reviewer_command_id: str | None = None,
) -> ChargeAllocationResult:
    """Allocate a charge exactly, or require review when the basis is ambiguous."""

    targets = sorted(set(target_entity_ids))
    if amount.value is None or not targets:
        return ChargeAllocationResult(
            charge_entity_id=charge_entity_id,
            decision=AllocationDecision.NEEDS_REVIEW,
            field_key=field_key,
            source_amount=amount,
            observation_ids=observation_ids,
            reviewer_command_id=reviewer_command_id,
            review_reason="charge_or_target_missing",
        )
    if len(targets) > 1 and weights is None:
        return ChargeAllocationResult(
            charge_entity_id=charge_entity_id,
            decision=AllocationDecision.NEEDS_REVIEW,
            field_key=field_key,
            source_amount=amount,
            observation_ids=observation_ids,
            reviewer_command_id=reviewer_command_id,
            review_reason="allocation_basis_missing",
        )
    resolved_weights = weights or {targets[0]: Decimal("1")}
    if set(resolved_weights) != set(targets) or any(value <= 0 for value in resolved_weights.values()):
        return ChargeAllocationResult(
            charge_entity_id=charge_entity_id,
            decision=AllocationDecision.NEEDS_REVIEW,
            field_key=field_key,
            source_amount=amount,
            observation_ids=observation_ids,
            reviewer_command_id=reviewer_command_id,
            review_reason="allocation_weights_invalid",
        )
    if not observation_ids and not reviewer_command_id:
        return ChargeAllocationResult(
            charge_entity_id=charge_entity_id,
            decision=AllocationDecision.NEEDS_REVIEW,
            field_key=field_key,
            source_amount=amount,
            review_reason="allocation_authority_missing",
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
        field_key=field_key,
        source_amount=amount,
        observation_ids=observation_ids,
        reviewer_command_id=reviewer_command_id,
        allocations=tuple(allocations),
    )


def approve_candidate_allocation(
    result: ChargeAllocationResult,
    *,
    entities: tuple[GraphEntity, ...],
    links: tuple[EntityGraphLink, ...],
    reviewer_command_id: str,
) -> ChargeAllocationResult:
    """Promote a preserved allocation proposal after bounded human review.

    Args:
        result: Review-required result whose complete candidate split is approved.
        entities: Snapshot-bound entities used to validate source and target types.
        links: Snapshot-bound links used to prove valuation or transport coverage.
        reviewer_command_id: Durable review command authorizing the promotion.

    Returns:
        An authoritative allocation result bound to the reviewer command.

    Raises:
        ValueError: If the proposal is incomplete, inconsistent, or outside approved
            valuation/transport evidence scope.
    """

    command_id = reviewer_command_id.strip()
    if not command_id:
        raise ValueError("allocation approval requires a reviewer command")
    if result.decision is not AllocationDecision.NEEDS_REVIEW:
        raise ValueError("allocation is not awaiting review")
    if not result.candidate_allocations:
        raise ValueError("allocation has no candidate split to approve")

    target_ids = [item.target_entity_id for item in result.candidate_allocations]
    if len(target_ids) != len(set(target_ids)):
        raise ValueError("candidate charge target cannot be allocated twice")
    entities_by_id = {item.entity_id: item for item in entities}
    charge = entities_by_id.get(result.charge_entity_id)
    if charge is None:
        raise ValueError(f"unknown allocation charge: {result.charge_entity_id}")
    if charge.entity_type is not GraphEntityType.CHARGE:
        raise ValueError("allocation source must be a charge entity")
    allowed_targets = {
        GraphEntityType.TRANSACTION,
        GraphEntityType.INVOICE,
        GraphEntityType.LINE,
    }
    for target_id in target_ids:
        target = entities_by_id.get(target_id)
        if target is None:
            raise ValueError(f"unknown allocation target: {target_id}")
        if target.entity_type not in allowed_targets:
            raise ValueError(f"unsupported allocation target: {target_id}")

    eligible_links = tuple(
        link
        for link in links
        if link.decision is LinkDecision.APPROVED and bool({"transport", "valuation"} & set(link.usable_for))
    )
    reachable = {result.charge_entity_id}
    changed = True
    while changed:
        changed = False
        for link in eligible_links:
            references = {
                link.source_entity_id,
                link.target_entity_id,
                *link.covered_entity_ids,
            }
            if references & reachable and not references <= reachable:
                reachable.update(references)
                changed = True
    uncovered = sorted(set(target_ids) - reachable)
    if uncovered:
        raise ValueError("allocation target lacks approved valuation or transport coverage: " + uncovered[0])

    payload = result.model_dump(mode="python")
    payload.update(
        {
            "decision": AllocationDecision.APPROVED,
            "reviewer_command_id": command_id,
            "allocations": result.candidate_allocations,
            "candidate_allocations": (),
            "review_reason": "",
        }
    )
    return ChargeAllocationResult.model_validate(payload)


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


def _migrate_v1_charge_allocations(payload: dict[str, object]) -> dict[str, object]:
    """Fail closed while preserving legacy allocation proposals for review."""

    migrated = dict(payload)
    raw_result_value = migrated.get("charge_allocations", [])
    raw_results = list(raw_result_value) if isinstance(raw_result_value, (list, tuple)) else []
    raw_entities = migrated.get("entities", [])
    entities = list(raw_entities) if isinstance(raw_entities, (list, tuple)) else []
    known_entity_ids = {_item_value(entity, "entity_id") for entity in entities}
    raw_issues = migrated.get("migration_issues", [])
    migration_issues = list(raw_issues) if isinstance(raw_issues, (list, tuple)) else []
    grouped_results: dict[str, list[tuple[int, dict[str, object]]]] = {}
    for index, raw_result in enumerate(raw_results):
        if isinstance(raw_result, BaseModel):
            result = raw_result.model_dump(mode="python")
        elif isinstance(raw_result, dict):
            result = dict(raw_result)
        else:
            continue
        charge_entity_id = str(result.get("charge_entity_id", ""))
        grouped_results.setdefault(charge_entity_id, []).append((index, result))

    results: list[dict[str, object]] = []
    for charge_entity_id, legacy_results in sorted(
        grouped_results.items(),
        key=lambda item: item[1][0][0],
    ):
        legacy_allocations: list[object] = []
        observation_ids: set[str] = set()
        field_keys: set[str] = set()
        explicit_source_amounts: list[object] = []
        for _, result in legacy_results:
            raw_allocations = result.get("allocations", [])
            if isinstance(raw_allocations, (list, tuple)):
                legacy_allocations.extend(raw_allocations)
            raw_observation_ids = result.get("observation_ids", [])
            if isinstance(raw_observation_ids, (list, tuple, set)):
                observation_ids.update(str(item) for item in raw_observation_ids if str(item))
            field_keys.add(str(result.get("field_key") or "valuation.charge"))
            if result.get("source_amount") is not None:
                explicit_source_amounts.append(result["source_amount"])

        source_amount = _sum_legacy_allocation_amounts(legacy_allocations)
        if source_amount is None and explicit_source_amounts:
            source_amount = _single_legacy_source_amount(explicit_source_amounts)
        results.append(
            {
                "charge_entity_id": charge_entity_id,
                "decision": AllocationDecision.NEEDS_REVIEW.value,
                "field_key": next(iter(field_keys)) if len(field_keys) == 1 else "valuation.charge",
                "source_amount": source_amount,
                "observation_ids": sorted(observation_ids),
                "reviewer_command_id": None,
                "allocations": [],
                "candidate_allocations": legacy_allocations,
                "review_reason": "legacy_allocation_requires_revalidation",
            }
        )
        if charge_entity_id and charge_entity_id not in known_entity_ids:
            entities.append(
                {
                    "entity_id": charge_entity_id,
                    "entity_type": GraphEntityType.CHARGE.value,
                }
            )
            known_entity_ids.add(charge_entity_id)
        migration_issues.append(
            {
                "issue_id": (
                    "migration:legacy-charge-allocation:"
                    + hashlib.sha256(f"{charge_entity_id}|{legacy_results[0][0]}".encode()).hexdigest()[:16]
                ),
                "code": "legacy_charge_allocation_revalidation_required",
                "severity": "blocking",
                "filename": charge_entity_id or "legacy_charge",
                "message": (
                    "Legacy allocation authority could not be verified; preserved "
                    "candidate targets require reviewer revalidation."
                ),
            }
        )
    migrated["schema_version"] = "packet_entity_graph.v2"
    migrated["entities"] = entities
    migrated["charge_allocations"] = results
    migrated["migration_issues"] = migration_issues
    return migrated


def _sum_legacy_allocation_amounts(
    allocations: list[object],
) -> dict[str, object] | None:
    """Return a preserved exact total only when legacy amounts are compatible."""

    amounts: list[ExactCustomsNumber] = []
    for allocation in allocations:
        if isinstance(allocation, ChargeAllocation):
            raw_amount = allocation.amount
        elif isinstance(allocation, dict):
            raw_amount = allocation.get("amount")
        else:
            return None
        try:
            amount = ExactCustomsNumber.model_validate(raw_amount)
        except (TypeError, ValueError):
            return None
        if (
            amount.value is None
            or amount.ambiguous
            or amount.requires_review
            or amount.currency_mismatch
            or not amount.currency
        ):
            return None
        amounts.append(amount)
    currencies = {amount.currency for amount in amounts}
    if not amounts or len(currencies) != 1:
        return None
    currency = next(iter(currencies))
    total = sum((amount.value for amount in amounts if amount.value is not None), Decimal("0"))
    scale = max((amount.scale or 0) for amount in amounts)
    token = format(total, f".{scale}f")
    return ExactCustomsNumber.parse(
        token,
        locale="en-US",
        currency=currency,
    ).model_dump(mode="python")


def _single_legacy_source_amount(values: list[object]) -> dict[str, object] | None:
    """Preserve one explicit legacy source amount only when all copies agree."""

    parsed: list[ExactCustomsNumber] = []
    for value in values:
        try:
            parsed.append(ExactCustomsNumber.model_validate(value))
        except (TypeError, ValueError):
            return None
    if not parsed or any(amount != parsed[0] for amount in parsed[1:]):
        return None
    return parsed[0].model_dump(mode="python")


def _item_value(item: object, key: str) -> str:
    if isinstance(item, dict):
        return str(item.get(key, ""))
    return str(getattr(item, key, ""))


def _conflict_comparison_key(field_key: str, value: str) -> str:
    """Return a type-aware key with compatibility for generic numeric fields."""

    normalized = normalize_conflict_value(field_key, value)
    if normalized.kind != "text":
        return normalized.key
    numeric = value.strip().replace(",", "").replace(" ", "")
    try:
        return format(Decimal(numeric), "f")
    except InvalidOperation:
        return normalized.key
