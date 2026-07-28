"""Packet-level OCR confirmation regressions for BWF-003."""

from __future__ import annotations

import json
import os

import pytest
from fasthtml.core import to_xml
from starlette.testclient import TestClient

os.environ.setdefault("CUSTOMS_USE_MOCK_LLM", "true")
os.environ.setdefault("OPENAI_API_KEY", "test-key")

import app.main as app_main
from app.db.batch_files import BatchFileRepository
from customs_assistant.batch.document_intelligence import (
    DocumentRole,
    DocumentTriageGroup,
    DocumentTriageResult,
    DocumentType,
)
from customs_assistant.batch.models import UploadedInvoice
from customs_assistant.batch.processor import BatchProcessor
from customs_assistant.batch.sse_events import (
    OcrExecutionStatus,
    OcrFileExecutionState,
)
from tests.test_batch_approved_stage_resume import _approved_job
from tests.test_batch_ocr_review_draft_active_path import _bound_file


def _row(
    file_id: int,
    filename: str,
    *,
    primary: bool = False,
    checksum: str | None = None,
) -> dict[str, object]:
    """Return one synthetic uploaded-file record."""

    return {
        "id": file_id,
        "filename": filename,
        "is_primary": primary,
        "checksum_sha256": checksum or f"hash-{file_id}",
        "evidence_id": f"evidence-{file_id}",
    }


def _triage(
    filename: str,
    document_type: DocumentType,
    role: DocumentRole,
    *,
    confidence: float = 0.98,
    needs_review: bool = False,
    disagreement: tuple[str, ...] = (),
) -> DocumentTriageResult:
    """Return a review-ready synthetic triage result."""

    return DocumentTriageResult(
        filename=filename,
        groups=[
            DocumentTriageGroup(
                filename=filename,
                document_type=document_type,
                role=role,
                confidence=confidence,
                needs_human_review=needs_review,
                candidate_margin=0.4,
                triage_disagreement_scope=list(disagreement),
            )
        ],
    )


@pytest.fixture(autouse=True)
def _packet_caches(monkeypatch: pytest.MonkeyPatch) -> None:
    """Isolate global OCR caches used by the route-level packet planner."""

    monkeypatch.setattr(app_main, "_triage_cache", {})
    monkeypatch.setattr(app_main, "_document_bundle_cache", {})
    monkeypatch.setattr(app_main, "_ocr_execution_state", {})
    monkeypatch.setattr(
        app_main,
        "_safe_supporting_document_for_batch_confirmation",
        lambda row: not bool(row.get("is_primary")),
    )


def _clean_files() -> list[dict[str, object]]:
    """Return a clean invoice, packing, and CMR packet."""

    files = [
        _row(1, "invoice.pdf", primary=True),
        _row(2, "packing.pdf"),
        _row(3, "cmr.pdf"),
    ]
    app_main._triage_cache.update(
        {
            1: _triage(
                "invoice.pdf",
                DocumentType.COMMERCIAL_INVOICE,
                DocumentRole.PRIMARY_GOODS_INVOICE,
            ),
            2: _triage(
                "packing.pdf",
                DocumentType.PACKING_LIST,
                DocumentRole.SUPPORTING_PACKING,
            ),
            3: _triage(
                "cmr.pdf",
                DocumentType.CMR,
                DocumentRole.SUPPORTING_TRANSPORT,
            ),
        }
    )
    return files


def test_clean_packet_uses_one_confirmation_and_stable_document_order() -> None:
    """A clean three-document packet is eligible without individual clicks."""

    plan = app_main._packet_confirmation_plan(_clean_files(), {})

    assert plan.can_confirm_packet is True
    assert plan.safe_file_ids == (1, 2, 3)
    assert plan.manual_review_file_ids == ()


def test_confirmation_audit_fields_bind_request_key_without_ocr_text() -> None:
    """The underlying confirmation commands carry IDs/key, never source text."""

    files = _clean_files()
    plan = app_main._packet_confirmation_plan(files, {})
    state: dict[int, dict[str, object]] = {}

    app_main._apply_packet_confirmation(state, plan)

    assert list(state) == [1, 2, 3]
    assert all(
        fields["field_document_review_confirmation_mode"] == "packet"
        and fields["field_packet_confirmation_request_key"] == plan.request_key
        for fields in state.values()
    )
    assert "INVOICE" not in str(state)


def test_document_hash_change_invalidates_packet_confirmation_request() -> None:
    """A changed source hash receives a new request key before persistence."""

    files = _clean_files()
    prior = app_main._packet_confirmation_plan(files, {})
    files[1]["checksum_sha256"] = "changed-hash"
    current = app_main._packet_confirmation_plan(files, {})

    assert current.request_key != prior.request_key


def test_low_quality_primary_requires_the_full_review_workspace() -> None:
    """The compact path never hides a weak primary invoice."""

    files = _clean_files()
    app_main._triage_cache[1] = _triage(
        "invoice.pdf",
        DocumentType.COMMERCIAL_INVOICE,
        DocumentRole.PRIMARY_GOODS_INVOICE,
        confidence=0.1,
    )

    plan = app_main._packet_confirmation_plan(files, {})

    assert plan.can_confirm_packet is False
    assert plan.manual_review_file_ids == (1,)


def test_multiple_primary_candidates_require_full_review() -> None:
    """An unresolved primary choice cannot enter the compact path."""

    files = _clean_files()
    files[1]["is_primary"] = True

    plan = app_main._packet_confirmation_plan(files, {})

    assert plan.can_confirm_packet is False
    assert set(plan.manual_review_file_ids) == {1, 2}


def test_material_triage_role_disagreement_requires_full_review() -> None:
    """Material deterministic/LLM disagreement remains reviewer-visible."""

    files = _clean_files()
    app_main._triage_cache[1] = _triage(
        "invoice.pdf",
        DocumentType.COMMERCIAL_INVOICE,
        DocumentRole.PRIMARY_GOODS_INVOICE,
        disagreement=("role",),
    )

    plan = app_main._packet_confirmation_plan(files, {})

    assert plan.can_confirm_packet is False
    assert plan.manual_review_file_ids == (1,)


def test_failed_atr_remains_unconfirmed_but_does_not_hide_safe_packet_action() -> None:
    """Failed support OCR stays a warning while safe documents can be confirmed."""

    files = [*_clean_files(), _row(4, "atr.pdf")]
    app_main._ocr_execution_state[4] = OcrFileExecutionState(
        file_id=4,
        status=OcrExecutionStatus.FAILED,
        error_category="provider_unavailable",
    )

    plan = app_main._packet_confirmation_plan(files, {})
    state: dict[int, dict[str, object]] = {
        4: {"field_document_review_confirmed": "true"}
    }
    app_main._apply_packet_confirmation(state, plan)

    assert plan.can_confirm_packet is True
    assert plan.failed_or_unusable_file_ids == (4,)
    assert state[4] == {}
    assert "origin" in plan.warning_domains


def test_failed_primary_invoice_requires_manual_review() -> None:
    """A failed primary source cannot be treated like optional support evidence."""

    files = _clean_files()
    app_main._ocr_execution_state[1] = OcrFileExecutionState(
        file_id=1,
        status=OcrExecutionStatus.FAILED,
        error_category="provider_unavailable",
    )

    plan = app_main._packet_confirmation_plan(files, {})

    assert plan.can_confirm_packet is False
    assert plan.manual_review_file_ids == (1,)


def test_no_primary_packet_requires_the_full_review_workspace() -> None:
    """Supporting documents alone can never make a packet confirmation-ready."""

    files = _clean_files()
    files[0]["is_primary"] = False

    plan = app_main._packet_confirmation_plan(files, {})

    assert plan.primary_file_id is None
    assert plan.can_confirm_packet is False


def test_material_invoice_edit_requires_full_review() -> None:
    """A packet confirmation cannot silently accept an invoice-row edit."""

    plan = app_main._packet_confirmation_plan(
        _clean_files(),
        {1: {"field_goods_candidate_1": "Corrected synthetic description"}},
    )

    assert plan.can_confirm_packet is False
    assert plan.manual_review_file_ids == (1,)


def test_duplicate_apply_is_logically_idempotent() -> None:
    """Repeating the same packet confirmation does not add another command."""

    plan = app_main._packet_confirmation_plan(_clean_files(), {})
    state: dict[int, dict[str, object]] = {}
    app_main._apply_packet_confirmation(state, plan)
    first = {file_id: dict(fields) for file_id, fields in state.items()}

    app_main._apply_packet_confirmation(state, plan)

    assert state == first


def test_duplicate_request_remains_idempotent_after_review_revisions_advance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A browser retry reuses its prior key when immutable source hashes match."""

    files = _clean_files()
    revisions = {1: 1, 2: 1, 3: 1}
    monkeypatch.setattr(
        app_main,
        "_bound_review_draft_revision_from_row",
        lambda row: revisions[int(row["id"])],
    )
    original = app_main._packet_confirmation_plan(files, {})
    state: dict[int, dict[str, object]] = {}
    app_main._apply_packet_confirmation(state, original)
    revisions.update({1: 2, 2: 2, 3: 2})
    current = app_main._packet_confirmation_plan(files, state)

    assert current.request_key != original.request_key
    assert app_main._is_current_packet_confirmation_replay(
        state,
        current,
        original.request_key,
    )


def test_duplicate_request_replays_after_real_bound_draft_persistence(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A persisted OCR draft revision does not turn a browser retry stale."""

    repository, _artifact_store, _draft_store, _artifact, row = _bound_file(
        tmp_path,
        monkeypatch,
    )
    file_id = int(row["id"])
    app_main._triage_cache[file_id] = _triage(
        "invoice.pdf",
        DocumentType.COMMERCIAL_INVOICE,
        DocumentRole.PRIMARY_GOODS_INVOICE,
    )
    original = app_main._packet_confirmation_plan([row], {})
    state: dict[int, dict[str, object]] = {}
    app_main._apply_packet_confirmation(state, original)
    app_main._persist_review_state("owner-a", [row], state)
    persisted = repository.get_for_owner("owner-a", file_id)
    assert persisted is not None
    persisted_state = app_main._stored_review_state([persisted])
    current = app_main._packet_confirmation_plan([persisted], persisted_state)

    assert current.request_key != original.request_key
    assert app_main._is_current_packet_confirmation_replay(
        persisted_state,
        current,
        original.request_key,
    )


def test_packet_confirmation_source_change_cannot_replay_old_request() -> None:
    """A retry key is invalid once any immutable document source has changed."""

    files = _clean_files()
    original = app_main._packet_confirmation_plan(files, {})
    state: dict[int, dict[str, object]] = {}
    app_main._apply_packet_confirmation(state, original)
    files[0]["checksum_sha256"] = "changed-after-confirmation"
    current = app_main._packet_confirmation_plan(files, state)

    assert not app_main._is_current_packet_confirmation_replay(
        state,
        current,
        original.request_key,
    )


def test_new_supporting_ocr_failure_cannot_replay_old_confirmation() -> None:
    """Changed eligibility forces a fresh confirmation that clears old support state."""

    files = _clean_files()
    original = app_main._packet_confirmation_plan(files, {})
    state: dict[int, dict[str, object]] = {}
    app_main._apply_packet_confirmation(state, original)
    app_main._ocr_execution_state[3] = OcrFileExecutionState(
        file_id=3,
        status=OcrExecutionStatus.FAILED,
        error_category="provider_unavailable",
    )
    current = app_main._packet_confirmation_plan(files, state)

    assert current.source_key != original.source_key
    assert not app_main._is_current_packet_confirmation_replay(
        state,
        current,
        original.request_key,
    )
    app_main._apply_packet_confirmation(state, current)
    assert state[3] == {}


def test_bulk_file_update_is_atomic_when_one_target_is_out_of_scope(
    tmp_path,
) -> None:
    """A failed packet-confirm persistence cannot expose a partial file update."""

    repository = BatchFileRepository(tmp_path / "packet-confirmation.sqlite")
    first = repository.insert(
        filename="invoice.pdf",
        content=b"invoice",
        is_primary=True,
        session_id="owner-1",
        tenant_id="default",
    )
    second = repository.insert(
        filename="packing.pdf",
        content=b"packing",
        is_primary=False,
        session_id="owner-1",
        tenant_id="default",
    )

    assert repository.update_many_for_owner(
        "owner-1",
        {
            int(first["id"]): {"review_state_json": '{"confirmed":true}'},
            int(second["id"]) + 1000: {"review_state_json": '{"confirmed":true}'},
        },
    ) is False

    stored = repository.list_for_owner("owner-1")
    assert [row["review_state_json"] for row in stored] == [None, None]


def test_draft_cas_failure_rolls_back_packet_confirmation_file_state(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A draft-write failure cannot leave a visible document confirmation behind."""

    repository, _artifact_store, draft_store, _artifact, row = _bound_file(
        tmp_path,
        monkeypatch,
    )
    file_id = int(row["id"])
    state = {
        file_id: {
            "field_document_review_confirmed": "true",
            "field_packet_confirmation_request_key": "request-key",
        }
    }

    def fail_save_many(*_args: object, **_kwargs: object) -> tuple[object, ...]:
        raise RuntimeError("synthetic draft CAS failure")

    monkeypatch.setattr(draft_store, "save_many", fail_save_many)

    with pytest.raises(RuntimeError, match="synthetic draft CAS failure"):
        app_main._persist_review_state("owner-a", [row], state)

    stored = repository.get_for_owner("owner-a", file_id)
    assert stored is not None
    assert stored["review_state_json"] == ""
    assert stored["ocr_review_draft_ref_json"] == ""


def test_failed_supporting_document_confirmation_clear_is_durable(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A new OCR failure cannot revive an earlier persisted confirmation."""

    repository, _artifact_store, _draft_store, _artifact, row = _bound_file(
        tmp_path,
        monkeypatch,
    )
    file_id = int(row["id"])
    initial_state = {
        file_id: {
            "field_document_review_confirmed": "true",
            "field_packet_confirmation_request_key": "old-request",
        }
    }
    app_main._persist_review_state("owner-a", [row], initial_state)
    persisted = repository.get_for_owner("owner-a", file_id)
    assert persisted is not None

    state = app_main._stored_review_state([persisted])
    failed_plan = app_main._PacketConfirmationPlan(
        request_key="new-request",
        source_key="source-after-failure",
        safe_file_ids=(),
        manual_review_file_ids=(),
        failed_or_unusable_file_ids=(file_id,),
        primary_file_id=None,
        role_counts=(),
        goods_row_count=0,
        warning_domains=("origin",),
        draft_revisions=(),
    )
    app_main._apply_packet_confirmation(state, failed_plan)
    assert state[file_id] == {}

    app_main._persist_review_state("owner-a", [persisted], state)
    refreshed = repository.get_for_owner("owner-a", file_id)
    assert refreshed is not None
    assert app_main._stored_review_state([refreshed]) == {}


def test_plan_exposes_exact_current_draft_revision_binding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The packet key changes when a bound review draft revision changes."""

    files = _clean_files()
    revisions = {1: 2, 2: 3, 3: 4}
    monkeypatch.setattr(
        app_main,
        "_bound_review_draft_revision_from_row",
        lambda row: revisions[int(row["id"])],
    )
    first = app_main._packet_confirmation_plan(files, {})
    revisions[2] = 4
    second = app_main._packet_confirmation_plan(files, {})

    assert dict(first.draft_revisions)[2] == 3
    assert second.request_key != first.request_key


def test_confirmation_post_applies_all_safe_documents_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One packet POST writes the existing confirmation fields in one batch."""

    files = _clean_files()
    plan = app_main._packet_confirmation_plan(files, {})
    persisted: list[dict[int, dict[str, object]]] = []
    launched: list[object] = []

    def capture_persist(
        _session_id: str,
        _files: list[object],
        state: dict[int, dict[str, object]],
        **_kwargs: object,
    ) -> set[int]:
        persisted.append({file_id: dict(fields) for file_id, fields in state.items()})
        return set(state)

    monkeypatch.setattr(app_main, "batch_processor", BatchProcessor())
    monkeypatch.setattr(app_main, "get_session_batch_files", lambda _session_id: files)
    monkeypatch.setattr(app_main, "_persist_review_state", capture_persist)
    monkeypatch.setattr(app_main, "_launch_confirmed_batch_finalization", launched.append)

    response = TestClient(app_main.app).post(
        "/batch/process/confirmed",
        data={
            "packet_confirmation_requested": "true",
            "packet_confirmation_request_key": plan.request_key,
            "field_review_state_json": "{}",
            "draft_review_revisions_json": json.dumps(
                {str(file_id): revision for file_id, revision in plan.draft_revisions}
            ),
        },
    )

    assert response.status_code == 202
    assert len(launched) == 1
    assert [list(state) for state in persisted] == [[1, 2, 3]]
    assert all(
        fields["field_document_review_confirmation_mode"] == "packet"
        for fields in persisted[0].values()
    )


def test_stale_packet_confirmation_key_fails_before_any_document_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A source hash conflict fails atomically before confirmation persistence."""

    files = _clean_files()
    plan = app_main._packet_confirmation_plan(files, {})
    files[0]["checksum_sha256"] = "changed-after-summary"
    persisted = False

    def fail_persist(*_args: object, **_kwargs: object) -> set[int]:
        nonlocal persisted
        persisted = True
        return set()

    monkeypatch.setattr(app_main, "get_session_batch_files", lambda _session_id: files)
    monkeypatch.setattr(app_main, "_persist_review_state", fail_persist)

    response = TestClient(app_main.app).post(
        "/batch/process/confirmed",
        data={
            "packet_confirmation_requested": "true",
            "packet_confirmation_request_key": plan.request_key,
            "field_review_state_json": "{}",
            "draft_review_revisions_json": "{}",
        },
    )

    assert response.status_code == 409
    assert response.json()["code"] == "packet_confirmation_snapshot_conflict"
    assert persisted is False


def test_duplicate_confirmation_post_reuses_the_same_reserved_packet(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The existing intake idempotency key prevents duplicate logical confirms."""

    files = _clean_files()
    plan = app_main._packet_confirmation_plan(files, {})
    processor = BatchProcessor()
    launched: list[object] = []
    durable_state: dict[int, dict[str, object]] = {}

    def persist_state(
        _session_id: str,
        _files: list[object],
        state: dict[int, dict[str, object]],
        **_kwargs: object,
    ) -> set[int]:
        durable_state.clear()
        durable_state.update({file_id: dict(fields) for file_id, fields in state.items()})
        return set(durable_state)

    monkeypatch.setattr(app_main, "batch_processor", processor)
    monkeypatch.setattr(app_main, "get_session_batch_files", lambda _session_id: files)
    monkeypatch.setattr(
        app_main,
        "_stored_review_state",
        lambda _files: {file_id: dict(fields) for file_id, fields in durable_state.items()},
    )
    monkeypatch.setattr(app_main, "_persist_review_state", persist_state)
    monkeypatch.setattr(app_main, "_launch_confirmed_batch_finalization", launched.append)
    payload = {
        "packet_confirmation_requested": "true",
        "packet_confirmation_request_key": plan.request_key,
        "field_review_state_json": "{}",
        "draft_review_revisions_json": json.dumps(
            {str(file_id): revision for file_id, revision in plan.draft_revisions}
        ),
    }

    with TestClient(app_main.app) as client:
        first = client.post("/batch/process/confirmed", data=payload)
        second = client.post("/batch/process/confirmed", data=payload)

    assert first.status_code == second.status_code == 202
    assert len(launched) == 1
    assert len(processor.snapshot_jobs()) == 1


def test_clean_packet_renders_compact_confirmation_instead_of_workspace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The clean entry surface exposes one CTA and keeps sources secondary."""

    files = _clean_files()
    monkeypatch.setattr(app_main, "get_session_batch_files", lambda _session_id: files)
    app_main._ocr_cache[1] = "synthetic invoice text"
    try:
        html = to_xml(app_main._ocr_verification_panel_for_file(1, files, "owner-1"))
    finally:
        app_main._ocr_cache.pop(1, None)

    assert "Confirm packet and continue" in html
    assert "View sources" in html
    assert 'id="verification-container"' not in html


def test_packet_confirmation_continues_through_existing_snapshot_approval_reuse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The final packet confirmation uses the existing exact-snapshot approval path."""

    import customs_assistant.batch.processor as processor_module

    job, _result = _approved_job("packet-confirmation-reuse")
    assert job.packet_snapshot_ledger is not None
    job.packet_snapshot_ledger = job.packet_snapshot_ledger.model_copy(
        update={"approvals": (), "audit_events": ()}
    )
    snapshot = job.packet_snapshot_ledger.current_snapshot
    invoice = UploadedInvoice(
        filename="commercial_invoice.pdf",
        file_type="pdf",
        raw_content=b"synthetic",
        ocr_verified=True,
        document_bundle=job.document_bundle,
        document_validation_report=job.document_validation_report,
    )
    monkeypatch.setattr(
        processor_module,
        "build_material_approval_gate",
        lambda _job: type("Gate", (), {"can_approve": True})(),
    )

    assert processor_module._approve_ocr_verified_packet(job, invoice) is True
    assert job.packet_snapshot_ledger is not None
    approval = job.packet_snapshot_ledger.active_approval
    assert approval is not None
    assert approval.snapshot_id == snapshot.snapshot_id
    assert approval.snapshot_sha256 == snapshot.content_sha256
