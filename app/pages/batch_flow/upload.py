"""Screen 1 — packet upload and primary invoice selection."""

from __future__ import annotations

from datetime import date

from fasthtml.common import H1, H2, Button, Div, Form, Input, Label, P, Script, Span

from app.i18n import t
from customs_assistant.core.config import get_config
from app.pages.batch_flow.ui import (
    flow_badge,
    flow_busy_overlay,
    flow_footer,
    flow_meta_bar,
    flow_step_request_attrs,
    flow_stepper,
    flow_styles,
)

_FLOW_DROP_SCRIPT = """
function flowUploadFiles(input, files) {
  var form = input && input.form;
  if (!form || !files || !files.length || !window.htmx) return;
  // Submit the actual files directly. A synthetic change/requestSubmit chain
  // can silently fail to dispatch the upload from a drag-and-drop event.
  var fd = new FormData(form);
  fd.delete('files');
  for (var i = 0; i < files.length; i++) fd.append('files', files[i]);
  return htmx.ajax('POST', form.getAttribute('hx-post') || '/batch/flow/upload', {
    source: form,
    target: form.getAttribute('hx-target') || '#flow-file-list',
    swap: form.getAttribute('hx-swap') || 'outerHTML',
    values: fd
  });
}
function flowHandleDrop(event, zone) {
  event.preventDefault();
  event.stopPropagation();
  zone.classList.remove('is-dragover');
  flowUploadFiles(zone.querySelector('input[type=file]'),
                  event.dataTransfer && event.dataTransfer.files);
}
function flowRestoreRemovedFile(event) {
  var trigger = event.detail && event.detail.elt;
  var row = trigger && trigger.closest('[data-flow-file-row]');
  if (!row) return;
  row.hidden = false;
  row.removeAttribute('aria-busy');
}
if (!window.flowUploadRemovalHandlersBound) {
  window.flowUploadRemovalHandlersBound = true;
  document.body.addEventListener('htmx:beforeRequest', function(event) {
    var trigger = event.detail && event.detail.elt;
    if (!trigger || !trigger.matches('[data-flow-remove-file]')) return;
    var row = trigger.closest('[data-flow-file-row]');
    if (!row) return;
    row.hidden = true;
    row.setAttribute('aria-busy', 'true');
  });
  document.body.addEventListener('htmx:responseError', flowRestoreRemovedFile);
  document.body.addEventListener('htmx:sendError', flowRestoreRemovedFile);
  document.body.addEventListener('htmx:timeout', flowRestoreRemovedFile);
}
"""


def _file_size_label(row: dict[str, object]) -> str:
    raw = row.get("size_bytes") or len(bytes(row.get("content") or b""))
    try:
        size = int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return ""
    if size >= 1_048_576:
        return f"{size / 1_048_576:.1f} MB"
    return f"{max(size // 1024, 1)} KB"


def render_flow_file_list(files: list[dict[str, object]]) -> object:
    """Render the uploaded-file list partial with primary-invoice radios.

    Args:
        files: Session-owned upload rows from ``BatchFileRepository``.

    Returns:
        FastHTML div with id ``flow-file-list`` for HTMX swaps.
    """

    if not files:
        body: list[object] = [
            Div(
                P(t("flow.upload_empty"), cls="flow-muted", style="margin:16px"),
            )
        ]
    else:
        body = []
        for row in files:
            file_id = row.get("id")
            is_primary = bool(row.get("is_primary"))
            badge = (
                flow_badge(t("flow.upload_primary_badge"), "info")
                if is_primary
                else flow_badge(t("flow.upload_supporting_badge"), "muted")
            )
            body.append(
                Div(
                    Label(
                        Input(
                            type="radio",
                            name="flow-primary",
                            cls="flow-radio",
                            checked=is_primary,
                            hx_post=f"/batch/flow/file/{file_id}/primary",
                            hx_target="#flow-file-list",
                            hx_swap="outerHTML",
                        ),
                        Div(
                            Div(
                                str(row.get("filename") or ""),
                                style="font-weight:600;color:#0F172A",
                            ),
                            Div(_file_size_label(row), cls="flow-muted"),
                            style="flex:1",
                        ),
                        badge,
                        cls="flow-file-row",
                        style="flex:1;border-bottom:0;padding:0",
                    ),
                    Button(
                        "✕",
                        type="button",
                        cls="flow-btn flow-btn-ghost",
                        title=t("flow.upload_remove"),
                        hx_post=f"/batch/flow/file/{file_id}/delete",
                        hx_target="#flow-root",
                        hx_swap="outerHTML",
                        hx_disabled_elt="this",
                        data_flow_remove_file="true",
                    ),
                    cls=f"flow-file-row{' is-primary' if is_primary else ''}",
                    id=f"flow-file-row-{file_id}",
                    data_flow_file_row="true",
                )
            )
    count_label = t("flow.upload_file_count").format(count=len(files))
    return Div(
        Div(
            Span(count_label, cls="flow-label"),
            cls="flow-pad",
            style="border-bottom:1px solid #E2E8F0",
        ),
        *body,
        id="flow-file-list",
        cls="flow-card",
    )


def render_flow_upload_page(files: list[dict[str, object]]) -> object:
    """Render the full upload screen (screen 1 of the agentic flow).

    Args:
        files: Session-owned upload rows.

    Returns:
        FastHTML element tree: stepper, drop zone, file list, footer CTA.
    """

    has_files = bool(files)
    has_primary = any(bool(row.get("is_primary")) for row in files)
    primary_name = next(
        (str(row.get("filename")) for row in files if bool(row.get("is_primary"))),
        "",
    )
    hint = (
        t("flow.upload_primary_hint").format(filename=primary_name)
        if has_primary
        else t("flow.upload_primary_missing")
    )
    file_input = Input(
        type="file",
        name="files",
        id="flow-file-input",
        multiple=True,
        accept=".pdf,.png,.jpg,.jpeg,.xlsx,.xls,.csv",
        onchange="this.closest('.flow-drop').classList.remove('is-dragover'); flowUploadFiles(this, this.files)",
    )
    if has_files:
        drop_body: list[object] = [
            Div(
                H2(t("flow.upload_add_files")),
                P(t("flow.upload_drop_limit"), cls="flow-muted", style="margin:0"),
            ),
            Button(
                t("flow.upload_button"),
                type="button",
                cls="flow-btn flow-btn-secondary",
                onclick="event.stopPropagation(); document.getElementById('flow-file-input').click()",
            ),
            file_input,
        ]
        drop_cls = "flow-drop is-compact"
    else:
        drop_body = [
            H2(t("flow.upload_drop_title")),
            P(t("flow.upload_drop_limit"), cls="flow-muted"),
            file_input,
            Button(
                t("flow.upload_button"),
                type="button",
                cls="flow-btn flow-btn-secondary",
                style="margin-top:16px",
                onclick="event.stopPropagation(); document.getElementById('flow-file-input').click()",
            ),
        ]
        drop_cls = "flow-drop"
    return Div(
        flow_styles(),
        Script(_FLOW_DROP_SCRIPT),
        flow_meta_bar(),
        flow_stepper("upload"),
        Div(
            H1(t("flow.upload_title")),
            P(t("flow.upload_lead"), cls="flow-lead"),
            P(t("flow.beta_diagnostics_notice"), cls="flow-hint") if get_config().journey_enabled else None,
            Div(
                Label(t("batch.regulatory_effective_date"), fr="flow-declaration-date"),
                Input(type="date", name="regulatory_effective_date", id="flow-declaration-date",
                      value=date.today().isoformat(), required=True, cls="form-control", style="max-width:220px"),
                P(t("flow.declaration_date_help"), cls="flow-hint"),
                cls="mb-3",
            ),
            Div(
                Form(
                    Div(
                        *drop_body,
                        cls=drop_cls,
                        ondragover="event.stopPropagation(); if(event.target.type!=='file') event.preventDefault(); event.dataTransfer.dropEffect='copy'; this.classList.add('is-dragover');",
                        ondragleave="event.preventDefault(); this.classList.remove('is-dragover');",
                        ondrop="event.stopPropagation(); this.classList.remove('is-dragover'); if(event.target.type!=='file') flowHandleDrop(event, this)",
                    ),
                    hx_post="/batch/flow/upload",
                    hx_target="#flow-file-list",
                    hx_swap="outerHTML",
                    hx_encoding="multipart/form-data",
                ),
                render_flow_file_list(files),
                cls="flow-upload-stack" if has_files else "flow-grid-2",
            ),
            cls="flow-stage",
        ),
        flow_footer(
            Span(hint, cls="flow-hint"),
            Div(cls="flow-spacer"),
            Button(
                t("flow.upload_analyze"),
                cls="flow-btn flow-btn-primary",
                disabled=not (files and has_primary),
                hx_post="/batch/flow/analyze",
                hx_include="#flow-declaration-date",
                hx_target="#flow-analyze-error",
                hx_swap="innerHTML",
                **flow_step_request_attrs(),
            ),
        ),
        Div(id="flow-analyze-error"),
        flow_busy_overlay(),
        id="flow-root",
    )
