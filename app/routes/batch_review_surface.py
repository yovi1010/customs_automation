"""Projection and command adapter for the packet-review work surface."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import uuid4

from app.components.batch_review_surface import (
    PacketReviewSurface,
    ReviewAllocationCandidate,
    ReviewChargeAllocation,
    ReviewDocument,
    ReviewFact,
    ReviewInvoiceRelationship,
    ReviewRow,
    SourceLink,
)
from customs_assistant.batch.document_intelligence.entity_graph import (
    InvoiceRelationshipDecision,
    approve_candidate_allocation,
    review_invoice_relationship,
)
from customs_assistant.batch.document_intelligence.models import (
    DocumentBundle,
    PriorCustomsOutputField,
)
from customs_assistant.batch.document_intelligence.prior_customs_outputs import (
    build_customs_output_variances,
)
from customs_assistant.batch.document_intelligence.review_commands import (
    PacketReviewCommand,
    PacketReviewCommandLog,
    ReviewCommandType,
    ReviewedGoodsRow,
)
from customs_assistant.batch.document_intelligence.snapshots import (
    ReviewedPacketSnapshot,
    invalidate_for_snapshot_change,
)
from customs_assistant.batch.line_set_integrity import (
    LineSetChangeEvent,
    LineSetChangeType,
    LineSetStage,
    line_set_snapshot_from_reviewed_rows,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from customs_assistant.batch.models import BatchJob
    from customs_assistant.batch.ocr_quality import OcrBoundingBox, OcrLayoutArtifact


def build_packet_review_surface(
    job: BatchJob,
    *,
    artifact_loader: Callable[[str], OcrLayoutArtifact] | None = None,
) -> PacketReviewSurface:
    """Build a bounded UI projection without changing authoritative packet state."""

    ledger = job.packet_snapshot_ledger
    if ledger is None or not ledger.snapshots:
        raise ValueError("Reviewed packet snapshot is not available.")
    snapshot = ledger.current_snapshot
    if snapshot.owner_id != job.owner_id or snapshot.packet_id != job.job_id:
        raise PermissionError("packet snapshot is not accessible")
    bundle = job.document_bundle
    artifacts = _load_document_artifacts(bundle, artifact_loader)
    document_ids = {
        document.filename: document.document_id or document.segment_id or document.filename
        for document in (bundle.documents if bundle else ())
    }
    documents = tuple(
        ReviewDocument(
            document_id=document.document_id or document.segment_id or document.filename,
            title=document.title or document.filename,
            role=_enum_value(document.role),
            extraction_state=("confirmed" if document.reviewer_confirmed else "machine extracted"),
            pages=tuple(sorted(set(document.page_range)))
            or tuple(page for page, _ in _page_text(artifacts.get(document.segment_id or document.filename))),
            page_text=_page_text(artifacts.get(document.segment_id or document.filename)),
        )
        for document in sorted(bundle.documents if bundle else [], key=lambda item: item.segment_id or item.filename)
    )
    facts = list(bundle.declaration_facts.all_facts()) if bundle else []
    goods_fact_ids = {
        id(fact) for line in (bundle.declaration_facts.goods.lines if bundle else []) for fact in line.facts()
    }
    headers = tuple(
        _review_fact(
            fact,
            artifacts=artifacts,
            reviewed_values=snapshot.reviewed_values,
            document_ids=document_ids,
        )
        for fact in sorted(facts, key=lambda item: item.key)
        if id(fact) not in goods_fact_ids
    )
    extracted_rows = {
        line.line_id: ReviewRow(
            line_id=line.line_id,
            values=tuple(
                _review_fact(
                    fact,
                    artifacts=artifacts,
                    reviewed_values=snapshot.reviewed_values,
                    document_ids=document_ids,
                )
                for fact in line.facts()
            ),
            warning="; ".join(item.reason for item in line.missing_source_warnings),
        )
        for line in (bundle.declaration_facts.goods.lines if bundle else [])
    }
    for row in snapshot.reviewed_rows:
        extracted_rows[row.line_id] = _reviewed_row(row, extracted_rows.get(row.line_id))
    rows = tuple(extracted_rows[key] for key in sorted(extracted_rows))
    readiness = job.domain_readiness
    blocker_ids = (
        tuple(
            sorted(
                issue.issue_id
                for issue in (readiness.issues if readiness else ())
                if _enum_value(issue.severity) == "blocking"
            )
        )
        or snapshot.unresolved_blocking_issue_ids
    )
    review_ids = tuple(
        sorted(
            issue.issue_id
            for issue in (readiness.issues if readiness else ())
            if _enum_value(issue.severity) == "review"
        )
    )
    domain_statuses = tuple(
        f"{_enum_value(state.dimension)}: {_enum_value(state.status)}"
        for state in (readiness.dimensions if readiness else ())
    )
    invoice_relationship_link_types = {
        "adjusts_invoice_value",
        "independent_invoice",
        "possible_invoice_representation",
        "represents_same_invoice_transaction",
    }
    reviewed_links = snapshot.reviewed_links
    invoice_relationships = tuple(
        ReviewInvoiceRelationship(
            link_id=item.link_id,
            source_entity_id=item.source_entity_id,
            target_entity_id=item.target_entity_id,
            relationship={
                "adjusts_invoice_value": InvoiceRelationshipDecision.CREDIT_DEBIT_RELATION.value,
                "independent_invoice": InvoiceRelationshipDecision.INDEPENDENT_INVOICE.value,
                "represents_same_invoice_transaction": InvoiceRelationshipDecision.SAME_TRANSACTION.value,
            }.get(item.link_type, item.link_type),
            decision=_enum_value(item.decision),
        )
        for item in reviewed_links
        if item.link_type in invoice_relationship_link_types
    )
    charge_allocations = tuple(
        ReviewChargeAllocation(
            charge_entity_id=result.charge_entity_id,
            field_key=result.field_key,
            source_amount=(
                f"{result.source_amount.canonical or result.source_amount.raw_token} "
                f"{result.source_amount.currency or '[currency missing]'}"
                if result.source_amount is not None
                else "[source amount missing]"
            ),
            candidates=tuple(
                ReviewAllocationCandidate(
                    target_entity_id=allocation.target_entity_id,
                    amount=(
                        f"{allocation.amount.canonical or allocation.amount.raw_token} "
                        f"{allocation.amount.currency or '[currency missing]'}"
                    ),
                )
                for allocation in result.candidate_allocations
            ),
            review_reason=result.review_reason,
        )
        for result in snapshot.reviewed_charge_allocations
        if _enum_value(result.decision) == "needs_review" and result.candidate_allocations
    )
    conflicts: list[str] = []
    if bundle:
        conflicts.extend(
            f"{item.field_key}: {item.suggested_reviewer_action}" for item in bundle.entity_graph.conflicts
        )
    conflicts.extend(f"Link {item.link_id}: {_enum_value(item.decision)}" for item in reviewed_links)
    conflicts.extend(
        f"Allocation {result.charge_entity_id}: needs_review · "
        + ", ".join(
            f"{allocation.target_entity_id}="
            f"{allocation.amount.canonical or allocation.amount.raw_token} "
            f"{allocation.amount.currency or '[currency missing]'}"
            for allocation in result.candidate_allocations
        )
        for result in snapshot.reviewed_charge_allocations
        if _enum_value(result.decision) == "needs_review" and result.candidate_allocations
    )
    log = job.packet_review_command_log
    audit = tuple(
        f"Revision {index}: {_enum_value(command.command_type)} · {command.target_id} · {command.reason}"
        for index, command in enumerate(log.commands if log else (), start=1)
    )
    stale = tuple(sorted({_enum_value(artifact.kind) for artifact in job.derived_snapshot_artifacts if artifact.stale}))
    status = (
        _enum_value(readiness.status)
        if readiness
        else ("blocked" if blocker_ids else "needs_review" if review_ids else "not_checked")
    )
    customs_output_variances = tuple(
        build_customs_output_variances(
            bundle.prior_customs_outputs,
            source_values=_current_source_customs_values(bundle),
            system_values=_current_system_customs_values(job),
        )
        if bundle is not None
        else ()
    )
    return PacketReviewSurface(
        packet_id=job.job_id,
        revision=log.revision if log else snapshot.command_log_position,
        snapshot_id=snapshot.snapshot_id,
        snapshot_sha256=snapshot.content_sha256,
        readiness=status,
        blocker_ids=blocker_ids,
        review_issue_ids=review_ids,
        domain_statuses=domain_statuses,
        documents=documents,
        header_facts=headers,
        rows=rows,
        invoice_relationships=invoice_relationships,
        charge_allocations=charge_allocations,
        customs_output_variances=customs_output_variances,
        conflict_labels=tuple(sorted(conflicts)),
        stale_domains=stale,
        audit_labels=audit,
    )


def _current_source_customs_values(
    bundle: DocumentBundle,
) -> dict[PriorCustomsOutputField, object]:
    """Project current primary-source facts into prior-output comparison fields."""

    values: dict[PriorCustomsOutputField, object] = {}
    source_codes = [
        str(line.hs_code.value)
        for line in bundle.declaration_facts.goods.lines
        if line.hs_code is not None and line.hs_code.value is not None and str(line.hs_code.value).strip()
    ]
    if source_codes:
        values[PriorCustomsOutputField.COMMODITY_CODE] = ", ".join(dict.fromkeys(source_codes))
    goods_value = bundle.declaration_facts.invoice.goods_value
    if goods_value is not None:
        values[PriorCustomsOutputField.TAX_BASE] = str(goods_value.value)
    tax_amount = bundle.declaration_facts.invoice.tax_amount
    if tax_amount is not None:
        values[PriorCustomsOutputField.TAX_AMOUNT] = str(tax_amount.value)
    return values


def _current_system_customs_values(
    job: BatchJob,
) -> dict[PriorCustomsOutputField, object]:
    """Project current system decisions without falling back to prior outputs."""

    values: dict[PriorCustomsOutputField, object] = {}
    codes = [item.taric_code for item in job.items if item.taric_code]
    if codes:
        values[PriorCustomsOutputField.COMMODITY_CODE] = ", ".join(dict.fromkeys(codes))
    rates = [f"{item.duty_rate}%" for item in job.items if item.duty_rate is not None]
    if rates:
        values[PriorCustomsOutputField.DUTY_RATE] = ", ".join(dict.fromkeys(rates))
    worksheet = job.declaration_valuation_worksheet
    if worksheet is not None:
        customs_value = (
            worksheet.total_customs_value_declaration_currency
            if worksheet.total_customs_value_declaration_currency is not None
            else worksheet.total_customs_value_eur
        )
        currency = (
            worksheet.declaration_currency if worksheet.total_customs_value_declaration_currency is not None else "EUR"
        )
        values[PriorCustomsOutputField.TAX_BASE] = f"{customs_value} {currency}"
    return values


def append_packet_review_command(
    job: BatchJob,
    *,
    actor_id: str,
    expected_revision: int,
    command_type: ReviewCommandType,
    target_id: str,
    reason: str,
    after_value: str | None = None,
    description: str | None = None,
    idempotency_key: str | None = None,
) -> bool:
    """Append a command, returning false only for an accepted identical retry."""

    ledger = job.packet_snapshot_ledger
    if ledger is None or not ledger.snapshots:
        raise ValueError("Reviewed packet snapshot is not available.")
    previous = ledger.current_snapshot
    if previous.owner_id != job.owner_id or previous.packet_id != job.job_id:
        raise PermissionError("packet snapshot is not accessible")
    log = job.packet_review_command_log or PacketReviewCommandLog(
        base_artifact_sha256=next(iter(previous.base_artifact_hashes.values()), previous.content_sha256)
    )
    if idempotency_key:
        existing = next((item for item in log.commands if item.idempotency_key == idempotency_key), None)
        if existing is not None:
            same_payload = (
                existing.expected_revision == expected_revision
                and existing.command_type is command_type
                and existing.target_id == target_id
                and existing.reason == reason
                and existing.after_value == after_value
                and (
                    description is None
                    or (existing.goods_row is not None and existing.goods_row.description == description)
                )
            )
            if same_payload:
                return False
            raise ValueError("idempotency key was reused with a different payload")
    row = None
    candidate_allocation = None
    if command_type == ReviewCommandType.APPROVE_ALLOCATION:
        candidate_allocation = next(
            (item for item in previous.reviewed_charge_allocations if item.charge_entity_id == target_id),
            None,
        )
        if candidate_allocation is None:
            raise ValueError("unknown charge allocation")
    if command_type in {
        ReviewCommandType.ADD_GOODS_ROW,
        ReviewCommandType.EDIT_GOODS_ROW,
        ReviewCommandType.REOPEN_GOODS_ROW,
    }:
        prior = next((item for item in previous.reviewed_rows if item.line_id == target_id), None)
        row = (prior or ReviewedGoodsRow(line_id=target_id, description=description or "")).model_copy(
            update={"description": description if description is not None else (prior.description if prior else "")}
        )
    command_id = f"review:{uuid4().hex}"
    command = PacketReviewCommand(
        command_id=command_id,
        idempotency_key=idempotency_key or command_id,
        command_type=command_type,
        actor_id=actor_id,
        occurred_at=datetime.now(UTC),
        expected_revision=expected_revision,
        reason=reason,
        target_id=target_id,
        after_value=after_value,
        goods_row=row,
        observation_ids=(
            row.observation_ids
            if row
            else candidate_allocation.observation_ids
            if candidate_allocation is not None
            else ()
        ),
    )
    updated_log = log.append(command)
    if updated_log is log:
        return False
    if command_type == ReviewCommandType.APPROVE_DOMAIN:
        if target_id not in {"packet", "classification", "origin", "valuation", "duty"}:
            raise ValueError("unknown packet review domain")
        job.packet_review_command_log = updated_log
        if target_id == "packet":
            approved_snapshot = _unchanged_review_successor(
                previous,
                snapshot_id=f"{job.job_id}:revision:{updated_log.revision}",
                revision=previous.revision + 1,
                command_log_position=updated_log.revision,
                actor_id=actor_id,
                created_at=datetime.now(UTC),
            )
            job.packet_snapshot_ledger = ledger.add_snapshot(approved_snapshot).approve(
                snapshot_id=approved_snapshot.snapshot_id,
                expected_sha256=approved_snapshot.content_sha256,
                actor_id=actor_id,
                owner_id=job.owner_id,
                reason=reason,
                approved_at=datetime.now(UTC),
            )
        else:
            next_snapshot = _unchanged_review_successor(
                previous,
                snapshot_id=f"{job.job_id}:revision:{updated_log.revision}",
                revision=previous.revision + 1,
                command_log_position=updated_log.revision,
                actor_id=actor_id,
                created_at=datetime.now(UTC),
            )
            job.packet_snapshot_ledger = ledger.add_snapshot(next_snapshot)
        _refresh_readiness_after_review_commands(job)
        return True
    values = dict(previous.reviewed_values)
    rows = {item.line_id: item for item in previous.reviewed_rows}
    reviewed_links = previous.reviewed_links
    reviewed_charge_allocations = previous.reviewed_charge_allocations
    if command_type == ReviewCommandType.APPROVE_ALLOCATION and candidate_allocation is not None:
        reviewed_charge_allocations = tuple(
            approve_candidate_allocation(
                item,
                entities=previous.reviewed_entities,
                links=previous.reviewed_links,
                reviewer_command_id=command.command_id,
            )
            if item.charge_entity_id == target_id
            else item
            for item in reviewed_charge_allocations
        )
    if command_type == ReviewCommandType.SET_INVOICE_RELATIONSHIP:
        relationship = InvoiceRelationshipDecision(str(after_value))
        if not any(link.link_id == target_id for link in reviewed_links):
            raise ValueError("unknown invoice relationship link")
        reviewed_links = tuple(
            review_invoice_relationship(
                link,
                relationship=relationship,
                reviewer_command_id=command.command_id,
            )
            if link.link_id == target_id
            else link
            for link in reviewed_links
        )
    if command_type == ReviewCommandType.CORRECT_FACT and after_value is not None:
        values[target_id] = after_value
    elif command_type in {
        ReviewCommandType.ADD_GOODS_ROW,
        ReviewCommandType.EDIT_GOODS_ROW,
        ReviewCommandType.REOPEN_GOODS_ROW,
    }:
        if row is not None:
            rows[target_id] = row
    elif command_type == ReviewCommandType.DELETE_GOODS_ROW:
        rows.pop(target_id, None)
    issues = previous.issues
    if command_type in {ReviewCommandType.RESOLVE_ISSUE, ReviewCommandType.DISMISS_ISSUE}:
        issues = tuple(
            item.model_copy(update={"resolved": True}) if item.issue_id == target_id else item for item in issues
        )
    if (
        command_type == ReviewCommandType.APPROVE_ALLOCATION
        and candidate_allocation is not None
        and candidate_allocation.review_reason == "legacy_allocation_requires_revalidation"
        and not any(
            item.decision.value == "needs_review" and item.review_reason == "legacy_allocation_requires_revalidation"
            for item in reviewed_charge_allocations
        )
    ):
        issues = tuple(
            item.model_copy(update={"resolved": True})
            if item.issue_id.startswith("migration:legacy-charge-allocation:")
            else item
            for item in issues
        )
    reviewed_rows = tuple(sorted(rows.values(), key=lambda item: item.line_id))
    current = ReviewedPacketSnapshot.build(
        snapshot_id=f"{job.job_id}:revision:{len(ledger.snapshots)}",
        packet_id=job.job_id,
        owner_id=job.owner_id,
        revision=len(ledger.snapshots),
        base_artifact_hashes=previous.base_artifact_hashes,
        command_log_position=updated_log.revision,
        reviewed_values=values,
        reviewed_rows=reviewed_rows,
        line_set_snapshot=line_set_snapshot_from_reviewed_rows(reviewed_rows),
        reviewed_entities=previous.reviewed_entities,
        reviewed_links=reviewed_links,
        reviewed_charge_allocations=reviewed_charge_allocations,
        reviewed_conflicts=previous.reviewed_conflicts,
        reviewed_conflict_field_keys=previous.reviewed_conflict_field_keys,
        reviewed_document_roles=previous.reviewed_document_roles,
        reviewed_missing_information=previous.reviewed_missing_information,
        issues=issues,
        schema_versions=previous.schema_versions,
        actor_id=actor_id,
        created_at=datetime.now(UTC),
    )
    invalidation = invalidate_for_snapshot_change(previous, current, tuple(job.derived_snapshot_artifacts))
    job.packet_review_command_log = updated_log
    job.packet_snapshot_ledger = ledger.add_snapshot(current)
    job.derived_snapshot_artifacts = [*invalidation.stale_artifacts, *invalidation.reusable_artifacts]
    derivation_event = _line_set_derivation_event(command, previous)
    if derivation_event is not None and all(
        existing.event_id != derivation_event.event_id for existing in job.line_set_change_events
    ):
        job.line_set_change_events.append(derivation_event)
    _refresh_readiness_after_review_commands(job)
    return True


def _line_set_derivation_event(
    command: PacketReviewCommand,
    previous: ReviewedPacketSnapshot,
) -> LineSetChangeEvent | None:
    """Translate attributable row add/drop commands into line-set audit events."""

    previous_ids = {row.line_id for row in previous.reviewed_rows}
    if command.command_type is ReviewCommandType.ADD_GOODS_ROW and command.target_id not in previous_ids:
        return LineSetChangeEvent(
            event_id=f"line-set:{command.command_id}",
            change_type=LineSetChangeType.RECOVERY,
            from_stage=LineSetStage.EXTRACTION,
            to_stage=LineSetStage.REVIEW,
            result_line_ids=(command.target_id,),
            actor_id=command.actor_id,
            reason=command.reason,
            occurred_at=command.occurred_at,
        )
    if command.command_type is ReviewCommandType.REOPEN_GOODS_ROW and command.target_id not in previous_ids:
        return LineSetChangeEvent(
            event_id=f"line-set:{command.command_id}",
            change_type=LineSetChangeType.RECOVERY,
            from_stage=LineSetStage.EXTRACTION,
            to_stage=LineSetStage.REVIEW,
            result_line_ids=(command.target_id,),
            actor_id=command.actor_id,
            reason=command.reason,
            occurred_at=command.occurred_at,
        )
    if command.command_type is ReviewCommandType.DELETE_GOODS_ROW and command.target_id in previous_ids:
        return LineSetChangeEvent(
            event_id=f"line-set:{command.command_id}",
            change_type=LineSetChangeType.DROP,
            from_stage=LineSetStage.EXTRACTION,
            to_stage=LineSetStage.REVIEW,
            source_line_ids=(command.target_id,),
            actor_id=command.actor_id,
            reason=command.reason,
            occurred_at=command.occurred_at,
        )
    return None


def _unchanged_review_successor(
    previous: ReviewedPacketSnapshot,
    *,
    snapshot_id: str,
    revision: int,
    command_log_position: int,
    actor_id: str,
    created_at: datetime,
) -> ReviewedPacketSnapshot:
    """Copy typed reviewed content into the next approval-only revision."""

    return ReviewedPacketSnapshot.build(
        snapshot_id=snapshot_id,
        packet_id=previous.packet_id,
        owner_id=previous.owner_id,
        revision=revision,
        base_artifact_hashes=dict(previous.base_artifact_hashes),
        command_log_position=command_log_position,
        reviewed_values=dict(previous.reviewed_values),
        reviewed_rows=previous.reviewed_rows,
        line_set_snapshot=previous.line_set_snapshot,
        reviewed_entities=previous.reviewed_entities,
        reviewed_links=previous.reviewed_links,
        reviewed_charge_allocations=previous.reviewed_charge_allocations,
        reviewed_conflicts=previous.reviewed_conflicts,
        reviewed_conflict_field_keys=previous.reviewed_conflict_field_keys,
        reviewed_document_roles=previous.reviewed_document_roles,
        reviewed_missing_information=previous.reviewed_missing_information,
        issues=previous.issues,
        schema_versions=dict(previous.schema_versions),
        actor_id=actor_id,
        created_at=created_at,
    )


def _refresh_readiness_after_review_commands(job: BatchJob) -> None:
    """Keep a current fail-closed aggregate after review changes or approvals."""

    from customs_assistant.batch.domain_readiness import (
        DomainReadinessState,
        ReadinessDimension,
        ReadinessStatus,
        build_readiness_aggregate,
    )

    ledger = job.packet_snapshot_ledger
    log = job.packet_review_command_log
    if ledger is None or not ledger.snapshots:
        return
    snapshot = ledger.current_snapshot
    commands = list(log.commands if log else ())
    latest_command = commands[-1] if commands else None
    last_mutation = max(
        (
            index
            for index, command in enumerate(commands)
            if command.command_type is not ReviewCommandType.APPROVE_DOMAIN
        ),
        default=-1,
    )
    dimension_by_target = {
        "classification": (ReadinessDimension.CLASSIFICATION,),
        "origin": (ReadinessDimension.ORIGIN,),
        "valuation": (ReadinessDimension.VALUATION,),
        "duty": (ReadinessDimension.DUTY,),
        "packet": (ReadinessDimension.PACKET_COMPLETENESS, ReadinessDimension.REVIEW),
    }
    states_by_dimension: dict[ReadinessDimension, DomainReadinessState] = {}
    prior = job.domain_readiness
    if (
        latest_command is not None
        and latest_command.command_type is ReviewCommandType.APPROVE_DOMAIN
        and prior is not None
    ):
        states_by_dimension.update(
            {
                state.dimension: state.model_copy(
                    update={
                        "input_snapshot_id": snapshot.snapshot_id,
                        "input_snapshot_sha256": snapshot.content_sha256,
                    }
                )
                for state in prior.dimensions
            }
        )
    approved: dict[ReadinessDimension, PacketReviewCommand] = {}
    for command in commands[last_mutation + 1 :]:
        if command.command_type is not ReviewCommandType.APPROVE_DOMAIN:
            continue
        for dimension in dimension_by_target.get(command.target_id, ()):
            approved[dimension] = command
    states_by_dimension.update(
        {
            dimension: DomainReadinessState(
                dimension=dimension,
                status=ReadinessStatus.READY,
                check_version=f"packet_review_command:{command.command_id}",
                input_snapshot_id=snapshot.snapshot_id,
                input_snapshot_sha256=snapshot.content_sha256,
            )
            for dimension, command in approved.items()
        }
    )
    job.domain_readiness = build_readiness_aggregate(
        packet_id=job.job_id,
        snapshot_id=snapshot.snapshot_id,
        snapshot_sha256=snapshot.content_sha256,
        states=states_by_dimension.values(),
    )


def _review_fact(
    fact: object,
    *,
    artifacts: dict[str, OcrLayoutArtifact],
    reviewed_values: dict[str, str],
    document_ids: dict[str, str],
) -> ReviewFact:
    anchors = getattr(fact, "anchors", ())
    sources = tuple(
        _source_link(
            fact,
            anchor,
            artifacts.get(anchor.source_document),
            document_id=(
                getattr(anchor, "source_document_id", "")
                or document_ids.get(anchor.source_document, anchor.source_document)
            ),
        )
        for anchor in anchors
        if anchor.source_document
    )
    ambiguous = bool(
        getattr(fact, "requires_confirmation", False)
        or getattr(fact, "contradictions", ())
        or getattr(fact, "missing_source_warnings", ())
    )
    return ReviewFact(
        field_key=fact.key,
        label=fact.label or fact.key.replace("_", " ").title(),
        value=reviewed_values.get(fact.key, str(fact.value) if fact.value is not None else ""),
        confidence=fact.confidence,
        sources=sources,
        state="ambiguous" if ambiguous else "confirmed" if sources else "missing",
        value_origin=_enum_value(getattr(fact, "value_origin", "printed")),
    )


def _reviewed_row(row: ReviewedGoodsRow, extracted: ReviewRow | None) -> ReviewRow:
    source_by_key = {fact.field_key: fact.sources for fact in extracted.values} if extracted else {}
    values = (
        ReviewFact(
            field_key="goods.description",
            label="Description",
            value=row.description,
            sources=source_by_key.get("goods.description", ()),
            state="confirmed" if row.observation_ids else "ambiguous",
            value_origin="reviewer",
        ),
    )
    return ReviewRow(
        line_id=row.line_id, values=values, warning=extracted.warning if extracted else "Reviewer-added row"
    )


def _enum_value(value: object) -> str:
    return str(getattr(value, "value", value))


def _load_document_artifacts(
    bundle: object,
    loader: Callable[[str], OcrLayoutArtifact] | None,
) -> dict[str, OcrLayoutArtifact]:
    if bundle is None or loader is None:
        return {}
    loaded: dict[str, OcrLayoutArtifact] = {}
    for document in bundle.documents:
        key = document.segment_id or document.filename
        for artifact_id in document.source_artifact_ids:
            try:
                artifact = loader(artifact_id)
            except (OSError, ValueError):
                continue
            loaded[key] = artifact
            loaded[document.filename] = artifact
            if document.segment_id:
                loaded[document.segment_id] = artifact
            break
    return loaded


def _page_text(artifact: OcrLayoutArtifact | None) -> tuple[tuple[int, str], ...]:
    if artifact is None:
        return ()
    return tuple(
        (
            page.page_number,
            "\n".join(block.text for block in page.blocks if block.text).strip() or artifact.normalized_text,
        )
        for page in sorted(artifact.pages, key=lambda item: item.page_number)
    )


def _source_link(
    fact: object,
    anchor: object,
    artifact: OcrLayoutArtifact | None,
    *,
    document_id: str,
) -> SourceLink:
    span = None
    polygon = None
    table_id = getattr(anchor, "table_id", None)
    if artifact is not None:
        needle = (anchor.excerpt or str(fact.value or "")).strip()
        start = artifact.normalized_text.casefold().find(needle.casefold()) if needle else -1
        if start >= 0:
            span = (start, start + len(needle))
        page = next(
            (item for item in artifact.pages if item.page_number == (anchor.page_number or 1)),
            None,
        )
        if page is not None:
            bbox, inferred_table = _matching_bbox(page, needle)
            polygon = _normalized_polygon(bbox, page.width, page.height)
            table_id = table_id or inferred_table
    return SourceLink(
        document_id=document_id,
        page_number=anchor.page_number,
        field_key=fact.key,
        excerpt=anchor.excerpt,
        character_span=span,
        polygon=polygon,
        table_id=table_id,
    )


def _matching_bbox(page: object, needle: str) -> tuple[OcrBoundingBox | None, str | None]:
    folded = needle.casefold()
    for table in page.tables:
        for cell in table.cells:
            cell_text = cell.text.casefold().strip()
            if folded and cell_text and (folded in cell_text or cell_text in folded):
                return cell.bbox, table.table_id
    for block in page.blocks:
        block_text = block.text.casefold().strip()
        if folded and block_text and (folded in block_text or block_text in folded):
            return block.bbox, None
    return None, None


def _normalized_polygon(
    bbox: OcrBoundingBox | None,
    width: float,
    height: float,
) -> tuple[tuple[float, float], ...] | None:
    if bbox is None or width <= 0 or height <= 0:
        return None
    x0, x1 = sorted((max(0.0, bbox.x0), min(width, bbox.x1)))
    y0, y1 = sorted((max(0.0, bbox.y0), min(height, bbox.y1)))
    if x1 <= x0 or y1 <= y0:
        return None
    return (
        (x0 / width, y0 / height),
        (x1 / width, y0 / height),
        (x1 / width, y1 / height),
        (x0 / width, y1 / height),
    )
