"""Screen 2 — document list while the packet is read and classified.

The narration is a deterministic projection of pipeline state (OCR execution
states, packet finalization stage, document bundle triage, comparison matrix)
into bilingual log lines. Field-level mismatches belong on the diffs screen.
Classification is shown per uploaded file, not per page segment.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass

from fasthtml.common import (
    H1,
    H2,
    H3,
    A,
    Button,
    Div,
    Iframe,
    Option,
    P,
    Script,
    Select,
    Span,
)

from app.i18n import t
from app.pages.batch_flow.ui import (
    flow_badge,
    flow_banner,
    flow_footer,
    flow_meta_bar,
    flow_packet_label,
    flow_stepper,
    flow_styles,
)

ScanPhase = str  # "ocr" | "finalizing" | "deciding" | "ready_diffs" | "ready_draft" | "blocked_ocr" | "blocked"

_TERMINAL_PHASES: frozenset[str] = frozenset(
    {"ready_diffs", "ready_draft", "blocked_ocr", "blocked"}
)

_OCR_DONE = frozenset({"completed"})
_OCR_FAILED = frozenset({"failed", "timed_out"})
_OCR_RUNNING = frozenset({"running", "retrying"})

FLOW_SCAN_TYPE_VALUES: tuple[str, ...] = (
    "commercial_invoice",
    "proforma_invoice",
    "freight_invoice",
    "service_invoice",
    "packing_list",
    "cmr",
    "bill_of_lading",
    "atr_movement_certificate",
    "certificate_of_origin",
    "certificate_of_analysis",
    "unknown",
)

CLASSIFIED_SCAN_TYPES: frozenset[str] = frozenset(FLOW_SCAN_TYPE_VALUES) - {"unknown"}


@dataclass(frozen=True)
class ScanLogLine:
    """Retained for compatibility; the v3 scan screen no longer narrates a log."""

    text: str
    tag: str
    tone: str = "ok"
    pending: bool = False


@dataclass(frozen=True)
class ScanDocumentRow:
    """One uploaded file on the scan list."""

    filename: str
    file_id: int | None = None
    document_id: str = ""
    type_value: str = ""
    type_label: str = ""
    status: str = "pending"
    is_primary: bool = False
    is_unknown: bool = False
    icon_label: str = "PDF"


@dataclass(frozen=True)
class ScanView:
    """Deterministic scan-screen projection consumed by the renderer."""

    phase: ScanPhase
    documents: tuple[ScanDocumentRow, ...] = ()
    log_lines: tuple[ScanLogLine, ...] = ()
    facts: tuple[tuple[str, str], ...] = ()
    job_id: str = ""
    error_message: str = ""
    block_stage: str = ""
    diff_count: int = 0
    missing_count: int = 0
    match_count: int = 0
    unknown_count: int = 0
    failed_files: tuple[str, ...] = ()
    done_count: int = 0
    total_count: int = 0

    @property
    def terminal(self) -> bool:
        """Whether polling can stop."""

        return self.phase in _TERMINAL_PHASES


_SEGMENT_FILENAME_RE = re.compile(r"^(?P<name>.+)#pages=(?P<pages>.+)$")


def document_type_label(document_type: str) -> str:
    """Return a localized document-type label with a humanized fallback."""

    return t(f"flow.doctype.{document_type}")


def source_filename(name: str) -> str:
    """Return the uploaded filename, stripping page-segment suffixes."""

    raw = str(name or "").strip()
    match = _SEGMENT_FILENAME_RE.match(raw)
    return match.group("name") if match else raw


def _scan_suggested_value(field_item: object) -> str:
    """Return the primary-ranked draft suggestion for one checklist field."""

    selected = str(getattr(field_item, "selected_value", "") or "").strip()
    if selected:
        return selected
    agreed = str(getattr(field_item, "agreed_value", "") or "").strip()
    if agreed:
        return agreed
    suggested_id = str(getattr(field_item, "suggested_option_id", "") or "")
    for option in getattr(field_item, "options", ()) or ():
        option_id = str(getattr(option, "option_id", "") or "")
        if getattr(option, "suggested", False) or (suggested_id and option_id == suggested_id):
            return str(getattr(option, "value_text", "") or "").strip()
    return ""


def _classification_restarts(bundle: object) -> tuple[tuple[str, str, str], ...]:
    """Return one (filename, from_type, to_type) line per classification restart."""

    restarts: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for record in getattr(bundle, "documents", ()) or ():
        filename = source_filename(
            str(getattr(record, "parent_filename", "") or "")
            or str(getattr(record, "filename", "") or "")
        )
        if not filename or filename in seen:
            continue
        previous = ""
        for provenance in getattr(record, "provenance", ()) or ():
            if str(getattr(provenance, "source_type", "") or "") == (
                "deterministic_type_before_override"
            ):
                previous = str(getattr(provenance, "excerpt", "") or "").strip()
                break
        current = _record_type_value(record)
        if previous and current and previous != current:
            seen.add(filename)
            restarts.append((filename, previous, current))
    return tuple(restarts)


def _record_file_key(record: object) -> str:
    parent = str(getattr(record, "parent_filename", "") or "").strip()
    filename = str(getattr(record, "filename", "") or "").strip()
    return parent or source_filename(filename) or filename


def _record_type_value(record: object) -> str:
    return str(getattr(getattr(record, "document_type", None), "value", "unknown") or "unknown")


def _record_role_value(record: object) -> str:
    return str(getattr(getattr(record, "role", None), "value", "") or "")


def aggregate_scan_documents(
    records: object,
    *,
    primary_filename: str = "",
) -> tuple[ScanDocumentRow, ...]:
    """Collapse page segments into one reviewer-facing row per uploaded file.

    The majority document type wins. The upload-radio filename is the only
    primary badge. Mixed page types stay one row.
    """

    primary_key = source_filename(primary_filename)
    grouped: dict[str, list[object]] = defaultdict(list)
    for record in records or ():
        key = _record_file_key(record)
        if not key:
            continue
        grouped[key].append(record)

    rows: list[ScanDocumentRow] = []
    for filename, group in grouped.items():
        roles = [_record_role_value(item) for item in group]
        types = [_record_type_value(item) for item in group]
        counts = Counter(types)
        doc_type = counts.most_common(1)[0][0] if counts else "unknown"
        is_user_primary = bool(primary_key) and source_filename(filename) == primary_key
        if is_user_primary:
            role = "primary_goods_invoice"
        elif all(item in {"", "unknown"} for item in roles):
            role = "unknown"
        else:
            role = "supporting"
        type_label = document_type_label(doc_type)
        if role == "primary_goods_invoice":
            badge_label, badge_tone = t("flow.scan_badge_primary"), "info"
        elif role == "unknown" or doc_type == "unknown":
            badge_label, badge_tone = t("flow.scan_badge_unknown"), "warn"
        else:
            badge_label, badge_tone = t("flow.scan_badge_supporting"), "muted"
        rows.append(
            ScanDocumentRow(
                filename=filename,
                type_label=type_label,
                badge_label=badge_label,
                badge_tone=badge_tone,
            )
        )
    return tuple(rows)


def blocked_stage_for_job(job: object) -> str:
    """Return the localized blocked-copy key suffix for a failed finalization."""

    finalization = getattr(job, "packet_finalization", None)
    status = getattr(getattr(finalization, "status", None), "value", "") or ""
    if status == "timed_out":
        return "timeout"
    stage = getattr(getattr(finalization, "stage", None), "value", "") or ""
    known = {"triage", "reconciliation", "validation", "invoice_build"}
    return stage if stage in known else "generic"


def build_scan_view(
    *,
    ocr_files: tuple[tuple[object, ...], ...],
    job: object | None,
    matrix: object | None,
    unknown_documents: tuple[str, ...] = (),
    type_overrides: dict[str, str] | None = None,
) -> ScanView:
    """Project pipeline state into the scan-screen view model.

    Args:
        ocr_files: Tuples of (file_id, filename, ocr_status, is_primary) or
            the legacy (filename, ocr_status, is_primary).
        job: The reserved ``BatchJob`` once finalization started, else None.
        matrix: ``PacketComparisonMatrix`` once a bundle exists, else None.
        unknown_documents: Filenames still treated as unknown after overlays.
        type_overrides: document_id → reviewer type from ``RECLASSIFY_DOCUMENT``.

    Returns:
        Deterministic ``ScanView`` with document rows and phase.
    """

    overrides = type_overrides or {}
    parsed = tuple(_parse_ocr_entry(entry) for entry in ocr_files)
    primary_failed = any(
        is_primary and status in _OCR_FAILED for _, _, status, is_primary in parsed
    )
    failed_files = tuple(name for _, name, status, _ in parsed if status in _OCR_FAILED)
    ocr_terminal = bool(parsed) and all(
        status in _OCR_DONE | _OCR_FAILED for _, _, status, _ in parsed
    )

    bundle_records: tuple[object, ...] = ()
    job_id = ""
    user_primary = next(
        (name for name, _status, is_primary in ocr_files if is_primary),
        "",
    )
    if job is not None:
        job_id = str(getattr(job, "job_id", "") or "")
        bundle = getattr(job, "document_bundle", None)
        if not user_primary and bundle is not None:
            user_primary = str(getattr(bundle, "primary_goods_document", "") or "")
        if bundle is not None:
            documents = list(
                aggregate_scan_documents(
                    getattr(bundle, "documents", ()) or (),
                    primary_filename=user_primary,
                )
            )
            for row in documents:
                if row.badge_tone == "warn":
                    lines.append(
                        ScanLogLine(
                            text=t("flow.scan_doc_unknown").format(filename=row.filename),
                            tag=t("flow.scan_tag_triage"),
                            tone="warn",
                        )
                    )
                elif row.badge_tone == "info":
                    lines.append(
                        ScanLogLine(
                            text=t("flow.scan_doc_primary").format(
                                filename=row.filename, type=row.type_label
                            ),
                            tag=t("flow.scan_tag_triage"),
                            tone="ok",
                        )
                    )
                else:
                    lines.append(
                        ScanLogLine(
                            text=t("flow.scan_doc_supporting").format(
                                filename=row.filename, type=row.type_label
                            ),
                            tag=t("flow.scan_tag_triage"),
                            tone="ok",
                        )
                    )
            for restart_name, from_type, to_type in _classification_restarts(bundle):
                lines.append(
                    ScanLogLine(
                        text=t("flow.scan_type_restart").format(
                            filename=restart_name,
                            from_type=document_type_label(from_type),
                            to_type=document_type_label(to_type),
                        ),
                        tag=t("flow.scan_tag_triage"),
                        tone="ok",
                    )
                )
        for filename in unknown_documents:
            display = source_filename(filename)
            if not any(row.filename == display for row in documents):
                documents.append(
                    ScanDocumentRow(
                        filename=display,
                        type_label=document_type_label("unknown"),
                        badge_label=t("flow.scan_badge_unknown"),
                        badge_tone="warn",
                    )
                )

    diff_count = missing_count = match_count = 0
    required_missing = 0
    if matrix is not None and getattr(matrix, "fields", None):
        diff_count = int(getattr(matrix, "mismatch_count", 0))
        missing_count = int(getattr(matrix, "missing_count", 0))
        match_count = int(getattr(matrix, "match_count", 0))
        required_missing = sum(
            1
            for field_item in getattr(matrix, "fields", ())
            if str(getattr(field_item, "status", "") or "") == "missing"
            and getattr(field_item, "required", True)
        )
        total = diff_count + missing_count + match_count
        lines.append(
            ScanLogLine(
                text=t("flow.scan_compared").format(
                    total=total,
                    matches=match_count,
                    diffs=diff_count,
                    missing=missing_count,
                ),
                tag=t("flow.scan_tag_compare"),
                tone="warn" if diff_count or missing_count else "ok",
            )
        )
        facts = tuple(
            (label, value)
            for field_item in getattr(matrix, "fields", ())
            if getattr(field_item, "required", True)
            and (value := _scan_suggested_value(field_item))
            and (
                label := (
                    getattr(field_item, "label_bg", "")
                    if lang == "bg"
                    else getattr(field_item, "label_en", "")
                )
            )
        )

    has_open_diffs = (
        bool(diff_count) or bool(required_missing) or bool(unknown_documents)
    )
    status_value = getattr(getattr(job, "status", None), "value", "") if job else ""
    bundle_ready = job is not None and getattr(job, "document_bundle", None) is not None
    if (
        job is not None
        and status_value == "blocked_before_decision"
        and bundle_ready
        and has_open_diffs
    ):
        return ScanView(
            phase="ready_diffs",
            log_lines=tuple(lines),
            documents=tuple(documents),
            facts=facts,
            job_id=job_id,
            diff_count=diff_count,
            missing_count=missing_count,
            match_count=match_count,
            failed_files=failed_files,
        )
    if job is not None and status_value == "blocked_before_decision":
        return ScanView(
            phase="blocked",
            documents=tuple(documents),
            job_id=job_id,
            block_stage=blocked_stage_for_job(job),
        )

    if not ocr_terminal:
        phase: ScanPhase = "ocr"
    elif validation_blocked:
        phase = "ready_diffs"
    elif job is None or getattr(job, "document_bundle", None) is None or matrix is None:
        phase = "finalizing"
    elif status_value in {"awaiting_review", "complete"}:
        phase = "ready_diffs" if has_open_diffs else "ready_draft"
    else:
        phase = "deciding"

    done_count = sum(1 for row in documents if row.status in {"done", "failed"})
    return ScanView(
        phase=phase,
        documents=tuple(documents),
        job_id=job_id,
        diff_count=diff_count,
        missing_count=missing_count,
        match_count=match_count,
        unknown_count=unknown_count,
        failed_files=failed_files,
        done_count=done_count,
        total_count=len(documents),
    )


def _type_select(view: ScanView, row: ScanDocumentRow) -> object:
    tone = "warn" if row.is_unknown else ("info" if row.is_primary else "muted")
    options = [
        Option(
            document_type_label(value),
            value=value,
            selected=value == row.type_value,
        )
        for value in FLOW_SCAN_TYPE_VALUES
    ]
    attrs: dict[str, object] = {
        "name": "document_type",
        "cls": f"flow-type-select is-{tone}",
    }
    if view.job_id and row.document_id:
        attrs.update(
            {
                "hx_post": (
                    f"/batch/flow/{view.job_id}/document/{row.document_id}/type"
                ),
                "hx_target": "#flow-scan-panel",
                "hx_swap": "outerHTML",
                "hx_trigger": "change",
            }
        )
    else:
        attrs["disabled"] = True
    return Select(*options, **attrs)

    note = None
    if view.phase == "ready_diffs":
        note = flow_banner(t("flow.scan_note_diffs"), "warn")
    elif view.phase == "ready_draft":
        note = flow_banner(t("flow.scan_note_clean"), "ok")
    elif view.phase == "blocked":
        note = _blocked_banner(view)

    right_column = Div(
        Div(
            Div(t("flow.scan_documents"), cls="flow-label"),
            *(
                Div(
                    Div(
                        Div(row.filename, style="font-weight:600;color:#0F172A"),
                        Div(row.type_label, cls="flow-muted"),
                        style="flex:1",
                    ),
                    flow_badge(row.badge_label, row.badge_tone),
                    cls="flow-file-row",
                    style="padding:8px 0",
                )
                for row in view.documents
            ),
            cls="flow-card flow-pad",
        ),
        Div(
            Div(t("flow.scan_extracted"), cls="flow-label"),
            Div(
                *(
                    (Div(label, cls="k"), Div(value))
                    for label, value in view.facts
                ),
                cls="flow-kv",
                style="margin-top:8px",
            )
            if view.facts
            else P(t("flow.scan_extracted_pending"), cls="flow-muted"),
            cls="flow-card flow-pad",
        ),
        cls="flow-stack",
    )
    file_cell = Div(
        Span(row.icon_label, cls="flow-doc-icon", aria_hidden="true"),
        Div(Div(row.filename, cls="flow-doc-name"), hint),
        **filename_attrs,
    )
    if row.status == "pending":
        aside = Div(
            Div(t("flow.scan_waiting"), cls="flow-doc-state"),
            cls="flow-doc-aside",
        )
    elif row.status == "processing":
        aside = Div(
            Div(
                Span(cls="flow-spinner"),
                t("flow.scan_processing"),
                cls="flow-doc-state is-processing",
            ),
            cls="flow-doc-aside",
        )
    elif row.status == "failed":
        aside = Div(
            flow_badge(t("flow.ocrfail_failed_badge"), "err"),
            cls="flow-doc-aside",
        )
    else:
        aside = Div(
            Span("✓", cls="flow-check", aria_hidden="true"),
            _type_select(view, row),
            cls="flow-doc-aside",
        )
    return Div(file_cell, aside, cls="flow-doc-row")


def _scan_summary(view: ScanView) -> object | None:
    if view.phase != "ready_diffs":
        return None
    total = view.diff_count + view.missing_count + view.match_count
    message = t("flow.scan_compared").format(
        total=total,
        matches=view.match_count,
        diffs=view.diff_count,
        missing=view.missing_count,
    )
    if view.unknown_count:
        message = f"{message} {t('flow.scan_summary_unknown').format(count=view.unknown_count)}"
    return Div(
        Div(message, cls="msg"),
        A(
            t("flow.scan_to_extracted"),
            href=f"/batch/flow/{view.job_id}/diffs",
            cls="flow-btn flow-btn-primary",
            style="text-decoration:none;white-space:nowrap",
        ),
        cls="flow-scan-summary is-warn",
    )


def _blocked_banner(view: ScanView) -> object:
    """Render a localized blocked-state explanation with a next step."""

    stage = view.block_stage or "generic"
    return flow_banner(
        Div(
            Div(
                t(f"flow.blocked_{stage}_title"),
                style="font-weight:700;margin-bottom:8px",
            ),
            P(t(f"flow.blocked_{stage}_body"), style="margin:0 0 8px"),
            P(t(f"flow.blocked_{stage}_next"), style="margin:0"),
        ),
        "err",
    )


def _scan_footer(view: ScanView) -> object:
    """Render footer actions for the current scan phase."""

    back = A(
        t("flow.scan_back"),
        href="/batch/flow",
        cls="flow-btn flow-btn-secondary",
        style="text-decoration:none",
    )
    draft_enabled = view.phase == "ready_draft" and bool(view.job_id)
    draft_attrs: dict[str, object] = {
        "cls": "flow-btn flow-btn-primary",
        "type": "button",
    }
    if draft_enabled:
        draft_attrs.update(
            {
                "hx_post": f"/batch/flow/{view.job_id}/proceed",
                "hx_vals": '{"mode": "resolve"}',
                "hx_target": "#flow-scan-panel",
                "hx_swap": "beforeend",
            }
        )
    else:
        draft_attrs["disabled"] = True
    draft = Button(t("flow.scan_to_draft"), **draft_attrs)
    if view.phase == "blocked":
        return flow_footer(
            Span(
                t(f"flow.blocked_{view.block_stage or 'generic'}_next"),
                cls="flow-hint",
            ),
            Div(cls="flow-spacer"),
            Button(
                t("flow.scan_retry_analysis"),
                cls="flow-btn flow-btn-primary",
                hx_post="/batch/flow/analyze",
                hx_target="#flow-analyze-error",
                hx_swap="innerHTML",
            ),
            A(
                t("flow.scan_back_to_upload"),
                href="/batch/flow",
                cls="flow-btn flow-btn-secondary",
                style="text-decoration:none",
            ),
        )
    hint = (
        t("flow.scan_footer_hint")
        if view.phase in {"ready_diffs", "ready_draft", "ocr", "finalizing", "deciding"}
        else t("flow.scan_running_hint")
    )
    return flow_footer(
        Span(hint, cls="flow-hint"),
        Div(cls="flow-spacer"),
        back,
        draft,
    )


def _render_ocr_blocked(view: ScanView) -> object:
    """Render the hard-stop panel when the primary invoice cannot be read."""

    failed = ", ".join(view.failed_files) or t("flow.ocrfail_failed_badge")
    rows = []
    for row in view.documents:
        badge = (
            flow_badge(t("flow.ocrfail_failed_badge"), "err")
            if row.is_primary or row.status == "failed"
            else flow_badge(t("flow.ocrfail_ok_badge"), "ok")
        )
        rows.append(
            Div(
                Div(
                    Div(row.filename, style="font-weight:600;color:#0F172A"),
                    Div(row.type_label, cls="flow-muted"),
                    style="flex:1",
                ),
                badge,
                cls="flow-file-row",
            )
        )
    return Div(
        Div(
            H1(t("flow.ocrfail_title")),
            P(t("flow.ocrfail_lead"), cls="flow-lead"),
            flow_banner(t("flow.ocrfail_banner").format(files=failed), "err"),
            Div(*rows, cls="flow-card") if rows else None,
            cls="flow-stage",
            style="padding-top:0",
        ),
        flow_footer(
            Span(t("flow.ocrfail_hint"), cls="flow-hint"),
            Div(cls="flow-spacer"),
            Button(
                t("flow.ocrfail_retry"),
                cls="flow-btn flow-btn-secondary",
                hx_post="/batch/flow/ocr/retry",
                hx_target="#flow-scan-panel",
                hx_swap="outerHTML",
            ),
            A(
                t("flow.ocrfail_upload_other"),
                href="/batch/flow",
                cls="flow-btn flow-btn-primary",
                style="text-decoration:none",
            ),
        ),
        id="flow-scan-panel",
    )


def render_scan_list_panel(view: ScanView) -> object:
    """Render the polling scan panel (document list + footer CTA).

    Args:
        view: Current scan projection.

    Returns:
        FastHTML div with id ``flow-scan-panel``; keeps polling until the
        view is terminal.
    """

    if view.phase == "blocked_ocr":
        return _render_ocr_blocked(view)

    all_done = view.total_count > 0 and view.done_count >= view.total_count
    header_meta: object
    if view.phase in {"ready_diffs", "ready_draft"}:
        header_meta = flow_badge(t("flow.scan_ready"), "ok")
    elif all_done and view.phase in {"finalizing", "deciding"}:
        header_meta = Span(
            t("flow.scan_processing"),
            cls="flow-muted",
            style="font-size:12px;font-weight:500",
        )
    else:
        header_meta = Span(
            f"{view.done_count} / {view.total_count}",
            cls="flow-muted",
            style="font-size:12px;font-weight:500",
        )

    note = None
    if view.phase == "blocked":
        note = flow_banner(view.error_message or t("flow.scan_note_blocked"), "err")

    attrs: dict[str, object] = {}
    if not view.terminal:
        attrs = {
            "hx_get": "/batch/flow/scan/list",
            "hx_trigger": "every 1.2s",
            "hx_target": "#flow-scan-panel",
            "hx_swap": "outerHTML",
        }
    return Div(
        Div(
            H1(t("flow.scan_title")),
            P(t("flow.scan_lead"), cls="flow-lead"),
            note,
            Div(
                Div(
                    Div(
                        H3(t("flow.scan_list_title")),
                        header_meta,
                        cls="flow-card-h",
                    ),
                    Div(*(_doc_row(view, row) for row in view.documents)),
                    _scan_summary(view),
                    cls="flow-card",
                ),
                cls="flow-scan-wrap",
            ),
            cls="flow-stage",
            style="padding-bottom:0",
        ),
        _scan_footer(view),
        id="flow-scan-panel",
        **attrs,
    )


def render_scan_log_panel(view: ScanView) -> object:
    """Alias for the v3 list panel so existing poll routes keep working."""

    return render_scan_list_panel(view)


def render_document_preview(
    file_id: int,
    filename: str,
    mime_type: str = "",
) -> object:
    """Render the source-document viewer modal.

    Args:
        file_id: Session-owned batch file id.
        filename: Display name.
        mime_type: Stored MIME type, used to pick img vs iframe.

    Returns:
        Overlay HTML. Zoom is client-side; no fields are extracted.
    """

    stream = f"/batch/file/{file_id}/stream"
    is_image = mime_type.startswith("image/") or filename.lower().endswith(
        (".png", ".jpg", ".jpeg", ".webp", ".gif")
    )
    frame = (
        Div(
            id="flow-preview-frame",
            data_zoom="1",
            cls="flow-preview-frame",
            style=f"background-image:url('{stream}');background-size:contain;background-repeat:no-repeat;background-position:top center;min-height:720px;",
        )
        if is_image
        else Div(
            Iframe(
                src=stream,
                cls="flow-preview-frame",
                id="flow-preview-frame",
                data_zoom="1",
                style="border:0;min-height:720px;width:100%;",
            )
        )
    )
    zoom_script = Script(
        """
        window.flowPreviewZoom = function(delta) {
          var frame = document.getElementById('flow-preview-frame');
          var label = document.getElementById('flow-preview-zoom');
          if (!frame) return;
          var current = parseFloat(frame.getAttribute('data-zoom') || '1');
          var next = Math.round((current + delta) * 100) / 100;
          if (next < 0.75) next = 0.75;
          if (next > 1.75) next = 1.75;
          frame.setAttribute('data-zoom', String(next));
          frame.style.transform = 'scale(' + next + ')';
          if (label) label.textContent = Math.round(next * 100) + '%';
        };
        """
    )
    return Div(
        Div(
            Div(
                H2(filename or t("flow.scan_preview_title")),
                Div(
                    Button(
                        "−",
                        type="button",
                        cls="flow-btn flow-btn-secondary",
                        onclick="flowPreviewZoom(-0.25)",
                    ),
                    Span("100%", id="flow-preview-zoom", cls="flow-viewer-zoom"),
                    Button(
                        "+",
                        type="button",
                        cls="flow-btn flow-btn-secondary",
                        onclick="flowPreviewZoom(0.25)",
                    ),
                    Button(
                        t("flow.scan_preview_close"),
                        cls="flow-btn flow-btn-secondary",
                        hx_get="/batch/flow/modal/close",
                        hx_target="#flow-modal",
                        hx_swap="innerHTML",
                    ),
                    cls="flow-viewer-tools",
                ),
                cls="flow-viewer-h",
            ),
            Div(frame, cls="flow-viewer-b"),
            zoom_script,
            cls="flow-viewer",
        ),
        cls="flow-modal-back",
        onclick="if(event.target===this) this.innerHTML=''",
    )


def render_flow_scan_page(view: ScanView) -> object:
    """Render the full scan screen shell (screen 2).

    Args:
        view: Initial scan projection (usually phase ``ocr``).

    Returns:
        FastHTML element tree with the polling panel.
    """

    return Div(
        flow_styles(),
        flow_meta_bar(packet_label=flow_packet_label(job_id=view.job_id)),
        flow_stepper("scan"),
        Div(
            H1(t("flow.scan_title")),
            P(t("flow.scan_lead"), cls="flow-lead"),
            cls="flow-stage",
            style="padding-bottom:0",
        ),
        render_scan_log_panel(view),
        Div(id="flow-analyze-error"),
        id="flow-root",
    )
