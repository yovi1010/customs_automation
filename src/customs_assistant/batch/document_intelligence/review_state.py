"""Domain initialization for immutable packet-review state."""

from __future__ import annotations

import hashlib
from decimal import Decimal
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from pydantic import BaseModel

from customs_assistant.batch.document_intelligence.conflicts import normalize_conflict_value
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationMissingSourceWarning,
    DocumentBundle,
    DocumentType,
    FieldValueOrigin,
    FieldVerificationVerdict,
)
from customs_assistant.batch.document_intelligence.review_commands import (
    PacketReviewCommandLog,
    ReviewedGoodsRow,
)
from customs_assistant.batch.document_intelligence.review_corrections import (
    ReviewCorrectionAuditRecord,
    ReviewCorrectionRejection,
    ReviewFieldCorrection,
    project_review_corrections_with_outcomes,
)
from customs_assistant.batch.document_intelligence.snapshots import (
    PacketSnapshotLedger,
    ReviewedDocumentRole,
    ReviewedOcrDraftProjection,
    ReviewedPacketSnapshot,
    SnapshotIssue,
)
from customs_assistant.batch.line_set_integrity import line_set_snapshot_from_reviewed_rows
from customs_assistant.core.models import EvidenceFact
from customs_assistant.core.money import parse_money_amount
from customs_assistant.core.observations import ExactCustomsNumber
from customs_assistant.observability.document_ai import record_goods_source_relink

if TYPE_CHECKING:
    from customs_assistant.batch.document_intelligence.models import (
        GoodsLineCandidate,
    )
    from customs_assistant.batch.document_intelligence.validation import (
        DocumentValidationReport,
    )


class ReviewedPacketProjection(BaseModel):
    """Effective packet facts and all outcomes from a reviewed snapshot.

    ``effective_bundle`` is the only bundle suitable for domain input. The
    caller must retain the original source bundle for extraction comparison and
    audit evidence.
    """

    effective_bundle: DocumentBundle
    applied_corrections: tuple[ReviewCorrectionAuditRecord, ...] = ()
    rejected_corrections: tuple[ReviewCorrectionRejection, ...] = ()
    nonprojected_value_keys: tuple[str, ...] = ()


class ReviewedPacketProjectionRejectedError(ValueError):
    """Raised before domain work when reviewed corrections cannot be applied."""

    def __init__(self, rejections: tuple[ReviewCorrectionRejection, ...]) -> None:
        self.rejections = rejections
        fields = ", ".join(item.field_key for item in rejections)
        super().__init__(f"Reviewed packet corrections require review: {fields}")


def initialize_packet_review_state(
    *,
    packet_id: str,
    owner_id: str,
    bundle: DocumentBundle,
    validation_report: DocumentValidationReport | None = None,
    actor_id: str = "packet-pipeline",
    created_at: datetime | None = None,
    reviewed_ocr_draft: ReviewedOcrDraftProjection | None = None,
    reviewed_ocr_rows: tuple[ReviewedGoodsRow, ...] | None = None,
) -> tuple[PacketSnapshotLedger, PacketReviewCommandLog]:
    """Create deterministic revision zero from a reconciled document bundle."""

    base_hashes = _base_artifact_hashes(bundle)
    base_log_hash = hashlib.sha256(
        "|".join(f"{key}:{value}" for key, value in sorted(base_hashes.items())).encode()
    ).hexdigest()
    goods_facts = {id(fact) for line in bundle.declaration_facts.goods.lines for fact in line.facts()}
    values = {
        fact.key: _fact_value(fact)
        for fact in bundle.declaration_facts.all_facts()
        if id(fact) not in goods_facts and fact.value is not None
    }
    rows = (
        reviewed_ocr_rows
        if reviewed_ocr_rows is not None
        else tuple(
            _reviewed_row(
                line,
                observation_ids=_line_observation_ids(bundle, line),
            )
            for line in bundle.declaration_facts.goods.lines
        )
    )
    if reviewed_ocr_draft is not None:
        base_hashes[f"ocr_review_draft:{reviewed_ocr_draft.document_id}"] = (
            reviewed_ocr_draft.content_sha256
        )
        values.update(reviewed_ocr_draft.reviewed_values)
    issue_severities = {
        issue.issue_id: ("blocking" if issue.severity.value == "blocking" else "warning")
        for issue in (validation_report.issues if validation_report else ())
        if not (
            reviewed_ocr_draft is not None
            and issue.issue_id == "pre_decision_no_normalized_goods_lines"
        )
    }
    for issue in bundle.entity_graph.migration_issues:
        severity = "blocking" if issue.severity == "blocking" else "warning"
        if issue_severities.get(issue.issue_id) != "blocking":
            issue_severities[issue.issue_id] = severity
    issues = tuple(
        SnapshotIssue(issue_id=issue_id, severity=severity) for issue_id, severity in sorted(issue_severities.items())
    )
    timestamp = created_at or datetime.now(UTC)
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id=f"{packet_id}:revision:0",
        packet_id=packet_id,
        owner_id=owner_id,
        revision=0,
        base_artifact_hashes=base_hashes,
        command_log_position=0,
        reviewed_values=values,
        reviewed_rows=rows,
        line_set_snapshot=line_set_snapshot_from_reviewed_rows(rows),
        reviewed_entities=tuple(bundle.entity_graph.entities),
        reviewed_links=tuple(bundle.entity_graph.links),
        reviewed_charge_allocations=tuple(bundle.entity_graph.charge_allocations),
        reviewed_conflicts=tuple(bundle.entity_graph.conflicts),
        reviewed_conflict_field_keys=tuple(conflict.field_key for conflict in bundle.conflicts),
        reviewed_document_roles=_reviewed_document_roles(bundle),
        reviewed_missing_information=tuple(bundle.missing_information),
        reviewed_ocr_draft=reviewed_ocr_draft,
        issues=issues,
        schema_versions={
            **_packet_schema_versions(bundle),
            **(
                {
                    "ocr_review_draft_projection": (
                        reviewed_ocr_draft.schema_version
                    )
                }
                if reviewed_ocr_draft is not None
                else {}
            ),
        },
        actor_id=actor_id,
        created_at=timestamp,
    )
    ledger = PacketSnapshotLedger.empty(packet_id=packet_id, owner_id=owner_id).add_snapshot(snapshot)
    return ledger, PacketReviewCommandLog(base_artifact_sha256=base_log_hash)


def _reviewed_document_roles(bundle: DocumentBundle) -> tuple[ReviewedDocumentRole, ...]:
    """Bind detected or confirmed document types to stable packet identities."""

    return tuple(
        ReviewedDocumentRole(document_id=document_id, document_type=document_type)
        for document_id, document_type in sorted(
            {
                (document_id, record.document_type.value)
                for record in bundle.documents
                for document_id in (record.document_id, record.segment_id)
                if document_id
            }
        )
    )


def _packet_schema_versions(bundle: DocumentBundle) -> dict[str, str]:
    """Return versions of packet contracts that are actually present."""

    versions = {
        "document_bundle": "document_bundle.v1",
        "entity_graph": bundle.entity_graph.schema_version,
        "review_command": "packet_review_command.v1",
        "line_set_snapshot": "line_set_snapshot.v1",
        "extraction_run_trace": "extraction_run_trace.v1",
        "invoice_line_extraction_result": (bundle.invoice_line_extraction.schema_version),
        "extraction_coverage": bundle.invoice_line_extraction.coverage.schema_version,
    }
    schema_result_versions = sorted({result.schema_version for result in bundle.schema_extraction_results})
    if len(schema_result_versions) == 1:
        versions["schema_extraction_result"] = schema_result_versions[0]
    elif schema_result_versions:
        versions["schema_extraction_result"] = "mixed:" + ",".join(schema_result_versions)
    profile_versions = sorted(
        {
            trace.extraction_profile_version
            for trace in bundle.extraction_run_traces
            if trace.extraction_profile_version
        }
    )
    if len(profile_versions) == 1:
        versions["extraction_profile"] = profile_versions[0]
    elif profile_versions:
        versions["extraction_profile"] = "mixed:" + ",".join(profile_versions)
    return versions


def _base_artifact_hashes(bundle: DocumentBundle) -> dict[str, str]:
    hashes = {
        f"ocr:{document.segment_id or document.filename}:{index}": artifact_id
        for document in bundle.documents
        for index, artifact_id in enumerate(document.source_artifact_ids)
        if len(artifact_id) == 64
    }
    if hashes:
        return dict(sorted(hashes.items()))
    digest = hashlib.sha256(
        bundle.model_dump_json(
            exclude={
                "document_links",
                "extraction_run_traces",
                "schema_extraction_results",
            }
        ).encode("utf-8")
    ).hexdigest()
    return {"reconciled_bundle": digest}


def project_reviewed_packet(
    bundle: DocumentBundle,
    snapshot: ReviewedPacketSnapshot,
) -> DocumentBundle:
    """Project one immutable reviewed snapshot onto a copy of its source bundle.

    Raw OCR artifacts and machine extraction results remain unchanged. Only the
    canonical declaration facts consumed by validation and downstream decision
    adapters are replaced with reviewer-owned values and rows.
    """

    return project_reviewed_packet_with_outcomes(bundle, snapshot).effective_bundle


def project_reviewed_packet_with_outcomes(
    bundle: DocumentBundle,
    snapshot: ReviewedPacketSnapshot,
) -> ReviewedPacketProjection:
    """Project a snapshot and retain rejected or intentionally routed values.

    Packet scalar corrections are applied only to canonical declaration facts.
    Domain-routed and UI control values remain in the immutable snapshot for
    their owning consumers and are never mistaken for failed scalar updates.
    """

    source_values = {
        fact.key: _fact_value(fact)
        for fact in bundle.declaration_facts.all_facts()
        if fact.value is not None
    }
    effective = bundle.model_copy(deep=True)
    from customs_assistant.batch.document_intelligence.review_commands import ConfirmationReviewDecision
    for request in effective.confirmation_requests:
        decision = snapshot.reviewed_values.get(f"flow.confirmation.{request.confirmation_id}")
        if decision is not None:
            reviewed = ConfirmationReviewDecision.model_validate_json(str(decision))
            request.status = reviewed.status
            request.proposed_value = reviewed.value
    excluded_document_ids = excluded_document_ids_for_snapshot(snapshot)
    inclusion_gaps = _apply_document_inclusion(effective, excluded_document_ids)
    raw_values = {
        fact.key: _fact_value(fact)
        for fact in effective.declaration_facts.all_facts()
        if fact.value is not None
    }
    corrections: list[ReviewFieldCorrection] = []
    nonprojected_value_keys: list[str] = []
    for field_key, value in sorted(snapshot.reviewed_values.items()):
        if is_intentionally_nonprojected_review_value_key(field_key):
            nonprojected_value_keys.append(field_key)
            continue
        if source_values.get(field_key) == str(value) and field_key not in raw_values:
            # Revision-zero values mirror source extraction. If that sole source
            # is excluded, do not turn the machine value into a reviewer fact.
            continue
        if raw_values.get(field_key) == str(value):
            continue
        corrections.append(
            ReviewFieldCorrection(
                field_key=field_key,
                corrected_value=value,
                reviewer_id=snapshot.actor_id,
                source_document=bundle.primary_goods_document or "",
                correction_id=f"snapshot:{snapshot.snapshot_id}:{field_key}",
            )
        )
    applied_corrections: tuple[ReviewCorrectionAuditRecord, ...] = ()
    rejected_corrections: tuple[ReviewCorrectionRejection, ...] = ()
    if corrections:
        correction_projection = project_review_corrections_with_outcomes(effective, corrections)
        effective = correction_projection.updated_bundle
        applied_corrections = tuple(correction_projection.applied_corrections)
        rejected_corrections = tuple(correction_projection.rejected_corrections)

    if snapshot.origin_unknown_decision is not None:
        effective.declaration_facts.countries = (
            effective.declaration_facts.countries.model_copy(
                update={"origin_country": None}
            )
        )

    source_lines = {
        line.line_id: line for line in bundle.declaration_facts.goods.lines
    }
    original_lines = {
        line.line_id: line for line in effective.declaration_facts.goods.lines
    }
    effective.declaration_facts.goods.lines = [
        _project_included_reviewed_line(row, original_lines.get(row.line_id), source_lines.get(row.line_id))
        if excluded_document_ids
        else _project_reviewed_line(row, original_lines.get(row.line_id))
        for row in snapshot.reviewed_rows
        if not _is_excluded_machine_row(
            row,
            source_line=source_lines.get(row.line_id),
            effective_source_line=original_lines.get(row.line_id),
            bundle=bundle,
        )
    ]
    active_conflict_fields = set(snapshot.reviewed_conflict_field_keys)
    _refresh_line_derived_subtotal(effective, bundle)
    effective.conflicts = [
        conflict
        for conflict in effective.conflicts
        if conflict.field_key in active_conflict_fields
    ]
    known_entity_ids = {entity.entity_id for entity in effective.entity_graph.entities}
    effective.entity_graph = effective.entity_graph.model_copy(
        update={
            "conflicts": tuple(
                conflict
                for conflict in snapshot.reviewed_conflicts
                if set(conflict.entity_ids) <= known_entity_ids
                and set(conflict.affected_entity_ids) <= known_entity_ids
            )
        },
        deep=True,
    )
    if inclusion_gaps:
        _add_document_inclusion_warnings(effective, inclusion_gaps)
    return ReviewedPacketProjection(
        effective_bundle=effective,
        applied_corrections=applied_corrections,
        rejected_corrections=rejected_corrections,
        nonprojected_value_keys=tuple(nonprojected_value_keys),
    )


def _refresh_line_derived_subtotal(effective: DocumentBundle, source: DocumentBundle) -> None:
    """Refresh the single-line extraction fallback, never a printed subtotal.

    Older packets marked this fallback as printed. Its goods-description anchor
    and exact source-row amount identify that alias without changing independent
    invoice subtotal evidence or an explicit reviewer subtotal correction.
    """
    fact = effective.declaration_facts.invoice.goods_value
    original = source.declaration_facts.invoice.goods_value
    source_rows = source.declaration_facts.goods.lines
    if (fact is None or original is None or fact.value_origin == FieldValueOrigin.REVIEWER
            or len(source_rows) != 1 or source_rows[0].value is None
            or not original.anchors
            or any(a.field_path != "goods.description" for a in original.anchors)):
        return
    original_amount = parse_money_amount(str(original.value))
    source_amount = parse_money_amount(str(source_rows[0].value.value))
    if original_amount is None or source_amount is None or original_amount.amount != source_amount.amount:
        return
    rows = effective.declaration_facts.goods.lines
    values = [parse_money_amount(str(row.value.value)) if row.value is not None else None for row in rows]
    if (not rows or any(v is None for v in values)
            or len({v.currency for v in values if v is not None and v.currency}) > 1):
        effective.declaration_facts.invoice.goods_value = None
        effective.valuation_evidence.goods_value = None
        return
    subtotal = sum((v.amount for v in values if v is not None), Decimal("0"))
    currency = next((v.currency for v in values if v is not None and v.currency), original_amount.currency) or ""
    fact.value = f"{subtotal:f} {currency}".strip()
    fact.value_origin = FieldValueOrigin.CALCULATED
    fact.notes = "Derived from the current reviewed invoice line values."
    fact.anchors = [anchor for row in rows for anchor in row.value.anchors]
    effective.valuation_evidence.goods_value = fact.to_evidence_fact()


def excluded_document_ids_for_snapshot(snapshot: ReviewedPacketSnapshot) -> frozenset[str]:
    """Return immutable document or segment IDs excluded by the active review."""

    return frozenset(
        decision.document_id
        for decision in snapshot.reviewed_document_inclusions
        if not decision.included
    )


def _apply_document_inclusion(
    bundle: DocumentBundle,
    excluded_document_ids: frozenset[str],
) -> set[str]:
    """Remove excluded source evidence from one effective bundle copy only."""

    if not excluded_document_ids:
        return set()

    filename_ids: dict[str, set[str]] = {}
    for record in bundle.documents:
        source_id = _record_source_id(record)
        if source_id and record.filename:
            filename_ids.setdefault(record.filename, set()).add(source_id)

    def is_excluded(
        *,
        document_id: str = "",
        segment_id: str = "",
        filename: str = "",
    ) -> bool:
        source_ids = {item for item in (document_id, segment_id) if item}
        if source_ids:
            return bool(source_ids & excluded_document_ids)
        return bool(
            filename
            and filename_ids.get(filename, set())
            and filename_ids[filename] <= excluded_document_ids
        )

    source_only_keys: set[str] = set()
    fully_excluded_filenames = {
        filename
        for filename, source_ids in filename_ids.items()
        if source_ids and source_ids <= excluded_document_ids
    }
    bundle.documents = [
        record
        for record in bundle.documents
        if not is_excluded(document_id=record.document_id, segment_id=record.segment_id)
    ]
    bundle.supporting_documents = [
        filename for filename in bundle.supporting_documents if filename not in fully_excluded_filenames
    ]
    bundle.document_links = [
        link
        for link in bundle.document_links
        if link.source_filename not in fully_excluded_filenames
        and link.target_filename not in fully_excluded_filenames
    ]
    if bundle.primary_goods_document_id in excluded_document_ids:
        bundle.primary_goods_document_id = None
        bundle.primary_goods_document = None
        source_only_keys.add("goods.source")
    if bundle.primary_invoice_scope is not None:
        retained_segments = [
            segment
            for segment in bundle.primary_invoice_scope.included_segments
            if segment.document_id not in excluded_document_ids
        ]
        selected_primary_document = bundle.primary_invoice_scope.selected_primary_document
        if selected_primary_document in excluded_document_ids:
            selected_primary_document = ""
        bundle.primary_invoice_scope = bundle.primary_invoice_scope.model_copy(
            update={
                "selected_primary_document": selected_primary_document,
                "included_segments": retained_segments,
            },
            deep=True,
        )

    _filter_declaration_fact_bundle(
        bundle,
        is_excluded=is_excluded,
        source_only_keys=source_only_keys,
    )
    bundle.goods_candidates = _filter_source_bound_models(
        bundle.goods_candidates,
        is_excluded=is_excluded,
    )
    bundle.merged_goods_candidates = _filter_source_bound_models(
        bundle.merged_goods_candidates,
        is_excluded=is_excluded,
    )
    bundle.invoice_line_extraction = bundle.invoice_line_extraction.model_copy(
        update={
            "candidates": _filter_source_bound_models(
                bundle.invoice_line_extraction.candidates,
                is_excluded=is_excluded,
            )
        },
        deep=True,
    )
    _filter_evidence_models(bundle, is_excluded=is_excluded)
    bundle.conflicts = _filter_source_bound_models(bundle.conflicts, is_excluded=is_excluded)
    bundle.confirmation_requests = _filter_source_bound_models(
        bundle.confirmation_requests,
        is_excluded=is_excluded,
    )
    _filter_supporting_evidence_store(bundle, is_excluded=is_excluded)
    _filter_entity_graph(bundle, excluded_document_ids)
    return source_only_keys


def _record_source_id(record: object) -> str:
    """Return the exact record identity used by review commands and anchors."""

    return str(getattr(record, "document_id", "") or getattr(record, "segment_id", "") or "")


def _fact_is_excluded(fact: DeclarationFact, *, is_excluded) -> bool:
    """Return whether every authoritative anchor for a fact was excluded."""

    return bool(fact.anchors) and all(
        is_excluded(
            document_id=anchor.source_document_id,
            segment_id=anchor.source_segment_id,
            filename=anchor.source_document,
        )
        for anchor in fact.anchors
    )


def _filter_declaration_fact(
    fact: DeclarationFact | None,
    *,
    is_excluded,
) -> DeclarationFact | None:
    """Retain only eligible source anchors for one declaration fact."""

    if fact is None or not fact.anchors:
        return fact
    anchors = [
        anchor
        for anchor in fact.anchors
        if not is_excluded(
            document_id=anchor.source_document_id,
            segment_id=anchor.source_segment_id,
            filename=anchor.source_document,
        )
    ]
    if not anchors:
        return None
    return fact.model_copy(update={"anchors": anchors}, deep=True)


def _filter_declaration_fact_bundle(
    bundle: DocumentBundle,
    *,
    is_excluded,
    source_only_keys: set[str],
) -> None:
    """Filter declaration facts without inventing substitute goods evidence."""

    facts = bundle.declaration_facts
    alternatives = [
        filtered
        for fact in facts.alternatives
        if (filtered := _filter_declaration_fact(fact, is_excluded=is_excluded)) is not None
    ]
    facts.alternatives = alternatives

    for group_name in (
        "shipment",
        "parties",
        "packages",
        "transport",
        "invoice",
        "currencies",
        "incoterms",
        "countries",
        "reference_numbers",
    ):
        group = getattr(facts, group_name)
        updates: dict[str, object] = {}
        for field_name in group.__class__.model_fields:
            value = getattr(group, field_name)
            if isinstance(value, DeclarationFact):
                filtered = _filter_declaration_fact(value, is_excluded=is_excluded)
                if filtered is None:
                    source_only_keys.add(value.key)
                updates[field_name] = filtered
            elif isinstance(value, list) and all(
                isinstance(item, DeclarationFact) for item in value
            ):
                updates[field_name] = [
                    filtered
                    for item in value
                    if (filtered := _filter_declaration_fact(item, is_excluded=is_excluded)) is not None
                ]
        if updates:
            setattr(facts, group_name, group.model_copy(update=updates, deep=True))

    facts.invoice = facts.invoice.model_copy(
        update={
            "amount_records": [
                record
                for record in facts.invoice.amount_records
                if _filter_declaration_fact(record.amount, is_excluded=is_excluded) is not None
            ]
        },
        deep=True,
    )
    facts.packages = facts.packages.model_copy(
        update={
            "rows": [
                _filter_package_row(row, is_excluded=is_excluded)
                for row in facts.packages.rows
                if _package_row_has_eligible_fact(row, is_excluded=is_excluded)
            ]
        },
        deep=True,
    )

    lines: list[DeclarationGoodsLine] = []
    for line in facts.goods.lines:
        filtered = _filter_goods_line(line, is_excluded=is_excluded)
        for fact in line.facts():
            if _filter_declaration_fact(fact, is_excluded=is_excluded) is None:
                source_only_keys.add(fact.key)
        if filtered is None:
            source_only_keys.add("goods.source")
            continue
        lines.append(filtered)
    facts.goods.lines = lines
    facts.certificate_goods_rows = _filter_source_bound_models(
        facts.certificate_goods_rows,
        is_excluded=is_excluded,
    )
    facts.technical_analysis_rows = _filter_source_bound_models(
        facts.technical_analysis_rows,
        is_excluded=is_excluded,
    )
    facts.logistics_rejections = [
        item
        for item in facts.logistics_rejections
        if not is_excluded(
            document_id=item.anchor.source_document_id,
            segment_id=item.anchor.source_segment_id,
            filename=item.anchor.source_document,
        )
    ]
    facts.conflicts = _filter_source_bound_models(facts.conflicts, is_excluded=is_excluded)


def _filter_package_row(row: object, *, is_excluded):
    """Return a package row with excluded source facts removed."""

    updates: dict[str, object] = {}
    for field_name in row.__class__.model_fields:
        value = getattr(row, field_name)
        if isinstance(value, DeclarationFact):
            updates[field_name] = _filter_declaration_fact(value, is_excluded=is_excluded)
    return row.model_copy(update=updates, deep=True)


def _package_row_has_eligible_fact(row: object, *, is_excluded) -> bool:
    """Keep a package row only when at least one source fact remains eligible."""

    return any(
        isinstance(getattr(row, field_name), DeclarationFact)
        and _filter_declaration_fact(getattr(row, field_name), is_excluded=is_excluded) is not None
        for field_name in row.__class__.model_fields
    )


def _filter_goods_line(
    line: DeclarationGoodsLine,
    *,
    is_excluded,
) -> DeclarationGoodsLine | None:
    """Filter one machine-derived goods line; never manufacture a replacement."""

    updates: dict[str, object] = {}
    for field_name in line.__class__.model_fields:
        value = getattr(line, field_name)
        if isinstance(value, DeclarationFact):
            updates[field_name] = _filter_declaration_fact(value, is_excluded=is_excluded)
        elif field_name == "supporting_facts":
            updates[field_name] = [
                filtered
                for fact in value
                if (filtered := _filter_declaration_fact(fact, is_excluded=is_excluded)) is not None
            ]
    projected = line.model_copy(update=updates, deep=True)
    return projected if projected.facts() else None


def _evidence_fact_is_excluded(fact: EvidenceFact, *, is_excluded) -> bool:
    """Return whether all provenance for an evidence fact is excluded."""

    return bool(fact.provenance) and all(
        is_excluded(
            document_id=provenance.source_document_id,
            segment_id=provenance.source_segment_id,
            filename=provenance.source_document,
        )
        for provenance in fact.provenance
    )


def _filter_evidence_fact(fact: EvidenceFact | None, *, is_excluded) -> EvidenceFact | None:
    """Return an evidence fact with excluded provenance removed."""

    if fact is None or not fact.provenance:
        return fact
    provenance = [
        item
        for item in fact.provenance
        if not is_excluded(
            document_id=item.source_document_id,
            segment_id=item.source_segment_id,
            filename=item.source_document,
        )
    ]
    if not provenance:
        return None
    return fact.model_copy(update={"provenance": provenance}, deep=True)


def _filter_source_bound_models(values: list[object], *, is_excluded) -> list[object]:
    """Drop list records whose exact provenance is entirely excluded."""

    retained: list[object] = []
    for value in values:
        provenance = getattr(value, "provenance", None) or getattr(value, "source_provenance", None)
        if provenance and all(
            is_excluded(
                document_id=getattr(item, "source_document_id", ""),
                segment_id=getattr(item, "source_segment_id", ""),
                filename=getattr(item, "source_document", ""),
            )
            for item in provenance
        ):
            continue
        retained.append(value)
    return retained


def _filter_evidence_models(bundle: DocumentBundle, *, is_excluded) -> None:
    """Project domain evidence containers to eligible source observations."""

    for attribute in ("valuation_evidence", "origin_evidence", "transport_evidence"):
        model = getattr(bundle, attribute)
        updates: dict[str, object] = {}
        for field_name in model.__class__.model_fields:
            value = getattr(model, field_name)
            if isinstance(value, EvidenceFact):
                updates[field_name] = _filter_evidence_fact(value, is_excluded=is_excluded)
            elif isinstance(value, list) and all(isinstance(item, EvidenceFact) for item in value):
                updates[field_name] = [
                    filtered
                    for item in value
                    if (filtered := _filter_evidence_fact(item, is_excluded=is_excluded)) is not None
                ]
        if updates:
            setattr(bundle, attribute, model.model_copy(update=updates, deep=True))


def _filter_supporting_evidence_store(bundle: DocumentBundle, *, is_excluded) -> None:
    """Retain supporting-store items only when their exact source remains eligible."""

    store = bundle.supporting_evidence_store
    store.buckets = {
        bucket: [
            item
            for item in items
            if not is_excluded(
                document_id=item.source_document_id,
                filename=item.source_document,
            )
        ]
        for bucket, items in store.buckets.items()
    }


def _filter_entity_graph(bundle: DocumentBundle, excluded_document_ids: frozenset[str]) -> None:
    """Prune graph relationships that cite excluded document or segment entities."""

    graph = bundle.entity_graph
    entities = tuple(
        entity
        for entity in graph.entities
        if entity.source_document_id not in excluded_document_ids
    )
    entity_ids = {entity.entity_id for entity in entities}
    links = tuple(
        link
        for link in graph.links
        if {
            link.source_entity_id,
            link.target_entity_id,
            *link.covered_entity_ids,
        }
        <= entity_ids
    )
    conflicts = tuple(
        conflict
        for conflict in graph.conflicts
        if set(conflict.entity_ids) <= entity_ids and set(conflict.affected_entity_ids) <= entity_ids
    )
    allocations = tuple(
        allocation
        for allocation in graph.charge_allocations
        if allocation.charge_entity_id in entity_ids
        and all(item.target_entity_id in entity_ids for item in allocation.allocations)
    )
    bundle.entity_graph = graph.model_copy(
        update={
            "entities": entities,
            "links": links,
            "conflicts": conflicts,
            "charge_allocations": allocations,
        },
        deep=True,
    )


def _add_document_inclusion_warnings(bundle: DocumentBundle, source_only_keys: set[str]) -> None:
    """Expose source-only evidence gaps without restoring excluded evidence."""

    for field_key in sorted(source_only_keys):
        warning = DeclarationMissingSourceWarning(
            field_key=field_key,
            message="The only active source evidence was excluded by the reviewer; verify or provide another source.",
            related_fact_keys=[field_key],
        )
        if warning not in bundle.declaration_facts.missing_source_warnings:
            bundle.declaration_facts.missing_source_warnings.append(warning)
        missing_key = f"source_only_evidence_gap:{field_key}"
        if missing_key not in bundle.missing_information:
            bundle.missing_information.append(missing_key)


def effective_reviewed_rows(
    snapshot: ReviewedPacketSnapshot,
    bundle: DocumentBundle,
) -> tuple[ReviewedGoodsRow, ...]:
    """Return inclusion-filtered rows from an already projected packet.

    Keep the immutable snapshot for audit; never reintroduce its excluded
    machine values during normalization or the approved handoff.
    """

    if not excluded_document_ids_for_snapshot(snapshot):
        return snapshot.reviewed_rows
    prior = {row.line_id: row for row in snapshot.reviewed_rows}
    return tuple(
        _reviewed_row(line, observation_ids=prior[line.line_id].observation_ids).model_copy(
            update={"cleared_fields": prior[line.line_id].cleared_fields}
        )
        for line in bundle.declaration_facts.goods.lines
        if line.line_id in prior
    )


def _project_included_reviewed_line(
    row: ReviewedGoodsRow,
    effective: DeclarationGoodsLine | None,
    source: DeclarationGoodsLine | None,
) -> DeclarationGoodsLine:
    projected = _project_reviewed_line(row, effective)
    if source is None:
        return projected
    original_row = _reviewed_row(source)
    for row_field, fact_field in (
        ("description", "description"), ("quantity", "quantity"), ("unit", "unit"),
        ("line_value", "value"), ("currency", "currency"),
        ("origin_country", "origin_country"), ("package_count", "package_count"),
    ):
        if getattr(row, row_field) == getattr(original_row, row_field):
            # An unchanged extraction value is not an attributable correction.
            setattr(projected, fact_field, getattr(effective, fact_field) if effective else None)
    for row_field, keys in (
        ("net_mass", {"goods.net_mass", "package.net_weight"}),
        ("gross_mass", {"goods.gross_mass", "package.gross_weight"}),
        ("unit_price", {"goods.unit_price"}),
    ):
        if getattr(row, row_field) == getattr(original_row, row_field):
            projected.supporting_facts = [fact for fact in projected.supporting_facts if fact.key not in keys]
            projected.supporting_facts.extend(fact for fact in (effective.supporting_facts if effective else ()) if fact.key in keys)
    return projected


def _is_excluded_machine_row(
    row: ReviewedGoodsRow,
    *,
    source_line: DeclarationGoodsLine | None,
    effective_source_line: DeclarationGoodsLine | None,
    bundle: DocumentBundle,
) -> bool:
    """Drop a machine row whose sole source was excluded, not a reviewer edit."""

    if source_line is None or effective_source_line is not None:
        return False
    source_row = _reviewed_row(
        source_line,
        observation_ids=_line_observation_ids(bundle, source_line),
    )
    return row == source_row


def is_intentionally_nonprojected_review_value_key(field_key: str) -> bool:
    """Return whether a review value is owned by a non-scalar consumer."""

    if field_key.startswith(("flow.", "line_items[", "classification.", "origin.")):
        return True
    return field_key.startswith("valuation.") and field_key not in {
        "valuation.freight_amount",
        "valuation.insurance_amount",
    }


def _reviewed_row(
    line: DeclarationGoodsLine,
    *,
    observation_ids: tuple[str, ...] = (),
) -> ReviewedGoodsRow:
    unit_price_fact = next(
        (fact for fact in line.supporting_facts if fact.key == "goods.unit_price"),
        None,
    )
    return ReviewedGoodsRow(
        line_id=line.line_id,
        description=_fact_value(line.description),
        quantity=_exact_number(line.quantity),
        unit=_fact_value(line.unit) or None,
        unit_price_unit=_line_supporting_fact_value(line, "goods.unit_price_unit"),
        unit_price=_exact_number(
            unit_price_fact,
            currency=_fact_value(line.currency) or None,
        ),
        unit_price_origin=(unit_price_fact.value_origin if unit_price_fact is not None else FieldValueOrigin.MISSING),
        line_value=_exact_number(line.value, currency=_fact_value(line.currency) or None),
        line_value_origin=(line.value.value_origin if line.value is not None else FieldValueOrigin.MISSING),
        currency=(_fact_value(line.currency) or None),
        origin_country=_fact_value(line.origin_country) or None,
        package_count=_fact_value(line.package_count) or None,
        net_mass=_line_supporting_fact_value(line, "goods.net_mass", "package.net_weight"),
        gross_mass=_line_supporting_fact_value(line, "goods.gross_mass", "package.gross_weight"),
        observation_ids=observation_ids,
    )


def _line_observation_ids(
    bundle: DocumentBundle,
    line: DeclarationGoodsLine,
) -> tuple[str, ...]:
    """Return source observations without relying on candidate array position."""

    if line.observation_ids:
        return tuple(dict.fromkeys(line.observation_ids))

    candidates: tuple[GoodsLineCandidate, ...] = tuple(
        bundle.merged_goods_candidates
        or bundle.invoice_line_extraction.candidates
        or bundle.goods_candidates
    )
    source_candidate_ids = {item for item in line.source_candidate_ids if item}
    direct_matches = [
        candidate
        for candidate in candidates
        if candidate.candidate_id
        and candidate.candidate_id in {*source_candidate_ids, line.line_id}
    ]
    if len(direct_matches) == 1:
        return _candidate_observation_ids(direct_matches[0])

    signature = _line_source_signature(line)
    relinked = [
        candidate
        for candidate in candidates
        if _candidate_source_signature(candidate) == signature
    ]
    if len(relinked) != 1:
        record_goods_source_relink("failure")
        return ()
    record_goods_source_relink("success")
    return _candidate_observation_ids(relinked[0])


def _candidate_observation_ids(candidate: GoodsLineCandidate) -> tuple[str, ...]:
    """Collect candidate and legacy provenance observation identifiers."""

    return tuple(
        dict.fromkeys(
            [
                *candidate.observation_ids,
                *(
                    observation_id
                    for provenance in candidate.provenance
                    for observation_id in provenance.observation_ids
                ),
            ]
        )
    )


def _line_source_signature(line: DeclarationGoodsLine) -> tuple[str, str, str, str]:
    """Build a conservative normalized signature for one canonical goods row."""

    return (
        normalize_conflict_value("goods.description", _fact_value(line.description)).key,
        _exact_signature(_exact_number(line.quantity)),
        _exact_signature(_exact_number(line.value, currency=_fact_value(line.currency) or None)),
        (_fact_value(line.currency) or "").strip().upper(),
    )


def _candidate_source_signature(candidate: GoodsLineCandidate) -> tuple[str, str, str, str]:
    """Build the comparable signature for one extraction candidate."""

    quantity = candidate.exact_quantity
    value = candidate.exact_value
    return (
        normalize_conflict_value("goods.description", candidate.description).key,
        _exact_signature(quantity),
        _exact_signature(value),
        candidate.currency.strip().upper(),
    )


def _exact_signature(number: ExactCustomsNumber | None) -> str:
    """Return a stable exact-number signature without binary-float comparison."""

    if number is None or number.value is None:
        return ""
    return format(number.value.normalize(), "f")


def _project_reviewed_line(
    row: ReviewedGoodsRow,
    original: DeclarationGoodsLine | None,
) -> DeclarationGoodsLine:
    """Build a declaration row from reviewer-owned structured values."""

    currency = row.currency
    supporting = [
        fact
        for fact in (original.supporting_facts if original is not None else ())
        if not (fact.key == "goods.unit_price_unit" and row.unit_price_unit is not None)
        if fact.key
        not in {
            "goods.unit_price",
            "goods.net_mass",
            "package.net_weight",
            "goods.gross_mass",
            "package.gross_weight",
        }
    ]
    if row.unit_price is not None:
        supporting.append(
            _reviewed_fact(
                key="goods.unit_price",
                value=_exact_value(row.unit_price),
                original=None,
                label="Unit price",
            )
        )
    if row.unit_price_unit is not None:
        supporting.append(_reviewed_fact(key="goods.unit_price_unit", value=row.unit_price_unit,
                                        original=None, label="Unit price basis"))
    for row_field, fact_key, label, original_keys in (
        ("net_mass", "goods.net_mass", "Net mass", ("goods.net_mass", "package.net_weight")),
        ("gross_mass", "goods.gross_mass", "Gross mass", ("goods.gross_mass", "package.gross_weight")),
    ):
        value = getattr(row, row_field)
        if value is not None:
            supporting.append(
                _reviewed_fact(
                    key=fact_key,
                    value=value,
                    original=_line_supporting_fact(original, *original_keys),
                    label=label,
                )
            )
    return DeclarationGoodsLine(
        line_id=row.line_id,
        description=_reviewed_fact(
            key="goods.description",
            value=row.description,
            original=original.description if original is not None else None,
            label="Goods description",
        ),
        quantity=(
            _reviewed_fact(
                key="goods.quantity",
                value=_exact_value(row.quantity),
                original=original.quantity if original is not None else None,
                label="Quantity",
            )
            if row.quantity is not None
            else None
        ),
        unit=(
            _reviewed_fact(
                key="goods.unit",
                value=row.unit,
                original=original.unit if original is not None else None,
                label="Unit",
            )
            if row.unit
            else None
        ),
        value=(
            _reviewed_fact(
                key="goods.line_value",
                value=_exact_value(row.line_value),
                original=original.value if original is not None else None,
                label="Line value",
            )
            if row.line_value is not None
            else None
        ),
        currency=(
            _reviewed_fact(
                key="goods.currency",
                value=currency,
                original=original.currency if original is not None else None,
                label="Currency",
            )
            if currency
            else None
        ),
        origin_country=(
            _reviewed_fact(
                key="goods.origin_country",
                value=row.origin_country,
                original=original.origin_country if original is not None else None,
                label="Origin country",
            )
            if row.origin_country
            else None
        ),
        hs_code=original.hs_code if original is not None else None,
        package_count=(
            _reviewed_fact(
                key="goods.package_count",
                value=row.package_count,
                original=original.package_count if original is not None else None,
                label="Package count",
            )
            if row.package_count is not None
            else None
            if "package_count" in row.cleared_fields
            else original.package_count
            if original is not None
            else None
        ),
        supporting_facts=supporting,
        source_candidate_ids=(
            list(original.source_candidate_ids) if original is not None else []
        ),
        observation_ids=list(row.observation_ids),
        source_document_type=(
            original.source_document_type
            if original is not None
            else DocumentType.COMMERCIAL_INVOICE
        ),
        confidence=1.0,
        missing_source_warnings=[],
    )


def _reviewed_fact(
    *,
    key: str,
    value: str | None,
    original: DeclarationFact | None,
    label: str,
) -> DeclarationFact:
    """Return a reviewer-confirmed fact while retaining original source anchors."""

    if original is not None:
        return original.model_copy(
            update={
                "value": value,
                "confidence": 1.0,
                "requires_confirmation": False,
                "value_origin": FieldValueOrigin.REVIEWER,
                "verification_status": FieldVerificationVerdict.CONFIRMED,
                "contradictions": [],
                "missing_source_warnings": [],
                "notes": "Reviewer-confirmed packet snapshot value.",
            },
            deep=True,
        )
    return DeclarationFact(
        key=key,
        category=DeclarationFactCategory.GOODS,
        value=value,
        label=label,
        confidence=1.0,
        material=True,
        requires_confirmation=False,
        value_origin=FieldValueOrigin.REVIEWER,
        verification_status=FieldVerificationVerdict.CONFIRMED,
        notes="Reviewer-entered packet snapshot value; provenance is the review command log.",
    )


def _exact_value(number: ExactCustomsNumber | None) -> str | None:
    """Return the exact decimal token retained by the numeric contract."""

    if number is None:
        return None
    return number.canonical or number.raw_token


def _fact_value(fact: DeclarationFact | None) -> str:
    if fact is None or fact.value is None:
        return ""
    return str(fact.value)


def _line_supporting_fact(
    line: DeclarationGoodsLine | None,
    *keys: str,
) -> DeclarationFact | None:
    """Return one source supporting fact for an exact reviewer row field."""

    if line is None:
        return None
    return next((fact for fact in line.supporting_facts if fact.key in keys), None)


def _line_supporting_fact_value(line: DeclarationGoodsLine, *keys: str) -> str | None:
    """Return a supporting value when the source row contains one."""

    return _fact_value(_line_supporting_fact(line, *keys)) or None


def _exact_number(
    fact: DeclarationFact | None,
    *,
    currency: str | None = None,
) -> ExactCustomsNumber | None:
    value = _fact_value(fact)
    if not value:
        return None
    if currency:
        parsed_money = parse_money_amount(value, default_currency=currency)
        if parsed_money is not None:
            parsed = ExactCustomsNumber.parse(
                format(parsed_money.amount, "f"),
                locale=None,
                currency=parsed_money.currency or currency,
            )
            return parsed.model_copy(update={"raw_token": value})
    try:
        return ExactCustomsNumber.parse(value, locale=None, currency=currency)
    except ValueError:
        return None
