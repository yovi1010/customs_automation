from customs_assistant.misv.bg415a.snapshot_export import Bg415ASnapshotExportStore, export_approved_bg415a_snapshot
from tests.misv.test_bg415a_snapshot_gate import NOW, _approval_inputs, _current_ledger, _draft


def test_restart_retains_exact_approval_acknowledgement_and_attempt(tmp_path):
    path = tmp_path / "audit.sqlite"
    store = Bg415ASnapshotExportStore(path)
    draft = _draft()
    store.save_snapshot(draft)
    ledger = _current_ledger(draft)
    approval = store.approve(
        draft,
        **_approval_inputs(draft),
        actor_id="reviewer",
        reason="declaration checked",
        approved_at=NOW,
    )
    assert approval.snapshot_sha256 == draft.content_sha256
    store.record_acknowledgement(snapshot=draft, actor_id="reviewer", acknowledgement_id="ack-1")
    first = export_approved_bg415a_snapshot(
        store=store,
        snapshot_id=draft.snapshot_id,
        owner_id=draft.owner_id,
        tenant_id=draft.tenant_id,
        actor_id="reviewer",
        acknowledgement_id="ack-1",
        current_ledger=ledger,
    )
    restarted = Bg415ASnapshotExportStore(path)
    second = export_approved_bg415a_snapshot(
        store=restarted,
        snapshot_id=draft.snapshot_id,
        owner_id=draft.owner_id,
        tenant_id=draft.tenant_id,
        actor_id="reviewer",
        acknowledgement_id="ack-1",
        current_ledger=ledger,
    )
    assert first.xml_sha256 == second.xml_sha256
    assert (
        restarted.export_attempts(draft.snapshot_id, owner_id=draft.owner_id, tenant_id=draft.tenant_id)[-1].can_submit
        is False
    )


def test_attempt_history_is_not_available_unscoped_or_cross_tenant(tmp_path):
    store = Bg415ASnapshotExportStore(tmp_path / "audit.sqlite")
    draft = _draft()
    store.save_snapshot(draft)
    assert store.export_attempts(draft.snapshot_id, owner_id="other", tenant_id=draft.tenant_id) == ()
