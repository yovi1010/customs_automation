"""Domain initialization for immutable packet-review state."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from customs_assistant.batch.document_intelligence.review_commands import (
    PacketReviewCommandLog,
    ReviewedGoodsRow,
)
from customs_assistant.batch.document_intelligence.snapshots import (
    PacketSnapshotLedger,
    ReviewedDocumentRole,
    ReviewedOcrDraftProjection,
    ReviewedPacketSnapshot,
    SnapshotIssue,
)
from customs_assistant.batch.line_set_integrity import line_set_snapshot_from_reviewed_rows
from customs_assistant.core.money import parse_money_amount
from customs_assistant.core.observations import ExactCustomsNumber

if TYPE_CHECKING:
    from customs_assistant.batch.document_intelligence.models import (
        DeclarationFact,
        DeclarationGoodsLine,
        DocumentBundle,
    )
    from customs_assistant.batch.document_intelligence.validation import (
        DocumentValidationReport,
    )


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
        else tuple(_reviewed_row(line) for line in bundle.declaration_facts.goods.lines)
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


def _reviewed_row(line: DeclarationGoodsLine) -> ReviewedGoodsRow:
    return ReviewedGoodsRow(
        line_id=line.line_id,
        description=_fact_value(line.description),
        quantity=_exact_number(line.quantity),
        unit=_fact_value(line.unit) or None,
        line_value=_exact_number(line.value, currency=_fact_value(line.currency) or None),
        currency=(_fact_value(line.currency) or None),
        origin_country=_fact_value(line.origin_country) or None,
    )


def _fact_value(fact: DeclarationFact | None) -> str:
    if fact is None or fact.value is None:
        return ""
    return str(fact.value)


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
