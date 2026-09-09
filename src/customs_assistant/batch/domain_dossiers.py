"""Snapshot-bound, domain-separated evidence dossiers and cited operation validation."""

from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Literal, Self, TypedDict

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from customs_assistant.batch.document_intelligence.entity_graph import (
    AllocationDecision,
    ChargeAllocation,
    ChargeAllocationResult,
    EntityConflict,
    EntityGraphLink,
    GraphEntity,
    LinkDecision,
)
from customs_assistant.batch.document_intelligence.review_state import (
    excluded_document_ids_for_snapshot,
)

# Runtime import is required for Pydantic schema resolution.
from customs_assistant.core.observations import ExactCustomsNumber  # noqa: TC001

if TYPE_CHECKING:
    from collections.abc import Sequence

    from customs_assistant.batch.document_intelligence.models import DocumentBundle
    from customs_assistant.batch.document_intelligence.snapshots import (
        ReviewedDocumentRole,
        ReviewedPacketSnapshot,
    )


class _DossierModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _DossierCommon(TypedDict):
    snapshot_id: str
    snapshot_sha256: str
    packet_id: str
    line_ids: tuple[str, ...]
    group_ids: tuple[str, ...]
    approved_links: tuple[EntityGraphLink, ...]
    ambiguous_link_ids: tuple[str, ...]
    entity_conflicts: tuple[EntityConflict, ...]
    missing_facts: tuple[str, ...]
    conflicting_facts: tuple[str, ...]
    rule_data_versions: dict[str, str]


class DossierFact(_DossierModel):
    """Reviewed fact constrained to one domain and line scope."""

    field_key: str
    value: str
    line_ids: tuple[str, ...] = ()
    observation_ids: tuple[str, ...] = ()


class OriginDossierEvidence(DossierFact):
    """Origin evidence with semantics kept distinct from origin conclusions."""

    evidence_kind: Literal[
        "country_marking",
        "non_preferential",
        "preferential_statement",
        "origin_declaration",
        "movement_evidence",
        "rex_identity",
        "other",
    ] = "other"


class ExactDossierAmount(_DossierModel):
    """Exact valuation amount without binary floating-point conversion."""

    field_key: str
    amount: Decimal
    currency: str
    line_ids: tuple[str, ...] = ()
    observation_ids: tuple[str, ...] = ()


class ScopedChargeAllocationResult(_DossierModel):
    """In-scope shares with the conserved parent allocation retained for audit."""

    schema_version: Literal["scoped_charge_allocation.v1"] = "scoped_charge_allocation.v1"
    charge_entity_id: str
    decision: Literal["approved"] = "approved"
    field_key: str
    source_amount: ExactCustomsNumber
    parent_allocation_total: Decimal
    in_scope_allocation_total: Decimal
    parent_allocation_ids: tuple[str, ...] = Field(min_length=1)
    allocations: tuple[ChargeAllocation, ...] = Field(min_length=1)
    excluded_allocation_ids: tuple[str, ...] = ()
    observation_ids: tuple[str, ...] = ()
    reviewer_command_id: str | None = None

    @model_validator(mode="after")
    def projection_is_auditable_and_exact(self) -> Self:
        """Validate the scoped shares without pretending they equal the parent total."""

        if self.source_amount.value is None:
            raise ValueError("scoped allocation requires an exact parent source amount")
        if self.parent_allocation_total != self.source_amount.value:
            raise ValueError("parent allocation total does not conserve source amount")
        if not self.observation_ids and not self.reviewer_command_id:
            raise ValueError("scoped allocation requires source authority")
        allocation_ids = tuple(item.allocation_id for item in self.allocations)
        if len(allocation_ids) != len(set(allocation_ids)):
            raise ValueError("scoped allocation IDs must be unique")
        if any(item.charge_entity_id != self.charge_entity_id for item in self.allocations):
            raise ValueError("scoped allocation source does not match parent charge")
        values = tuple(item.amount.value for item in self.allocations)
        if any(value is None for value in values):
            raise ValueError("scoped allocation shares must be exact")
        in_scope_total = sum(
            (value for value in values if value is not None),
            Decimal("0"),
        )
        if in_scope_total != self.in_scope_allocation_total:
            raise ValueError("scoped allocation total does not match included shares")
        if any(item.amount.currency != self.source_amount.currency for item in self.allocations):
            raise ValueError("scoped allocation currency does not match source amount")
        parent_ids = set(self.parent_allocation_ids)
        excluded_ids = set(self.excluded_allocation_ids)
        if len(parent_ids) != len(self.parent_allocation_ids):
            raise ValueError("parent allocation IDs must be unique")
        if excluded_ids & set(allocation_ids):
            raise ValueError("included and excluded allocation IDs must be disjoint")
        if parent_ids != {*allocation_ids, *excluded_ids}:
            raise ValueError("scoped allocation does not account for every parent share")
        return self


class SnapshotDossierBase(_DossierModel):
    """Common immutable snapshot binding and audit metadata."""

    schema_version: str
    snapshot_id: str
    snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    packet_id: str
    line_ids: tuple[str, ...] = ()
    group_ids: tuple[str, ...] = ()
    approved_links: tuple[EntityGraphLink, ...] = ()
    ambiguous_link_ids: tuple[str, ...] = ()
    entity_conflicts: tuple[EntityConflict, ...] = ()
    missing_facts: tuple[str, ...] = ()
    conflicting_facts: tuple[str, ...] = ()
    rule_data_versions: dict[str, str] = Field(default_factory=dict)
    explicit_exclusions: tuple[str, ...]
    status: Literal["ready", "needs_review", "not_checked"] = "not_checked"


class ClassificationDossier(SnapshotDossierBase):
    schema_version: str = "classification_dossier.v1"
    facts: tuple[DossierFact, ...] = ()
    candidate_codes: tuple[str, ...] = ()


class OriginDossier(SnapshotDossierBase):
    schema_version: str = "origin_dossier.v1"
    evidence: tuple[OriginDossierEvidence, ...] = ()


class ValuationDossier(SnapshotDossierBase):
    schema_version: str = "valuation_dossier.v1"
    method_cascade: tuple[str, ...] = ("article_70", "article_74_2a", "article_74_2b", "article_74_2c", "article_74_3")
    facts: tuple[DossierFact, ...] = ()
    amounts: tuple[ExactDossierAmount, ...] = ()
    charge_allocations: tuple[ScopedChargeAllocationResult, ...] = ()
    ambiguous_allocation_ids: tuple[str, ...] = ()


class SnapshotBoundDomainDossiers(_DossierModel):
    """All three dossiers produced together for a single immutable snapshot."""

    classification: ClassificationDossier
    origin: OriginDossier
    valuation: ValuationDossier


class LlmDecisionTrace(_DossierModel):
    """PII-safe execution identity; raw prompts and document text are excluded."""

    model_version: str = "not_checked"
    prompt_version: str = "not_checked"
    config_version: str = "not_checked"
    redacted_summary: str = "No authoritative mutation was applied."


class CitedLlmOperation(_DossierModel):
    """Constrained proposal; deterministic code decides whether to apply it."""

    operation: Literal["candidate_selection", "cited_inference", "question", "missing_information"]
    snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    observation_ids: tuple[str, ...] = ()
    candidate_code: str | None = None
    inferred_value: str | None = None
    question: str | None = None
    missing_field: str | None = None
    confidence: Literal["low", "medium", "high"]
    trace: LlmDecisionTrace = Field(default_factory=LlmDecisionTrace)

    @model_validator(mode="after")
    def operation_has_required_payload(self) -> CitedLlmOperation:
        required = {
            "candidate_selection": self.candidate_code,
            "cited_inference": self.inferred_value,
            "question": self.question,
            "missing_information": self.missing_field,
        }[self.operation]
        if not required:
            raise ValueError("operation payload is missing")
        if self.operation in {"candidate_selection", "cited_inference"} and not self.observation_ids:
            raise ValueError("accepted inference requires evidence citations")
        return self


class ReviewFallback(_DossierModel):
    operation: Literal["question"] = "question"
    status: Literal["not_checked"] = "not_checked"
    question: str = "Review the proposed operation against the approved packet evidence."
    reason: str


class CitedOperationValidationResult(_DossierModel):
    accepted: bool
    operation: CitedLlmOperation | None = None
    fallback: ReviewFallback | None = None


class DossierValidationContext(BaseModel):
    """Known identifiers and values against which a proposal is validated."""

    snapshot_sha256: str
    observation_ids: set[str] = Field(default_factory=set)
    allowed_codes: set[str] = Field(default_factory=set)
    allowed_values: set[str] = Field(default_factory=set)


def _effective_snapshot_graph_evidence(
    snapshot: ReviewedPacketSnapshot,
    bundle: DocumentBundle,
) -> tuple[
    tuple[GraphEntity, ...],
    tuple[EntityGraphLink, ...],
    tuple[EntityConflict, ...],
    tuple[ChargeAllocationResult, ...],
    tuple[ReviewedDocumentRole, ...],
]:
    """Filter snapshot-bound graph evidence using immutable inclusion decisions."""

    excluded_document_ids = excluded_document_ids_for_snapshot(snapshot)
    if not excluded_document_ids:
        return (
            snapshot.reviewed_entities,
            snapshot.reviewed_links,
            snapshot.reviewed_conflicts,
            snapshot.reviewed_charge_allocations,
            snapshot.reviewed_document_roles,
        )
    source_by_entity = {
        entity.entity_id: entity.source_document_id
        for entity in (*snapshot.reviewed_entities, *bundle.entity_graph.entities)
        if entity.source_document_id
    }
    removed_entity_ids = {
        entity_id
        for entity_id, document_id in source_by_entity.items()
        if document_id in excluded_document_ids
    }
    reviewed_entities = tuple(
        entity
        for entity in snapshot.reviewed_entities
        if entity.entity_id not in removed_entity_ids
    )
    entity_ids = {entity.entity_id for entity in reviewed_entities}
    reviewed_links = tuple(
        link
        for link in snapshot.reviewed_links
        if {
            link.source_entity_id,
            link.target_entity_id,
            *link.covered_entity_ids,
        }
        <= entity_ids
    )
    reviewed_conflicts = tuple(
        conflict
        for conflict in snapshot.reviewed_conflicts
        if set(conflict.entity_ids) <= entity_ids and set(conflict.affected_entity_ids) <= entity_ids
    )
    reviewed_allocations = tuple(
        allocation
        for allocation in snapshot.reviewed_charge_allocations
        if allocation.charge_entity_id in entity_ids
        and all(item.target_entity_id in entity_ids for item in allocation.allocations)
    )
    reviewed_document_roles = tuple(
        role
        for role in snapshot.reviewed_document_roles
        if role.document_id not in excluded_document_ids
    )
    return (
        reviewed_entities,
        reviewed_links,
        reviewed_conflicts,
        reviewed_allocations,
        reviewed_document_roles,
    )


def build_snapshot_bound_domain_dossiers(
    *,
    snapshot: ReviewedPacketSnapshot,
    bundle: DocumentBundle,
    line_ids: list[str] | tuple[str, ...] = (),
    group_ids: list[str] | tuple[str, ...] = (),
    line_id_mapping: dict[str, tuple[str, ...]] | None = None,
    source_line_ids_in_scope: list[str] | tuple[str, ...] | None = None,
) -> SnapshotBoundDomainDossiers:
    """Build deterministic dossiers only from the reviewed snapshot projection."""

    lines = tuple(sorted(set(line_ids)))
    groups = tuple(sorted(set(group_ids)))
    (
        reviewed_entities,
        reviewed_links,
        reviewed_conflicts,
        reviewed_allocations,
        reviewed_document_roles,
    ) = _effective_snapshot_graph_evidence(snapshot, bundle)
    scope_entity_ids = _scope_entity_ids(
        reviewed_entities,
        lines,
        line_id_mapping=line_id_mapping,
        source_line_ids_in_scope=source_line_ids_in_scope,
    )
    reviewed_line_entity_ids = {entity.entity_id for entity in reviewed_entities if entity.entity_type.value == "line"}
    graph_line_entity_ids = reviewed_line_entity_ids | set(lines)
    links_by_domain: dict[str, tuple[EntityGraphLink, ...]] = {}
    ambiguous_links_by_domain: dict[str, tuple[str, ...]] = {}
    for domain in ("classification", "origin", "valuation"):
        domain_links = tuple(link for link in reviewed_links if _link_is_usable_for_domain(link, domain))
        approved = tuple(link for link in domain_links if link.decision is LinkDecision.APPROVED)
        reachable = _reachable_entity_ids(
            approved,
            scope_entity_ids,
            graph_line_entity_ids=graph_line_entity_ids,
        )
        links_by_domain[domain] = tuple(
            sorted(
                (
                    link
                    for link in approved
                    if _link_in_scope(
                        link,
                        lines,
                        scope_entity_ids,
                        reachable,
                        graph_line_entity_ids,
                    )
                ),
                key=lambda item: item.link_id,
            )
        )
        ambiguous_links_by_domain[domain] = tuple(
            sorted(
                {
                    *(
                        link.link_id
                        for link in domain_links
                        if link.decision is LinkDecision.CANDIDATE
                        and _link_in_scope(
                            link,
                            lines,
                            scope_entity_ids,
                            reachable,
                            graph_line_entity_ids,
                        )
                    ),
                    *(
                        link.link_id
                        for link in reviewed_links
                        if not link.usable_for
                        and _link_in_scope(
                            link,
                            lines,
                            scope_entity_ids,
                            reachable,
                            graph_line_entity_ids,
                        )
                    ),
                }
            )
        )
    routed, row_lineage_issues = _routed_values(
        snapshot,
        lines,
        line_id_mapping=line_id_mapping,
        source_line_ids_in_scope=source_line_ids_in_scope,
    )
    missing_by_domain = {
        domain: tuple(
            sorted(
                {
                    *(item for item in snapshot.reviewed_missing_information if domain in _domains_for_field_key(item)),
                    *row_lineage_issues,
                }
            )
        )
        for domain in ("classification", "origin", "valuation")
    }
    unresolved_entity_conflicts = tuple(item for item in reviewed_conflicts if not item.resolved)
    unresolved_conflict_keys = tuple(
        [
            *snapshot.reviewed_conflict_field_keys,
            *(item.field_key for item in unresolved_entity_conflicts),
        ]
    )
    conflicts_by_domain = {
        domain: tuple(sorted({item for item in unresolved_conflict_keys if domain in _domains_for_field_key(item)}))
        for domain in ("classification", "origin", "valuation")
    }
    entity_conflicts_by_domain = {
        domain: tuple(item for item in unresolved_entity_conflicts if domain in _domains_for_field_key(item.field_key))
        for domain in ("classification", "origin", "valuation")
    }

    allocation_links = links_by_domain["valuation"]
    allocation_reachable = _reachable_entity_ids(
        allocation_links,
        scope_entity_ids,
        graph_line_entity_ids=graph_line_entity_ids,
    )
    allocation_scope_entity_ids = {
        *scope_entity_ids,
        *allocation_reachable,
        *lines,
    }
    selected_allocation_target_ids = (
        reviewed_line_entity_ids & scope_entity_ids if lines else allocation_scope_entity_ids
    )
    valuation_link_entity_ids = {
        entity_id
        for link in allocation_links
        for entity_id in (
            link.source_entity_id,
            link.target_entity_id,
            *link.covered_entity_ids,
        )
    }
    authoritative_charge_ids = allocation_reachable if lines else valuation_link_entity_ids
    approved_allocations = tuple(
        sorted(
            (
                scoped
                for item in reviewed_allocations
                if item.decision is AllocationDecision.APPROVED and item.charge_entity_id in authoritative_charge_ids
                if (
                    scoped := _project_approved_allocation(
                        item,
                        lines=lines,
                        selected_entity_ids=selected_allocation_target_ids,
                    )
                )
            ),
            key=lambda item: item.charge_entity_id,
        )
    )
    potential_valuation_links = tuple(
        link
        for link in reviewed_links
        if link.decision is not LinkDecision.REJECTED and _link_is_potentially_usable_for_valuation(link)
    )
    potential_allocation_reachable = _reachable_entity_ids(
        potential_valuation_links,
        scope_entity_ids,
        graph_line_entity_ids=graph_line_entity_ids,
    )
    entity_types_by_id = {entity.entity_id: entity.entity_type.value for entity in reviewed_entities}
    non_line_scope_allocation_ids = {
        item.charge_entity_id
        for item in reviewed_allocations
        if lines
        and item.decision is AllocationDecision.APPROVED
        and item.charge_entity_id in authoritative_charge_ids
        and any(entity_types_by_id.get(allocation.target_entity_id) != "line" for allocation in item.allocations)
    }
    ambiguous_allocation_ids = tuple(
        sorted(
            item.charge_entity_id
            for item in reviewed_allocations
            if item.charge_entity_id in non_line_scope_allocation_ids
            or (
                (
                    item.decision is AllocationDecision.NEEDS_REVIEW
                    or item.charge_entity_id not in authoritative_charge_ids
                )
                and _ambiguous_allocation_in_scope(
                    item,
                    lines,
                    potential_allocation_reachable,
                    potential_valuation_links,
                    graph_line_entity_ids,
                )
            )
        )
    )

    def common(domain: str) -> _DossierCommon:
        return {
            "snapshot_id": snapshot.snapshot_id,
            "snapshot_sha256": snapshot.content_sha256,
            "packet_id": snapshot.packet_id,
            "line_ids": lines,
            "group_ids": groups,
            "approved_links": links_by_domain[domain],
            "ambiguous_link_ids": ambiguous_links_by_domain[domain],
            "entity_conflicts": entity_conflicts_by_domain[domain],
            "missing_facts": missing_by_domain[domain],
            "conflicting_facts": conflicts_by_domain[domain],
            "rule_data_versions": dict(sorted(snapshot.schema_versions.items())),
        }

    return SnapshotBoundDomainDossiers(
        classification=ClassificationDossier(
            **common("classification"),
            facts=tuple(routed["classification"]),
            candidate_codes=tuple(
                sorted({fact.value for fact in routed["classification"] if "code" in fact.field_key})
            ),
            explicit_exclusions=("valuation amounts and reasoning", "origin preference conclusions"),
            status=_status(
                routed["classification"],
                missing_by_domain["classification"],
                conflicts_by_domain["classification"],
                ambiguous_links_by_domain["classification"],
            ),
        ),
        origin=OriginDossier(
            **common("origin"),
            evidence=tuple(
                _origin_fact(
                    item,
                    links_by_domain["origin"],
                    reviewed_entities=reviewed_entities,
                    reviewed_document_roles=reviewed_document_roles,
                    line_id_mapping=line_id_mapping,
                )
                for item in routed["origin"]
            ),
            explicit_exclusions=("classification candidate selection", "valuation method and amounts"),
            status=_status(
                routed["origin"],
                missing_by_domain["origin"],
                conflicts_by_domain["origin"],
                ambiguous_links_by_domain["origin"],
            ),
        ),
        valuation=ValuationDossier(
            **common("valuation"),
            facts=tuple(item for item in routed["valuation"] if _exact_amount(item) is None),
            amounts=tuple(amount for item in routed["valuation"] if (amount := _exact_amount(item)) is not None),
            charge_allocations=approved_allocations,
            ambiguous_allocation_ids=ambiguous_allocation_ids,
            explicit_exclusions=("classification reasoning", "origin preference conclusions"),
            status=_status(
                [*routed["valuation"], *approved_allocations],
                missing_by_domain["valuation"],
                conflicts_by_domain["valuation"],
                (*ambiguous_links_by_domain["valuation"], *ambiguous_allocation_ids),
            ),
        ),
    )


def validate_cited_llm_operation(
    raw: str | bytes | dict[str, object], *, context: DossierValidationContext
) -> CitedOperationValidationResult:
    """Parse and fail closed unless every citation, code, value and hash is known."""

    try:
        payload = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
        operation = CitedLlmOperation.model_validate(payload)
        if operation.snapshot_sha256 != context.snapshot_sha256:
            raise ValueError("stale_snapshot_hash")
        if operation.confidence == "low":
            raise ValueError("low_confidence_requires_review")
        if set(operation.observation_ids) - context.observation_ids:
            raise ValueError("unknown_observation")
        if operation.candidate_code and operation.candidate_code not in context.allowed_codes:
            raise ValueError("unsupported_code")
        if operation.inferred_value and operation.inferred_value not in context.allowed_values:
            raise ValueError("unsupported_value")
        return CitedOperationValidationResult(accepted=True, operation=operation)
    except (json.JSONDecodeError, ValidationError, ValueError, TypeError) as exc:
        reason = exc.args[0] if isinstance(exc, ValueError) and exc.args else "malformed_or_unsupported_operation"
        return CitedOperationValidationResult(accepted=False, fallback=ReviewFallback(reason=str(reason)[:120]))


def _link_in_scope(
    link: EntityGraphLink,
    line_ids: tuple[str, ...],
    scope_entity_ids: set[str],
    reachable_entity_ids: set[str],
    graph_line_entity_ids: set[str],
) -> bool:
    if not line_ids:
        return True
    if not _link_matches_selected_rows(
        link,
        scope_entity_ids,
        graph_line_entity_ids,
    ):
        return False
    references = {link.source_entity_id, link.target_entity_id, *link.covered_entity_ids}
    return bool(references & (scope_entity_ids | reachable_entity_ids | set(line_ids)))


def _scope_entity_ids(
    reviewed_entities: tuple[GraphEntity, ...],
    line_ids: tuple[str, ...],
    *,
    line_id_mapping: dict[str, tuple[str, ...]] | None,
    source_line_ids_in_scope: list[str] | tuple[str, ...] | None,
) -> set[str]:
    """Resolve selected rows to immutable graph IDs without filename matching."""

    source_ids = set(source_line_ids_in_scope or ())
    if line_id_mapping is not None:
        selected = set(line_ids)
        source_ids.update(source_id for source_id, targets in line_id_mapping.items() if selected & set(targets))
    aliases = {*line_ids, *source_ids}
    resolved = set(aliases)
    for entity in reviewed_entities:
        if entity.entity_id in aliases or (entity.source_line_id and entity.source_line_id in aliases):
            resolved.add(entity.entity_id)
    return resolved


def _reachable_entity_ids(
    links: tuple[EntityGraphLink, ...],
    seed_entity_ids: set[str],
    *,
    graph_line_entity_ids: set[str],
) -> set[str]:
    """Expand through ancestors/support without crossing into sibling rows."""

    reachable = set(seed_entity_ids)
    if not reachable:
        return reachable
    changed = True
    while changed:
        changed = False
        for link in links:
            if not _link_matches_selected_rows(
                link,
                seed_entity_ids,
                graph_line_entity_ids,
            ):
                continue
            references = {
                link.source_entity_id,
                link.target_entity_id,
                *(set(link.covered_entity_ids) & seed_entity_ids),
            }
            if references & reachable and not references <= reachable:
                reachable.update(references)
                changed = True
    return reachable


def _link_matches_selected_rows(
    link: EntityGraphLink,
    selected_entity_ids: set[str],
    graph_line_entity_ids: set[str],
) -> bool:
    """Return whether exact item/coverage evidence applies to selected rows."""

    covered = set(link.covered_entity_ids)
    if covered:
        return bool(covered & selected_entity_ids)
    if link.scope in {"item", "line"}:
        endpoint_lines = {
            link.source_entity_id,
            link.target_entity_id,
        } & graph_line_entity_ids
        return bool(endpoint_lines & selected_entity_ids)
    return True


def _link_is_usable_for_domain(link: EntityGraphLink, domain: str) -> bool:
    """Keep legal-use routing explicit; untyped legacy links require review."""

    uses = {str(item).lower() for item in link.usable_for}
    if not uses:
        return False
    aliases = {
        "classification": {"classification"},
        "origin": {"origin", "movement"},
        "valuation": {"valuation", "transport"},
    }[domain]
    return bool(uses & aliases)


def _domains_for_field_key(field_key: str) -> frozenset[str]:
    """Route known customs fields narrowly and unknown blockers fail-closed."""

    key = field_key.strip().lower().replace("/", ".")
    token_key = re.sub(r"[^a-z0-9]+", "_", key).strip("_")
    all_domains = frozenset({"classification", "origin", "valuation"})
    if not key:
        return all_domains
    if key.startswith(("classification.", "taric.", "commodity.", "hs_code")):
        return frozenset({"classification"})
    if key.startswith(("origin.", "country.origin", "goods.origin", "preference.", "rex.")):
        return frozenset({"origin"})
    if key.startswith(
        (
            "valuation.",
            "currency.",
            "incoterm.",
            "insurance.",
            "freight.",
            "service.",
            "charge.",
            "transport.",
        )
    ):
        return frozenset({"valuation"})
    if key.startswith("invoice."):
        valuation_tokens = (
            "amount",
            "price",
            "value",
            "total",
            "currency",
            "incoterm",
            "freight",
            "insurance",
            "charge",
            "credit",
        )
        return frozenset({"valuation"}) if any(token in key for token in valuation_tokens) else all_domains
    if key.startswith("goods."):
        if any(token in key for token in ("amount", "price", "value")):
            return frozenset({"valuation"})
        if any(token in key for token in ("quantity", "unit", "weight")):
            return frozenset({"classification", "valuation"})
        return frozenset({"classification"})
    if key.startswith(("package.", "weight.")):
        return frozenset({"classification", "valuation"})
    if any(
        token in token_key
        for token in (
            "origin_country",
            "country_of_origin",
            "proof_of_origin",
            "origin_proof",
            "direct_transport",
            "non_manipulation",
        )
    ):
        return frozenset({"origin"})
    if any(
        token in token_key
        for token in (
            "valuation",
            "goods_value",
            "invoice_value",
            "invoice_total",
            "invoice_date",
            "transaction_currency",
            "incoterm",
            "freight",
            "insurance",
            "service_charge",
            "tax_amount",
        )
    ):
        return frozenset({"valuation"})
    if any(
        token in token_key
        for token in (
            "taric",
            "commodity_code",
            "hs_code",
            "document_supplied_hs",
            "classification",
            "manufacturer",
            "material",
            "composition",
        )
    ):
        return frozenset({"classification"})
    if any(token in token_key for token in ("quantity", "weight", "package")):
        return frozenset({"classification", "valuation"})
    return all_domains


def _project_approved_allocation(
    result: ChargeAllocationResult,
    *,
    lines: tuple[str, ...],
    selected_entity_ids: set[str],
) -> ScopedChargeAllocationResult | None:
    """Project approved shares without breaking the conserved parent audit."""

    if result.source_amount is None or result.source_amount.value is None:
        return None
    parent_allocations = tuple(sorted(result.allocations, key=lambda item: item.allocation_id))
    included = (
        parent_allocations
        if not lines
        else tuple(item for item in parent_allocations if item.target_entity_id in selected_entity_ids)
    )
    if not included:
        return None
    parent_values = tuple(item.amount.value for item in parent_allocations)
    included_values = tuple(item.amount.value for item in included)
    if any(value is None for value in (*parent_values, *included_values)):
        return None
    included_ids = {item.allocation_id for item in included}
    return ScopedChargeAllocationResult(
        charge_entity_id=result.charge_entity_id,
        field_key=result.field_key,
        source_amount=result.source_amount,
        parent_allocation_total=sum(
            (value for value in parent_values if value is not None),
            Decimal("0"),
        ),
        in_scope_allocation_total=sum(
            (value for value in included_values if value is not None),
            Decimal("0"),
        ),
        parent_allocation_ids=tuple(item.allocation_id for item in parent_allocations),
        allocations=included,
        excluded_allocation_ids=tuple(
            item.allocation_id for item in parent_allocations if item.allocation_id not in included_ids
        ),
        observation_ids=result.observation_ids,
        reviewer_command_id=result.reviewer_command_id,
    )


def _link_is_potentially_usable_for_valuation(link: EntityGraphLink) -> bool:
    """Include unresolved generic coverage only for potential valuation routing."""

    uses = {str(item).lower() for item in link.usable_for}
    return not uses or bool(uses & {"valuation", "transport", "review_only"})


def _ambiguous_allocation_in_scope(
    result: ChargeAllocationResult,
    line_ids: tuple[str, ...],
    potentially_reachable_entity_ids: set[str],
    potential_links: tuple[EntityGraphLink, ...],
    graph_line_entity_ids: set[str],
) -> bool:
    """Fail closed when an unresolved charge can apply to the selected rows."""

    if not line_ids or result.charge_entity_id in potentially_reachable_entity_ids:
        return True
    selected = set(line_ids)
    charge_links = tuple(
        link for link in potential_links if result.charge_entity_id in {link.source_entity_id, link.target_entity_id}
    )
    if not charge_links:
        return True
    explicitly_out_of_scope = True
    for link in charge_links:
        covered = set(link.covered_entity_ids)
        if covered:
            if covered & selected:
                return True
            continue
        if link.scope in {"item", "line"}:
            endpoint_lines = {
                link.source_entity_id,
                link.target_entity_id,
            } & graph_line_entity_ids
            if endpoint_lines & selected:
                return True
            if endpoint_lines:
                continue
        explicitly_out_of_scope = False
    return not explicitly_out_of_scope


def _status(
    facts: Sequence[object],
    missing: tuple[str, ...],
    conflicts: tuple[str, ...],
    ambiguous_ids: tuple[str, ...] = (),
) -> Literal["ready", "needs_review", "not_checked"]:
    if missing or conflicts or ambiguous_ids:
        return "needs_review"
    return "ready" if facts else "not_checked"


def _routed_values(
    snapshot: ReviewedPacketSnapshot,
    line_ids: tuple[str, ...],
    *,
    line_id_mapping: dict[str, tuple[str, ...]] | None,
    source_line_ids_in_scope: list[str] | tuple[str, ...] | None,
) -> tuple[dict[str, list[DossierFact]], tuple[str, ...]]:
    result: dict[str, list[DossierFact]] = {"classification": [], "origin": [], "valuation": []}
    for key, value in sorted(snapshot.reviewed_values.items()):
        parts = key.split(".", 2)
        if len(parts) != 3 or parts[0] not in result:
            continue
        domain, scope, field_key = parts
        if line_ids and scope not in line_ids and scope not in {"shipment", "packet"}:
            continue
        scope_lines = () if scope in {"shipment", "packet"} else (scope,)
        result[domain].append(DossierFact(field_key=field_key, value=value, line_ids=scope_lines))
    lineage_issues: list[str] = []
    scoped_source_ids = None if source_line_ids_in_scope is None else set(source_line_ids_in_scope)
    for row in sorted(snapshot.reviewed_rows, key=lambda item: item.line_id):
        if scoped_source_ids is not None and row.line_id not in scoped_source_ids:
            continue
        target_ids = _reviewed_row_target_ids(
            row.line_id,
            line_ids=line_ids,
            line_id_mapping=line_id_mapping,
        )
        if len(target_ids) != 1:
            status = "unmapped" if not target_ids else "ambiguous"
            lineage_issues.append(f"reviewed_row_lineage.{status}.{row.line_id}")
            continue
        target_id = target_ids[0]
        row_observations = tuple(sorted(set(row.observation_ids)))
        _append_row_fact(
            result,
            "classification",
            "description",
            row.description,
            target_id,
            row_observations,
        )
        if row.quantity is not None and row.quantity.canonical is not None:
            _append_row_fact(
                result,
                "classification",
                "quantity",
                row.quantity.canonical,
                target_id,
                row_observations,
            )
            _append_row_fact(
                result,
                "valuation",
                "quantity",
                row.quantity.canonical,
                target_id,
                row_observations,
            )
        _append_row_fact(result, "classification", "unit", row.unit, target_id, row_observations)
        _append_row_fact(result, "valuation", "unit", row.unit, target_id, row_observations)
        _append_row_amount(result, "unit_price_amount", row.unit_price, row.currency, target_id, row_observations)
        _append_row_amount(result, "line_amount", row.line_value, row.currency, target_id, row_observations)
        _append_row_fact(result, "valuation", "currency", row.currency, target_id, row_observations)
        _append_row_fact(
            result,
            "origin",
            "country_marking",
            row.origin_country,
            target_id,
            row_observations,
        )
    for facts in result.values():
        facts.sort(key=lambda item: (item.line_ids, item.field_key, item.value, item.observation_ids))
    return result, tuple(sorted(lineage_issues))


def _reviewed_row_target_ids(
    source_line_id: str,
    *,
    line_ids: tuple[str, ...],
    line_id_mapping: dict[str, tuple[str, ...]] | None,
) -> tuple[str, ...]:
    """Resolve one reviewed source row without guessing across declaration lines."""

    if line_id_mapping is not None:
        return tuple(sorted(set(line_id_mapping.get(source_line_id, ()))))
    if not line_ids or source_line_id in line_ids:
        return (source_line_id,)
    return ()


def _append_row_fact(
    result: dict[str, list[DossierFact]],
    domain: str,
    field_key: str,
    value: str | None,
    line_id: str,
    observation_ids: tuple[str, ...],
) -> None:
    if value is None or not value.strip():
        return
    result[domain].append(
        DossierFact(
            field_key=field_key,
            value=value,
            line_ids=(line_id,),
            observation_ids=observation_ids,
        )
    )


def _append_row_amount(
    result: dict[str, list[DossierFact]],
    field_key: str,
    number: ExactCustomsNumber | None,
    fallback_currency: str | None,
    line_id: str,
    observation_ids: tuple[str, ...],
) -> None:
    if number is None or number.canonical is None:
        return
    currency = number.currency or fallback_currency
    value = f"{number.canonical} {currency}" if currency else number.canonical
    _append_row_fact(result, "valuation", field_key, value, line_id, observation_ids)


def _origin_fact(
    fact: DossierFact,
    links: tuple[EntityGraphLink, ...],
    *,
    reviewed_entities: tuple[GraphEntity, ...],
    reviewed_document_roles: tuple[ReviewedDocumentRole, ...],
    line_id_mapping: dict[str, tuple[str, ...]] | None,
) -> OriginDossierEvidence:
    kind = (
        fact.field_key
        if fact.field_key in OriginDossierEvidence.model_fields["evidence_kind"].annotation.__args__
        else "other"
    )
    document_types = _document_types_for_fact(
        fact,
        links,
        reviewed_entities=reviewed_entities,
        reviewed_document_roles=reviewed_document_roles,
        line_id_mapping=line_id_mapping,
    )
    preferential_types = {"proof_of_origin", "supplier_declaration"}
    if "atr_movement_certificate" in document_types and not (document_types & preferential_types):
        kind = "movement_evidence"
    elif (
        "certificate_of_origin" in document_types
        and not (document_types & preferential_types)
        and kind
        in {
            "preferential_statement",
            "origin_declaration",
            "other",
        }
    ):
        kind = "non_preferential"
    return OriginDossierEvidence(**fact.model_dump(), evidence_kind=kind)


def _document_types_for_fact(
    fact: DossierFact,
    links: tuple[EntityGraphLink, ...],
    *,
    reviewed_entities: tuple[GraphEntity, ...],
    reviewed_document_roles: tuple[ReviewedDocumentRole, ...],
    line_id_mapping: dict[str, tuple[str, ...]] | None,
) -> set[str]:
    """Resolve evidence roles only through immutable graph/document IDs."""

    aliases = set(fact.line_ids)
    if line_id_mapping is not None:
        aliases.update(source_id for source_id, targets in line_id_mapping.items() if aliases & set(targets))
    aliases.update(
        entity.entity_id
        for entity in reviewed_entities
        if entity.entity_id in aliases or (entity.source_line_id and entity.source_line_id in aliases)
    )
    applicable_links = (
        links
        if not fact.line_ids
        else tuple(
            link for link in links if {link.source_entity_id, link.target_entity_id, *link.covered_entity_ids} & aliases
        )
    )
    entity_ids = {
        entity_id for link in applicable_links for entity_id in (link.source_entity_id, link.target_entity_id)
    }
    document_ids = {
        entity.source_document_id
        for entity in reviewed_entities
        if entity.entity_id in entity_ids and entity.source_document_id
    }
    return {role.document_type for role in reviewed_document_roles if role.document_id in document_ids}


def _exact_amount(fact: DossierFact) -> ExactDossierAmount | None:
    if not any(token in fact.field_key for token in ("amount", "freight", "insurance", "assist", "royalty", "credit")):
        return None
    match = re.fullmatch(r"\s*([+-]?\d+(?:\.\d+)?)\s+([A-Za-z]{3})\s*", fact.value)
    if not match:
        return None
    try:
        amount = Decimal(match.group(1))
    except InvalidOperation:
        return None
    return ExactDossierAmount(
        field_key=fact.field_key,
        amount=amount,
        currency=match.group(2).upper(),
        line_ids=fact.line_ids,
        observation_ids=fact.observation_ids,
    )
