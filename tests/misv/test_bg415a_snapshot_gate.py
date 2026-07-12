import hashlib
import json
from datetime import UTC, datetime

import pytest

from customs_assistant.batch.document_intelligence.models import DocumentBundle
from customs_assistant.batch.document_intelligence.review_commands import (
    PacketReviewCommand,
    PacketReviewCommandLog,
    ReviewCommandType,
)
from customs_assistant.batch.document_intelligence.snapshots import PacketSnapshotLedger
from customs_assistant.batch.domain_dossiers import build_snapshot_bound_domain_dossiers
from customs_assistant.misv.bg415a.export_service import _build_bg415a_draft_export
from customs_assistant.misv.bg415a.snapshot_export import (
    Bg415AFieldSourceMap,
    Bg415ASnapshotExportStore,
    DraftDeclarationSnapshot,
    DutyResultBinding,
    EvidenceIndex,
    SnapshotReadinessBinding,
    _declaration_field,
    _emitted_xml_values,
    build_bg415a_field_source_map,
    build_xml_lineage_manifest,
    export_approved_bg415a_snapshot,
)
from tests.misv.test_bg415a_export_service import _load_fixture, _synthetic_context, _synthetic_lines
from tests.test_snapshot_bound_domain_dossiers import _snapshot

NOW = datetime(2026, 7, 12, tzinfo=UTC)


def _command_log() -> PacketReviewCommandLog:
    command_log = PacketReviewCommandLog(base_artifact_sha256="a" * 64)
    command_log = command_log.append(
        PacketReviewCommand(
            command_id="approve-link",
            idempotency_key="approve-link",
            command_type=ReviewCommandType.APPROVE_LINK,
            actor_id="reviewer",
            occurred_at=NOW,
            expected_revision=0,
            reason="accepted product evidence link",
            target_id="link-product",
            observation_ids=("obs-product",),
        )
    )
    for revision, domain in enumerate(("classification", "origin", "valuation", "duty"), start=1):
        command_log = command_log.append(
            PacketReviewCommand(
                command_id=f"approve-{domain}",
                idempotency_key=f"approve-{domain}",
                command_type=ReviewCommandType.APPROVE_DOMAIN,
                actor_id="reviewer",
                occurred_at=NOW,
                expected_revision=revision,
                reason=f"accepted {domain} result",
                target_id=domain,
            )
        )
    rendered = _build_bg415a_draft_export(
        batch_id="packet-1",
        lines=_synthetic_lines(),
        metadata_profile_data=_load_fixture("synthetic_metadata.json"),
        mapping_context=_synthetic_context(),
        acknowledge_review=True,
        generated_at=NOW,
    )
    assert rendered.xml_bytes
    targets = [
        _declaration_field(path, line_id=None)
        for path in _emitted_xml_values(rendered.xml_bytes)
        if "/GOODITEM[" not in path
    ]
    targets.extend(line.line_id for line in _synthetic_lines())
    for target in targets:
        revision = command_log.revision
        command_log = command_log.append(
            PacketReviewCommand(
                command_id=f"accept-field-{revision}",
                idempotency_key=f"accept-field-{revision}",
                command_type=ReviewCommandType.CORRECT_FACT,
                actor_id="reviewer",
                occurred_at=NOW,
                expected_revision=revision,
                reason="accepted exact declaration field",
                target_id=target,
                after_value="reviewed",
            )
        )
    return command_log


def _reviewed_packet():
    command_log = _command_log()
    source = _snapshot()
    from customs_assistant.batch.document_intelligence.snapshots import ReviewedPacketSnapshot

    return ReviewedPacketSnapshot.build(
        snapshot_id=source.snapshot_id,
        packet_id=source.packet_id,
        owner_id=source.owner_id,
        revision=source.revision,
        base_artifact_hashes=dict(source.base_artifact_hashes),
        command_log_position=command_log.revision,
        reviewed_values=dict(source.reviewed_values),
        reviewed_links=tuple(
            link.model_copy(update={"reviewer_command_id": "approve-link"}) for link in source.reviewed_links
        ),
        actor_id=source.actor_id,
        created_at=source.created_at,
    )


def _duty_binding(packet) -> DutyResultBinding:
    payload = {"line_id": "line-1", "duty_amount": "0.00", "currency": "EUR"}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return DutyResultBinding(
        result_id=f"duty:{digest}",
        payload=payload,
        input_snapshot_id=packet.snapshot_id,
        input_snapshot_sha256=packet.content_sha256,
        accepted_by="reviewer",
        acceptance_command_id="approve-duty",
    )


@pytest.mark.parametrize(
    "changes",
    (
        {"accepted_by": "forged-reviewer"},
        {"acceptance_command_id": "approve-origin"},
        {"result_id": "duty:caller-chosen"},
    ),
)
def test_duty_binding_requires_exact_attributable_canonical_acceptance(changes):
    command_log = _command_log()
    packet = _reviewed_packet()
    ledger = (
        PacketSnapshotLedger.empty(packet_id="packet-1", owner_id="owner-1")
        .add_snapshot(packet)
        .approve(
            snapshot_id=packet.snapshot_id,
            expected_sha256=packet.content_sha256,
            actor_id="reviewer",
            owner_id="owner-1",
            reason="checked",
            approved_at=NOW,
        )
    )
    dossiers = build_snapshot_bound_domain_dossiers(
        snapshot=packet, bundle=DocumentBundle(bundle_id="packet-1"), line_ids=["line-1"]
    )
    binding = _duty_binding(packet).model_copy(update=changes)
    with pytest.raises(ValueError, match="duty result acceptance"):
        EvidenceIndex.from_review_state(
            ledger=ledger,
            command_log=command_log,
            dossiers=dossiers,
            duty_result_binding=binding,
        )


def _draft(**changes: object) -> DraftDeclarationSnapshot:
    command_log = _command_log()
    packet = _reviewed_packet()
    ledger = PacketSnapshotLedger.empty(packet_id="packet-1", owner_id="owner-1").add_snapshot(packet)
    ledger = ledger.approve(
        snapshot_id=packet.snapshot_id,
        expected_sha256=packet.content_sha256,
        actor_id="reviewer",
        owner_id="owner-1",
        reason="checked",
        approved_at=NOW,
    )
    dossiers = build_snapshot_bound_domain_dossiers(
        snapshot=packet, bundle=DocumentBundle(bundle_id="packet-1"), line_ids=["line-1"]
    )
    evidence = EvidenceIndex.from_review_state(
        ledger=ledger,
        command_log=command_log,
        dossiers=dossiers,
        duty_result_binding=_duty_binding(packet),
    )
    lines = tuple(_synthetic_lines())
    metadata = _load_fixture("synthetic_metadata.json")
    context = _synthetic_context()
    rendered = _build_bg415a_draft_export(
        batch_id="packet-1",
        lines=lines,
        metadata_profile_data=metadata,
        mapping_context=context,
        acknowledge_review=True,
        generated_at=NOW,
    )
    assert rendered.xml_bytes
    values = dict(
        snapshot_id="declaration-1",
        packet_id="packet-1",
        owner_id="owner-1",
        tenant_id="tenant-1",
        packet_snapshot_id=packet.snapshot_id,
        packet_snapshot_sha256=packet.content_sha256,
        normalized_lines=lines,
        metadata_profile_data=metadata,
        mapping_context=context,
        domain_readiness=tuple(
            SnapshotReadinessBinding(
                dimension=dimension,
                status="ready",
                check_version="v1",
                input_snapshot_id=packet.snapshot_id,
                input_snapshot_sha256=packet.content_sha256,
            )
            for dimension in ("classification", "origin", "valuation", "duty")
        ),
        required_domains=("classification", "origin", "valuation", "duty"),
        evidence_index=evidence,
        lineage=build_xml_lineage_manifest(
            rendered.xml_bytes,
            evidence_index=evidence,
            field_source_map=build_bg415a_field_source_map(
                rendered.xml_bytes,
                evidence_index=evidence,
                line_ids=tuple(line.line_id for line in lines),
            ),
        ),
        code_list_versions={"taric": "2026-07"},
        rule_versions={"mapping": "v2"},
    )
    values.update(changes)
    return DraftDeclarationSnapshot.build(**values)


def _current_ledger(draft: DraftDeclarationSnapshot) -> PacketSnapshotLedger:
    packet = _reviewed_packet()
    assert packet.snapshot_id == draft.packet_snapshot_id
    assert packet.content_sha256 == draft.packet_snapshot_sha256
    return (
        PacketSnapshotLedger.empty(packet_id="packet-1", owner_id="owner-1")
        .add_snapshot(packet)
        .approve(
            snapshot_id=packet.snapshot_id,
            expected_sha256=packet.content_sha256,
            actor_id="reviewer",
            owner_id="owner-1",
            reason="checked",
            approved_at=NOW,
        )
    )


def _approval_inputs(draft: DraftDeclarationSnapshot) -> dict[str, object]:
    ledger = _current_ledger(draft)
    packet = ledger.current_snapshot
    return {
        "ledger": ledger,
        "command_log": _command_log(),
        "dossiers": build_snapshot_bound_domain_dossiers(
            snapshot=packet,
            bundle=DocumentBundle(bundle_id=packet.packet_id),
            line_ids=["line-1"],
        ),
        "duty_result_binding": _duty_binding(packet),
    }


def test_unapproved_query_ack_and_wrong_owner_fail_closed(tmp_path):
    store = Bg415ASnapshotExportStore(tmp_path / "audit.sqlite")
    draft = _draft()
    store.save_snapshot(draft)
    blocked = export_approved_bg415a_snapshot(
        store=store,
        snapshot_id=draft.snapshot_id,
        owner_id=draft.owner_id,
        tenant_id=draft.tenant_id,
        actor_id="reviewer",
        acknowledgement_id="query-yes",
        current_ledger=_current_ledger(draft),
    )
    assert blocked.xml_bytes is None
    with pytest.raises(PermissionError):
        store.get_snapshot(draft.snapshot_id, owner_id="other", tenant_id=draft.tenant_id)


@pytest.mark.parametrize("changes", [{"superseded": True}, {"declarable": False}, {"domain_readiness": ()}])
def test_superseded_non_declarable_and_stale_domain_cannot_be_approved(tmp_path, changes):
    store = Bg415ASnapshotExportStore(tmp_path / "audit.sqlite")
    draft = _draft(**changes)
    store.save_snapshot(draft)
    with pytest.raises(ValueError, match="not approvable"):
        store.approve(draft, **_approval_inputs(draft), actor_id="reviewer", reason="checked", approved_at=NOW)


def test_changed_hash_is_rejected():
    payload = _draft().model_dump()
    payload["content_sha256"] = "b" * 64
    with pytest.raises(ValueError, match="hash"):
        DraftDeclarationSnapshot.model_validate(payload)


def test_snapshot_mappings_are_deeply_immutable():
    draft = _draft()
    with pytest.raises(TypeError, match="immutable"):
        draft.metadata_profile_data["message"] = {}


def test_unrelated_command_cannot_source_a_header_field():
    draft = _draft()
    first_header = next(item for item in draft.lineage if item.line_id is None)
    source_map = Bg415AFieldSourceMap(
        fields=tuple(
            item.model_copy(update={"reviewer_command_ids": ("approve-duty",)})
            if item.xml_path == first_header.xml_path
            else item
            for item in build_bg415a_field_source_map(
                _build_bg415a_draft_export(
                    batch_id="packet-1",
                    lines=draft.normalized_lines,
                    metadata_profile_data=draft.metadata_profile_data,
                    mapping_context=draft.mapping_context,
                    acknowledge_review=True,
                    generated_at=NOW,
                ).xml_bytes,
                evidence_index=draft.evidence_index,
                line_ids=tuple(line.line_id for line in draft.normalized_lines),
            ).fields
        )
    )
    rendered = _build_bg415a_draft_export(
        batch_id="packet-1",
        lines=draft.normalized_lines,
        metadata_profile_data=draft.metadata_profile_data,
        mapping_context=draft.mapping_context,
        acknowledge_review=True,
        generated_at=NOW,
    )
    with pytest.raises(ValueError, match="header reviewer command does not match"):
        build_xml_lineage_manifest(rendered.xml_bytes, evidence_index=draft.evidence_index, field_source_map=source_map)


def test_distinct_headers_and_multiple_lines_have_distinct_exact_sources():
    draft = _draft()
    headers = [item for item in draft.lineage if item.line_id is None]
    assert len({item.declaration_field for item in headers}) == len(headers)
    assert {item.line_id for item in draft.lineage if item.line_id is not None} == {
        line.line_id for line in draft.normalized_lines
    }
    assert all(item.reviewer_command_ids for item in headers)


def test_new_packet_revision_invalidates_declaration_approval(tmp_path):
    store = Bg415ASnapshotExportStore(tmp_path / "audit.sqlite")
    draft = _draft()
    ledger = _current_ledger(draft)
    store.save_snapshot(draft)
    store.approve(draft, **_approval_inputs(draft), actor_id="reviewer", reason="checked", approved_at=NOW)
    store.record_acknowledgement(snapshot=draft, actor_id="reviewer", acknowledgement_id="ack")
    prior = ledger.current_snapshot
    newer = prior.model_copy(update={"snapshot_id": "snap-2", "revision": 1, "content_sha256": "0" * 64})
    from customs_assistant.batch.document_intelligence.snapshots import ReviewedPacketSnapshot

    newer = ReviewedPacketSnapshot.build(
        snapshot_id="snap-2",
        packet_id=prior.packet_id,
        owner_id=prior.owner_id,
        revision=1,
        base_artifact_hashes=dict(prior.base_artifact_hashes),
        command_log_position=0,
        reviewed_values=dict(prior.reviewed_values),
        reviewed_links=prior.reviewed_links,
        actor_id="reviewer",
        created_at=NOW,
    )
    stale_ledger = ledger.add_snapshot(newer)
    result = export_approved_bg415a_snapshot(
        store=store,
        snapshot_id=draft.snapshot_id,
        owner_id=draft.owner_id,
        tenant_id=draft.tenant_id,
        actor_id="reviewer",
        acknowledgement_id="ack",
        current_ledger=stale_ledger,
    )
    assert result.xml_bytes is None
    assert any("stale" in error.lower() or "superseded" in error.lower() for error in result.errors)


def test_ready_state_bound_to_old_snapshot_is_stale():
    draft = _draft()
    stale = tuple(
        item.model_copy(update={"input_snapshot_sha256": "b" * 64}) if item.dimension == "classification" else item
        for item in draft.domain_readiness
    )
    changed = DraftDeclarationSnapshot.build(
        **draft.model_dump(exclude={"content_sha256", "domain_readiness"}),
        domain_readiness=stale,
    )
    assert any("classification" in error for error in changed.gate_errors())


def test_replacement_approval_supersedes_prior_declaration(tmp_path):
    store = Bg415ASnapshotExportStore(tmp_path / "audit.sqlite")
    first = _draft()
    second = DraftDeclarationSnapshot.build(
        **first.model_dump(exclude={"content_sha256", "snapshot_id"}),
        snapshot_id="declaration-2",
    )
    store.save_snapshot(first)
    store.save_snapshot(second)
    store.approve(first, **_approval_inputs(first), actor_id="reviewer", reason="first", approved_at=NOW)
    store.approve(second, **_approval_inputs(second), actor_id="reviewer", reason="replacement", approved_at=NOW)
    assert store.active_approval(first) is None
    assert store.active_approval(second) is not None
