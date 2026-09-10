from datetime import UTC, datetime

import pytest

from app.routes.batch_review_surface import append_packet_review_command
from customs_assistant.batch.document_intelligence.entity_graph import (
    ChargeAllocationResult,
    EntityConflict,
    EntityGraphLink,
    GraphEntity,
    GraphEntityType,
    LinkDecision,
    allocate_charge,
)
from customs_assistant.batch.document_intelligence.review_commands import (
    ReviewCommandType,
    ReviewedGoodsRow,
)
from customs_assistant.batch.document_intelligence.review_questions import ReviewImpactDomain
from customs_assistant.batch.document_intelligence.snapshots import (
    DerivedArtifact,
    DerivedArtifactKind,
    PacketSnapshotLedger,
    ReviewedDocumentRole,
    ReviewedPacketSnapshot,
    SnapshotIssue,
    compute_invalidation,
    invalidate_for_snapshot_change,
)
from customs_assistant.batch.models import BatchJob, JobStatus
from customs_assistant.core.observations import ExactCustomsNumber

HASH = "a" * 64


def _artifact(kind: DerivedArtifactKind) -> DerivedArtifact:
    return DerivedArtifact(
        artifact_id=f"artifact-{kind.value}",
        kind=kind,
        input_snapshot_id="snapshot-1",
        input_snapshot_sha256=HASH,
        dependency_sha256=HASH,
        algorithm_version="v1",
    )


def _allocation(
    charge_id: str = "charge-1",
    target_id: str = "invoice-1",
    amount: str = "100.00",
) -> ChargeAllocationResult:
    exact = ExactCustomsNumber.parse(amount, locale="en-US", currency="EUR")
    return allocate_charge(
        charge_id,
        exact,
        [target_id],
        field_key="valuation.insurance",
        observation_ids=(f"obs-{charge_id}",),
    )


def _link(*, link_id: str = "link-1", usable_for: tuple[str, ...]) -> EntityGraphLink:
    return EntityGraphLink(
        link_id=link_id,
        source_entity_id="support-1",
        target_entity_id="invoice-1",
        link_type="supports_invoice",
        observation_ids=(f"obs-{link_id}",),
        confidence="1",
        decision=LinkDecision.APPROVED,
        usable_for=usable_for,
    )


def _snapshot(
    revision: int,
    *,
    links: tuple[EntityGraphLink, ...] = (),
    allocations: tuple[ChargeAllocationResult, ...] = (),
    conflicts: tuple[EntityConflict, ...] = (),
    entities: tuple[GraphEntity, ...] = (),
    document_roles: tuple[ReviewedDocumentRole, ...] = (),
    missing_information: tuple[str, ...] = (),
    issues: tuple[SnapshotIssue, ...] = (),
) -> ReviewedPacketSnapshot:
    return ReviewedPacketSnapshot.build(
        snapshot_id=f"snapshot-{revision}",
        packet_id="packet-1",
        owner_id="tenant-1",
        revision=revision,
        base_artifact_hashes={"ocr": HASH},
        command_log_position=revision,
        reviewed_values={},
        reviewed_entities=entities,
        reviewed_links=links,
        reviewed_charge_allocations=allocations,
        reviewed_conflicts=conflicts,
        reviewed_document_roles=document_roles,
        reviewed_missing_information=missing_information,
        issues=issues,
        actor_id="reviewer",
        created_at=datetime(2026, 7, 16, tzinfo=UTC),
    )


def test_description_change_invalidates_classification_mapping_and_xml() -> None:
    result = compute_invalidation({"goods.description"}, tuple(_artifact(kind) for kind in DerivedArtifactKind))
    assert {item.kind for item in result.stale_artifacts} >= {
        DerivedArtifactKind.DECLARATION_LINES,
        DerivedArtifactKind.CLASSIFICATION,
        DerivedArtifactKind.TARIC_NTM,
        DerivedArtifactKind.READINESS,
        DerivedArtifactKind.XML,
    }


def test_origin_evidence_change_invalidates_origin_preferences_duty_and_xml() -> None:
    result = compute_invalidation({"origin.evidence"}, tuple(_artifact(kind) for kind in DerivedArtifactKind))
    assert {item.kind for item in result.stale_artifacts} >= {
        DerivedArtifactKind.ORIGIN,
        DerivedArtifactKind.DUTY,
        DerivedArtifactKind.XML,
    }


def test_valuation_change_invalidates_valuation_duty_and_xml() -> None:
    result = compute_invalidation({"valuation.freight"}, tuple(_artifact(kind) for kind in DerivedArtifactKind))
    assert {item.kind for item in result.stale_artifacts} >= {
        DerivedArtifactKind.VALUATION,
        DerivedArtifactKind.DUTY,
        DerivedArtifactKind.XML,
    }


def test_regulatory_context_change_invalidates_taric_duty_and_readiness() -> None:
    result = compute_invalidation(
        {"regulatory.effective_date"},
        tuple(_artifact(kind) for kind in DerivedArtifactKind),
    )
    assert {item.kind for item in result.stale_artifacts} == {
        DerivedArtifactKind.TARIC_NTM,
        DerivedArtifactKind.DUTY,
        DerivedArtifactKind.READINESS,
        DerivedArtifactKind.XML,
    }


def test_permitted_warning_override_is_append_only_and_invalidates_downstream() -> None:
    """A documented warning acknowledgement must stale readiness and XML."""

    snapshot = _snapshot(
        0,
        issues=(SnapshotIssue(issue_id="review-warning", severity="warning"),),
    )
    job = BatchJob(
        job_id="packet-1",
        owner_id="tenant-1",
        packet_snapshot_ledger=PacketSnapshotLedger.empty(
            packet_id="packet-1",
            owner_id="tenant-1",
        ).add_snapshot(snapshot),
        derived_snapshot_artifacts=[
            _artifact(DerivedArtifactKind.READINESS),
            _artifact(DerivedArtifactKind.XML),
            _artifact(DerivedArtifactKind.CLASSIFICATION),
        ],
    )

    assert append_packet_review_command(
        job,
        actor_id="reviewer-7",
        expected_revision=0,
        command_type=ReviewCommandType.RESOLVE_ISSUE,
        target_id="review-warning",
        field_key="invoice.total_amount",
        reason="Reviewed exact source total and accepted the documented variance",
        before_value="unresolved",
        after_value="acknowledged",
        observation_ids=("obs-total-1",),
        invalidated_domains=(ReviewImpactDomain.READINESS, ReviewImpactDomain.XML),
    )

    assert job.packet_review_command_log is not None
    command = job.packet_review_command_log.commands[0]
    assert command.actor_id == "reviewer-7"
    assert command.expected_revision == 0
    assert command.affected_ids == ("review-warning", "invoice.total_amount")
    assert command.observation_ids == ("obs-total-1",)
    assert command.invalidated_domains == (
        ReviewImpactDomain.READINESS,
        ReviewImpactDomain.XML,
    )
    assert job.packet_snapshot_ledger is not None
    assert job.packet_snapshot_ledger.current_snapshot.issues[0].resolved is True
    by_kind = {item.kind: item for item in job.derived_snapshot_artifacts}
    assert by_kind[DerivedArtifactKind.READINESS].stale is True
    assert by_kind[DerivedArtifactKind.XML].stale is True
    assert by_kind[DerivedArtifactKind.CLASSIFICATION].stale is False


def test_material_blocker_cannot_be_overridden() -> None:
    """Hard snapshot blockers require evidence correction, never acknowledgement."""

    snapshot = _snapshot(
        0,
        issues=(SnapshotIssue(issue_id="hard-blocker", severity="blocking"),),
    )
    job = BatchJob(
        job_id="packet-1",
        owner_id="tenant-1",
        packet_snapshot_ledger=PacketSnapshotLedger.empty(
            packet_id="packet-1",
            owner_id="tenant-1",
        ).add_snapshot(snapshot),
    )

    with pytest.raises(ValueError, match="material blocking issues cannot be overridden"):
        append_packet_review_command(
            job,
            actor_id="reviewer-7",
            expected_revision=0,
            command_type=ReviewCommandType.RESOLVE_ISSUE,
            target_id="hard-blocker",
            field_key="goods.line_items",
            reason="Unsafe acknowledgement attempt",
            observation_ids=("obs-row-1",),
            invalidated_domains=(ReviewImpactDomain.READINESS,),
        )

    assert job.packet_review_command_log is None
    assert job.packet_snapshot_ledger is not None
    assert job.packet_snapshot_ledger.current_snapshot.issues[0].resolved is False

def test_reviewer_note_does_not_invalidate_domain_results() -> None:
    result = compute_invalidation({"review.note"}, tuple(_artifact(kind) for kind in DerivedArtifactKind))
    assert result.stale_artifacts == ()


@pytest.mark.parametrize(
    ("field_key", "expected"),
    [
        ("invoice.goods_value", {"valuation", "duty", "readiness", "xml"}),
        ("invoice.total_amount", {"valuation", "duty", "readiness", "xml"}),
        ("currency.transaction_currency", {"valuation", "duty", "readiness", "xml"}),
        ("incoterm.code", {"valuation", "duty", "readiness", "xml"}),
        ("country.origin_country", {"origin", "taric_ntm", "duty", "readiness", "xml"}),
    ],
)
def test_review_schema_keys_invalidate_all_dependent_artifacts(field_key: str, expected: set[str]) -> None:
    result = compute_invalidation({field_key}, tuple(_artifact(kind) for kind in DerivedArtifactKind))

    assert {artifact.kind.value for artifact in result.stale_artifacts} == expected


def test_stale_artifacts_are_not_returned_as_current() -> None:
    stale = _artifact(DerivedArtifactKind.CLASSIFICATION).model_copy(update={"stale": True})
    assert stale.is_current(snapshot_id="snapshot-1", snapshot_sha256=HASH) is False


def test_vertical_description_correction_never_exposes_old_results_as_current() -> None:
    def snapshot(revision: int, description: str) -> ReviewedPacketSnapshot:
        return ReviewedPacketSnapshot.build(
            snapshot_id=f"snapshot-{revision}",
            packet_id="packet-1",
            owner_id="tenant-1",
            revision=revision,
            base_artifact_hashes={"ocr": HASH},
            command_log_position=revision,
            reviewed_values={},
            reviewed_rows=(ReviewedGoodsRow(line_id="line-1", description=description),),
            actor_id="reviewer",
            created_at=datetime(2026, 7, 11, tzinfo=UTC),
        )

    artifacts = tuple(_artifact(kind) for kind in DerivedArtifactKind)
    result = invalidate_for_snapshot_change(snapshot(0, "plastic sheet"), snapshot(1, "woven plastic sack"), artifacts)
    stale_kinds = {item.kind for item in result.stale_artifacts}
    assert DerivedArtifactKind.CLASSIFICATION in stale_kinds
    assert DerivedArtifactKind.XML in stale_kinds
    assert DerivedArtifactKind.ORIGIN not in stale_kinds
    assert DerivedArtifactKind.VALUATION not in stale_kinds


def test_restore_failed_draft_inputs_preserves_source_code_and_gross_mass() -> None:
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="snapshot-restore-1",
        packet_id="packet-restore-1",
        owner_id="owner-1",
        revision=0,
        base_artifact_hashes={"ocr": HASH},
        command_log_position=0,
        reviewed_values={"classification.line-1.document_hs_code": "39012090"},
        reviewed_rows=(
            ReviewedGoodsRow(
                line_id="line-1",
                description="HDPE pipe",
                currency="EUR",
                gross_mass="23.923,00 KGS",
            ),
        ),
        actor_id="reviewer",
        created_at=datetime(2026, 9, 10, tzinfo=UTC),
    )
    job = BatchJob(
        job_id="packet-restore-1",
        owner_id="owner-1",
        status=JobStatus.AWAITING_REVIEW,
        packet_snapshot_ledger=PacketSnapshotLedger(
            packet_id="packet-restore-1",
            owner_id="owner-1",
            snapshots=(snapshot,),
        ),
        error="candidate rows disappeared",
    )

    job.restore_failed_draft_inputs()

    assert len(job.items) == 1
    assert job.items[0].gross_mass == "23.923,00 KGS"
    assert job.items[0].taric_code == "39012090"


def test_vertical_origin_correction_makes_prior_taric_ntm_artifact_stale() -> None:
    def snapshot(revision: int, origin_country: str) -> ReviewedPacketSnapshot:
        return ReviewedPacketSnapshot.build(
            snapshot_id=f"snapshot-{revision}",
            packet_id="packet-1",
            owner_id="tenant-1",
            revision=revision,
            base_artifact_hashes={"ocr": HASH},
            command_log_position=revision,
            reviewed_values={"country.origin_country": origin_country},
            actor_id="reviewer",
            created_at=datetime(2026, 7, 12, tzinfo=UTC),
        )

    result = invalidate_for_snapshot_change(
        snapshot(0, "TR"),
        snapshot(1, "CN"),
        tuple(_artifact(kind) for kind in DerivedArtifactKind),
    )

    stale = {item.kind: item for item in result.stale_artifacts}
    assert DerivedArtifactKind.TARIC_NTM in stale
    assert stale[DerivedArtifactKind.TARIC_NTM].is_current(snapshot_id="snapshot-1", snapshot_sha256=HASH) is False


def test_reviewed_row_origin_correction_makes_prior_taric_ntm_artifact_stale() -> None:
    def snapshot(revision: int, origin_country: str) -> ReviewedPacketSnapshot:
        return ReviewedPacketSnapshot.build(
            snapshot_id=f"snapshot-row-{revision}",
            packet_id="packet-1",
            owner_id="tenant-1",
            revision=revision,
            base_artifact_hashes={"ocr": HASH},
            command_log_position=revision,
            reviewed_values={},
            reviewed_rows=(
                ReviewedGoodsRow(
                    line_id="source-line-1",
                    description="Polyethylene granules",
                    origin_country=origin_country,
                ),
            ),
            actor_id="reviewer",
            created_at=datetime(2026, 7, 12, tzinfo=UTC),
        )

    result = invalidate_for_snapshot_change(
        snapshot(0, "TR"),
        snapshot(1, "CN"),
        tuple(_artifact(kind) for kind in DerivedArtifactKind),
    )

    assert DerivedArtifactKind.TARIC_NTM in {artifact.kind for artifact in result.stale_artifacts}


def test_empty_reviewed_allocations_preserve_historical_v1_snapshot_hash() -> None:
    snapshot = _snapshot(0)

    assert snapshot.content_sha256 == "75bdb71398c11d8368054bbe9a452d991eeea0b4d80d2eaf45a922603ae51eac"
    historical_payload = snapshot.model_dump(mode="json")
    historical_payload.pop("reviewed_entities")
    historical_payload.pop("reviewed_charge_allocations")
    historical_payload.pop("reviewed_conflicts")
    historical_payload.pop("reviewed_conflict_field_keys")
    historical_payload.pop("reviewed_document_roles")
    historical_payload.pop("reviewed_missing_information")
    restored = ReviewedPacketSnapshot.model_validate(historical_payload)
    assert restored.reviewed_entities == ()
    assert restored.reviewed_charge_allocations == ()
    assert restored.reviewed_conflicts == ()
    assert restored.reviewed_conflict_field_keys == ()
    assert restored.reviewed_document_roles == ()
    assert restored.reviewed_missing_information == ()
    assert restored.content_sha256 == snapshot.content_sha256


@pytest.mark.parametrize("changed_projection", ["document_roles", "missing_information"])
def test_reviewed_document_projection_changes_hash_and_invalidates_all_artifacts(
    changed_projection: str,
) -> None:
    before = _snapshot(0)
    kwargs = (
        {
            "document_roles": (
                ReviewedDocumentRole(
                    document_id="document-1",
                    document_type="certificate_of_origin",
                ),
            )
        }
        if changed_projection == "document_roles"
        else {"missing_information": ("invoice.incoterm",)}
    )
    after = _snapshot(1, **kwargs)

    result = invalidate_for_snapshot_change(
        before,
        after,
        tuple(_artifact(kind) for kind in DerivedArtifactKind),
    )

    assert before.content_sha256 != after.content_sha256
    assert {item.kind for item in result.stale_artifacts} == set(DerivedArtifactKind)


def test_reviewed_allocations_are_sorted_and_change_snapshot_hash() -> None:
    first = _snapshot(
        0,
        allocations=(_allocation("charge-2"), _allocation("charge-1")),
    )
    reordered = _snapshot(
        0,
        allocations=(_allocation("charge-1"), _allocation("charge-2")),
    )
    changed = _snapshot(
        0,
        allocations=(_allocation("charge-1", target_id="line-2"), _allocation("charge-2")),
    )

    assert [item.charge_entity_id for item in first.reviewed_charge_allocations] == [
        "charge-1",
        "charge-2",
    ]
    assert first.schema_version == "reviewed_packet_snapshot.v2"
    assert first.content_sha256 == reordered.content_sha256
    assert first.content_sha256 != changed.content_sha256


def test_allocation_change_invalidates_only_valuation_dependants() -> None:
    result = invalidate_for_snapshot_change(
        _snapshot(0, allocations=(_allocation(target_id="invoice-1"),)),
        _snapshot(1, allocations=(_allocation(target_id="line-1"),)),
        tuple(_artifact(kind) for kind in DerivedArtifactKind),
    )

    assert result.changed_field_keys == ("allocation.graph",)
    assert {artifact.kind for artifact in result.stale_artifacts} == {
        DerivedArtifactKind.VALUATION,
        DerivedArtifactKind.DUTY,
        DerivedArtifactKind.READINESS,
        DerivedArtifactKind.XML,
    }


def test_reviewed_conflicts_are_sorted_hashed_and_invalidate_derived_artifacts() -> None:
    first_conflict = EntityConflict(
        conflict_id="conflict-1",
        field_key="valuation.currency",
        entity_ids=("invoice-1", "invoice-2"),
        values=("EUR", "USD"),
        observation_ids=("obs-eur", "obs-usd"),
        suggested_reviewer_action="Confirm currency.",
    )
    second_conflict = EntityConflict(
        conflict_id="conflict-2",
        field_key="origin.country",
        entity_ids=("invoice-1", "invoice-2"),
        values=("DE", "TR"),
        observation_ids=("obs-de", "obs-tr"),
        suggested_reviewer_action="Confirm origin.",
    )
    first = _snapshot(0, conflicts=(second_conflict, first_conflict))
    reordered = _snapshot(0, conflicts=(first_conflict, second_conflict))
    resolved = _snapshot(
        1,
        conflicts=(
            first_conflict.model_copy(
                update={
                    "resolved": True,
                    "selected_value": "EUR",
                    "reviewer_command_id": "command-resolve-currency",
                }
            ),
            second_conflict,
        ),
    )

    assert first.schema_version == "reviewed_packet_snapshot.v2"
    assert tuple(item.conflict_id for item in first.reviewed_conflicts) == (
        "conflict-1",
        "conflict-2",
    )
    assert first.content_sha256 == reordered.content_sha256
    assert first.content_sha256 != resolved.content_sha256

    invalidation = invalidate_for_snapshot_change(
        first,
        resolved,
        tuple(_artifact(kind) for kind in DerivedArtifactKind),
    )
    assert invalidation.changed_field_keys == ("conflict.graph",)
    assert {artifact.kind for artifact in invalidation.stale_artifacts} == set(DerivedArtifactKind)


def test_reviewed_entity_change_is_hashed_and_invalidates_all_domains() -> None:
    original = GraphEntity(
        entity_id="doc-1",
        entity_type=GraphEntityType.DOCUMENT,
        source_document_id="source-1",
    )
    changed = original.model_copy(update={"source_document_id": "source-2"})
    first = _snapshot(0, entities=(original,))
    second = _snapshot(1, entities=(changed,))

    assert first.content_sha256 != second.content_sha256
    invalidation = invalidate_for_snapshot_change(
        first,
        second,
        tuple(_artifact(kind) for kind in DerivedArtifactKind),
    )
    assert invalidation.changed_field_keys == ("entity.graph",)
    assert {artifact.kind for artifact in invalidation.stale_artifacts} == set(DerivedArtifactKind)


@pytest.mark.parametrize(
    ("usable_for", "expected"),
    [
        (
            ("classification",),
            {"classification", "taric_ntm", "duty", "readiness", "xml"},
        ),
        (
            ("origin",),
            {"origin", "taric_ntm", "duty", "readiness", "xml"},
        ),
        (
            ("valuation",),
            {"valuation", "duty", "readiness", "xml"},
        ),
        (
            ("transport",),
            {"declaration_lines", "valuation", "duty", "readiness", "xml"},
        ),
    ],
)
def test_link_change_invalidates_only_declared_evidence_domains(
    usable_for: tuple[str, ...], expected: set[str]
) -> None:
    result = invalidate_for_snapshot_change(
        _snapshot(0),
        _snapshot(1, links=(_link(usable_for=usable_for),)),
        tuple(_artifact(kind) for kind in DerivedArtifactKind),
    )

    assert result.changed_field_keys == (f"link.{usable_for[0]}",)
    assert {artifact.kind.value for artifact in result.stale_artifacts} == expected


@pytest.mark.parametrize("usable_for", [(), ("future_domain",)])
def test_untyped_or_unknown_link_change_fails_closed(
    usable_for: tuple[str, ...],
) -> None:
    result = invalidate_for_snapshot_change(
        _snapshot(0),
        _snapshot(1, links=(_link(usable_for=usable_for),)),
        tuple(_artifact(kind) for kind in DerivedArtifactKind),
    )

    assert result.changed_field_keys == ("link.legacy",)
    assert {artifact.kind for artifact in result.stale_artifacts} == set(DerivedArtifactKind)
