"""Domain initialization for immutable packet-review state."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from customs_assistant.batch.document_intelligence.conflicts import normalize_conflict_value
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactCategory,
    DeclarationGoodsLine,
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
    ReviewFieldCorrection,
    project_review_corrections,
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
from customs_assistant.observability.document_ai import record_goods_source_relink

if TYPE_CHECKING:
    from customs_assistant.batch.document_intelligence.models import (
        GoodsLineCandidate,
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

    effective = bundle.model_copy(deep=True)
    raw_values = {
        fact.key: _fact_value(fact)
        for fact in bundle.declaration_facts.all_facts()
        if fact.value is not None
    }
    corrections = [
        ReviewFieldCorrection(
            field_key=field_key,
            corrected_value=value,
            reviewer_id=snapshot.actor_id,
            source_document=bundle.primary_goods_document or "",
            correction_id=f"snapshot:{snapshot.snapshot_id}:{field_key}",
        )
        for field_key, value in snapshot.reviewed_values.items()
        if raw_values.get(field_key) != str(value)
    ]
    if corrections:
        effective = project_review_corrections(effective, corrections)

    original_lines = {
        line.line_id: line for line in bundle.declaration_facts.goods.lines
    }
    effective.declaration_facts.goods.lines = [
        _project_reviewed_line(row, original_lines.get(row.line_id))
        for row in snapshot.reviewed_rows
    ]
    active_conflict_fields = set(snapshot.reviewed_conflict_field_keys)
    effective.conflicts = [
        conflict
        for conflict in effective.conflicts
        if conflict.field_key in active_conflict_fields
    ]
    effective.entity_graph = effective.entity_graph.model_copy(
        update={"conflicts": tuple(snapshot.reviewed_conflicts)},
        deep=True,
    )
    return effective


def _reviewed_row(
    line: DeclarationGoodsLine,
    *,
    observation_ids: tuple[str, ...] = (),
) -> ReviewedGoodsRow:
    return ReviewedGoodsRow(
        line_id=line.line_id,
        description=_fact_value(line.description),
        quantity=_exact_number(line.quantity),
        unit=_fact_value(line.unit) or None,
        unit_price=_exact_number(
            next(
                (fact for fact in line.supporting_facts if fact.key == "goods.unit_price"),
                None,
            ),
            currency=_fact_value(line.currency) or None,
        ),
        line_value=_exact_number(line.value, currency=_fact_value(line.currency) or None),
        currency=(_fact_value(line.currency) or None),
        origin_country=_fact_value(line.origin_country) or None,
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
        if fact.key != "goods.unit_price"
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
        package_count=original.package_count if original is not None else None,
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
