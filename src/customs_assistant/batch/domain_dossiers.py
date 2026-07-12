"""Snapshot-bound, domain-separated evidence dossiers and cited operation validation."""

from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from customs_assistant.batch.document_intelligence.entity_graph import EntityGraphLink, LinkDecision

if TYPE_CHECKING:
    from customs_assistant.batch.document_intelligence.models import DocumentBundle
    from customs_assistant.batch.document_intelligence.snapshots import ReviewedPacketSnapshot


class _DossierModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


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


class SnapshotDossierBase(_DossierModel):
    """Common immutable snapshot binding and audit metadata."""

    schema_version: str
    snapshot_id: str
    snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    packet_id: str
    line_ids: tuple[str, ...] = ()
    group_ids: tuple[str, ...] = ()
    approved_links: tuple[EntityGraphLink, ...] = ()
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


def build_snapshot_bound_domain_dossiers(
    *,
    snapshot: ReviewedPacketSnapshot,
    bundle: DocumentBundle,
    line_ids: list[str] | tuple[str, ...] = (),
    group_ids: list[str] | tuple[str, ...] = (),
) -> SnapshotBoundDomainDossiers:
    """Build deterministic dossiers only from the reviewed snapshot projection."""

    lines = tuple(sorted(set(line_ids)))
    groups = tuple(sorted(set(group_ids)))
    links = tuple(
        sorted(
            (
                link
                for link in snapshot.reviewed_links
                if link.decision is LinkDecision.APPROVED and _link_in_scope(link, lines)
            ),
            key=lambda item: item.link_id,
        )
    )
    common = dict(
        snapshot_id=snapshot.snapshot_id,
        snapshot_sha256=snapshot.content_sha256,
        packet_id=snapshot.packet_id,
        line_ids=lines,
        group_ids=groups,
        approved_links=links,
        missing_facts=tuple(sorted(bundle.missing_information)),
        conflicting_facts=tuple(sorted({item.field_key for item in bundle.conflicts})),
        rule_data_versions=dict(sorted(snapshot.schema_versions.items())),
    )
    routed = _routed_values(snapshot, lines, links)
    return SnapshotBoundDomainDossiers(
        classification=ClassificationDossier(
            **common,
            facts=tuple(routed["classification"]),
            candidate_codes=tuple(
                sorted({fact.value for fact in routed["classification"] if "code" in fact.field_key})
            ),
            explicit_exclusions=("valuation amounts and reasoning", "origin preference conclusions"),
            status=_status(routed["classification"], common["missing_facts"], common["conflicting_facts"]),
        ),
        origin=OriginDossier(
            **common,
            evidence=tuple(_origin_fact(item) for item in routed["origin"]),
            explicit_exclusions=("classification candidate selection", "valuation method and amounts"),
            status=_status(routed["origin"], common["missing_facts"], common["conflicting_facts"]),
        ),
        valuation=ValuationDossier(
            **common,
            facts=tuple(item for item in routed["valuation"] if _exact_amount(item) is None),
            amounts=tuple(amount for item in routed["valuation"] if (amount := _exact_amount(item)) is not None),
            explicit_exclusions=("classification reasoning", "origin preference conclusions"),
            status=_status(routed["valuation"], common["missing_facts"], common["conflicting_facts"]),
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


def _link_in_scope(link: EntityGraphLink, line_ids: tuple[str, ...]) -> bool:
    return not line_ids or bool(
        {link.source_entity_id, link.target_entity_id, *link.covered_entity_ids} & set(line_ids)
    )


def _status(
    facts: list[DossierFact], missing: tuple[str, ...], conflicts: tuple[str, ...]
) -> Literal["ready", "needs_review", "not_checked"]:
    if missing or conflicts:
        return "needs_review"
    return "ready" if facts else "not_checked"


def _routed_values(
    snapshot: ReviewedPacketSnapshot, line_ids: tuple[str, ...], links: tuple[EntityGraphLink, ...]
) -> dict[str, list[DossierFact]]:
    observations = tuple(sorted({obs for link in links for obs in link.observation_ids}))
    result: dict[str, list[DossierFact]] = {"classification": [], "origin": [], "valuation": []}
    for key, value in sorted(snapshot.reviewed_values.items()):
        parts = key.split(".", 2)
        if len(parts) != 3 or parts[0] not in result:
            continue
        domain, scope, field_key = parts
        if line_ids and scope not in line_ids and scope not in {"shipment", "packet"}:
            continue
        scope_lines = () if scope in {"shipment", "packet"} else (scope,)
        result[domain].append(
            DossierFact(field_key=field_key, value=value, line_ids=scope_lines, observation_ids=observations)
        )
    return result


def _origin_fact(fact: DossierFact) -> OriginDossierEvidence:
    kind = (
        fact.field_key
        if fact.field_key in OriginDossierEvidence.model_fields["evidence_kind"].annotation.__args__
        else "other"
    )
    return OriginDossierEvidence(**fact.model_dump(), evidence_kind=kind)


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
