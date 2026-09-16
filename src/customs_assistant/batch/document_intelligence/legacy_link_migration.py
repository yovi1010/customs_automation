"""Fail-closed adapter from filename links to stable packet entity links."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable  # noqa: TC003 - public annotations
from decimal import Decimal

from pydantic import BaseModel, ConfigDict

from customs_assistant.batch.document_intelligence.entity_graph import (
    EntityGraphLink,
    EntityGraphMigrationAudit,
    EntityGraphMigrationIssue,
    EntityLinkObservation,
    GraphEntity,
    LinkDecision,
    PacketEntityGraph,
)
from customs_assistant.batch.document_intelligence.models import (
    DocumentBundle,
    DocumentEvidenceUse,
    DocumentLink,
    DocumentLinkApplicability,
    DocumentLinkScope,
    DocumentRecord,
    DocumentShipmentLinkage,
)


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class LegacyLinkAudit(_Model):
    link_id: str
    relation: str
    scope: str
    applicability: str
    usable_for: tuple[str, ...]
    classification_code_validated: bool
    shipment_linkage: str
    exclusion_reasons: tuple[str, ...]
    provenance_json: str


LegacyLinkMigrationIssue = EntityGraphMigrationIssue


class LegacyLinkMigrationResult(_Model):
    graph: PacketEntityGraph
    audit: tuple[LegacyLinkAudit, ...] = ()
    issues: tuple[LegacyLinkMigrationIssue, ...] = ()


class LegacyLinkProjectionIssue(_Model):
    """Stable fail-closed issue at the temporary filename-normalizer boundary."""

    issue_id: str
    code: str
    severity: str
    entity_ids: tuple[str, ...]
    message: str
    reviewer_action: str


class LegacyLinkProjectionBlocked(ValueError):
    """Raised when stable graph links cannot be represented without ambiguity."""

    def __init__(self, issues: tuple[LegacyLinkProjectionIssue, ...]) -> None:
        self.issues = issues
        super().__init__("; ".join(issue.issue_id for issue in issues))


class LegacyLinkProjectionResult(_Model):
    links: tuple[DocumentLink, ...] = ()
    issues: tuple[LegacyLinkProjectionIssue, ...] = ()


def migrate_legacy_document_links(
    *, packet_id: str, tenant_id: str = "", records: Iterable[DocumentRecord], links: Iterable[DocumentLink]
) -> LegacyLinkMigrationResult:
    """Resolve legacy filenames only when one stable in-packet record matches."""

    by_filename: dict[str, list[DocumentRecord]] = {}
    for record in records:
        by_filename.setdefault(record.filename, []).append(record)
    entities: dict[str, GraphEntity] = {}
    graph_links: dict[str, EntityGraphLink] = {}
    audits: dict[str, LegacyLinkAudit] = {}
    issues: dict[str, LegacyLinkMigrationIssue] = {}
    for legacy in links:
        source = _resolve(packet_id, legacy.source_filename, by_filename, issues)
        target = _resolve(packet_id, legacy.target_filename, by_filename, issues)
        if source is None or target is None:
            _issue(
                issues,
                "relationship_not_migrated",
                "review",
                legacy.source_filename,
                "; ".join(legacy.exclusion_reasons)
                or "no shared shipment reference with the primary commercial invoice",
            )
            continue
        source_id, target_id = _stable_id(source), _stable_id(target)
        link_id = (
            "legacy-link:"
            + _digest(
                {
                    "packet": packet_id,
                    "source": source_id,
                    "target": target_id,
                    "relation": legacy.relation,
                    "scope": str(legacy.scope),
                }
            )[:24]
        )
        evidence_payload_json = json.dumps(
            [
                {
                    "source_entity_id": source_id,
                    "field_path": item.field_path,
                    "observation_ids": sorted(item.observation_ids),
                    "page_number": item.page_number,
                }
                for item in legacy.evidence
            ],
            sort_keys=True,
            separators=(",", ":"),
        )
        evidence_sha256 = hashlib.sha256(evidence_payload_json.encode()).hexdigest()
        observation_ids = tuple(sorted({obs for evidence in legacy.evidence for obs in evidence.observation_ids}))
        if not observation_ids and legacy.evidence:
            observation_ids = (f"legacy-observation:{evidence_sha256[:24]}",)
        observations = tuple(
            EntityLinkObservation(
                observation_id=observation_id,
                source_entity_id=source_id,
                target_entity_id=target_id,
                rule_id="legacy_document_link_evidence.v1",
                evidence_payload_json=evidence_payload_json,
                evidence_sha256=evidence_sha256,
            )
            for observation_id in observation_ids
        )
        decision = {"linked": LinkDecision.APPROVED, "unlinked": LinkDecision.REJECTED}.get(
            legacy.applicability.value, LinkDecision.CANDIDATE
        )
        if decision is LinkDecision.APPROVED and not observation_ids:
            decision = LinkDecision.CANDIDATE
            _issue(
                issues,
                "missing_link_evidence",
                "review",
                legacy.source_filename,
                "Legacy linked relationship lacks stable observation evidence.",
            )
        graph_links[link_id] = EntityGraphLink(
            link_id=link_id,
            source_entity_id=source_id,
            target_entity_id=target_id,
            link_type=legacy.relation,
            scope=legacy.scope.value,
            observation_ids=observation_ids,
            observations=observations,
            confidence=Decimal(str(legacy.confidence)),
            decision=decision,
            usable_for=tuple(sorted(item.value for item in legacy.usable_for)),
            shipment_linkage=legacy.shipment_linkage.value,
            exclusion_reasons=tuple(legacy.exclusion_reasons),
            migration_source="legacy_document_link.v1",
            classification_code_validated=legacy.classification_code_validated,
        )
        for _record, entity_id in ((source, source_id), (target, target_id)):
            entities[entity_id] = GraphEntity(entity_id=entity_id, entity_type="document", source_document_id=entity_id)
        audits[link_id] = LegacyLinkAudit(
            link_id=link_id,
            relation=legacy.relation,
            scope=legacy.scope.value,
            applicability=legacy.applicability.value,
            usable_for=tuple(sorted(item.value for item in legacy.usable_for)),
            classification_code_validated=legacy.classification_code_validated,
            shipment_linkage=legacy.shipment_linkage.value,
            exclusion_reasons=tuple(legacy.exclusion_reasons),
            provenance_json=json.dumps([item.model_dump(mode="json") for item in legacy.evidence], sort_keys=True),
        )
    return LegacyLinkMigrationResult(
        graph=PacketEntityGraph(
            packet_id=packet_id,
            tenant_id=tenant_id,
            entities=tuple(entities.values()),
            links=tuple(graph_links.values()),
            migration_issues=tuple(sorted(issues.values(), key=lambda item: item.issue_id)),
            migration_audit=tuple(
                EntityGraphMigrationAudit(link_id=item.link_id, provenance_json=item.provenance_json)
                for item in sorted(audits.values(), key=lambda item: item.link_id)
            ),
        ),
        audit=tuple(sorted(audits.values(), key=lambda item: item.link_id)),
        issues=tuple(sorted(issues.values(), key=lambda item: item.issue_id)),
    )


def project_entity_graph_links_result(
    *, graph: PacketEntityGraph, records: Iterable[DocumentRecord]
) -> LegacyLinkProjectionResult:
    """Project stable links or return explicit issues when filenames are ambiguous."""

    by_id: dict[str, list[DocumentRecord]] = {}
    filename_counts: dict[str, int] = {}
    for record in records:
        by_id.setdefault(_stable_id(record), []).append(record)
        filename_counts[record.filename] = filename_counts.get(record.filename, 0) + 1
    projected: list[DocumentLink] = []
    issues: dict[str, LegacyLinkProjectionIssue] = {}
    for link in graph.links:
        sources = by_id.get(link.source_entity_id, [])
        targets = by_id.get(link.target_entity_id, [])
        if len(sources) != 1 or len(targets) != 1:
            _projection_issue(issues, "missing_entity", link)
            continue
        if filename_counts.get(sources[0].filename) != 1 or filename_counts.get(targets[0].filename) != 1:
            _projection_issue(issues, "ambiguous_filename", link)
            continue
        usable_for = list(link.usable_for)
        projected.append(
            DocumentLink(
                source_filename=sources[0].filename,
                target_filename=targets[0].filename,
                relation=link.link_type,
                confidence=float(link.confidence),
                applicability={
                    LinkDecision.APPROVED: DocumentLinkApplicability.LINKED,
                    LinkDecision.REJECTED: DocumentLinkApplicability.UNLINKED,
                }.get(link.decision, DocumentLinkApplicability.NEEDS_REVIEW),
                scope=DocumentLinkScope(link.scope),
                usable_for=[DocumentEvidenceUse(item) for item in usable_for],
                classification_code_validated=link.classification_code_validated,
                shipment_linkage=DocumentShipmentLinkage(link.shipment_linkage),
                exclusion_reasons=list(link.exclusion_reasons),
            )
        )
    return LegacyLinkProjectionResult(
        links=tuple(sorted(projected, key=lambda item: (item.source_filename, item.target_filename, item.relation))),
        issues=tuple(sorted(issues.values(), key=lambda item: item.issue_id)),
    )


def project_entity_graph_links(*, graph: PacketEntityGraph, records: Iterable[DocumentRecord]) -> list[DocumentLink]:
    """Project stable graph decisions and block ambiguous compatibility input."""

    result = project_entity_graph_links_result(graph=graph, records=records)
    if result.issues:
        raise LegacyLinkProjectionBlocked(result.issues)
    return list(result.links)


def _projection_issue(
    issues: dict[str, LegacyLinkProjectionIssue], code: str, link: EntityGraphLink
) -> None:
    entity_ids = tuple(sorted((link.source_entity_id, link.target_entity_id)))
    issue_id = f"legacy-link-projection.{code}.{_digest(entity_ids)[:16]}"
    issues[issue_id] = LegacyLinkProjectionIssue(
        issue_id=issue_id,
        code=code,
        severity="blocking",
        entity_ids=entity_ids,
        message="Stable entity relationship cannot be represented safely by unique packet filenames.",
        reviewer_action="Resolve document identity ambiguity before running the legacy declaration normalizer.",
    )


def project_bundle_links_for_legacy_normalizer(bundle: DocumentBundle) -> list[DocumentLink]:
    """Adapt one loaded historical bundle before the isolated legacy normalizer runs."""

    graph = bundle.entity_graph
    if not graph.links and not graph.migration_issues and bundle.document_links:
        graph = migrate_legacy_document_links(
            packet_id=bundle.bundle_id or "legacy-unscoped-packet",
            tenant_id=bundle.entity_graph.tenant_id or "unscoped",
            records=bundle.documents,
            links=bundle.document_links,
        ).graph
    if bundle.primary_goods_document_id:
        graph = graph.model_copy(
            update={
                "links": tuple(
                    link for link in graph.links if link.target_entity_id == bundle.primary_goods_document_id
                )
            }
        )
    projected = project_entity_graph_links(graph=graph, records=bundle.documents)
    by_source: dict[str, list[DocumentLink]] = {}
    for link in projected:
        by_source.setdefault(link.source_filename, []).append(link)
    aggregated: list[DocumentLink] = []
    for links in by_source.values():
        if len(links) == 1:
            aggregated.append(links[0])
            continue
        all_approved = all(link.applicability is DocumentLinkApplicability.LINKED for link in links)
        all_rejected = all(link.applicability is DocumentLinkApplicability.UNLINKED for link in links)
        applicability = (
            DocumentLinkApplicability.LINKED
            if all_approved
            else DocumentLinkApplicability.UNLINKED
            if all_rejected
            else DocumentLinkApplicability.NEEDS_REVIEW
        )
        aggregated.append(
            links[0].model_copy(
                update={
                    "relation": "entity_graph_relationships:" + ",".join(sorted({link.relation for link in links})),
                    "applicability": applicability,
                    "usable_for": (
                        sorted(
                            {item for link in links for item in link.usable_for},
                            key=lambda item: item.value,
                        )
                        if all_approved
                        else [DocumentEvidenceUse.REVIEW_ONLY]
                    ),
                    "classification_code_validated": all_approved
                    and any(link.classification_code_validated for link in links),
                }
            )
        )
    return sorted(aggregated, key=lambda item: (item.source_filename, item.target_filename))


def resolve_authoritative_entity_graph(
    bundle: DocumentBundle,
    *,
    packet_id: str | None = None,
    tenant_id: str | None = None,
) -> PacketEntityGraph:
    """Load or migrate and persist the graph before authoritative processing."""

    graph = bundle.entity_graph
    if not graph.links and not graph.migration_issues and bundle.document_links:
        graph = migrate_legacy_document_links(
            packet_id=packet_id or bundle.bundle_id or "legacy-unscoped-packet",
            tenant_id=tenant_id or graph.tenant_id or "unscoped",
            records=bundle.documents,
            links=bundle.document_links,
        ).graph
        bundle.entity_graph = graph
    _bind_historical_anchor_ids(bundle)
    return graph


def approved_item_linked_documents(
    bundle: DocumentBundle, *, source_document: str, source_document_id: str | None = None,
) -> tuple[tuple[DocumentRecord, EntityGraphLink], ...]:
    """Resolve approved item links from one unambiguous in-packet source.

    Filenames are a historical lookup only; page suffixes remain significant.
    Callers must additionally enforce the link's domain and shipment permissions.
    """
    graph = resolve_authoritative_entity_graph(bundle)
    sources = [record for record in bundle.documents if (
        _stable_id(record) == source_document_id if source_document_id
        else record.filename == source_document
    )]
    if len(sources) != 1 or not (source_id := _stable_id(sources[0])):
        return ()
    records_by_id: dict[str, list[DocumentRecord]] = {}
    for record in bundle.documents:
        if record_id := _stable_id(record):
            records_by_id.setdefault(record_id, []).append(record)
    matches: list[tuple[DocumentRecord, EntityGraphLink]] = []
    for link in graph.links:
        if link.decision is not LinkDecision.APPROVED or link.scope != "item":
            continue
        endpoints = {link.source_entity_id, link.target_entity_id}
        if source_id not in endpoints:
            continue
        for other_id in sorted(endpoints - {source_id}):
            records = records_by_id.get(other_id, [])
            if len(records) == 1:
                matches.append((records[0], link))
    return tuple(matches)


def _bind_historical_anchor_ids(bundle: DocumentBundle) -> None:
    """Bind unique legacy display references once at the historical load boundary."""

    by_filename: dict[str, list[str]] = {}
    for record in bundle.documents:
        stable_id = _stable_id(record)
        if stable_id:
            by_filename.setdefault(record.filename, []).append(stable_id)
    payload = bundle.declaration_facts.model_dump(mode="python")

    def bind(value: object) -> None:
        if isinstance(value, dict):
            source = value.get("source_document")
            if "source_document_id" in value and not value.get("source_document_id") and isinstance(source, str):
                candidates = by_filename.get(source, [])
                if len(candidates) == 1:
                    value["source_document_id"] = candidates[0]
            for child in value.values():
                bind(child)
        elif isinstance(value, list):
            for child in value:
                bind(child)

    bind(payload)
    bundle.declaration_facts = type(bundle.declaration_facts).model_validate(payload)


def _resolve(
    packet_id: str, filename: str, records: dict[str, list[DocumentRecord]], issues: dict[str, LegacyLinkMigrationIssue]
) -> DocumentRecord | None:
    candidates = records.get(filename, [])
    if not candidates:
        _issue(issues, "missing_document", "blocking", filename, "No packet document matches the legacy filename.")
        return None
    if len(candidates) != 1:
        _issue(issues, "ambiguous_filename", "review", filename, "Multiple packet documents share the legacy filename.")
        return None
    record = candidates[0]
    if not _stable_id(record):
        _issue(issues, "missing_stable_id", "blocking", filename, "Document has no stable segment ID.")
        return None
    return record


def _stable_id(record: DocumentRecord) -> str:
    return record.document_id or record.segment_id


def _issue(issues: dict[str, LegacyLinkMigrationIssue], code: str, severity: str, filename: str, message: str) -> None:
    issue_id = f"legacy-link.{code}.{_digest(filename)[:16]}"
    issues[issue_id] = LegacyLinkMigrationIssue(
        issue_id=issue_id, code=code, severity=severity, filename=filename, message=message
    )


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


__all__ = [
    "LegacyLinkAudit",
    "LegacyLinkMigrationIssue",
    "LegacyLinkMigrationResult",
    "LegacyLinkProjectionBlocked",
    "LegacyLinkProjectionIssue",
    "LegacyLinkProjectionResult",
    "migrate_legacy_document_links",
    "project_bundle_links_for_legacy_normalizer",
    "project_entity_graph_links",
    "project_entity_graph_links_result",
    "resolve_authoritative_entity_graph",
]
