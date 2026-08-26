"""Screen 1 — packet upload and primary invoice selection."""

from __future__ import annotations

from fasthtml.common import H1, H2, Button, Div, Form, Input, Label, P, Span

from app.i18n import t
from app.pages.batch_flow.ui import flow_badge, flow_footer, flow_meta_bar, flow_packet_label, flow_stepper, flow_styles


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
                    ),
                    cls=f"flow-file-row{' is-primary' if is_primary else ''}",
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
    return Div(
        flow_styles(),
        flow_meta_bar(),
        flow_stepper("upload"),
        Div(
            H1(t("flow.upload_title")),
            P(t("flow.upload_lead"), cls="flow-lead"),
            Div(
                Form(
                    Div(
                        H2(t("flow.upload_drop_title")),
                        P(t("flow.upload_drop_limit"), cls="flow-muted"),
                        Input(
                            type="file",
                            name="files",
                            id="flow-file-input",
                            multiple=True,
                            accept=".pdf,.png,.jpg,.jpeg,.xlsx,.xls,.csv",
                            onchange="this.form.requestSubmit()",
                        ),
                        Button(
                            t("flow.upload_button"),
                            type="button",
                            cls="flow-btn flow-btn-secondary",
                            style="margin-top:16px",
                            onclick="event.stopPropagation(); document.getElementById('flow-file-input').click()",
                        ),
                        P(t("flow.upload_drop_or_click"), cls="flow-muted", style="margin-top:8px"),
                        cls="flow-drop",
                        onclick="document.getElementById('flow-file-input').click()",
                        ondragover="event.preventDefault(); this.classList.add('is-dragover');",
                        ondragleave="event.preventDefault(); this.classList.remove('is-dragover');",
                        ondrop="""
                            event.preventDefault();
                            event.stopPropagation();
                            this.classList.remove('is-dragover');
                            const files = event.dataTransfer.files;
                            if (!files.length) { return; }
                            const input = document.getElementById('flow-file-input');
                            input.files = files;
                            input.dispatchEvent(new Event('change', { bubbles: true }));
                        """,
                    ),
                    hx_post="/batch/flow/upload",
                    hx_target="#flow-file-list",
                    hx_swap="outerHTML",
                    hx_encoding="multipart/form-data",
                ),
                render_flow_file_list(files),
                cls="flow-grid-2",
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
                hx_target="#flow-analyze-error",
                hx_swap="innerHTML",
            ),
        ),
        Div(id="flow-analyze-error"),
        id="flow-root",
    )
