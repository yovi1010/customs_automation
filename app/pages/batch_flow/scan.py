"""Screen 2 — agent activity log while the packet is read and compared.

The narration is a deterministic projection of pipeline state (OCR execution
states, packet finalization stage, document bundle triage, comparison matrix)
into bilingual log lines. No per-page confirmation happens here.
"""

from __future__ import annotations

from dataclasses import dataclass

from fasthtml.common import H1, A, Button, Div, P, Span

from app.i18n import get_lang, t
from app.pages.batch_flow.ui import (
    flow_badge,
    flow_banner,
    flow_footer,
    flow_stepper,
    flow_styles,
)

ScanPhase = str  # "ocr" | "finalizing" | "deciding" | "ready_diffs" | "ready_draft" | "blocked_ocr" | "blocked"

_TERMINAL_PHASES: frozenset[str] = frozenset(
    {"ready_diffs", "ready_draft", "blocked_ocr", "blocked"}
)


@dataclass(frozen=True)
class ScanLogLine:
    """One narration line for the agent activity log."""

    text: str
    tag: str
    tone: str = "ok"
    pending: bool = False


@dataclass(frozen=True)
class ScanDocumentRow:
    """One document entry for the right-hand column."""

    filename: str
    type_label: str
    badge_label: str
    badge_tone: str


@dataclass(frozen=True)
class ScanView:
    """Deterministic scan-screen projection consumed by the renderer."""

    phase: ScanPhase
    log_lines: tuple[ScanLogLine, ...] = ()
    documents: tuple[ScanDocumentRow, ...] = ()
    facts: tuple[tuple[str, str], ...] = ()
    job_id: str = ""
    error_message: str = ""
    diff_count: int = 0
    missing_count: int = 0
    match_count: int = 0
    failed_files: tuple[str, ...] = ()

    @property
    def terminal(self) -> bool:
        """Whether polling can stop."""

        return self.phase in _TERMINAL_PHASES


def document_type_label(document_type: str) -> str:
    """Return a localized document-type label with a humanized fallback."""

    return t(f"flow.doctype.{document_type}")


def build_scan_view(
    *,
    ocr_files: tuple[tuple[str, str, bool], ...],
    job: object | None,
    matrix: object | None,
    unknown_documents: tuple[str, ...] = (),
) -> ScanView:
    """Project pipeline state into the scan-screen view model.

    Args:
        ocr_files: Tuples of (filename, ocr_status, is_primary) where status
            is one of queued/running/retrying/completed/failed/timed_out.
        job: The reserved ``BatchJob`` once finalization started, else None.
        matrix: ``PacketComparisonMatrix`` once a bundle exists, else None.
        unknown_documents: Filenames triaged as unknown/unclassifiable.

    Returns:
        Deterministic ``ScanView`` with narration lines and phase.
    """

    lines: list[ScanLogLine] = []
    lang = get_lang()

    primary_failed = any(
        is_primary and status in {"failed", "timed_out"}
        for _, status, is_primary in ocr_files
    )
    failed_files = tuple(
        name for name, status, _ in ocr_files if status in {"failed", "timed_out"}
    )
    ocr_terminal = bool(ocr_files) and all(
        status in {"completed", "failed", "timed_out"} for _, status, _ in ocr_files
    )

    for name, status, _is_primary in ocr_files:
        if status == "completed":
            lines.append(
                ScanLogLine(
                    text=t("flow.scan_ocr_done").format(filename=name),
                    tag=t("flow.scan_tag_ocr"),
                    tone="ok",
                )
            )
        elif status in {"failed", "timed_out"}:
            lines.append(
                ScanLogLine(
                    text=t("flow.scan_ocr_failed").format(filename=name),
                    tag=t("flow.scan_tag_ocr"),
                    tone="err",
                )
            )
        else:
            lines.append(
                ScanLogLine(
                    text=t("flow.scan_ocr_reading").format(filename=name),
                    tag=t("flow.scan_tag_ocr"),
                    tone="muted",
                    pending=True,
                )
            )

    if primary_failed and ocr_terminal:
        return ScanView(
            phase="blocked_ocr",
            log_lines=tuple(lines),
            failed_files=failed_files,
        )

    documents: list[ScanDocumentRow] = []
    facts: tuple[tuple[str, str], ...] = ()
    job_id = ""
    if job is not None:
        job_id = str(getattr(job, "job_id", "") or "")
        bundle = getattr(job, "document_bundle", None)
        if bundle is not None:
            for record in getattr(bundle, "documents", ()) or ():
                doc_type = getattr(
                    getattr(record, "document_type", None), "value", "unknown"
                )
                role = getattr(getattr(record, "role", None), "value", "")
                type_label = document_type_label(doc_type)
                filename = str(getattr(record, "filename", "") or "")
                if doc_type == "unknown" or role == "unknown":
                    badge_label, badge_tone = t("flow.scan_badge_unknown"), "warn"
                    lines.append(
                        ScanLogLine(
                            text=t("flow.scan_doc_unknown").format(filename=filename),
                            tag=t("flow.scan_tag_triage"),
                            tone="warn",
                        )
                    )
                elif role == "primary_goods_invoice":
                    badge_label, badge_tone = t("flow.scan_badge_primary"), "info"
                    lines.append(
                        ScanLogLine(
                            text=t("flow.scan_doc_primary").format(
                                filename=filename, type=type_label
                            ),
                            tag=t("flow.scan_tag_triage"),
                            tone="ok",
                        )
                    )
                else:
                    badge_label, badge_tone = t("flow.scan_badge_supporting"), "muted"
                    lines.append(
                        ScanLogLine(
                            text=t("flow.scan_doc_supporting").format(
                                filename=filename, type=type_label
                            ),
                            tag=t("flow.scan_tag_triage"),
                            tone="ok",
                        )
                    )
                documents.append(
                    ScanDocumentRow(
                        filename=filename,
                        type_label=type_label,
                        badge_label=badge_label,
                        badge_tone=badge_tone,
                    )
                )
        for filename in unknown_documents:
            if not any(row.filename == filename for row in documents):
                documents.append(
                    ScanDocumentRow(
                        filename=filename,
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
            if getattr(field_item, "status", "") == "missing"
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
        for field_item in getattr(matrix, "fields", ()):
            if getattr(field_item, "status", "") != "mismatch":
                continue
            label = (
                getattr(field_item, "label_bg", "")
                if lang == "bg"
                else getattr(field_item, "label_en", "")
            )
            values = " · ".join(
                f"{source.source_document}: {source.value_text}"
                for source in getattr(field_item, "sources", ())[:3]
            )
            lines.append(
                ScanLogLine(
                    text=f"{label}: {values}",
                    tag=t("flow.scan_tag_diff"),
                    tone="warn",
                )
            )
        facts = tuple(
            (
                (
                    getattr(field_item, "label_bg", "")
                    if lang == "bg"
                    else getattr(field_item, "label_en", "")
                ),
                getattr(field_item, "agreed_value", "")
                or getattr(field_item, "selected_value", "")
                or (
                    getattr(field_item, "sources")[0].value_text
                    if getattr(field_item, "sources", None)
                    else ""
                ),
            )
            for field_item in getattr(matrix, "fields", ())
            if getattr(field_item, "status", "") == "match"
        )[:6]

    status_value = getattr(getattr(job, "status", None), "value", "") if job else ""
    if job is not None and status_value == "blocked_before_decision":
        return ScanView(
            phase="blocked",
            log_lines=tuple(lines),
            documents=tuple(documents),
            facts=facts,
            job_id=job_id,
            error_message=str(getattr(job, "error", "") or ""),
        )

    if not ocr_terminal:
        phase: ScanPhase = "ocr"
    elif job is None or getattr(job, "document_bundle", None) is None or matrix is None:
        phase = "finalizing"
        lines.append(
            ScanLogLine(
                text=t("flow.scan_finalizing"),
                tag=t("flow.scan_tag_triage"),
                tone="muted",
                pending=True,
            )
        )
    elif status_value in {"awaiting_review", "complete"}:
        has_open_diffs = (
            bool(diff_count) or bool(required_missing) or bool(unknown_documents)
        )
        phase = "ready_diffs" if has_open_diffs else "ready_draft"
    else:
        phase = "deciding"
        lines.append(
            ScanLogLine(
                text=t("flow.scan_deciding"),
                tag=t("flow.scan_tag_compare"),
                tone="muted",
                pending=True,
            )
        )

    return ScanView(
        phase=phase,
        log_lines=tuple(lines),
        documents=tuple(documents),
        facts=facts,
        job_id=job_id,
        diff_count=diff_count,
        missing_count=missing_count,
        match_count=match_count,
        failed_files=failed_files,
    )


def render_scan_log_panel(view: ScanView) -> object:
    """Render the polling scan panel (log + right column + footer CTA).

    Args:
        view: Current scan projection.

    Returns:
        FastHTML div with id ``flow-scan-panel``; keeps polling until the
        view is terminal.
    """

    if view.phase == "blocked_ocr":
        return _render_ocr_blocked(view)

    log_children: list[object] = [
        Div(t("flow.scan_activity"), cls="flow-label", style="margin-bottom:8px")
    ]
    for line in view.log_lines:
        log_children.append(
            Div(
                Span("·", cls="flow-mono flow-muted"),
                Span(line.text),
                flow_badge(
                    t("flow.scan_pending") if line.pending else line.tag,
                    "muted" if line.pending else line.tone,
                ),
                cls=f"flow-log-line{' is-pending' if line.pending else ''}",
            )
        )

    note = None
    if view.phase == "ready_diffs":
        note = flow_banner(t("flow.scan_note_diffs"), "warn")
    elif view.phase == "ready_draft":
        note = flow_banner(t("flow.scan_note_clean"), "ok")
    elif view.phase == "blocked":
        note = flow_banner(
            view.error_message or t("flow.scan_note_blocked"), "err"
        )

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

    footer = _scan_footer(view)
    attrs: dict[str, object] = {}
    if not view.terminal:
        attrs = {
            "hx_get": "/batch/flow/scan/log",
            "hx_trigger": "every 1.2s",
            "hx_target": "#flow-scan-panel",
            "hx_swap": "outerHTML",
        }
    return Div(
        Div(
            Div(
                Div(*log_children, note, cls="flow-card flow-pad"),
                right_column,
                cls="flow-grid-2",
            ),
            cls="flow-stage",
            style="padding-top:0",
        ),
        footer,
        id="flow-scan-panel",
        **attrs,
    )


def _scan_footer(view: ScanView) -> object:
    """Render footer actions for the current scan phase."""

    if view.phase == "ready_diffs":
        return flow_footer(
            Span(t("flow.scan_footer_hint"), cls="flow-hint"),
            Div(cls="flow-spacer"),
            A(
                t("flow.scan_to_diffs"),
                href=f"/batch/flow/{view.job_id}/diffs",
                cls="flow-btn flow-btn-primary",
                style="text-decoration:none",
            ),
        )
    if view.phase == "ready_draft":
        return flow_footer(
            Span(t("flow.scan_footer_hint"), cls="flow-hint"),
            Div(cls="flow-spacer"),
            Button(
                t("flow.scan_to_draft"),
                cls="flow-btn flow-btn-primary",
                hx_post=f"/batch/flow/{view.job_id}/proceed",
                hx_vals='{"mode": "resolve"}',
                hx_target="#flow-scan-panel",
                hx_swap="beforeend",
            ),
        )
    if view.phase == "blocked":
        return flow_footer(
            Span(t("flow.scan_blocked_hint"), cls="flow-hint"),
            Div(cls="flow-spacer"),
            A(
                t("flow.scan_back_to_upload"),
                href="/batch/flow",
                cls="flow-btn flow-btn-secondary",
                style="text-decoration:none",
            ),
        )
    return flow_footer(
        Span(t("flow.scan_running_hint"), cls="flow-hint"),
        Div(cls="flow-spacer"),
    )


def _render_ocr_blocked(view: ScanView) -> object:
    """Render the hard-stop panel when the primary invoice cannot be read."""

    failed = ", ".join(view.failed_files)
    return Div(
        Div(
            H1(t("flow.ocrfail_title")),
            P(t("flow.ocrfail_lead"), cls="flow-lead"),
            flow_banner(
                t("flow.ocrfail_banner").format(files=failed),
                "err",
            ),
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


def render_flow_scan_page(view: ScanView) -> object:
    """Render the full scan screen shell (screen 2).

    Args:
        view: Initial scan projection (usually phase ``ocr``).

    Returns:
        FastHTML element tree with the polling panel.
    """

    return Div(
        flow_styles(),
        flow_stepper("scan"),
        Div(
            H1(t("flow.scan_title")),
            P(t("flow.scan_lead"), cls="flow-lead"),
            cls="flow-stage",
            style="padding-bottom:0",
        ),
        render_scan_log_panel(view),
        id="flow-root",
    )
