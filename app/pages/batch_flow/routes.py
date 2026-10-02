"""Route handlers for the agentic 4-screen batch flow.

Registered from ``app.main`` via :func:`register_batch_flow_routes`. Handlers
lazily import ``app.main`` (safe at request time) to reuse the existing
upload repository, OCR queue, packet finalization, review command log, and
BG415A export services without duplicating that machinery.
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import json
import logging
import re
import threading
import uuid
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

from fasthtml.common import A, Div, P
from fasthtml.core import to_xml
from starlette.datastructures import UploadFile
from starlette.responses import PlainTextResponse, Response

from app.components.runtime_readiness import RuntimeReadinessBanner
from customs_assistant.batch.draft_valuation import (
    DraftCostConfirmation, DraftValuationState, build_draft_valuation,
    draft_cost_confirmation_required, draft_cost_context, draft_valuation_basis,
    apply_draft_invoice_amount, allocate_draft_invoice_total,
    draft_invoice_total, draft_invoice_header_total, draft_invoice_basis,
)
from customs_assistant.valuation.currency_service import CurrencyService, CustomsExchangeRateQuote
from customs_assistant.batch.provisional_decision import current_preview, preview_view, start_provisional_decision
from app.i18n import get_lang, t
from app.pages.batch_flow.declaration import (
    EDITABLE_XML_PATHS,
    build_declaration_field_views,
    render_declaration_body,
    render_export_modal,
    render_flow_declaration_page,
    state_form_values,
    xml_path_values,
)
from app.pages.batch_flow.diffs import (
    UnknownDocumentCard,
    origin_pick_status_partial,
    render_flow_diffs_body,
    render_flow_diffs_page,
    render_flow_diffs_pick_html,
)
from app.pages.batch_flow.draft import (
    _display_value,
    packet_has_atr_evidence_from_job,
    render_closed_sheet,
    render_draft_save_status,
    render_flow_draft_body,
    render_flow_draft_page,
    render_flow_draft_pending,
    render_origin_sheet,
    render_taric_sheet,
    render_value_sheet,
)
from app.pages.batch_flow.scan import (
    FLOW_SCAN_TYPE_VALUES,
    ScanView,
    _filename_type_hint,
    build_scan_view,
    merge_filename_type_hints,
    render_document_preview,
    render_flow_scan_page,
    render_scan_list_panel,
    render_scan_log_panel,
    scan_completed_files_have_types,
    scan_type_field_name,
    source_filename,
)
from app.pages.batch_flow.upload import render_flow_file_list, render_flow_upload_page
from app.routes.batch_flow_resolution import (
    COMPARISON_FIELD_KEYS,
    apply_diff_value_pick,
    apply_explicit_unknown_origin,
    changed_scan_type_overrides,
    comparison_matrix_for_job,
    ensure_job_packet_review_state,
    flow_visible_diffs_resolved,
    matrix_selected_values,
    origin_is_explicitly_unknown,
    source_file_id_for_document,
)
from app.routes.batch_review_surface import (
    append_packet_review_command,
)
from customs_assistant.batch.document_intelligence.review_commands import (
    ReviewCommandType,
)
from customs_assistant.batch.draft_duty import (
    apply_manual_duty_percent,
    invalidate_line_duty,
    mark_manual_duty_rate_for_review,
    parse_duty_percent,
    recalculate_line_duty_amount,
    refresh_line_duty_from_taric,
    normalized_taric_code,
)
from customs_assistant.batch.origin_precedence import (
    apply_effective_origin,
    effective_origin,
    latest_explicit_origin_override,
)
from customs_assistant.core.log_safety import log_safe_event
from customs_assistant.observability.logger import emit_event
from customs_assistant.observability.models import TelemetryStatus
from customs_assistant.core.observations import ExactCustomsNumber

if TYPE_CHECKING:
    from customs_assistant.batch.models import BatchJob, ProcessedLineItem
    from customs_assistant.core.duty_service import DutyResult
    from customs_assistant.core.models import TaricConditionEvidence

_FLOW_JOB_SESSION_KEY = "flow_job_id"
_FLOW_FLAGGED_SESSION_KEY = "flow_flagged_jobs"
_FLOW_DIFFS_SEEN_KEY = "flow_diffs_jobs"
_FLOW_SCAN_FILE_TYPES_KEY = "flow_scan_file_types"
_LODGING_XML_PATH = "BG415A/CUSDEC/LODGINGOFFICE/CustOfficeCode"
_DRAFT_FREE_TEXT_KEYS: frozenset[str] = frozenset(
    {"flow.procedure", "flow.invoice_ref", "flow.declarant"}
)
_logger = logging.getLogger(__name__)
_SAFE_PROCEED_EVENT_SUFFIX = re.compile(r"^[a-z][a-z0-9_.:-]{2,127}$")
_scan_reextract_state: dict[str, dict[str, str]] = {}
_scan_reextract_lock = threading.Lock()


def _appmain():
    """Return the fully initialized ``app.main`` module."""

    import app.main as appmain

    return appmain


def _session_id(session) -> str:
    return str(session.get("session_id") or "")


def _remember_flow_job_id(session, requested: str) -> None:
    """Keep a poll-provided job id when the session cookie dropped it."""

    job_id = str(requested or "").strip()
    if not job_id:
        return
    current = str(session.get(_FLOW_JOB_SESSION_KEY) or "").strip()
    if current and current != job_id:
        return
    session[_FLOW_JOB_SESSION_KEY] = job_id


def _session_files(session) -> list[dict[str, object]]:
    appmain = _appmain()
    return list(appmain.get_session_batch_files(_session_id(session)))


def _flow_job(session, job_id: str) -> BatchJob | None:
    return _appmain()._authorized_batch_job(job_id, session)


def _citation_preview_page(source: object, record: object | None) -> int | None:
    """Return a citation page only when both source and document bounds allow it."""
    source_pages = [int(page) for page in (getattr(source, "page_range", ()) or ())]
    record_pages = [int(page) for page in (getattr(record, "page_range", ()) or ())] if record else []
    requested = getattr(source, "page_number", None)
    if requested is None:
        requested = source_pages[0] if source_pages else record_pages[0] if record_pages else 1
    page = int(requested)
    if page < 1 or (source_pages and page not in source_pages) or (record_pages and page not in record_pages):
        return None
    return page


def _log_revision(job: BatchJob) -> int:
    log = job.packet_review_command_log
    return log.revision if log is not None else 0


def _type_overrides(job: BatchJob) -> dict[str, str]:
    """Return the latest reviewer type overlay per document id."""

    log = job.packet_review_command_log
    if log is None:
        return {}
    chosen: dict[str, str] = {}
    for command in log.commands:
        if (
            command.command_type is ReviewCommandType.RECLASSIFY_DOCUMENT
            and command.after_value
        ):
            chosen[command.target_id] = command.after_value
    return chosen


def _effective_type_overlays(job: BatchJob) -> dict[str, str]:
    """Reviewer type overlays plus filename hints for still-unknown files."""

    return merge_filename_type_hints(job.document_bundle, _type_overrides(job))


def _hx_flow_root_page(page: object, url: str) -> Response:
    """Swap #flow-root in place and push the destination URL.

    Empty 204 + HX-Redirect can wipe the HTMX target before navigation,
    leaving Diffs or Draft as a blank shell with no back/continue controls.
    """

    return Response(
        content=to_xml(page),
        media_type="text/html",
        headers={
            "HX-Retarget": "#flow-root",
            "HX-Reswap": "outerHTML",
            "HX-Reselect": "unset",
            "HX-Push-Url": url,
        },
    )


def _render_diffs_root(session, job: BatchJob) -> object:
    """Initialize review state and return the Diffs #flow-root page."""

    _mark_diffs_seen(session, job.job_id)
    appmain = _appmain()
    had_snapshot = _had_flow_snapshot(job)
    _ensure_flow_review_state(job)
    _persist_initialized_flow_review_state(
        appmain, job, had_snapshot=had_snapshot
    )
    matrix = comparison_matrix_for_job(job)
    return render_flow_diffs_page(
        job.job_id,
        matrix,
        _unknown_document_cards(job),
        job=job, expected_revision=_log_revision(job),
        origin_explicitly_unknown=origin_is_explicitly_unknown(job),
    )


def _hx_draft_after_proceed(appmain, session, job: BatchJob, *, review_required: bool = False) -> Response:
    """Return the draft screen as an HTMX swap so Diffs is never replaced with nothing.

    A 204 plus HX-Redirect can leave #flow-diffs-body blank when the client
    swaps before (or instead of) following the header. Retargeting #flow-root
    paints the pending draft spinner in place and updates the URL.
    """

    # Draft navigation is provisional, but the draft should still explain
    # material approval blockers and keep their source-review controls handy.
    # This is a read-only gate check: only the explicit Calculate action may
    # append APPROVE_DOMAIN or schedule domain work.
    if not review_required:
        from customs_assistant.batch.document_intelligence.approval_gate import (
            build_material_approval_gate,
        )

        review_required = not build_material_approval_gate(job).can_approve
    body = _draft_body(session, job, auto_quote=not review_required)
    if review_required:
        body = Div(
            Div(
                P(t("flow.review_calculate_pending")),
                A(t("flow.source_compare"), href="#flow-source-review",
                  onclick="document.getElementById('flow-source-review').open = true",
                  cls="flow-btn flow-btn-secondary"),
                cls="flow-banner flow-banner-warn", role="alert",
            ),
            body,
        )
    page = render_flow_draft_page(
        job.job_id,
        body,
        skip_diffs=job.job_id not in _diffs_seen_job_ids(session)
        and job.job_id not in _flagged_job_ids(session),
    )
    return _hx_flow_root_page(page, f"/batch/flow/{job.job_id}/draft")


def _htmx_ignore() -> Response:
    """Drop a stale HTMX request without swapping the current screen."""

    return Response(status_code=204)


def _request_already_left_scan(request) -> bool:
    """Return True when the browser is already on Differences or Draft."""

    headers = getattr(request, "headers", None) or {}
    current = str(headers.get("HX-Current-URL") or headers.get("Referer") or "")
    path = current.split("?", 1)[0].lower()
    return "/diffs" in path or "/draft" in path


def _htmx_redirect(url: str) -> Response:
    """Return an HTMX redirect that does not swap the triggering target.

    A 200 with an empty body plus ``HX-Redirect`` still lets HTMX swap
    ``outerHTML`` to nothing when the client does not follow the header.
    204 skips the swap and keeps the existing screen until navigation.
    """

    return Response(status_code=204, headers={"HX-Redirect": url})


def _hx_diffs_error_response(content: object) -> Response:
    """Keep proceed errors on Diffs without replacing the questions."""

    return Response(
        content=to_xml(content),
        media_type="text/html",
        headers={
            "HX-Reswap": "none",
            "HX-Push-Url": "false",
        },
    )


def _hx_diffs_body_fragment(content: object) -> Response:
    """Refresh Diffs chrome out-of-band; never swap the questions node."""

    return Response(
        content=content if isinstance(content, str) else to_xml(content),
        media_type="text/html",
        headers={
            "HX-Reswap": "none",
            "HX-Push-Url": "false",
        },
    )


def _diffs_body_response(
    job: BatchJob,
    job_id: str,
    *,
    error_message: str = "",
    updated_field_key: str | None = None,
) -> Response:
    """Refresh saved evidence and dependent questions without replacing the shell."""

    try:
        return _hx_diffs_body_fragment(
            render_flow_diffs_pick_html(
                job_id,
                comparison_matrix_for_job(job),
                _unknown_document_cards(job),
                job=job, expected_revision=_log_revision(job),
                origin_explicitly_unknown=origin_is_explicitly_unknown(job),
                error_message=error_message,
                updated_field_key=updated_field_key,
            )
        )
    except Exception:
        _logger.exception("flow.diffs_body_render_failed")
        fallback = (
            error_message.strip() or t("flow.error_review_pending")
        ).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        back = t("flow.diffs_back")
        return Response(
            content=(
                '<div id="flow-diffs-error" hx-swap-oob="innerHTML">'
                f'<div class="flow-banner flow-banner-err"><p>{fallback}</p></div>'
                "</div>"
                '<div id="flow-diffs-footer" hx-swap-oob="outerHTML">'
                '<div class="flow-footer-bar">'
                f'<a href="/batch/flow/scan" class="flow-btn flow-btn-secondary"'
                f' style="text-decoration:none">{back}</a>'
                "</div></div>"
            ),
            media_type="text/html",
            headers={
                "HX-Reswap": "none",
                "HX-Push-Url": "false",
            },
        )


def _hx_scan_panel_fragment(content: object) -> Response:
    """Return a Scan panel fragment without navigating to Diffs or Draft."""

    return Response(
        content=to_xml(content),
        media_type="text/html",
        headers={
            "HX-Retarget": "#flow-scan-panel",
            "HX-Reswap": "outerHTML",
            "HX-Reselect": "unset",
            "HX-Push-Url": "false",
        },
    )


def _hx_stay_on_scan_root(session, *, error_message: str = "") -> Response:
    """Keep Analysis on #flow-root after a Continue that must not leave yet."""

    return Response(
        content=to_xml(
            render_flow_scan_page(_scan_view(session, error_message=error_message))
        ),
        media_type="text/html",
        headers={
            "HX-Retarget": "#flow-root",
            "HX-Reswap": "outerHTML",
            "HX-Reselect": "unset",
            "HX-Push-Url": "false",
        },
    )


def _flow_ready_for_draft(job: BatchJob) -> bool:
    """Return whether every Diffs choice is in place for To-the-draft."""

    return flow_visible_diffs_resolved(job)


def _flow_declaration_date(session: Mapping[str, object]) -> str:
    """Use the date explicitly chosen for this packet, otherwise today's date."""
    return str(session.get("flow_declaration_date") or datetime.date.today().isoformat())


def _prepare_flow_draft(appmain, job: BatchJob) -> None:
    """Persist editable review state without claiming a human approved it."""
    ensure_job_packet_review_state(job)
    matrix = comparison_matrix_for_job(job)
    _logger.info("flow.review_policy policy=meaningful_review.v3 questions=%d repairs=%d rejected_sources=%d",
                 len(matrix.question_fields), len(matrix.repair_fields),
                 sum(len(field.rejected_sources) for field in matrix.fields))
    appmain.batch_processor.save_authorized_job(job)
    # First entry starts suggestions, never approval. Existing/failed previews
    # require an explicit retry so polling or navigation cannot spend repeatedly.
    if (job.document_bundle is not None and current_preview(job) is None
            and job.packet_snapshot_ledger.active_approval is None
            and (not job.error or job.error in _BLOCKING_JOB_ERRORS or job.error == _INPUTS_CHANGED_ERROR)):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        start_provisional_decision(appmain.batch_processor, job, expected_revision=_log_revision(job))


def _scan_continue_redirect(session, job_id: str, next_step: str) -> Response:
    """Leave Analysis by swapping the next screen into #flow-root."""

    job = _flow_job(session, job_id)
    if job is not None:
        next_step = "draft" if flow_visible_diffs_resolved(job) else "diffs"
    destination = (
        f"/batch/flow/{job_id}/draft"
        if next_step == "draft"
        else f"/batch/flow/{job_id}/diffs"
    )
    job = _flow_job(session, job_id)
    if job is None:
        return _htmx_redirect(destination)
    if next_step == "draft":
        _prepare_flow_draft(_appmain(), job)
        return _hx_draft_after_proceed(_appmain(), session, job)
    try:
        page = _render_diffs_root(session, job)
    except Exception:
        _logger.exception("flow.diffs_root_render_failed")
        return _hx_stay_on_scan_root(
            session, error_message=t("flow.error_review_pending")
        )
    return _hx_flow_root_page(page, destination)


def _scan_file_types(session) -> dict[int, str]:
    """Return reviewer-confirmed Scan types keyed by upload file id."""

    raw = session.get(_FLOW_SCAN_FILE_TYPES_KEY) if session is not None else None
    if not isinstance(raw, dict):
        return {}
    chosen: dict[int, str] = {}
    for key, value in raw.items():
        try:
            file_id = int(key)
        except (TypeError, ValueError):
            continue
        type_value = str(value or "").strip()
        if type_value in FLOW_SCAN_TYPE_VALUES:
            chosen[file_id] = type_value
    return chosen


def _store_scan_file_types(session, types: dict[int, str]) -> None:
    session[_FLOW_SCAN_FILE_TYPES_KEY] = {
        str(file_id): dtype for file_id, dtype in types.items()
    }


def _normalized_scan_type_for_file(appmain, row: object | None, document_type: str) -> str:
    """Return the persisted Scan type after one-primary-invoice normalization."""

    parsed = appmain._document_type_from_review_value(document_type)
    if parsed is None:
        return document_type
    return appmain._flow_effective_document_type_for_file(row, parsed).value


def _scan_file_row_by_id(
    appmain,
    files: Sequence[object],
    file_id: int | None,
) -> object | None:
    """Return the upload row for a Scan file id."""

    if file_id is None:
        return None
    return next((row for row in files if appmain._batch_row_id(row) == file_id), None)


def _document_id_for_scan_file(bundle: object | None, file_id: int) -> str | None:
    """Return the packet document id associated with one uploaded file id."""

    if bundle is None:
        return None
    for record in getattr(bundle, "documents", ()) or ():
        document_id = str(getattr(record, "document_id", "") or "")
        if not document_id:
            continue
        if source_file_id_for_document(bundle, document_id) == file_id:
            return document_id
    return None


def _document_type_for_id(bundle: object | None, document_id: str) -> str:
    """Return the current bundle document type value for a packet document id."""

    if bundle is None:
        return ""
    for record in getattr(bundle, "documents", ()) or ():
        if str(getattr(record, "document_id", "") or "") != document_id:
            continue
        document_type = getattr(record, "document_type", None)
        value = getattr(document_type, "value", document_type)
        return str(value or "")
    return ""


def _posted_scan_file_type_overrides(form) -> tuple[dict[int, str], bool]:
    """Return all posted pre-job Scan type overrides keyed by upload file id."""

    overrides: dict[int, str] = {}
    invalid = False
    prefix = "document_type_"
    for key in form.keys():
        name = str(key)
        if not name.startswith(prefix):
            continue
        try:
            file_id = int(name[len(prefix) :])
        except ValueError:
            continue
        document_type = str(form.get(key) or "").strip()
        if document_type not in FLOW_SCAN_TYPE_VALUES:
            invalid = True
            continue
        overrides[file_id] = document_type
    return overrides, invalid


def _posted_scan_document_type(
    form,
    *,
    file_id: int | None = None,
    document_id: str = "",
) -> str:
    """Return the type posted for one Scan row, ignoring neighbor selects."""

    keys = [
        scan_type_field_name(file_id=file_id, document_id=document_id),
        scan_type_field_name(document_id=document_id) if document_id else "",
        scan_type_field_name(file_id=file_id) if file_id is not None else "",
        "document_type",
    ]
    seen: set[str] = set()
    for key in keys:
        if not key or key in seen:
            continue
        seen.add(key)
        value = str(form.get(key) or "").strip()
        if value:
            return value
    return ""


def _seed_scan_file_types(
    session,
    ocr_files: tuple[tuple[int | None, str, str, bool], ...],
    *,
    triage_types: dict[int, str] | None = None,
    review_state_types: dict[int, str] | None = None,
) -> dict[int, str]:
    """Prefer durable reviewer picks, then fresh triage, over cached suggestions."""

    previous = _scan_file_types(session)
    current_ids = {file_id for file_id, *_rest in ocr_files if file_id is not None}
    seeded = {file_id: dtype for file_id, dtype in previous.items() if file_id in current_ids}
    changed = seeded != previous
    durable = review_state_types or {}
    triage = triage_types or {}
    for file_id, name, status, _is_primary in ocr_files:
        if file_id is None or status != "completed":
            continue
        reviewed = str(durable.get(file_id) or "").strip()
        if reviewed in FLOW_SCAN_TYPE_VALUES:
            changed = changed or seeded.get(file_id) != reviewed
            seeded[file_id] = reviewed
            continue
        triaged = str(triage.get(file_id) or "").strip()
        if triaged in FLOW_SCAN_TYPE_VALUES and triaged != "unknown":
            changed = changed or seeded.get(file_id) != triaged
            seeded[file_id] = triaged
            continue
        # Cookies also contain automatic suggestions. They are only a fallback
        # while triage is unavailable, never evidence of a reviewer correction.
        if file_id in seeded and seeded[file_id] != "unknown":
            continue
        hinted = _filename_type_hint(name)
        if not hinted:
            continue
        seeded[file_id] = hinted
        changed = True
    if changed:
        _store_scan_file_types(session, seeded)
    return seeded


def _review_state_scan_file_types(appmain, files: Sequence[object]) -> dict[int, str]:
    """Return durable reviewer-selected Scan types from upload row review state."""

    chosen: dict[int, str] = {}
    for file_id, state in appmain._stored_review_state(list(files)).items():
        document_type = str(state.get("field_document_type") or "").strip()
        if document_type in FLOW_SCAN_TYPE_VALUES:
            chosen[file_id] = document_type
    return chosen


def _persist_scan_file_types(
    appmain, session, files: Sequence[object], types: dict[int, str],
) -> None:
    """Save type picks on owned upload review drafts, independently of cookies."""
    stored = appmain._stored_review_state(list(files))
    updates: dict[int, dict[str, object]] = {}
    for row in files:
        file_id = appmain._batch_row_id(row)
        if file_id is None:
            continue
        dtype = types.get(file_id, "")
        if dtype not in FLOW_SCAN_TYPE_VALUES:
            continue
        fields = dict(stored.get(file_id, {}))
        type_fields = appmain._flow_scan_review_state_fields(row, dtype)
        if dtype == "unknown":
            type_fields = {"field_document_type": "unknown", "field_document_role": "unknown"}
        fields.update(type_fields)
        if fields != stored.get(file_id):
            updates[file_id] = fields
    if updates:
        appmain._persist_review_state(_session_id(session), list(files), updates)


def _maybe_schedule_flow_resume(appmain, job: BatchJob) -> None:
    """Schedule only when an approved revision lacks matching decision outputs."""

    ledger = job.packet_snapshot_ledger
    if ledger is None or ledger.active_approval is None:
        return
    if _draft_results_match_current_approval(job):
        return
    if _repair_cached_invoice_parser_views(appmain, job):
        appmain.batch_processor.save_authorized_job(job)
    try:
        appmain.batch_processor.schedule_approved_job_resume(
            job.job_id,
            owner_id=job.owner_id,
            tenant_id=job.tenant_id,
        )
    except RuntimeError as exc:
        _log_flow_proceed_failure(exc, "flow.proceed_resume_blocked")
        raise


def _repair_cached_invoice_parser_views(appmain, job: BatchJob) -> bool:
    """Repair old parser aliases from verified cached OCR before draft retry."""
    from customs_assistant.batch.document_intelligence import DocumentInput, DocumentReconciler
    from customs_assistant.batch.document_intelligence.extraction_candidate_fusion import duplicate_parser_view_groups

    bundle = job.document_bundle
    store = getattr(appmain, "_ocr_layout_artifact_store", None)
    if bundle is None or store is None or len(bundle.invoice_line_extraction.candidates) < 2:
        return False
    if not bundle.invoice_line_extraction.fusion_inputs:
        return False
    primary = next((d for d in bundle.documents if d.role.value == "primary_goods_invoice"), None)
    if primary is None:
        return False
    for artifact_id in primary.source_artifact_ids:
        try:
            artifact = store.load(artifact_id)
        except (FileNotFoundError, ValueError):
            continue
        if artifact is None or not duplicate_parser_view_groups(
            bundle.invoice_line_extraction.candidates, source_text=artifact.normalized_text
        ):
            continue
        repaired = bundle.model_copy(deep=True)
        document = DocumentInput(
            filename=primary.filename, text=artifact.normalized_text,
            document_type=primary.document_type, source_file_id=primary.source_file_id,
            segment_id=primary.segment_id, page_range=primary.page_range,
            layout_artifacts=[artifact],
        )
        DocumentReconciler()._rebuild_current_extraction_after_input_metadata(
            repaired, document=document, record=primary
        )
        if len(repaired.invoice_line_extraction.candidates) >= len(bundle.invoice_line_extraction.candidates):
            continue
        job.document_bundle = repaired
        job.line_set_integrity = None
        return True
    return False


def _draft_results_match_current_approval(job: BatchJob) -> bool:
    """Return whether visible decision results bind to the active approval.

    Displayable legacy jobs remain visible but need an approval-bound refresh
    before their results can be considered current.
    """

    ledger = job.packet_snapshot_ledger
    approval = ledger.active_approval if ledger is not None else None
    if approval is None:
        return False
    handoff = job.approved_extraction_handoff
    if handoff is None:
        return False
    return (
        handoff.status == "ready"
        and handoff.approval_id == approval.approval_id
        and handoff.snapshot_id == approval.snapshot_id
        and handoff.snapshot_sha256 == approval.snapshot_sha256
        and job.decision_output_snapshot_id == approval.snapshot_id
        and job.decision_output_snapshot_sha256 == approval.snapshot_sha256
    )


async def _save_draft_review(request, job_id: str, session, *, action: str) -> object:
    """Persist one owner-scoped, revision-checked draft decision atomically."""
    appmain = _appmain()
    original = _flow_job(session, job_id)
    if original is None:
        return PlainTextResponse("Job not found", status_code=404)
    # Work on a copy: a rejected command or compare-and-swap must not mutate cache.
    job = original.model_copy(deep=True)
    form = await request.form()
    try:
        ensure_job_packet_review_state(job)
        revision = int(str(form.get("expected_revision", "-1")))
        if revision != _log_revision(job):
            raise ValueError("revision_changed")
        actor_id = _session_id(session) or "reviewer"
        if action == "preview":
            start_provisional_decision(appmain.batch_processor, job, expected_revision=revision)
            return _draft_body(session, job)
        if action == "date":
            chosen_date = datetime.date.fromisoformat(str(form.get("value") or ""))
            if chosen_date == job.regulatory_context.effective_date:
                return _draft_body(session, job)
            append_packet_review_command(job, actor_id=actor_id, expected_revision=revision,
                command_type=ReviewCommandType.CORRECT_FACT, target_id="flow.declaration_date",
                field_key="flow.declaration_date", after_value=chosen_date.isoformat(),
                reason="reviewer_changed_declaration_date")
            job.regulatory_context = job.regulatory_context.model_copy(update={"effective_date": chosen_date})
            job.regulatory_effective_date = chosen_date
            job.invalidate_decision_outputs(reason="Reviewer changed declaration date")
            appmain.batch_processor.save_reviewed_job(job, expected_revision=revision)
            return _draft_body(session, job)
        if action == "calculate":
            from customs_assistant.batch.provisional_decision import preview_review_digest
            preview = current_preview(job)
            if preview and preview.calculation and str(form.get("preview_digest") or "") != preview_review_digest(job):
                raise ValueError("revision_changed")
            job = _approve_flow_calculation(
                appmain, job, expected_revision=revision, actor_id=actor_id,
            )
            return _draft_body(session, job)
        if action == "field":
            changed = apply_diff_value_pick(
                job, field_key=str(form.get("field_key") or ""),
                value=str(form.get("value") or ""), actor_id=actor_id,
                reason="draft_source_correction",
            )
        elif action == "candidate":
            if form.get("action") != "reject_candidate" or not str(form.get("reason") or "").strip():
                raise ValueError("invalid_candidate_action")
            candidate_id = str(form.get("candidate_id") or "")
            if job.document_bundle is None or not any(
                candidate.candidate_id == candidate_id for candidate in job.document_bundle.invoice_line_extraction.candidates
            ):
                raise ValueError("unknown_candidate")
            changed = append_packet_review_command(
                job, actor_id=actor_id, expected_revision=revision,
                command_type=ReviewCommandType.REJECT_CANDIDATE,
                target_id=str(form.get("candidate_id") or ""),
                reason=str(form["reason"]).strip(),
            )
        if changed:
            appmain.batch_processor.save_reviewed_job(job, expected_revision=revision)
        emit_event("flow.draft.action.applied", status=TelemetryStatus.SUCCESS,
                   safe_details={"action": action, "revision": _log_revision(job)})
        return _draft_body(session, job)
    except (ValueError, RuntimeError) as exc:
        _log_flow_proceed_failure(exc, "flow.draft_review_failed")
        latest = _flow_job(session, job_id) or original
        message = t("flow.review_revision_changed") if (str(exc) == "revision_changed" or type(exc).__name__ == "ReviewRevisionConflict") else t("flow.review_calculate_pending")
        body = _draft_body(session, latest)
        body.children = (Div(message, role="alert", cls="flow-banner flow-banner-warn"), *body.children)
        return body


def _approve_flow_calculation(appmain, job: BatchJob, *, expected_revision: int, actor_id: str) -> BatchJob:
    """Record input review and retain current calculations without another model run."""
    reviewed = job.model_copy(deep=True)
    ensure_job_packet_review_state(reviewed)
    if expected_revision != _log_revision(reviewed):
        raise ValueError("revision_changed")
    if not _flow_ready_for_draft(reviewed):
        raise ValueError("review_pending")
    preview = current_preview(reviewed)
    if preview is not None and preview.status == "completed" and preview.calculation is not None:
        from customs_assistant.batch.decision_pipeline import bind_reviewed_preview

        append_packet_review_command(
            reviewed, actor_id=actor_id, expected_revision=expected_revision,
            command_type=ReviewCommandType.APPROVE_DOMAIN,
            target_id="packet", reason="explicit_draft_review_confirmation",
        )
        # Both approval and checked outputs commit together. A failed handoff
        # leaves the displayed preview untouched and records no false approval.
        result = bind_reviewed_preview(reviewed, preview.calculation)
        appmain.batch_processor._apply_approved_resume_result(reviewed, result)
        appmain.batch_processor.save_reviewed_job(reviewed, expected_revision=expected_revision)
        return reviewed
    # This flow explicitly presents "Import into Bulgaria". Carry that known
    # destination to TARIC discovery; procedure and preference stay unresolved.
    if (reviewed.packet_snapshot_ledger.active_approval is None
            and reviewed.regulatory_context.destination_country is None and not reviewed.target_market):
        reviewed.regulatory_context = reviewed.regulatory_context.model_copy(
            update={"destination_country": "BG"}, deep=True,
        )
    if reviewed.packet_snapshot_ledger.active_approval is None:
        changed = append_packet_review_command(
            reviewed, actor_id=actor_id, expected_revision=expected_revision,
            command_type=ReviewCommandType.APPROVE_DOMAIN,
            target_id="packet", reason="explicit_draft_calculation_approval",
        )
        if changed:
            appmain.batch_processor.save_reviewed_job(reviewed, expected_revision=expected_revision)
    _maybe_schedule_flow_resume(appmain, reviewed)
    return reviewed


def _refresh_revised_draft(appmain, job: BatchJob, *, actor_id: str) -> None:
    """Keep corrections provisional until the reviewer explicitly calculates."""
    # Saving a correction invalidates the prior approval through the command log.
    # A source edit is not consent to approve the replacement packet.
    if job.packet_snapshot_ledger and job.packet_snapshot_ledger.active_approval:
        _maybe_schedule_flow_resume(appmain, job)


def _log_flow_proceed_failure(exc: BaseException, event_id: str) -> None:
    """Log a proceed/resume failure without document text or exception messages."""

    issue_id = str(getattr(exc, "issue_id", "") or "")
    if issue_id and _SAFE_PROCEED_EVENT_SUFFIX.fullmatch(issue_id):
        event_id = f"{event_id}:{issue_id}"
    log_safe_event(_logger, logging.WARNING, event_id, error=exc)


def _diffs_picked_origin_country(job: BatchJob) -> str | None:
    """Return a reviewed or agreed packet origin, preserving explicit unknown."""

    from customs_assistant.core.countries import normalize_country_code

    if origin_is_explicitly_unknown(job):
        return None
    selected = str(matrix_selected_values(job).get("country.origin_country") or "").strip()
    if not selected:
        selected = str(_reviewed_values_for_job(job).get("country.origin_country") or "").strip()
    if not selected:
        origin_field = next(
            (field for field in comparison_matrix_for_job(job).fields
             if field.field_key == "country.origin_country"), None
        )
        if origin_field is not None and origin_field.status == "match":
            selected = str(origin_field.agreed_value or "").strip()
    return normalize_country_code(selected)


def _draft_duty_condition_evidence(
    job: BatchJob,
    item: ProcessedLineItem,
) -> list[TaricConditionEvidence]:
    """Return current typed evidence only when it still matches the line/code.

    A TARIC override must not carry evidence attached to a previous code. The
    enrichment is the existing typed/auditable condition-evidence source; no
    document text or new inference is introduced by Draft refresh.
    """

    line_id = str(item.line_id or "").strip()
    item_code = "".join(char for char in str(item.taric_code or "") if char.isdigit())
    if not line_id or len(item_code) != 10:
        return []
    for enrichment in job.declaration_taric_enrichments:
        enrichment_code = "".join(
            char for char in str(enrichment.taric_code or "") if char.isdigit()
        )
        if enrichment.line_id == line_id and enrichment_code == item_code:
            return [evidence.model_copy(deep=True) for evidence in enrichment.condition_evidence]
    return []


async def _refresh_line_duty_with_job_context(
    job: BatchJob,
    item: ProcessedLineItem,
    *,
    dispatch_country: str | None,
    proof_types: Sequence[str],
) -> DutyResult | None:
    """Refresh one line with the persisted typed context used by the pipeline."""

    from customs_assistant.batch.decision_pipeline import resolved_job_regulatory_context

    return await refresh_line_duty_from_taric(
        item,
        dispatch_country=dispatch_country,
        proof_types=proof_types,
        language=job.language,
        regulatory_context=resolved_job_regulatory_context(job),
        condition_evidence=_draft_duty_condition_evidence(job, item),
    )


async def _apply_diffs_origin_and_refresh_duty(job: BatchJob) -> None:
    """Apply the packet origin only to inheriting lines and refresh duty.

    A packet pick is a default, not a bulk line mutation.  Explicit and
    source-backed product origins remain independent.  A lookup is retried
    only when the effective line origin changed.
    """

    packet_default = _diffs_picked_origin_country(job)
    if not job.items:
        return
    from customs_assistant.batch.decision_pipeline import duty_lookup_context

    rate_present = 0
    lookup_attempted = 0
    for item in job.items:
        origin_changed = apply_effective_origin(
            item,
            packet_default=packet_default,
        )
        if not origin_changed:
            if item.duty_rate is not None and float(item.duty_rate) >= 0:
                rate_present += 1
            continue
        if item.origin_country is None or not normalized_taric_code(item):
            invalidate_line_duty(item)
            continue
        if item.duty_rate_override is not None:
            mark_manual_duty_rate_for_review(item)
            continue
        dispatch_country, proof_types = duty_lookup_context(
            bundle=job.document_bundle,
            item=item,
        )
        result = await _refresh_line_duty_with_job_context(
            job,
            item,
            dispatch_country=dispatch_country,
            proof_types=proof_types,
        )
        if result is not None or "taric_duty" in (item.missing_information or []):
            lookup_attempted += 1
        if item.duty_rate is not None and float(item.duty_rate) >= 0:
            rate_present += 1
    log_safe_event(
        _logger,
        logging.INFO,
        "flow.proceed_duty_refreshed",
        metrics={
            "lines": len(list(job.items)),
            "lookup_attempted": lookup_attempted,
            "rate_present": rate_present,
        },
    )


def _changed_file_ids_missing_ocr(
    appmain, job: BatchJob, changed: dict[str, str]
) -> bool:
    bundle = job.document_bundle
    for document_id in changed:
        file_id = source_file_id_for_document(bundle, document_id)
        if file_id is None:
            return True
        if not str(appmain._ocr_cache.get(file_id, "") or "").strip():
            return True
    return False


def _run_scan_type_reextract(
    job_id: str,
    session_id: str,
    next_step: str,
    overlays: dict[str, str],
    retry_document_ids: tuple[str, ...] = (),
) -> None:
    """Apply Scan type overlays in a worker, then mark poll state done."""

    appmain = _appmain()
    try:
        asyncio.run(
            _apply_scan_type_reextract(
                appmain,
                job_id=job_id,
                session_id=session_id,
                next_step=next_step,
                overlays=overlays,
                **({"retry_document_ids": retry_document_ids} if retry_document_ids else {}),
            )
        )
        with _scan_reextract_lock:
            _scan_reextract_state[job_id] = {"status": "done", "next": next_step}
    except ValueError as exc:
        error = "ocr_missing" if str(exc) == "ocr_missing" else "failed"
        _logger.warning("Scan type re-extract failed for job_id=%s: %s", job_id, error)
        with _scan_reextract_lock:
            _scan_reextract_state[job_id] = {"status": "error", "error": error}
    except Exception:
        _logger.exception("Scan type re-extract failed for job_id=%s", job_id)
        with _scan_reextract_lock:
            _scan_reextract_state[job_id] = {"status": "error", "error": "failed"}


async def _apply_scan_type_reextract(
    appmain,
    *,
    job_id: str,
    session_id: str,
    next_step: str,
    overlays: dict[str, str],
    retry_document_ids: tuple[str, ...] = (),
) -> None:
    job = appmain.batch_processor.jobs.get(job_id)
    if job is None:
        raise ValueError("job_missing")
    files = list(appmain.get_session_batch_files(session_id))
    await appmain.apply_flow_scan_type_overrides(
        job,
        files=files,
        session_id=session_id,
        overlays=overlays,
        **({"retry_document_ids": retry_document_ids} if retry_document_ids else {}),
    )
    _prepare_flow_draft(appmain, job)



def _unknown_document_cards(job: BatchJob) -> tuple[UnknownDocumentCard, ...]:
    """Return unknown-document cards with the latest reviewer role choice."""

    bundle = job.document_bundle
    if bundle is None:
        return ()
    chosen: dict[str, str] = {}
    type_overrides = _effective_type_overlays(job)
    log = job.packet_review_command_log
    if log is not None:
        for command in log.commands:
            if (
                command.command_type is ReviewCommandType.CONFIRM_DOCUMENT
                and command.field_key == "document.role"
                and command.after_value
            ):
                chosen[command.target_id] = command.after_value
    cards: list[UnknownDocumentCard] = []
    for record in bundle.documents:
        document_id = str(
            getattr(record, "document_id", "")
            or getattr(record, "segment_id", "")
            or ""
        )
        if not document_id:
            continue
        overlay_type = type_overrides.get(document_id)
        if overlay_type and overlay_type not in {"unknown", ""}:
            continue
        doc_type = overlay_type or getattr(getattr(record, "document_type", None), "value", "")
        role = getattr(getattr(record, "role", None), "value", "")
        if doc_type != "unknown" and role != "unknown":
            continue
        cards.append(
            UnknownDocumentCard(
                document_id=document_id,
                filename=source_filename(
            str(
                getattr(record, "parent_filename", "")
                or getattr(record, "filename", "")
                or document_id
            )
        ),
                chosen_role=chosen.get(document_id, ""),
            )
        )
    return tuple(cards)


def _ocr_file_states(
    appmain, files: list[dict[str, object]]
) -> tuple[tuple[int | None, str, str, bool], ...]:
    """Return (file_id, filename, ocr_status, is_primary) per OCR-relevant file."""

    states: list[tuple[int | None, str, str, bool]] = []
    for row in appmain._ordered_ocr_batch_files(files):
        file_id = appmain._batch_row_id(row)
        if file_id is None:
            continue
        execution = appmain._ocr_execution_state.get(file_id)
        status = getattr(getattr(execution, "status", None), "value", "queued")
        states.append(
            (
                file_id,
                str(appmain._batch_row_value(row, "filename", "") or ""),
                str(status),
                bool(appmain._batch_row_value(row, "is_primary", False)),
            )
        )
    return tuple(states)


def _agentic_finalization_form(
    appmain,
    files: list[dict[str, object]],
    review_state: dict[int, dict[str, object]],
) -> tuple[dict[str, object], str]:
    """Build the confirm-form snapshot the packet finalizer expects.

    The old OCR panel posted ``document_file_id`` and the primary invoice OCR
    text. The agentic flow has no such panel, so this reconstructs those
    fields from the reviewer-selected primary upload and the OCR cache.

    Returns:
        Form snapshot and primary OCR text.
    """

    form_snapshot: dict[str, object] = {
        "field_review_state_json": json.dumps(
            review_state,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    }
    primary = appmain._explicit_primary_batch_file(files)
    primary_id = appmain._batch_row_id(primary) if primary is not None else None
    ocr_text = ""
    if primary_id is not None:
        form_snapshot["document_file_id"] = str(primary_id)
        filename = str(appmain._batch_row_value(primary, "filename", "") or "")
        if filename:
            form_snapshot["document_filename"] = filename
        ocr_text = str(appmain._ocr_cache.get(primary_id, "") or "")
    return form_snapshot, ocr_text


def _auto_confirm_and_start(appmain, session, files: list[dict[str, object]]) -> str | None:
    """Confirm every readable document and launch packet finalization.

    Scan confirms document types first. After that step every completed
    document is marked reviewer-confirmed in mode ``agentic_auto`` and the
    confirmed-packet finalization worker is launched. Failed supporting
    documents stay unconfirmed so validation can flag them.

    Returns:
        The reserved job id, or None when the packet cannot start.
    """

    session_id = _session_id(session)
    review_state = appmain._stored_review_state(files)
    file_types = _scan_file_types(session)
    confirmed_at = datetime.datetime.now(datetime.UTC).isoformat()
    completed_status = appmain.OcrExecutionStatus.COMPLETED
    for row in appmain._ordered_ocr_batch_files(files):
        file_id = appmain._batch_row_id(row)
        if file_id is None:
            continue
        execution = appmain._ocr_execution_state.get(file_id)
        if execution is None or execution.status is not completed_status:
            continue
        fields = dict(review_state.get(file_id, {}))
        fields.update(
            {
                "field_document_review_confirmed": "true",
                "field_document_review_confirmation_mode": "agentic_auto",
                "field_document_review_confirmation_actor": "reviewer",
                "field_document_review_confirmation_at": fields.get("field_document_review_confirmation_at") or confirmed_at,
            }
        )
        type_fields = appmain._flow_scan_review_state_fields(
            row,
            file_types.get(file_id, ""),
        )
        if type_fields:
            fields.update(type_fields)
        review_state[file_id] = fields
    appmain._persist_review_state(session_id, files, review_state)
    files = list(appmain.get_session_batch_files(session_id))
    # OCR may persist artifact refs after the first file snapshot. Bind drafts
    # on the fresh rows so invoice-build has a complete artifact/draft pair.
    appmain._persist_review_state(session_id, files, review_state)
    files = list(appmain.get_session_batch_files(session_id))

    stored_origin = session.get(appmain._BATCH_ORIGIN_CONFIG_SESSION_KEY)
    origin_config = dict(stored_origin) if isinstance(stored_origin, dict) else {}
    stored_regulatory = session.get(appmain._BATCH_REGULATORY_CONTEXT_SESSION_KEY)
    regulatory_context = appmain._batch_regulatory_context_from_form(
        {"regulatory_destination_country": (stored_regulatory.get("destination_country") or "BG")
            if isinstance(stored_regulatory, dict) else "BG",
         "regulatory_effective_date": _flow_declaration_date(session)},
        fallback=stored_regulatory if isinstance(stored_regulatory, dict) else None,
    )
    form_snapshot, ocr_text = _agentic_finalization_form(appmain, files, review_state)
    if file_types:
        form_snapshot["flow_file_type_overrides"] = json.dumps(
            {str(file_id): dtype for file_id, dtype in sorted(file_types.items())},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    packet_input_hash = appmain._confirmed_packet_hash(files, form_snapshot, ocr_text)
    idempotency_key = appmain._confirmed_intake_idempotency_key(
        packet_input_hash=packet_input_hash,
        origin_config=origin_config,
        regulatory_context=regulatory_context,
    )
    language = get_lang()
    reservation = appmain.batch_processor.reserve_job(
        origin_config=origin_config,
        regulatory_context=regulatory_context,
        language=language,
        owner_id=session_id,
        tenant_id="default",
        intake_idempotency_key=idempotency_key,
        packet_input_hash=packet_input_hash,
        source_file_ids=tuple(
            file_id
            for row in files
            if (file_id := appmain._batch_row_id(row)) is not None
        ),
    )
    reserved_job = appmain.batch_processor.jobs.get(reservation.job_id)
    finalization_request = appmain._ConfirmedBatchFinalizationRequest(
        job_id=reservation.job_id,
        session_id=session_id,
        files=tuple(dict(row) if isinstance(row, dict) else row for row in files),
        form=form_snapshot,
        ocr_text=ocr_text,
        origin_config=origin_config,
        regulatory_context=regulatory_context,
        language=language,
        packet_input_hash=packet_input_hash,
        retention_epoch=appmain._retention_epoch_by_job.get(reservation.job_id, 0),
        file_type_overrides=tuple(sorted(file_types.items())),
        locked_file_type_ids=tuple(sorted(file_types)),
        extraction_profile_name=reserved_job.extraction_profile_name if reserved_job is not None else None,
        extraction_profile_version=reserved_job.extraction_profile_version if reserved_job is not None else None,
    )
    if reservation.created:
        appmain._launch_confirmed_batch_finalization(finalization_request)
    else:
        existing_job = appmain.batch_processor.jobs.get(reservation.job_id)
        if existing_job is not None and existing_job.status in {
            appmain.JobStatus.BLOCKED_BEFORE_DECISION,
            appmain.JobStatus.ERROR,
        }:
            existing_job.status = appmain.JobStatus.PROCESSING
            existing_job.error = None
            existing_job.provisional_decision_preview = None
            existing_job.packet_finalization.stage = (
                appmain.PacketFinalizationStage.QUEUED
            )
            existing_job.packet_finalization.status = (
                appmain.PacketFinalizationStatus.QUEUED
            )
            existing_job.packet_finalization.percent = 0
            existing_job.packet_finalization.completed_at = None
            existing_job.packet_finalization.safe_message = ""
            appmain.batch_processor.save_authorized_job(existing_job)
            appmain._launch_confirmed_batch_finalization(finalization_request)
    return reservation.job_id


def _scan_view(session, *, error_message: str = "") -> ScanView:
    """Build the current scan projection without starting finalization."""

    appmain = _appmain()
    session_id = _session_id(session)
    files = list(appmain.get_session_batch_files(session_id))
    ocr_files = _ocr_file_states(appmain, files)
    file_ids = tuple(file_id for file_id, *_rest in ocr_files if isinstance(file_id, int))
    file_type_overrides = _seed_scan_file_types(
        session,
        ocr_files,
        triage_types=appmain.cached_scan_triage_types(file_ids),
        review_state_types=_review_state_scan_file_types(appmain, files),
    )

    job_id = str(session.get(_FLOW_JOB_SESSION_KEY) or "")
    job = _flow_job(session, job_id) if job_id else None

    matrix = None
    unknown_documents: tuple[str, ...] = ()
    type_overrides: dict[str, str] = {}
    if job is not None and job.document_bundle is not None:
        matrix = comparison_matrix_for_job(job)
        type_overrides = _effective_type_overlays(job)
        unknown_documents = tuple(
            card.filename for card in _unknown_document_cards(job)
        )
    if job is not None:
        job_id = job.job_id
    preview_bundles = appmain.cached_scan_preview_bundles(file_ids, job_id)
    reextracting = False
    if job_id:
        with _scan_reextract_lock:
            state = _scan_reextract_state.get(job_id)
        reextracting = bool(state and state.get("status") == "running")
    return build_scan_view(
        ocr_files=ocr_files,
        job=job,
        matrix=matrix,
        unknown_documents=unknown_documents,
        type_overrides=type_overrides,
        file_type_overrides=file_type_overrides,
        reextracting=reextracting,
        error_message=error_message,
        reserved_job_id=job_id if job is None else "",
        preview_bundles=preview_bundles,
    )


def _flagged_job_ids(session) -> set[str]:
    raw = session.get(_FLOW_FLAGGED_SESSION_KEY)
    return set(raw) if isinstance(raw, list) else set()


def _diffs_seen_job_ids(session) -> set[str]:
    raw = session.get(_FLOW_DIFFS_SEEN_KEY)
    return set(raw) if isinstance(raw, list) else set()


def _mark_diffs_seen(session, job_id: str) -> None:
    seen = _diffs_seen_job_ids(session)
    seen.add(job_id)
    session[_FLOW_DIFFS_SEEN_KEY] = sorted(seen)


def _reviewed_values_for_job(job: BatchJob) -> dict[str, str]:
    ledger = job.packet_snapshot_ledger
    if ledger is None or not ledger.snapshots:
        return {}
    snapshot = ledger.current_snapshot
    return dict(getattr(snapshot, "reviewed_values", {}) or {})


def _ensure_flow_review_state(job: BatchJob) -> bool:
    """Initialize the packet snapshot so flow review commands can append."""

    ledger = job.packet_snapshot_ledger
    if ledger is not None and ledger.snapshots:
        return True
    if job.document_bundle is None:
        return False
    from customs_assistant.batch.document_intelligence.review_state import (
        initialize_packet_review_state,
    )

    new_ledger, command_log = initialize_packet_review_state(
        packet_id=job.job_id,
        owner_id=job.owner_id,
        bundle=job.document_bundle,
        validation_report=job.document_validation_report,
        reviewed_ocr_draft=job.reviewed_ocr_draft,
        reviewed_ocr_rows=job.reviewed_ocr_rows,
    )
    job.packet_snapshot_ledger = new_ledger
    job.packet_review_command_log = command_log
    return True


def _persist_initialized_flow_review_state(
    appmain, job: BatchJob, *, had_snapshot: bool
) -> None:
    """Persist a snapshot created on a diffs GET/pick for an existing blocked job."""

    if had_snapshot or job.packet_snapshot_ledger is None:
        return
    appmain.batch_processor.save_authorized_job(job)


_PACKET_INCONSISTENCY_ERROR = (
    "Resolve the highlighted packet inconsistency before classification."
)
_MISSING_EVIDENCE_ERROR = "Resolve the missing evidence before classification."
_EXTRACTION_REVIEW_REQUIRED_ERROR = (
    "Packet validation needs reviewer confirmation before customs decisions can start."
)
_NO_NORMALIZED_LINES_ERROR = (
    "Document bundle was present but no normalized declaration lines could be produced; "
    "reviewer action required."
)
_PARTIAL_DECISION_ERROR = (
    "Some customs decision checks require review. Completed results are preserved."
)
_SNAPSHOT_UNAVAILABLE_ERROR = "Reviewed packet snapshot is not available."
_IDEMPOTENCY_REUSE_ERROR = "idempotency key was reused with a different payload"
_RESUME_INVALID_JOB_STATUS_ERROR = (
    "Only an awaiting-review packet can enter the approved decision stage."
)
_RESUME_STAGE_NOT_RUNNABLE_ERROR = (
    "The approved decision stage requires operator review before retry."
)
_RESUME_STORAGE_ERROR = "approved-stage resume requires durable batch storage"
_RESUME_SNAPSHOT_NOT_APPROVED_ERROR = (
    "The current packet snapshot does not have an active approval."
)
_INPUTS_CHANGED_ERROR = "Packet inputs changed; refresh decisions for the current approved revision."

_BLOCKING_JOB_ERRORS: frozenset[str] = frozenset(
    {
        _PACKET_INCONSISTENCY_ERROR,
        _MISSING_EVIDENCE_ERROR,
        # Finalization parks unapproved evidence here. This is a review gate,
        # not a failed provider call; provisional suggestions may still run.
        _EXTRACTION_REVIEW_REQUIRED_ERROR,
        _NO_NORMALIZED_LINES_ERROR,
    }
)


def _flow_review_error_message(exc: BaseException) -> str:
    """Return a localized reviewer-facing error for a diffs command failure."""

    return _localize_job_error(str(exc)) or str(exc)


def _localize_job_error(message: str) -> str:
    """Map known English job errors to flow.* copy; hide unknown English.

    Unknown English strings map to ``flow.error_proceed_failed``. ``flow.draft_blocked``
    remains the copy for a draft that is waiting on packet review.
    """

    raw = str(message or "").strip()
    if not raw:
        return ""
    mapping = {
        _PACKET_INCONSISTENCY_ERROR: "flow.error_packet_inconsistency",
        _MISSING_EVIDENCE_ERROR: "flow.error_missing_evidence",
        _SNAPSHOT_UNAVAILABLE_ERROR: "flow.error_snapshot_unavailable",
        _NO_NORMALIZED_LINES_ERROR: "flow.error_no_lines",
        _PARTIAL_DECISION_ERROR: "flow.error_partial_decision",
        _IDEMPOTENCY_REUSE_ERROR: "flow.error_review_conflict",
        _RESUME_INVALID_JOB_STATUS_ERROR: "flow.error_resume_not_runnable",
        _RESUME_STAGE_NOT_RUNNABLE_ERROR: "flow.error_resume_not_runnable",
        _RESUME_STORAGE_ERROR: "flow.error_resume_storage",
        _RESUME_SNAPSHOT_NOT_APPROVED_ERROR: "flow.error_resume_not_approved",
    }
    key = mapping.get(raw)
    if key:
        return t(key)
    if any(ord(ch) > 127 for ch in raw):
        return raw
    return t("flow.error_proceed_failed")


def _job_error_is_blocking(message: str) -> bool:
    return str(message or "").strip() in _BLOCKING_JOB_ERRORS


def _flow_diffs_error_body(job: BatchJob, job_id: str, error_message: str) -> object:
    """Render the diffs body with an in-page error instead of replacing the screen."""

    return render_flow_diffs_body(
        job_id,
        comparison_matrix_for_job(job),
        _unknown_document_cards(job),
        job=job, error_message=error_message,
    )


def _had_flow_snapshot(job: BatchJob) -> bool:
    ledger = job.packet_snapshot_ledger
    return ledger is not None and bool(ledger.snapshots)


def _draft_ready(job: BatchJob) -> bool:
    status = getattr(getattr(job, "status", None), "value", "")
    return bool(job.items) and status in {"complete", "awaiting_review", "processing"}


def _draft_refresh_state(job: BatchJob) -> str:
    """Classify visible Draft output freshness without blanking old results."""

    preview = current_preview(job)
    if preview is not None and not (job.packet_snapshot_ledger and job.packet_snapshot_ledger.active_approval):
        if preview.status == "running":
            elapsed = (datetime.datetime.now(datetime.UTC) - preview.started_at).total_seconds()
            return "refreshing" if elapsed < 310 else "failed"
        return "provisional" if preview.status == "completed" else "failed"
    error = str(getattr(job, "error", "") or "").strip()
    if getattr(job.status, "value", "") == "error":
        return "failed"
    # An input edit parks pending lines and sets a freshness marker. It is not
    # evidence that classification or calculations ran and failed.
    ledger = job.packet_snapshot_ledger
    if (ledger is None or ledger.active_approval is None) and (
        not error or error == _INPUTS_CHANGED_ERROR
    ):
        return "unavailable"
    if (error and error not in {_INPUTS_CHANGED_ERROR, _PARTIAL_DECISION_ERROR}
            and error not in _BLOCKING_JOB_ERRORS):
        return "failed"
    if not _draft_ready(job):
        return "refreshing" if _draft_pipeline_waiting(job) else "unavailable"
    if not job.decision_outputs_stale and _draft_results_match_current_approval(job):
        return "fresh"
    if _draft_pipeline_waiting(job):
        return "refreshing"
    if error and error != _INPUTS_CHANGED_ERROR:
        return "failed"
    return "stale"


def _draft_pipeline_waiting(job: BatchJob) -> bool:
    """Return whether classification was started and the draft should keep polling.

    After Diffs Continue the job often stays ``blocked_before_decision`` until
    the resume worker claims it. That must still poll. Stop only when there is
    no approval, the job is in ``error``, or resume persisted a non-packet
    failure (so the parked page can show that error instead of spinning).
    """

    ledger = job.packet_snapshot_ledger
    approved = ledger is not None and ledger.active_approval is not None
    if not approved:
        return False
    if not job.decision_outputs_stale and _draft_results_match_current_approval(job):
        return False
    status = getattr(getattr(job, "status", None), "value", "")
    if status == "error":
        return False
    raw_error = str(getattr(job, "error", "") or "").strip()
    if raw_error and raw_error not in _BLOCKING_JOB_ERRORS and raw_error != _INPUTS_CHANGED_ERROR:
        return False
    return True


def _draft_skip_diffs(session, job_id: str) -> bool:
    return (
        job_id not in _diffs_seen_job_ids(session)
        and job_id not in _flagged_job_ids(session)
    )


async def _get_draft_exchange_quote(currency: str, customs_date: datetime.date) -> CustomsExchangeRateQuote:
    """Retrieve a dated quote through the existing currency boundary."""
    service = None
    try:
        service = CurrencyService()
        return await service.get_customs_exchange_rate_quote(currency, customs_date, declaration_currency="EUR")
    except Exception:
        # An unavailable estimate is recoverable; never log commercial inputs.
        return CustomsExchangeRateQuote(transaction_currency=currency, declaration_currency="EUR",
            requested_customs_date=customs_date, customs_reference_date=customs_date,
            status="not_available", reason="lookup_failed")
    finally:
        if service is not None:
            service.close()


def _draft_body(session, job: BatchJob, *, auto_quote: bool = True) -> object:
    job = preview_view(job)
    if not _draft_ready(job) and job.document_bundle is None:
        raw_error = str(getattr(job, "error", "") or "")
        waiting = _draft_pipeline_waiting(job)
        skip_diffs = _draft_skip_diffs(session, job.job_id)
        if waiting:
            return render_flow_draft_pending(
                job.job_id,
                error_message="",
                blocked=False,
                skip_diffs=skip_diffs,
            )
        return render_flow_draft_pending(
            job.job_id,
            error_message=_localize_job_error(raw_error) or t("flow.draft_blocked"),
            blocked=True,
            skip_diffs=skip_diffs,
        )
    if not job.items:
        job = job.model_copy(deep=True)
        ensure_job_packet_review_state(job)
    draft_items = list(job.items) or job.provisional_draft_items()
    from customs_assistant.misv.bg415a.job_adapter import bg415a_export_state_for_job

    state = bg415a_export_state_for_job(job)
    lodging_office = (
        state.lodging_office_code or state.reviewer_profile.lodging_office_code or ""
    )
    matrix = comparison_matrix_for_job(job)
    flagged = job.job_id in _flagged_job_ids(session)
    diffs_seen = job.job_id in _diffs_seen_job_ids(session)
    return render_flow_draft_body(
        job.job_id,
        items=draft_items,
        matrix=matrix,
        worksheet=job.declaration_valuation_worksheet,
        flagged=flagged,
        lodging_office=lodging_office,
        reviewed_values=_reviewed_values_for_job(job),
        diffs_seen=diffs_seen,
        show_atr_note=packet_has_atr_evidence_from_job(job),
        job=job,
        refresh_state=_draft_refresh_state(job),
        auto_quote=auto_quote,
        origin_explicitly_unknown=origin_is_explicitly_unknown(job),
    )


def _line_item(job: BatchJob, line_number: int) -> object | None:
    items = _line_items(job, line_number)
    return items[0] if items else None


def _line_items(job: BatchJob, line_number: int) -> list[object]:
    """Return every displayed draft item addressed by one line number."""

    return [
        item
        for item in preview_view(job).items
        if int(getattr(item, "line_number", -1)) == line_number
    ]


def _reviewed_source_row_id(job: BatchJob, item: object) -> str:
    """Resolve one Draft item to exactly one current reviewed source row.

    The displayed normalized line ID is not a reviewed-row identity. Legacy
    items without ``source_line_id`` may use an exact source ID or one unique
    normalized-to-source mapping already retained on the job.
    """

    ledger = job.packet_snapshot_ledger
    if ledger is None or not ledger.snapshots:
        raise ValueError("Reviewed packet snapshot is not available for this draft row.")
    source_ids = [row.line_id for row in ledger.current_snapshot.reviewed_rows]
    source_id = str(getattr(item, "source_line_id", "") or "").strip()
    if source_id:
        if source_ids.count(source_id) == 1:
            return source_id
        raise ValueError("The draft row source identity is not available in the current reviewed packet.")

    normalized_id = str(getattr(item, "line_id", "") or "").strip()
    if source_ids.count(normalized_id) == 1:
        return normalized_id
    mapped_source_ids = {
        str(line.source_line_id)
        for line in job.normalized_declaration_lines
        if line.line_id == normalized_id and source_ids.count(str(line.source_line_id)) == 1
    }
    if len(mapped_source_ids) == 1:
        return next(iter(mapped_source_ids))
    raise ValueError(
        "The draft row has no unambiguous reviewed source identity. Refresh Draft and select the source row."
    )


def _declaration_context(job: BatchJob) -> tuple[object, dict[str, str], dict[str, object]]:
    """Return (readiness_check, xml values per path, field source records)."""

    from customs_assistant.misv.bg415a.export_service import (
        check_bg415a_draft_export_readiness,
    )
    from customs_assistant.misv.bg415a.job_adapter import (
        build_bg415a_field_source_records,
        build_bg415a_mapping_context_for_job,
        build_bg415a_metadata_profile_payload_for_job,
    )
    from customs_assistant.misv.bg415a.wip_export import (
        build_work_in_progress_bg415a_xml,
        current_draft_xml_lines,
        job_has_draft_lines,
    )

    current_lines = current_draft_xml_lines(job)
    readiness_check = check_bg415a_draft_export_readiness(
        batch_id=job.job_id,
        lines=current_lines or None,
        metadata_profile_data=build_bg415a_metadata_profile_payload_for_job(job, lines=current_lines),
        mapping_context=build_bg415a_mapping_context_for_job(job, lines=current_lines),
    )
    xml_values: dict[str, str] = {}
    if job_has_draft_lines(job):
        xml_values = xml_path_values(build_work_in_progress_bg415a_xml(job).xml_bytes, individual_fields=True)
    if job.bg415a_export_state is not None:
        xml_values.update(job.bg415a_export_state.declaration_field_overrides)
    return readiness_check, xml_values, build_bg415a_field_source_records(job)


def _reviewer_edited_paths(job: BatchJob) -> frozenset[str]:
    state = job.bg415a_export_state
    if state is None:
        return frozenset()
    edited_keys = {command.field_key for command in state.setup_audit_commands}
    return frozenset(state.declaration_field_overrides) | frozenset(
        xml_path
        for xml_path, form_key in EDITABLE_XML_PATHS.items()
        if form_key in edited_keys
    )


def _declaration_body(job: BatchJob) -> object:
    from app.pages.batch_flow.declaration import add_declaration_review_context

    readiness_check, xml_values, records = _declaration_context(job)
    from customs_assistant.misv.bg415a.field_catalog import get_bg415a_field_catalog

    sections = build_declaration_field_views(
        get_bg415a_field_catalog(),
        xml_values=xml_values,
        field_sources=records,
        reviewer_edited_paths=_reviewer_edited_paths(job),
    )
    sections = add_declaration_review_context(sections, job)
    missing_required = sum(
        1
        for _, views in sections
        for view in views
        if view.status == "missing"
    )
    return render_declaration_body(
        job.job_id, sections, missing_required=missing_required
    )


def _taric_review_data(job: BatchJob, item: object) -> tuple[object, object, bool]:
    """Use the master workbench projection; keep archived analysis read-only."""
    job = preview_view(job)
    from types import SimpleNamespace
    from app.pages.batch.fasthtml_routes import _classification_workbench_data

    workbenches = list(job.declaration_classification_workbenches or job.classification_workbenches)
    historical = False
    if job.decision_outputs_stale and not getattr(item, "classification_reasoning", None):
        for archive in reversed(job.decision_output_history):
            matches = [
                candidate
                for candidate in archive.items
                if (getattr(item, "line_id", None) and candidate.line_id == item.line_id)
                or (getattr(item, "source_line_id", None) and candidate.source_line_id == item.source_line_id)
            ]
            if not getattr(item, "line_id", None) and not getattr(item, "source_line_id", None):
                matches = [candidate for candidate in archive.items if candidate.line_number == item.line_number]
            if len(matches) == 1 and matches[0].classification_reasoning:
                item = matches[0].model_copy(update={"line_number": item.line_number}, deep=True)
                workbenches = list(archive.classifications)
                historical = True
                break
    if not workbenches and not getattr(item, "taric_code", None):
        candidates = [
            candidate for candidate in job.provisional_draft_items() if candidate.line_number == item.line_number
        ]
        if len(candidates) == 1:
            item = candidates[0]
    matches = [
        w
        for w in workbenches
        if (
            getattr(item, "line_id", None)
            and (w.line_id == item.line_id or item.line_id in w.classification_group_member_line_ids)
        )
        or (getattr(item, "source_line_id", None) and w.source_line_id == item.source_line_id)
    ]
    if not matches:
        matches = [
            w for w in workbenches if any(c.taric_code == getattr(item, "taric_code", None) for c in w.candidates)
        ]
    data = item.model_dump()
    if len(matches) == 1:
        # Keep nested evidence contracts typed; dict conversion loses the
        # comparison in the side sheet's attribute-based renderer.
        return item, matches[0], historical
    projected = _classification_workbench_data(data)
    projected["candidates"] = [SimpleNamespace(**candidate) for candidate in projected.get("candidates", [])]
    return item, SimpleNamespace(**projected), historical


def _taric_sheet_definitions(item: object, workbench: object | None) -> dict[str, str]:
    """Reuse master's hierarchy and CN/TARIC nomenclature display sources."""
    from app.pages.batch.fasthtml_routes import _classification_nomenclature_description, _classification_workbench_data
    from app.pages.chat.fasthtml_routes import _get_hierarchy_descriptions

    data = item.model_dump()
    projected = _classification_workbench_data(data)
    codes = {str(getattr(item, "taric_code", "") or "")}
    codes.update(str(getattr(c, "taric_code", "")) for c in getattr(workbench, "candidates", ()))
    result: dict[str, str] = {}
    for raw in sorted(codes):
        code = "".join(c for c in raw if c.isdigit())
        if len(code) < 2:
            continue
        hierarchy = _get_hierarchy_descriptions(code)
        for size, key in ((2, "chapter"), (4, "heading"), (6, "subheading")):
            if len(code) >= size and hierarchy.get(key):
                result[code[:size]] = hierarchy[key]
        for size in (8, 10):
            if len(code) >= size:
                candidate_data = data
                if code != str(getattr(item, "taric_code", "")):
                    candidate = next((c for c in getattr(workbench, "candidates", ()) if c.taric_code == code), None)
                    candidate_data = {"taric_description": getattr(candidate, "description", "")}
                description = _classification_nomenclature_description(
                    candidate_data, projected, code, level_length=size
                )
                if description:
                    result[code[:size]] = description
    return result


def _persist_declaration_field(session, job: BatchJob, xml_path: str, value: str) -> bool:
    """Persist one reviewer edit into the BG415A export state with audit."""

    if xml_path in {"packet.invoice.invoice_date", "packet.transport.vessel_or_vehicle"}:
        if not value:
            return False
        field_key = xml_path.removeprefix("packet.")
        if not _ensure_flow_review_state(job):
            return False
        revision = _log_revision(job)
        try:
            appended = append_packet_review_command(
                job, actor_id=_session_id(session) or "reviewer", expected_revision=revision,
                command_type=ReviewCommandType.CORRECT_FACT, target_id=field_key,
                field_key=field_key, after_value=value, reason="flow_declaration_field_correction",
                idempotency_key=f"declaration:{field_key}:{hashlib.sha256(value.encode()).hexdigest()}:r{revision}",
            )
            if appended:
                _appmain().batch_processor.save_reviewed_job(job, expected_revision=revision)
            return True
        except ValueError:
            return False
    form_key = EDITABLE_XML_PATHS.get(xml_path)
    from customs_assistant.misv.bg415a.export_state import (
        Bg415ASetupAuditCommand,
        merge_bg415a_state_values,
    )
    from customs_assistant.misv.bg415a.job_adapter import bg415a_export_state_for_job

    appmain = _appmain()
    state = bg415a_export_state_for_job(job)
    from lxml import etree

    from customs_assistant.misv.bg415a.declaration_edits import apply_declaration_edits, validate_declaration_edit
    from customs_assistant.misv.bg415a.wip_export import build_work_in_progress_bg415a_xml

    try:
        value = validate_declaration_edit(xml_path, value)
        if form_key is None:
            root = etree.fromstring(build_work_in_progress_bg415a_xml(job).xml_bytes)
            apply_declaration_edits(root, {xml_path: value})
            overrides = dict(state.declaration_field_overrides)
            overrides[xml_path] = value
            updated_state = state.model_copy(update={"declaration_field_overrides": overrides})
        else:
            values = state_form_values(state)
            values[form_key] = value
            updated_state = merge_bg415a_state_values(state, values)
            overrides = dict(state.declaration_field_overrides)
            if value:
                overrides.pop(xml_path, None)
            else:
                overrides[xml_path] = ""
            updated_state = updated_state.model_copy(update={"declaration_field_overrides": overrides})
    except ValueError:
        return False
    setup_commands = list(updated_state.setup_audit_commands)
    setup_commands.append(
        Bg415ASetupAuditCommand(
            command_id=f"bg415a-setup:{job.job_id}:{uuid.uuid4().hex}",
            actor_id=_session_id(session) or "reviewer",
            field_key=form_key or xml_path,
            value_sha256=hashlib.sha256(value.strip().encode()).hexdigest(),
            occurred_at=datetime.datetime.now(datetime.UTC),
        )
    )
    job.bg415a_export_state = updated_state.model_copy(
        update={"setup_audit_commands": tuple(setup_commands)}
    )
    appmain.batch_processor.save_authorized_job(job)
    return True


def _export_modal(job: BatchJob) -> object:
    readiness_check, _xml_values, _records = _declaration_context(job)
    readiness = readiness_check.readiness
    blocking_issues = getattr(readiness, "blocking_issues", None)
    if blocking_issues is None:
        blocking_issues = tuple(
            issue
            for issue in getattr(readiness, "issues", ())
            if str(getattr(issue, "severity", "")).lower() == "blocking"
        )
    blocking = tuple(
        str(getattr(issue, "message", "") or getattr(issue, "issue_id", ""))
        for issue in blocking_issues
    )
    warnings_left = any(
        str(getattr(issue, "severity", "")).lower() != "blocking"
        for issue in getattr(readiness, "issues", ())
    )
    from customs_assistant.misv.bg415a.wip_export import work_in_progress_bg415a_filename

    return render_export_modal(
        job.job_id,
        can_download=True,
        missing_labels=blocking,
        has_warnings=warnings_left,
        lodging_office_missing=False,
        filename_hint=work_in_progress_bg415a_filename(job),
    )


def render_flow_entry_page(session) -> object:
    """Render the upload entry wrapped in the app layout and readiness banner.

    ``GET /batch`` and ``GET /batch/flow`` share this so the landing-page
    Batch Mode link opens the agentic flow without dropping the runtime
    readiness banner that existing tests and operators rely on.
    """

    appmain = _appmain()
    return appmain.layout(
        Div(
            RuntimeReadinessBanner(appmain._current_runtime_readiness()),
            Div(
                render_flow_upload_page(_session_files(session)),
                id="batch-view",
            ),
        ),
        show_demo_banner=False,
    )


def _error_fragment(message: str) -> object:
    from customs_assistant.observability.journey import mark_outcome
    mark_outcome("failure")
    emit_event("flow.action.rejected", status=TelemetryStatus.FAILURE,
               safe_details={"reason_code": "validation_rejected"})
    return Div(P(message), cls="flow-banner flow-banner-err")


def register_batch_flow_routes(rt) -> None:
    """Register all agentic batch-flow routes on the FastHTML router.

    Args:
        rt: The FastHTML route decorator from ``create_app``.
    """

    @rt("/batch/flow")
    async def get(session):
        return render_flow_entry_page(session)

    @rt("/batch/flow/upload")
    async def post(files: list[UploadFile], session):
        appmain = _appmain()
        session_id = _session_id(session)
        upload_files = files if isinstance(files, list) else [files]
        existing = list(appmain.get_session_batch_files(session_id))
        current_session_bytes = sum(
            len(row.get("content", b"") or b"") for row in existing
        )
        existing_upload_keys = appmain._batch_upload_keys(existing)
        upload_sequence = len(existing)
        intake_job_id = appmain.declaration_intake_job_id(session_id)
        upload_actor = appmain.declaration_upload_actor(session_id)
        for upload in upload_files:
            if not isinstance(upload, UploadFile) or not upload.filename:
                continue
            content = await upload.read()
            incoming_key = appmain._batch_upload_key(
                upload.filename, hashlib.sha256(content).hexdigest()
            )
            if incoming_key is not None and incoming_key in existing_upload_keys:
                continue
            try:
                validated = appmain.validate_upload(
                    upload.filename, content, current_session_bytes
                )
            except appmain.UploadValidationError as exc:
                return Div(
                    _error_fragment(str(exc)),
                    render_flow_file_list(
                        list(appmain.get_session_batch_files(session_id))
                    ),
                    id="flow-file-list",
                )
            upload_sequence += 1
            intake_record = appmain.create_declaration_intake_record(
                filename=validated.filename,
                content=validated.content,
                mime_type=validated.mime_type,
                session_id=session_id,
                upload_actor=upload_actor,
                intake_job_id=intake_job_id,
                upload_sequence=upload_sequence,
            )
            current_session_bytes += validated.size_bytes
            uploaded_row = appmain.batch_files.insert(
                filename=validated.filename,
                content=validated.content,
                is_primary=False,
                session_id=session_id,
                checksum_sha256=intake_record.checksum_sha256,
                source_type=intake_record.source_type,
                upload_actor=intake_record.upload_actor,
                intake_job_id=intake_record.intake_job_id,
                evidence_id=intake_record.evidence_id,
                mime_type=intake_record.mime_type,
                size_bytes=intake_record.size_bytes,
                storage_uri=intake_record.storage_uri or "",
                immutable_lineage_json=intake_record.lineage_json(),
                ocr_artifact_ref_json="",
                ocr_review_draft_ref_json="",
                review_state_json="",
            )
            from customs_assistant.observability.journey import journey_context
            with journey_context(document_id=str(uploaded_row["id"])):
                emit_event("flow.document.retained", status=TelemetryStatus.SUCCESS,
                           safe_details={"file_id": int(uploaded_row["id"])})
            if incoming_key is not None:
                existing_upload_keys.add(incoming_key)
        emit_event("flow.upload.completed", status=TelemetryStatus.SUCCESS,
                   safe_details={"file_count": len(_session_files(session))})
        return _htmx_redirect("/batch/flow")

    @rt("/batch/flow/file/{file_id}/primary")
    async def post(file_id: int, session):
        appmain = _appmain()
        appmain._set_primary_batch_file(_session_id(session), file_id)
        return _htmx_redirect("/batch/flow")

    @rt("/batch/flow/file/{file_id}/delete")
    async def post(file_id: int, session):
        appmain = _appmain()
        session_id = _session_id(session)
        retention = getattr(appmain, "batch_retention_service", None)
        if retention is not None and getattr(retention, "raw_repository", None) is appmain.batch_files:
            retention.delete_file(
                owner_id=session_id,
                tenant_id="default",
                file_id=file_id,
            )
        else:
            appmain.batch_files.delete_for_owner(session_id, file_id)
        appmain._clear_ocr_file_cache(file_id)
        return render_flow_upload_page(
            list(appmain.get_session_batch_files(session_id))
        )

    @rt("/batch/flow/analyze")
    async def post(request, session):
        appmain = _appmain()
        session_id = _session_id(session)
        files = list(appmain.get_session_batch_files(session_id))
        if not files:
            return _error_fragment(t("flow.error_no_files"))
        primary = appmain._explicit_primary_batch_file(files)
        if primary is None:
            return _error_fragment(t("flow.error_no_primary"))
        form = await request.form()
        try:
            declaration_date = datetime.date.fromisoformat(
                str(form.get("regulatory_effective_date") or datetime.date.today().isoformat()))
        except ValueError:
            return _error_fragment(t("flow.declaration_date_invalid"))
        session["flow_declaration_date"] = declaration_date.isoformat()
        session.pop(_FLOW_JOB_SESSION_KEY, None)
        if appmain._ordered_ocr_batch_files(files):
            appmain._start_ocr_batch_tasks(files, session_id)
        else:
            job_id = _auto_confirm_and_start(appmain, session, files)
            if job_id:
                session[_FLOW_JOB_SESSION_KEY] = job_id
        return _htmx_redirect("/batch/flow/scan")

    @rt("/batch/flow/scan")
    async def get(session):
        appmain = _appmain()
        view = _scan_view(session)
        return appmain.layout(
            render_flow_scan_page(view),
        )

    @rt("/batch/flow/scan/log")
    async def get(session):
        return render_scan_log_panel(_scan_view(session))

    @rt("/batch/flow/scan/list")
    async def get(session, job_id: str = ""):
        _remember_flow_job_id(session, job_id or "")
        job_id = str(session.get(_FLOW_JOB_SESSION_KEY) or "")
        if job_id:
            with _scan_reextract_lock:
                state = dict(_scan_reextract_state.get(job_id) or {})
            if state.get("status") == "done":
                with _scan_reextract_lock:
                    _scan_reextract_state.pop(job_id, None)
                return _hx_scan_panel_fragment(render_scan_list_panel(_scan_view(session)))
            if state.get("status") == "error":
                with _scan_reextract_lock:
                    _scan_reextract_state.pop(job_id, None)
                error_key = (
                    "flow.error_reextract_ocr_missing"
                    if state.get("error") == "ocr_missing"
                    else "flow.error_reextract_failed"
                )
                return _hx_scan_panel_fragment(
                    render_scan_list_panel(
                        _scan_view(session, error_message=t(error_key))
                    )
                )
        view = _scan_view(session)
        if view.phase == "ready_types":
            _logger.info(
                "flow.scan.list.types_phase has_session_job=%s",
                bool(session.get(_FLOW_JOB_SESSION_KEY)),
            )
        return _hx_scan_panel_fragment(render_scan_list_panel(view))

    @rt("/batch/flow/file/{file_id}/type")
    async def post(request, file_id: int, session):
        appmain = _appmain()
        form = await request.form()
        document_type = _posted_scan_document_type(form, file_id=file_id)
        if document_type not in FLOW_SCAN_TYPE_VALUES:
            return _hx_scan_panel_fragment(
                render_scan_list_panel(
                    _scan_view(
                        session,
                        error_message=t("flow.error_invalid_document_type"),
                    )
                )
            )
        files = list(appmain.get_session_batch_files(_session_id(session)))
        row = _scan_file_row_by_id(appmain, files, file_id)
        document_type = _normalized_scan_type_for_file(appmain, row, document_type)
        _persist_scan_file_types(appmain, session, files, {file_id: document_type})
        types = _scan_file_types(session)
        types[file_id] = document_type
        _store_scan_file_types(session, types)
        return _hx_scan_panel_fragment(render_scan_list_panel(_scan_view(session)))

    @rt("/batch/flow/scan/confirm")
    async def post(request, session):
        view = _scan_view(session)
        if view.phase in {"ready_diffs", "ready_draft"} and view.job_id:
            return _hx_scan_panel_fragment(render_scan_list_panel(view))
        if view.phase != "ready_types":
            return _hx_scan_panel_fragment(render_scan_list_panel(view))
        form = await request.form()
        posted_types, has_invalid_type = _posted_scan_file_type_overrides(form)
        if has_invalid_type:
            return _hx_scan_panel_fragment(
                render_scan_list_panel(
                    _scan_view(
                        session,
                        error_message=t("flow.error_invalid_document_type"),
                    )
                )
            )
        appmain = _appmain()
        files = list(appmain.get_session_batch_files(_session_id(session)))
        if posted_types:
            posted_types = {
                file_id: _normalized_scan_type_for_file(
                    appmain,
                    _scan_file_row_by_id(appmain, files, file_id),
                    document_type,
                )
                for file_id, document_type in posted_types.items()
            }
            _persist_scan_file_types(appmain, session, files, posted_types)
            # Type saves create revisioned draft bindings. Finalization must not
            # reuse the pre-save rows and try to create those drafts again.
            files = list(appmain.get_session_batch_files(_session_id(session)))
            types = _scan_file_types(session)
            types.update(posted_types)
            _store_scan_file_types(session, types)
            view = _scan_view(session)
        if not scan_completed_files_have_types(view):
            return _hx_scan_panel_fragment(
                render_scan_list_panel(
                    _scan_view(session, error_message=t("flow.error_types_unconfirmed"))
                )
            )
        job_id = _auto_confirm_and_start(appmain, session, files)
        if job_id:
            session[_FLOW_JOB_SESSION_KEY] = job_id
        return _hx_scan_panel_fragment(render_scan_list_panel(_scan_view(session)))

    @rt("/batch/flow/file/{file_id}/preview")
    async def get(file_id: int, session, page: int = 1):
        appmain = _appmain()
        row = appmain._get_session_batch_file(_session_id(session), file_id)
        if not row:
            return PlainTextResponse("Not found", status_code=404)
        filename = str(appmain._batch_row_value(row, "filename", "") or "")
        mime = str(appmain._batch_row_value(row, "mime_type", "") or "")
        return render_document_preview(file_id, filename, mime, page=max(1, page))

    @rt("/batch/flow/ocr/retry")
    async def post(session):
        appmain = _appmain()
        files = list(appmain.get_session_batch_files(_session_id(session)))
        appmain._start_ocr_batch_tasks(files, _session_id(session), retry_failed=True)
        return render_scan_log_panel(_scan_view(session))

    @rt("/batch/flow/{job_id}/diffs")
    async def get(job_id: str, session):
        appmain = _appmain()
        job = _flow_job(session, job_id)
        if job is None:
            return PlainTextResponse("Job not found", status_code=404)
        return appmain.layout(
            _render_diffs_root(session, job),
        )

    @rt("/batch/flow/{job_id}/diffs/pick")
    async def post(request, job_id: str, session):
        appmain = _appmain()
        job = _flow_job(session, job_id)
        if job is None:
            return _htmx_ignore()
        # A failed compare-and-swap must not leave the cached packet edited.
        job = job.model_copy(deep=True)
        try:
            form = await request.form()
            field_key = str(form.get("field_key") or "")
            value = str(form.get("value") or form.get("origin_country") or "")
            origin_typed = str(form.get("origin_country") or "").strip()
            if field_key == "country.origin_country" and len(origin_typed) == 2:
                value = origin_typed.upper()
                origin_typed = value
            if not value.strip():
                if field_key == "country.origin_country":
                    matrix = comparison_matrix_for_job(job)
                    return Response(
                        origin_pick_status_partial(
                            job_id,
                            matrix,
                            _unknown_document_cards(job),
                            expected_revision=_log_revision(job),
                            message="",
                        ),
                        media_type="text/html",
                    )
                return _diffs_body_response(job, job_id)
            had_snapshot = _had_flow_snapshot(job)
            if not _ensure_flow_review_state(job):
                if field_key == "country.origin_country":
                    matrix = comparison_matrix_for_job(job)
                    return Response(
                        origin_pick_status_partial(
                            job_id,
                            matrix,
                            _unknown_document_cards(job),
                            expected_revision=_log_revision(job),
                            message=t("flow.error_review_pending"),
                        ),
                        media_type="text/html",
                    )
                return _diffs_body_response(
                    job, job_id, error_message=t("flow.error_review_pending")
                )
            _persist_initialized_flow_review_state(
                appmain, job, had_snapshot=had_snapshot
            )
            expected_revision = _log_revision(job)
            try:
                ensure_job_packet_review_state(job)
                expected_revision = _log_revision(job)
                appended = apply_diff_value_pick(
                    job,
                    field_key=field_key,
                    value=value,
                    actor_id=_session_id(session) or "reviewer",
                )
                if (
                    origin_typed
                    and field_key != "country.origin_country"
                    and origin_typed != value.strip()
                ):
                    apply_diff_value_pick(
                        job,
                        field_key="country.origin_country",
                        value=origin_typed,
                        actor_id=_session_id(session) or "reviewer",
                    )
                    appended = True
            except ValueError as exc:
                if field_key == "country.origin_country":
                    matrix = comparison_matrix_for_job(job)
                    return Response(
                        origin_pick_status_partial(
                            job_id,
                            matrix,
                            _unknown_document_cards(job),
                            expected_revision=_log_revision(job),
                            message=_flow_review_error_message(exc),
                        ),
                        media_type="text/html",
                    )
                return _diffs_body_response(
                    job, job_id, error_message=_flow_review_error_message(exc)
                )
            if appended:
                try:
                    appmain.batch_processor.save_reviewed_job(
                        job, expected_revision=expected_revision
                    )
                    job = _flow_job(session, job_id) or job
                except Exception:
                    _logger.exception("flow.diffs_pick_save_failed")
                    return _diffs_body_response(
                        _flow_job(session, job_id) or job, job_id, error_message=t("flow.error_review_pending")
                    )
            if field_key == "country.origin_country":
                try:
                    matrix = comparison_matrix_for_job(job)
                    return Response(
                        origin_pick_status_partial(
                            job_id, matrix, _unknown_document_cards(job), expected_revision=_log_revision(job)
                        ),
                        media_type="text/html",
                    )
                except Exception:
                    _logger.exception("flow.diffs_origin_status_failed")
                    return _diffs_body_response(job, job_id)
            return _diffs_body_response(job, job_id, updated_field_key=field_key)
        except Exception:
            _logger.exception("flow.diffs_pick_failed")
            return _diffs_body_response(
                job, job_id, error_message=t("flow.error_review_pending")
            )

    @rt("/batch/flow/{job_id}/diffs/origin/unknown")
    async def post(job_id: str, session):
        """Persist an origin-only insufficient-evidence decision via HTMX."""

        appmain = _appmain()
        job = _flow_job(session, job_id)
        if job is None:
            return _htmx_ignore()
        had_snapshot = _had_flow_snapshot(job)
        if not _ensure_flow_review_state(job):
            return _diffs_body_response(
                job, job_id, error_message=t("flow.error_review_pending")
            )
        _persist_initialized_flow_review_state(
            appmain, job, had_snapshot=had_snapshot
        )
        expected_revision = _log_revision(job)
        try:
            appended = apply_explicit_unknown_origin(
                job,
                actor_id=_session_id(session) or "reviewer",
            )
        except ValueError as exc:
            return _diffs_body_response(
                job, job_id, error_message=_flow_review_error_message(exc)
            )
        if appended:
            try:
                appmain.batch_processor.save_reviewed_job(
                    job, expected_revision=expected_revision
                )
                job = _flow_job(session, job_id) or job
            except Exception:
                _logger.exception("flow.diffs_origin_unknown_save_failed")
                return _diffs_body_response(
                    job, job_id, error_message=t("flow.error_review_pending")
                )
        else:
            appmain.batch_processor.save_authorized_job(job)
        matrix = comparison_matrix_for_job(job)
        return Response(
            origin_pick_status_partial(
                job_id,
                matrix,
                _unknown_document_cards(job),
                expected_revision=_log_revision(job),
                origin_explicitly_unknown=origin_is_explicitly_unknown(job),
                message=t("flow.diffs_origin_unknown_saved"),
            ),
            media_type="text/html",
        )

    @rt("/batch/flow/{job_id}/document/{document_id}/role")
    async def post(request, job_id: str, document_id: str, session):
        appmain = _appmain()
        job = _flow_job(session, job_id)
        if job is None:
            return _htmx_ignore()
        try:
            form = await request.form()
            role = str(form.get("role") or "")
            if role not in {"ignore", "support"}:
                return _diffs_body_response(job, job_id)
            ensure_job_packet_review_state(job)
            expected_revision = _log_revision(job)
            appended = append_packet_review_command(
                job,
                actor_id=_session_id(session) or "reviewer",
                expected_revision=expected_revision,
                command_type=ReviewCommandType.CONFIRM_DOCUMENT,
                target_id=document_id,
                reason="unknown_document_role_choice",
                field_key="document.role",
                after_value=role,
                idempotency_key=(
                    f"flow_doc_inclusion:{document_id}:{role}:{expected_revision}"
                ),
            )
            if appended:
                try:
                    appmain.batch_processor.save_reviewed_job(
                        job, expected_revision=expected_revision
                    )
                    job = _flow_job(session, job_id) or job
                except Exception:
                    _logger.exception("flow.diffs_role_save_failed")
                    return _diffs_body_response(
                        job, job_id, error_message=t("flow.error_review_pending")
                    )
            return _diffs_body_response(job, job_id)
        except ValueError as exc:
            return _diffs_body_response(
                job, job_id, error_message=_flow_review_error_message(exc)
            )
        except Exception:
            _logger.exception("flow.diffs_role_failed")
            return _diffs_body_response(
                job, job_id, error_message=t("flow.error_review_pending")
            )

    @rt("/batch/flow/{job_id}/document/{document_id}/type")
    async def post(request, job_id: str, document_id: str, session):
        appmain = _appmain()
        job = _flow_job(session, job_id)
        if job is None:
            return PlainTextResponse("Job not found", status_code=404)
        form = await request.form()
        source_file_id = source_file_id_for_document(job.document_bundle, document_id) if job.document_bundle else None
        document_type = _posted_scan_document_type(
            form, file_id=source_file_id, document_id=document_id,
        )
        if document_type not in FLOW_SCAN_TYPE_VALUES:
            return _hx_scan_panel_fragment(
                render_scan_list_panel(
                    _scan_view(
                        session,
                        error_message=t("flow.error_invalid_document_type"),
                    )
                )
            )
        bundle = job.document_bundle
        known_ids = {
            str(getattr(record, "document_id", "") or "")
            for record in (getattr(bundle, "documents", ()) or ())
        }
        if document_id not in known_ids:
            return _hx_scan_panel_fragment(
                render_scan_list_panel(
                    _scan_view(
                        session, error_message=t("flow.error_unknown_document")
                    )
                )
            )
        files = list(appmain.get_session_batch_files(_session_id(session)))
        row = _scan_file_row_by_id(appmain, files, source_file_id)
        document_type = _normalized_scan_type_for_file(appmain, row, document_type)
        if not _ensure_flow_review_state(job):
            return _hx_scan_panel_fragment(
                render_scan_list_panel(
                    _scan_view(session, error_message=t("flow.error_review_pending"))
                )
            )
        expected_revision = _log_revision(job)
        try:
            appended = append_packet_review_command(
                job,
                actor_id=_session_id(session) or "reviewer",
                expected_revision=expected_revision,
                command_type=ReviewCommandType.RECLASSIFY_DOCUMENT,
                target_id=document_id,
                reason="flow_scan_type_override",
                field_key="document.type",
                after_value=document_type,
                idempotency_key=f"flow_doc_type:{document_id}:{document_type}",
            )
        except ValueError as exc:
            return _hx_scan_panel_fragment(
                render_scan_list_panel(
                    _scan_view(session, error_message=str(exc))
                )
            )
        if appended:
            appmain.batch_processor.save_reviewed_job(
                job, expected_revision=expected_revision
            )
        if source_file_id is not None:
            types = _scan_file_types(session)
            types[source_file_id] = document_type
            _store_scan_file_types(session, types)
        return _hx_scan_panel_fragment(render_scan_list_panel(_scan_view(session)))

    @rt("/batch/flow/{job_id}/scan/continue")
    async def post(request, job_id: str, session):
        appmain = _appmain()
        job = _flow_job(session, job_id)
        if _request_already_left_scan(request) or job is None:
            return _htmx_ignore()
        form = await request.form()
        next_step = str(form.get("next") or "diffs").strip()
        retry_id = str(form.get("reextract_document_id") or "").strip()
        retry_document_ids = (retry_id,) if retry_id else ()
        try:
            displayed_revision = int(str(form.get("expected_revision", "-1")))
        except ValueError:
            displayed_revision = -1
        if retry_id and displayed_revision != _log_revision(job):
            return _hx_stay_on_scan_root(session, error_message=t("flow.review_revision_changed"))
        if next_step not in {"diffs", "draft"}:
            next_step = "diffs"
        if retry_id:
            with _scan_reextract_lock:
                if (_scan_reextract_state.get(job_id) or {}).get("status") == "running":
                    return _hx_stay_on_scan_root(session)
            if retry_id not in changed_scan_type_overrides(job.document_bundle, _type_overrides(job), retry_document_ids=retry_document_ids):
                return _hx_stay_on_scan_root(session, error_message=t("flow.error_invalid_document_type"))
            revision = _log_revision(job)
            current = _type_overrides(job).get(retry_id) or _document_type_for_id(job.document_bundle, retry_id)
            append_packet_review_command(job, actor_id=_session_id(session) or "reviewer",
                expected_revision=revision, command_type=ReviewCommandType.RECLASSIFY_DOCUMENT,
                target_id=retry_id, reason="flow_explicit_document_reextract", field_key="document.type",
                before_value=current, after_value=current,
                idempotency_key=f"flow_reextract:{retry_id}:{revision}")
            appmain.batch_processor.save_reviewed_job(job, expected_revision=revision)
        posted_types, has_invalid_type = _posted_scan_file_type_overrides(form)
        if has_invalid_type:
            return _hx_stay_on_scan_root(
                session,
                error_message=t("flow.error_invalid_document_type"),
            )
        posted_types = {key: value for key, value in posted_types.items() if value not in {"", "unknown"}}
        if posted_types:
            files = list(appmain.get_session_batch_files(_session_id(session)))
            normalized_types = {
                file_id: _normalized_scan_type_for_file(
                    appmain,
                    _scan_file_row_by_id(appmain, files, file_id),
                    document_type,
                )
                for file_id, document_type in posted_types.items()
            }
            if not _ensure_flow_review_state(job):
                return _hx_stay_on_scan_root(
                    session,
                    error_message=t("flow.error_review_pending"),
                )
            overlays = _type_overrides(job)
            expected_revision = _log_revision(job)
            save_expected_revision = expected_revision
            appended_any = False
            for file_id, document_type in sorted(normalized_types.items()):
                document_id = _document_id_for_scan_file(job.document_bundle, file_id)
                if document_id is None:
                    continue
                current_type = overlays.get(document_id) or _document_type_for_id(
                    job.document_bundle,
                    document_id,
                )
                if current_type == document_type:
                    continue
                try:
                    appended = append_packet_review_command(
                        job,
                        actor_id=_session_id(session) or "reviewer",
                        expected_revision=expected_revision,
                        command_type=ReviewCommandType.RECLASSIFY_DOCUMENT,
                        target_id=document_id,
                        reason="flow_scan_type_override",
                        field_key="document.type",
                        before_value=current_type or None,
                        after_value=document_type,
                        idempotency_key=f"flow_doc_type:{document_id}:{document_type}",
                    )
                except ValueError as exc:
                    return _hx_stay_on_scan_root(
                        session,
                        error_message=str(exc),
                    )
                if appended:
                    appended_any = True
                    expected_revision += 1
                    overlays[document_id] = document_type
            if appended_any:
                appmain.batch_processor.save_reviewed_job(
                    job,
                    expected_revision=save_expected_revision,
                )
            types = _scan_file_types(session)
            types.update(normalized_types)
            _store_scan_file_types(session, types)
        # Filename hints are display-only. Re-extract only when the reviewer
        # actually changed a type dropdown (RECLASSIFY_DOCUMENT overlays).
        overlays = _type_overrides(job)
        changed = changed_scan_type_overrides(job.document_bundle, overlays, retry_document_ids=retry_document_ids)
        if not changed:
            _prepare_flow_draft(appmain, job)
            return _scan_continue_redirect(session, job_id, next_step)
        if _changed_file_ids_missing_ocr(appmain, job, changed):
            return _hx_stay_on_scan_root(
                session,
                error_message=t("flow.error_reextract_ocr_missing"),
            )
        with _scan_reextract_lock:
            existing = _scan_reextract_state.get(job_id)
            if existing and existing.get("status") == "running":
                return _hx_stay_on_scan_root(session)
            _scan_reextract_state[job_id] = {"status": "running", "next": next_step}
        thread = threading.Thread(
            target=_run_scan_type_reextract,
            args=(job_id, _session_id(session), next_step, dict(overlays), retry_document_ids),
            daemon=True,
            name=f"scan-reextract-{job_id[:8]}",
        )
        thread.start()
        return _hx_stay_on_scan_root(session)

    @rt("/batch/flow/{job_id}/proceed")
    async def post(request, job_id: str, session):
        appmain = _appmain()
        job = _flow_job(session, job_id)
        if job is None:
            return _htmx_ignore()
        form = await request.form()
        mode = str(form.get("mode") or "resolve")
        try:
            displayed_revision = int(str(form.get("expected_revision", "-1")))
        except ValueError:
            displayed_revision = -1
        if displayed_revision != _log_revision(job):
            return _diffs_body_response(job, job_id, error_message=t("flow.review_revision_changed"))
        job = job.model_copy(deep=True)
        origin_typed = str(form.get("origin_country") or "").strip()
        if origin_typed:
            if len(origin_typed) == 2:
                origin_typed = origin_typed.upper()
            try:
                ensure_job_packet_review_state(job)
                expected_origin_revision = _log_revision(job)
                origin_appended = apply_diff_value_pick(
                    job,
                    field_key="country.origin_country",
                    value=origin_typed,
                    actor_id=_session_id(session) or "reviewer",
                )
                if origin_appended:
                    appmain.batch_processor.save_reviewed_job(
                        job, expected_revision=expected_origin_revision
                    )
            except ValueError as exc:
                _log_flow_proceed_failure(exc, "flow.proceed_origin_pick_failed")
                return _diffs_body_response(job, job_id, error_message=_flow_review_error_message(exc))

        ensure_job_packet_review_state(job)
        if job.packet_snapshot_ledger is None or not job.packet_snapshot_ledger.snapshots:
            return _diffs_body_response(
                job, job_id, error_message=t("flow.error_review_pending")
            )
        appmain.batch_processor.save_authorized_job(job)

        if mode == "flag":
            flagged = _flagged_job_ids(session)
            flagged.add(job_id)
            session[_FLOW_FLAGGED_SESSION_KEY] = sorted(flagged)

        if mode != "flag" and not _flow_ready_for_draft(job):
            return _diffs_body_response(job, job_id, error_message=t("flow.diffs_to_draft_blocked"))
        _prepare_flow_draft(appmain, job)
        _mark_diffs_seen(session, job_id)
        return _hx_draft_after_proceed(appmain, session, job)

    @rt("/batch/flow/{job_id}/draft")
    async def get(job_id: str, session):
        appmain = _appmain()
        job = _flow_job(session, job_id)
        if job is None:
            return PlainTextResponse("Job not found", status_code=404)
        if job_id not in _flagged_job_ids(session) and not _flow_ready_for_draft(job):
            return Response(status_code=303, headers={"Location": f"/batch/flow/{job_id}/diffs"})
        _prepare_flow_draft(appmain, job)
        page = render_flow_draft_page(
            job_id,
            _draft_body(session, job),
            skip_diffs=job_id not in _diffs_seen_job_ids(session)
            and job_id not in _flagged_job_ids(session),
        )
        return appmain.layout(page)

    @rt("/batch/flow/{job_id}/draft/body")
    async def get(job_id: str, session, known_state: str = ""):
        job = _flow_job(session, job_id)
        if job is None:
            return PlainTextResponse("Job not found", status_code=404)
        if known_state in {"unavailable", "stale"} and _draft_refresh_state(job) == known_state:
            return Response(status_code=204)
        return _draft_body(session, job)

    @rt("/batch/flow/{job_id}/draft/evidence")
    async def get(job_id: str, session, citation_id: str = "", revision: str = ""):
        """Preview a revision-bound source belonging to this authorized job and session."""
        import base64
        from fasthtml.common import A, Button, Img
        from app.pages.batch_flow.evidence_preview import render_evidence_region
        from app.pages.batch_flow.source_review import source_revision, stable_source_id

        appmain = _appmain()
        job = _flow_job(session, job_id)
        if job is None or job.document_bundle is None:
            return PlainTextResponse("Not found", status_code=404)
        job = preview_view(job)
        current_revision = source_revision(job)
        if not citation_id or revision != current_revision:
            return PlainTextResponse("Source citation is stale", status_code=409)
        target = None
        target_field = ""
        matrix = comparison_matrix_for_job(job)
        for field in matrix.fields:
            for source in field.sources:
                if stable_source_id(job_id, current_revision, field.field_key, source) == citation_id:
                    target, target_field = source, field.field_key
                    break
            if target is not None:
                break
        if target is None:
            for item in job.items or job.provisional_draft_items():
                for source in getattr(item, "source_provenance", ()) or ():
                    field_key = str(getattr(source, "field_path", "") or "goods.row")
                    if stable_source_id(job_id, current_revision, field_key, source) == citation_id:
                        target, target_field = source, field_key
                        break
                if target is not None:
                    break
        if target is None:
            return PlainTextResponse("Not found", status_code=404)
        source = target
        source_file_id = getattr(source, "source_file_id", None)
        document_name = str(getattr(source, "source_document", "") or "")
        document_id = str(getattr(source, "source_document_id", "") or "")
        record = next((d for d in job.document_bundle.documents
                       if source_file_id is not None and d.source_file_id == source_file_id
                       and ((document_name and d.filename == document_name)
                            or (document_id and document_id in {d.document_id, d.segment_id}))), None)
        if record is None:
            record = next((d for d in job.document_bundle.documents
                           if (document_name and d.filename == document_name)
                           or (document_id and document_id in {d.document_id, d.segment_id})), None)
        if source_file_id is None and record is not None:
            source_file_id = record.source_file_id
        if source_file_id is None:
            return PlainTextResponse("Not found", status_code=404)
        row = appmain._get_session_batch_file(_session_id(session), source_file_id)
        if row is None:
            return PlainTextResponse("Not found", status_code=404)
        page = _citation_preview_page(source, record)
        if page is None:
            return PlainTextResponse("Not found", status_code=404)
        content = appmain._batch_file_content(row)
        store = getattr(appmain, "_ocr_layout_artifact_store", None)
        rendered = None
        content_hash = hashlib.sha256(content).hexdigest()
        if record is not None and store is not None and record.source_content_sha256 == content_hash:
            for artifact_id in record.source_artifact_ids:
                try:
                    artifact = await asyncio.to_thread(store.load, artifact_id)
                    if artifact is not None and artifact.source_sha256 == content_hash:
                        rendered = await asyncio.to_thread(
                            render_evidence_region,
                            content,
                            artifact,
                            page,
                            source_region=str(getattr(source, "source_region", "") or ""),
                            table_id=str(getattr(source, "table_id", "") or ""),
                            row_number=getattr(source, "row_number", None),
                            cell_ids=tuple(getattr(source, "cell_ids", ()) or ()),
                            excerpt=str(getattr(source, "excerpt", "") or ""),
                        )
                except (OSError, ValueError):
                    continue
                if rendered:
                    break
        if rendered is None:
            fallback = render_document_preview(source_file_id, source_filename(document_name),
                                               str(appmain._batch_row_value(row, "mime_type", "")), page=page)
            label = t("flow.source_page_fallback")
            if getattr(source, "table_id", None):
                label += " · " + t("flow.source_table_fallback").format(table=getattr(source, "table_id"))
            return Div(P(label, cls="flow-hint"), fallback, cls="flow-source-preview")
        crop, crop_label = rendered
        crop_label = t("flow.source_table_level") if crop_label == "table-level source" else t("flow.source_region_verified")
        url = f"/batch/flow/file/{source_file_id}/preview?page={page}"
        return Div(Div(
            Button("×", hx_get="/batch/flow/modal/close", hx_target="#flow-modal", aria_label=t("flow.scan_preview_close")),
            P(source_filename(document_name), " · ", t("flow.source_page_label").format(page=page), " · ", crop_label),
            Img(src="data:image/png;base64," + base64.b64encode(crop).decode("ascii"),
                alt=str(getattr(source, "excerpt", "") or target_field), style="max-width:100%;height:auto"),
            A(t("flow.repair_open_document"), href=url, hx_get=url, hx_target="#flow-modal"),
            cls="flow-card flow-pad"), cls="flow-modal-back flow-preview-back")

    @rt("/batch/flow/{job_id}/diffs/repair")
    async def post(request, job_id: str, session):
        from app.pages.batch_flow.packet_issues import repair_issues, normalize_repair_value, apply_package_source_choice
        from customs_assistant.batch.document_intelligence.review_commands import ConfirmationReviewDecision
        original = _flow_job(session, job_id)
        if original is None:
            return PlainTextResponse("Job not found", status_code=404)
        job = original.model_copy(deep=True)
        form = await request.form()
        error = ""
        try:
            revision = int(str(form.get("expected_revision", "-1")))
            if revision != _log_revision(job):
                raise ValueError("revision_changed")
            issue = next((i for i in repair_issues(job) if i.issue_id == str(form.get("issue_id") or "")), None)
            if issue is None:
                raise ValueError("unknown_issue")
            if form.get("source_document"):
                apply_package_source_choice(job, issue, str(form["source_document"]), actor_id=_session_id(session) or "reviewer")
            elif issue.confirmation_id:
                action = str(form.get("action") or "")
                if action not in {"confirm", "correct", "reject"}:
                    raise ValueError("invalid_action")
                reason = str(form.get("reason") or "").strip()
                if not reason and (issue.source_references or issue.evidence_options):
                    reason = f"reviewer_{action}_cited_interpretation"
                value = str(form.get("value") or "").strip()
                if not value and action != "reject":
                    raise ValueError("empty_value")
                if issue.field_keys == ["invoice.tax_amount"] and action != "reject":
                    from customs_assistant.core.money import parse_money_amount
                    amount = parse_money_amount(value)
                    if amount is None or not amount.currency or amount.amount < 0:
                        raise ValueError("invalid_tax_amount")
                decision = ConfirmationReviewDecision(status="rejected" if action == "reject" else "confirmed", value=value, reason=reason)
                key = f"flow.confirmation.{issue.confirmation_id}"
                append_packet_review_command(job, actor_id=_session_id(session) or "reviewer", expected_revision=revision,
                    command_type=ReviewCommandType.CORRECT_FACT, target_id=key, field_key=key,
                    after_value=decision.model_dump_json(), reason=reason)
            else:
                for field in issue.field_keys:
                    if not field.startswith("package."):
                        continue
                    value = str(form.get(field) or "").strip()
                    if not value:
                        raise ValueError("empty_value")
                    value = normalize_repair_value(field, value)
                    append_packet_review_command(job, actor_id=_session_id(session) or "reviewer", expected_revision=_log_revision(job),
                        command_type=ReviewCommandType.CORRECT_FACT, target_id=field, field_key=field,
                        after_value=value, reason="packet_source_correction")
            _appmain().batch_processor.save_reviewed_job(job, expected_revision=revision)
        except (ValueError, RuntimeError) as exc:
            job = _flow_job(session, job_id) or original
            error = t("flow.review_revision_changed" if str(exc) == "revision_changed" or type(exc).__name__ == "ReviewRevisionConflict" else "flow.error_invalid_value")
        return _diffs_body_response(job, job_id, error_message=error)

    @rt("/batch/flow/{job_id}/draft/review-field")
    async def post(request, job_id: str, session):
        return await _save_draft_review(request, job_id, session, action="field")

    @rt("/batch/flow/{job_id}/draft/candidate")
    async def post(request, job_id: str, session):
        return await _save_draft_review(request, job_id, session, action="candidate")

    @rt("/batch/flow/{job_id}/draft/calculate")
    async def post(request, job_id: str, session):
        return await _save_draft_review(request, job_id, session, action="calculate")

    @rt("/batch/flow/{job_id}/draft/preview")
    async def post(request, job_id: str, session):
        return await _save_draft_review(request, job_id, session, action="preview")

    @rt("/batch/flow/{job_id}/draft/date")
    async def post(request, job_id: str, session):
        return await _save_draft_review(request, job_id, session, action="date")

    @rt("/batch/flow/{job_id}/draft/refresh")
    async def post(job_id: str, session):
        """Retry the current approval-bound Draft refresh without new input."""

        appmain = _appmain()
        job = _flow_job(session, job_id)
        if job is None:
            return PlainTextResponse("Job not found", status_code=404)
        try:
            _maybe_schedule_flow_resume(appmain, job)
        except RuntimeError as exc:
            _log_flow_proceed_failure(exc, "flow.draft_refresh_retry_failed")
            return _draft_body(session, job)
        return _draft_body(session, job)

    @rt("/batch/flow/{job_id}/draft/exchange-rates")
    async def post(request, job_id: str, session):
        form = await request.form()
        job = _flow_job(session, job_id)
        if job is None:
            return PlainTextResponse("Job not found", status_code=404)
        job = job.model_copy(deep=True)
        quotes = {}
        for index, item in enumerate(job.items):
            view = build_draft_valuation(item, job.regulatory_context.effective_date)
            if view.invoice_currency == "EUR" or not view.invoice_currency or view.customs_date is None or view.invoice_amount is None:
                continue
            expected = item.model_copy(deep=True)
            key = (view.invoice_currency, view.customs_date)
            if key not in quotes:
                quotes[key] = await _get_draft_exchange_quote(*key)
            state = item.draft_valuation_state or DraftValuationState()
            item.draft_valuation_state = state.model_copy(update={"quote": quotes[key]})
            _appmain().batch_processor.save_authorized_item(job, item_index=index, expected_item=expected)
        # A concurrent revision can reject the quote write. Do not emit another
        # load-triggered request from its response and lock every page action.
        latest = _flow_job(session, job_id) or job
        declaration = str(request.headers.get("HX-Current-URL", "")).split("?")[0].endswith("/declaration")
        body = _declaration_body(latest) if declaration else _draft_body(session, latest, auto_quote=False)
        line_number = str(form.get("line_number") or "")
        if line_number.isdigit():
            current = _line_item(latest, int(line_number))
            if current is not None:
                sheet = render_value_sheet(job_id, current, worksheet=latest.declaration_valuation_worksheet, job=latest, target="#flow-decl-body" if declaration else "#flow-draft-body")
                sheet.attrs["hx-swap-oob"] = "outerHTML"
                return body, sheet
        return body

    @rt("/batch/flow/sheet/close")
    async def get(session):
        return render_closed_sheet()

    @rt("/batch/flow/{job_id}/sheet/{kind}/{line_number}")
    async def get(job_id: str, kind: str, line_number: int, session, request):
        job = _flow_job(session, job_id)
        if job is None:
            return PlainTextResponse("Job not found", status_code=404)
        item = _line_item(job, line_number)
        if item is None:
            return PlainTextResponse("Line not found", status_code=404)
        if kind == "taric":
            item, workbench, historical = _taric_review_data(job, item)
            definitions = await asyncio.to_thread(_taric_sheet_definitions, item, workbench)
            return render_taric_sheet(job_id, item, workbench=workbench, definitions=definitions, historical=historical, job=job)
        if kind == "origin":
            return render_origin_sheet(
                job_id,
                item,
                job=job,
                packet_default=_diffs_picked_origin_country(job),
            )
        return render_value_sheet(
            job_id, item, worksheet=job.declaration_valuation_worksheet, job=job,
            target="#flow-decl-body" if str(request.headers.get("HX-Current-URL", "")).split("?")[0].endswith("/declaration") else "#flow-draft-body",
        )

    @rt("/batch/flow/{job_id}/line/{line_number}/override")
    async def post(request, job_id: str, line_number: int, session):
        from customs_assistant.batch.models import BatchReviewerOverrideRecord

        appmain = _appmain()
        job = _flow_job(session, job_id)
        if job is None:
            return PlainTextResponse("Job not found", status_code=404)
        job = preview_view(job)
        item = _line_item(job, line_number)
        if item is None:
            return PlainTextResponse("Line not found", status_code=404)
        form = await request.form()
        kind = str(form.get("kind") or "")
        value = str(form.get("value") or "").strip()
        if kind == "duty_retry":
            # Retry enrichment without treating the click as tariff approval.
            from customs_assistant.batch.decision_pipeline import duty_lookup_context

            if value != str(item.taric_code or ""):
                return _draft_body(session, job)
            expected = item.model_copy(deep=True)
            item_index = job.items.index(item)
            job = job.model_copy(deep=True)
            item = job.items[item_index]
            dispatch, proofs = duty_lookup_context(bundle=job.document_bundle, item=item)
            await _refresh_line_duty_with_job_context(job, item, dispatch_country=dispatch, proof_types=proofs)
            appmain.batch_processor.save_authorized_item(job, item_index=item_index, expected_item=expected)
            return _draft_body(session, _flow_job(session, job_id) or job)
        if kind == "value_components":
            def value_error(message: str) -> Response:
                return Response(to_xml(_error_fragment(message)), media_type="text/html", headers={"HX-Retarget": "#flow-value-error", "HX-Reswap": "innerHTML"})

            current_date = job.regulatory_context.effective_date
            view = build_draft_valuation(item, current_date)
            if str(form.get("valuation_basis") or "") != draft_valuation_basis(item, view.customs_date):
                return value_error(t("flow.draft_value_stale"))
            amount_basis = str(form.get("amount_basis") or "")
            baseline_item = item.model_copy(deep=True)
            job = job.model_copy(deep=True)
            item_index = next(i for i, row in enumerate(job.items) if row.line_number == line_number)
            item = job.items[item_index]
            if amount_basis in {"invoice", "eur"}:
                try:
                    amount = Decimal(str(form.get("invoice_eur" if amount_basis == "eur" else "invoice_amount") or ""))
                    apply_draft_invoice_amount(item, amount, amount_basis, current_date, reviewer=_session_id(session) or "reviewer")
                    view = build_draft_valuation(item, current_date)
                except (ValueError, InvalidOperation):
                    return value_error(t("flow.error_invalid_value"))
            if view.base_eur is None and amount_basis != "invoice":
                return value_error(t("flow.draft_fx_missing"))
            try:
                changes = {name: Decimal(str(form.get(name) or "0")) for name in ("transport_eur", "insurance_eur")}
                state = DraftValuationState(**{**(item.draft_valuation_state or DraftValuationState()).model_dump(), **changes})
            except (ValueError, InvalidOperation):
                return value_error(t("flow.error_invalid_value"))
            reviewed_costs = set()
            for cost in ("transport", "insurance"):
                amount = changes[f"{cost}_eur"]
                if not draft_cost_confirmation_required(item, view, cost, amount):
                    continue
                reason = str(form.get(f"{cost}_reason") or "").strip()
                if str(form.get(f"confirm_{cost}") or "") != "on" or not 3 <= len(reason) <= 500:
                    return value_error(t("flow.draft_cost_confirmation_required"))
                state.confirmations[cost] = DraftCostConfirmation(
                    amount_eur=amount, context_sha256=draft_cost_context(item), reason=reason,
                )
                reviewed_costs.add(cost)
            expected = baseline_item
            for name, amount in changes.items():
                old = getattr(item.draft_valuation_state, name, None)
                if old is None and amount == getattr(view, name).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP):
                    # Merely displaying a default does not confirm a cost fact.
                    setattr(state, name, None)
                    continue
                cost = name.removesuffix("_eur")
                if old != amount or cost in reviewed_costs:
                    item.draft_valuation_override_records.append(BatchReviewerOverrideRecord(
                        override_id=f"flow-estimate:{uuid.uuid4().hex}", field_path=f"draft_valuation_state.{name}",
                        old_value=str(old) if old is not None else None, new_value=str(amount), scope="item",
                        reviewer_identity=_session_id(session) or "reviewer",
                        reason=("flow_draft_estimate_adjustment: additional line cost to EU border; "
                                + state.confirmations[cost].reason)))
            item.draft_valuation_state = state
            item.user_edited = True
            if not appmain.batch_processor.save_authorized_item(job, item_index=item_index, expected_item=expected):
                return value_error(t("flow.draft_value_stale"))
            current = _flow_job(session, job_id) or job
            body = _declaration_body(current) if str(request.headers.get("HX-Current-URL", "")).split("?")[0].endswith("/declaration") else _draft_body(session, current)
            return body, render_closed_sheet(oob=True)
        if kind not in {"duty", "origin"} and not value:
            return _error_fragment(t("flow.error_empty_override"))

        baseline_item = item.model_copy(deep=True)
        item_index = job.items.index(item)
        job = job.model_copy(deep=True)
        item = job.items[item_index]
        field_path = ""
        old_value: str | None = None
        refresh_duty = False
        if kind == "taric":
            def taric_error(message: str) -> Response:
                return Response(to_xml(_error_fragment(message)), media_type="text/html",
                    headers={"HX-Retarget": "#flow-taric-error", "HX-Reswap": "innerHTML"})

            digits = "".join(value.split())
            if len(digits) != 10 or not digits.isascii() or not digits.isdigit():
                return taric_error(t("flow.error_invalid_taric"))
            from customs_assistant.core.duty_service import TaricDutyService, DeclarabilityStatus

            try:
                verified = await TaricDutyService().check_declarable_status(
                    digits, reference_date=job.regulatory_context.effective_date)
            except Exception:
                return taric_error(t("flow.taric_verification_unavailable"))
            if verified.status is not DeclarabilityStatus.AVAILABLE or verified.is_declarable is None:
                return taric_error(t("flow.taric_verification_unavailable"))
            if verified.is_declarable is not True:
                return taric_error(t("flow.taric_not_declarable"))
            field_path = "taric_code"
            old_value = item.taric_code
            item.taric_code = digits
            item.classification_candidate_confirmed = True
            refresh_duty = True
        elif kind == "origin":
            country = value.upper() or None
            if country is not None and (len(country) != 2 or not country.isalpha()):
                return _error_fragment(t("flow.error_invalid_origin"))
            existing_override = latest_explicit_origin_override(item)
            if (
                existing_override is not None
                and effective_origin(item).country == country
            ):
                return _draft_body(session, job), render_closed_sheet(oob=True)
            field_path = "origin_country"
            old_value = effective_origin(item).country
            item.origin_country = country
            item.origin_country_source = "explicit"
            refresh_duty = True
        elif kind == "value":
            try:
                amount = float(value.replace(",", "."))
            except ValueError:
                return _error_fragment(t("flow.error_invalid_value"))
            if amount < 0:
                return _error_fragment(t("flow.error_invalid_value"))
            field_path = "customs_value"
            old_value = (
                f"{item.customs_value:.2f}" if item.customs_value is not None else None
            )
            item.customs_value = amount
            recalculate_line_duty_amount(item)
        elif kind == "duty":
            try:
                percent = parse_duty_percent(value)
            except ValueError:
                return Response(to_xml(_error_fragment(t("flow.error_invalid_duty_rate"))), media_type="text/html",
                                headers={"HX-Retarget": "#flow-draft-save-status", "HX-Reswap": "innerHTML"})
            field_path = "duty_rate_override"
            old_value = (
                f"{item.duty_rate:g}" if item.duty_rate is not None else None
            )
            apply_manual_duty_percent(item, percent)
        else:
            return _error_fragment(t("flow.error_invalid_override_kind"))

        record = BatchReviewerOverrideRecord(
            override_id=f"flow-override:{uuid.uuid4().hex}",
            field_path=field_path,
            old_value=old_value,
            new_value=(country if kind == "origin" else value),
            scope="item",
            reviewer_identity=_session_id(session) or "reviewer",
            reason="flow_draft_manual_override",
        )
        if kind == "origin":
            item.origin_override_records.append(record)
        else:
            item.valuation_override_records.append(record)
        item.user_edited = True
        item_index = job.items.index(item)
        expected_item = None
        if refresh_duty:
            # Persist the reviewer decision before awaiting external work.
            if not appmain.batch_processor.save_authorized_item(job, item_index=item_index, expected_item=baseline_item):
                return Response(to_xml(_error_fragment(t("flow.draft_value_stale"))), media_type="text/html",
                                headers={"HX-Retarget": "#flow-origin-error" if kind == "origin" else "#flow-sheet", "HX-Reswap": "innerHTML"})
            expected_item = item.model_copy(deep=True)
            job = job.model_copy(deep=True)
            item = job.items[item_index]
        if refresh_duty:
            from customs_assistant.batch.decision_pipeline import duty_lookup_context

            if item.duty_rate_override is not None:
                mark_manual_duty_rate_for_review(item)
            else:
                dispatch_country, proof_types = duty_lookup_context(
                    bundle=job.document_bundle,
                    item=item,
                )
                await _refresh_line_duty_with_job_context(
                    job,
                    item,
                    dispatch_country=dispatch_country,
                    proof_types=proof_types,
                )
        appmain.batch_processor.save_authorized_item(
            job, item_index=item_index, expected_item=expected_item,
        )
        job = _flow_job(session, job_id) or job
        if kind == "duty":
            if str(form.get("refresh_draft") or "") == "1":
                return _draft_body(session, job)
            return render_draft_save_status()
        return _draft_body(session, job), render_closed_sheet(oob=True)

    @rt("/batch/flow/{job_id}/draft/field")
    async def post(request, job_id: str, session):
        appmain = _appmain()
        job = _flow_job(session, job_id)
        if job is None:
            return PlainTextResponse("Job not found", status_code=404)
        form = await request.form()
        field_key = str(form.get("field_key") or "").strip()
        value = str(form.get("value") or "").strip()
        if field_key == "invoice.total_amount" and preview_view(job).items:
            job = preview_view(job)
            original = job.model_copy(deep=True)
            edited = job.model_copy(deep=True)
            if str(form.get("valuation_basis") or "") != draft_invoice_basis(job.items, job.regulatory_context.effective_date):
                return _error_fragment(t("flow.draft_value_stale"))
            try:
                amount = ExactCustomsNumber.parse(value, locale="bg" if get_lang() == "bg" else "en").value
                if amount is None:
                    raise ValueError("missing amount")
                source_text = _display_value(comparison_matrix_for_job(job), _reviewed_values_for_job(job), "invoice.total_amount")
                source_text = source_text.upper().replace(str(job.items[0].currency or "").upper(), "").strip()
                source_total = ExactCustomsNumber.parse(source_text, locale=None).value if source_text else None
                line_total = draft_invoice_total(edited.items, edited.regulatory_context.effective_date)
                header_total = draft_invoice_header_total(edited.items, edited.regulatory_context.effective_date, source_total)
                if line_total is None or header_total is None:
                    raise ValueError("line amounts unavailable")
                amount = line_total + amount - header_total
                amounts = allocate_draft_invoice_total(edited.items, amount, edited.regulatory_context.effective_date)
                for row, allocated in zip(edited.items, amounts):
                    apply_draft_invoice_amount(row, allocated, "invoice", edited.regulatory_context.effective_date,
                                               reviewer=_session_id(session) or "reviewer")
            except (ValueError, InvalidOperation):
                return _error_fragment(t("flow.error_invalid_value"))
            if not appmain.batch_processor.save_authorized_draft_values(edited, expected_job=original):
                return _error_fragment(t("flow.draft_value_stale"))
            body = _draft_body(session, _flow_job(session, job_id) or edited)
            return Response(to_xml(body), media_type="text/html",
                            headers={"HX-Retarget": "#flow-draft-body", "HX-Reswap": "outerHTML"})
        if field_key == "lodging_office":
            if not _persist_declaration_field(session, job, _LODGING_XML_PATH, value):
                return _error_fragment(t("flow.error_field_not_editable"))
            return render_draft_save_status()
        if not field_key:
            return _error_fragment(t("flow.error_empty_override"))
        if not _ensure_flow_review_state(job):
            return _error_fragment(t("flow.error_review_pending"))
        expected_revision = _log_revision(job)
        try:
            if field_key in COMPARISON_FIELD_KEYS:
                if not value:
                    return render_draft_save_status()
                appended = apply_diff_value_pick(
                    job,
                    field_key=field_key,
                    value=value,
                    actor_id=_session_id(session) or "reviewer",
                    reason="flow_draft_field_correction",
                )
            elif field_key in _DRAFT_FREE_TEXT_KEYS:
                digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]
                appended = append_packet_review_command(
                    job,
                    actor_id=_session_id(session) or "reviewer",
                    expected_revision=expected_revision,
                    command_type=ReviewCommandType.CORRECT_FACT,
                    target_id=field_key,
                    field_key=field_key,
                    after_value=value,
                    reason="flow_draft_field_correction",
                    idempotency_key=(
                        f"flow_draft_field:{field_key}:{digest}:r{expected_revision}"
                    ),
                )
            else:
                return _error_fragment(t("flow.error_field_not_editable"))
        except ValueError as exc:
            return _error_fragment(_flow_review_error_message(exc))
        if appended:
            appmain.batch_processor.save_reviewed_job(
                job, expected_revision=expected_revision
            )
            emit_event("flow.draft.field.saved", status=TelemetryStatus.SUCCESS,
                       safe_details={"field": field_key, "expected_revision": expected_revision,
                                     "revision": _log_revision(job)})
            job = _flow_job(session, job_id) or job
            if field_key in COMPARISON_FIELD_KEYS:
                try:
                    _refresh_revised_draft(
                        appmain,
                        job,
                        actor_id=_session_id(session) or "reviewer",
                    )
                except (RuntimeError, ValueError) as exc:
                    _log_flow_proceed_failure(exc, "flow.draft_refresh_start_failed")
                    return _error_fragment(
                        "Draft edit saved, but refreshed results could not start. Retry from Draft."
                    )
        return render_draft_save_status()

    @rt("/batch/flow/{job_id}/line/{line_number}/goods")
    async def post(request, job_id: str, line_number: int, session):
        appmain = _appmain()
        job = _flow_job(session, job_id)
        if job is None:
            return PlainTextResponse("Job not found", status_code=404)
        form = await request.form()
        source_row_id = str(form.get("source_row_id") or "")
        if source_row_id:
            job = job.model_copy(deep=True)
            try:
                revision = int(str(form.get("expected_revision", "-1")))
                if revision != _log_revision(job):
                    raise ValueError("revision_changed")
                ledger = job.packet_snapshot_ledger
                if ledger is None or sum(r.line_id == source_row_id for r in ledger.current_snapshot.reviewed_rows) != 1:
                    raise ValueError("unknown_source_row")
                field = str(form.get("field") or "")
                from app.pages.batch_flow.packet_issues import normalize_repair_value
                value = normalize_repair_value(field, str(form.get("value") or ""))
                changed = apply_diff_value_pick(job, field_key=f"goods-line:{source_row_id}:{field}",
                    value=value, actor_id=_session_id(session) or "reviewer",
                    reason="flow_draft_goods_edit")
                if changed:
                    appmain.batch_processor.save_reviewed_job(job, expected_revision=revision)
                body = _draft_body(session, job, auto_quote=False)
            except (ValueError, RuntimeError) as exc:
                latest = _flow_job(session, job_id) or job
                body = _draft_body(session, latest, auto_quote=False)
                key = "flow.review_revision_changed" if str(exc) in {"revision_changed", "unknown_source_row"} or type(exc).__name__ == "ReviewRevisionConflict" else "flow.error_invalid_value"
                from app.review_issue_localization import review_issue_field_label
                label = review_issue_field_label(f"goods.{str(form.get('field') or '')}")
                body.children = (Div(f"{label}: {t(key)}", role="alert", cls="flow-banner flow-banner-warn"), *body.children)
            return Response(to_xml(body), media_type="text/html",
                headers={"HX-Retarget": "#flow-draft-body", "HX-Reswap": "outerHTML"})
        matching_items = _line_items(job, line_number)
        if not matching_items:
            return PlainTextResponse("Line not found", status_code=404)
        if len(matching_items) != 1:
            return _error_fragment("The displayed line number is ambiguous; refresh Draft before editing.")
        item = matching_items[0]
        form = await request.form()
        field = str(form.get("field") or "").strip()
        value = str(form.get("value") or "").strip()
        if field == "line_number":
            try:
                item.line_number = int(value)
            except ValueError:
                return _error_fragment(t("flow.error_empty_override"))
            item.user_edited = True
            appmain.batch_processor.save_authorized_item(
                job, item_index=job.items.index(item)
            )
            return render_draft_save_status()
        if field not in {"description", "quantity", "package_count", "net_mass", "gross_mass"}:
            return _error_fragment(t("flow.error_invalid_override_kind"))
        parsed_quantity: ExactCustomsNumber | None = None
        if field == "description":
            if not value:
                return _error_fragment(t("flow.error_empty_override"))
        elif field == "quantity":
            try:
                parsed_quantity = ExactCustomsNumber.parse(value, locale="en")
                if parsed_quantity.value is None or not parsed_quantity.value.is_finite():
                    raise ValueError("quantity is not finite")
            except ValueError:
                return _error_fragment(t("flow.error_invalid_value"))
        if not _ensure_flow_review_state(job):
            if field == "description":
                item.description = value
            elif field == "quantity" and parsed_quantity is not None:
                item.quantity = float(parsed_quantity.value)
            else:
                setattr(item, field, value or None)
            item.user_edited = True
            appmain.batch_processor.save_authorized_item(
                job, item_index=job.items.index(item)
            )
            return render_draft_save_status()
        try:
            source_row_id = _reviewed_source_row_id(job, item)
        except ValueError as exc:
            return _error_fragment(str(exc))
        expected_revision = _log_revision(job)
        try:
            current_row = next(
                row
                for row in job.packet_snapshot_ledger.current_snapshot.reviewed_rows
                if row.line_id == source_row_id
            )
            proposed_value = (
                value
                if field != "quantity" or parsed_quantity is None
                else parsed_quantity.canonical
            )
            if field in {"package_count", "net_mass", "gross_mass"} and not value:
                proposed_value = None
            current_value = (
                current_row.quantity.canonical if field == "quantity" and current_row.quantity is not None
                else getattr(current_row, field)
            )
            if current_value == proposed_value:
                appended = False
            else:
                edit_fields: dict[str, object] = {field: proposed_value}
                if field in {"package_count", "net_mass", "gross_mass"} and not value:
                    edit_fields[field] = None
                    edit_fields["clear_fields"] = (field,)
                appended = append_packet_review_command(
                    job,
                    actor_id=_session_id(session) or "reviewer",
                    expected_revision=expected_revision,
                    command_type=ReviewCommandType.EDIT_GOODS_ROW,
                    target_id=source_row_id,
                    field_key=field,
                    reason="flow_draft_goods_edit",
                    idempotency_key=(
                        f"flow_goods:{source_row_id}:{field}:"
                        f"{hashlib.sha256(value.encode('utf-8')).hexdigest()[:16]}"
                        f":r{expected_revision}"
                    ),
                    **edit_fields,
                )
        except ValueError as exc:
            return _error_fragment(_flow_review_error_message(exc))
        if appended:
            appmain.batch_processor.save_reviewed_job(
                job, expected_revision=expected_revision
            )
            job = _flow_job(session, job_id) or job
            item = next(
                (
                    candidate
                    for candidate in job.items
                    if str(getattr(candidate, "source_line_id", "") or "") == source_row_id
                ),
                item,
            )
        if field == "description":
            item.description = value
        elif field == "quantity" and parsed_quantity is not None:
            item.quantity = float(parsed_quantity.value)
        else:
            setattr(item, field, value or None)
        item.user_edited = True
        appmain.batch_processor.save_authorized_item(
            job, item_index=job.items.index(item)
        )
        if appended:
            job = _flow_job(session, job_id) or job
            try:
                _refresh_revised_draft(
                    appmain,
                    job,
                    actor_id=_session_id(session) or "reviewer",
                )
            except (RuntimeError, ValueError) as exc:
                _log_flow_proceed_failure(exc, "flow.draft_refresh_start_failed")
                return _error_fragment(
                    "Draft edit saved, but refreshed results could not start. Retry from Draft."
                )
        return render_draft_save_status()

    @rt("/batch/flow/{job_id}/declaration")
    async def get(job_id: str, session):
        appmain = _appmain()
        job = _flow_job(session, job_id)
        if job is None:
            return PlainTextResponse("Job not found", status_code=404)
        page = render_flow_declaration_page(job_id, _declaration_body(job))
        return appmain.layout(page)

    @rt("/batch/flow/{job_id}/declaration/field")
    async def post(request, job_id: str, session):
        job = _flow_job(session, job_id)
        if job is None:
            return PlainTextResponse("Job not found", status_code=404)
        form = await request.form()
        xml_path = str(form.get("xml_path") or "")
        value = str(form.get("value") or "").strip()
        reopen_export = str(form.get("reopen_export") or "") == "true"
        if not _persist_declaration_field(session, job, xml_path, value):
            return Response(to_xml(_error_fragment(t("flow.decl_invalid_edit"))), media_type="text/html", headers={"HX-Retarget": "#flow-decl-error", "HX-Reswap": "innerHTML"})
        job = _flow_job(session, job_id) or job
        if reopen_export:
            return _export_modal(job)
        return _declaration_body(job)

    @rt("/batch/flow/{job_id}/export/modal")
    async def get(job_id: str, session):
        job = _flow_job(session, job_id)
        if job is None:
            return PlainTextResponse("Job not found", status_code=404)
        if _draft_refresh_state(job) == "refreshing":
            return PlainTextResponse(t("flow.draft_recalculating_title"), status_code=409)
        return _export_modal(job)

    @rt("/batch/flow/modal/close")
    async def get(session):
        return Div()

    @rt("/batch/flow/{job_id}/export/xml")
    async def get(job_id: str, session):
        from customs_assistant.misv.bg415a.wip_export import (
            WorkInProgressBg415AExportError,
            build_work_in_progress_bg415a_xml,
        )

        job = _flow_job(session, job_id)
        if job is None:
            return PlainTextResponse("Job not found", status_code=404)
        if _draft_refresh_state(job) == "refreshing":
            return PlainTextResponse(t("flow.draft_recalculating_title"), status_code=409)
        try:
            export = build_work_in_progress_bg415a_xml(job)
        except WorkInProgressBg415AExportError as exc:
            _log_flow_proceed_failure(exc, "flow.export.rejected")
            return PlainTextResponse(str(exc), status_code=409)
        emit_event("flow.export.generated", status=TelemetryStatus.EXPORTED,
                   safe_details={"action": "work_in_progress_xml"}, metadata={"draft_only": True, "incomplete": True})
        return Response(
            content=export.xml_bytes,
            media_type="application/xml",
            headers={
                "Content-Disposition": f'attachment; filename="{export.filename}"',
                "X-BG415A-Draft-Only": "true",
                "X-BG415A-Incomplete": "true",
            },
        )
