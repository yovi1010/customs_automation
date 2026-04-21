from fasthtml.common import *
from app.i18n import t
from customs_assistant.batch.models import (
    BatchJob,
    ProcessedLineItem,
    ItemStatus,
    ConfidenceLevel,
    JobStatus,
)
import json

# Bootstrap Helper Components
Card = lambda *c, **kwargs: Div(
    *c,
    cls=f"card {kwargs.get('cls', '')}",
    **{k: v for k, v in kwargs.items() if k != "cls"},
)
CardHeader = lambda *c, **kwargs: Div(
    *c,
    cls=f"card-header {kwargs.get('cls', '')}",
    **{k: v for k, v in kwargs.items() if k != "cls"},
)
CardBody = lambda *c, **kwargs: Div(
    *c,
    cls=f"card-body {kwargs.get('cls', '')}",
    **{k: v for k, v in kwargs.items() if k != "cls"},
)

# Database for batch files
db = database("data/batch_files.db")
batch_files = db.t.batch_files
if batch_files not in db.t:
    batch_files.create(id=int, filename=str, content=bytes, is_primary=bool, pk="id")


def WorkflowHeader(active_step="upload"):
    steps = [
        ("upload", "Upload Docs"),
        ("verify", "OCR Verify"),
        ("review", "Result Review"),
    ]
    step_elements = []
    for i, (key, label) in enumerate(steps):
        is_active = key == active_step
        dot_cls = "vibe-step-dot-active" if is_active else "vibe-step-dot-pending"
        text_cls = "vibe-step-text-active" if is_active else "vibe-step-text-pending"

        step_elements.append(
            Div(
                Span(str(i + 1), cls=f"vibe-step-num {dot_cls}"),
                Span(label, cls=f"vibe-step-label {text_cls}"),
                cls="d-flex align-items-center gap-2",
            )
        )
        if i < len(steps) - 1:
            step_elements.append(Div(cls="vibe-step-line"))

    return Div(
        Div(
            A(
                I(cls="bi bi-arrow-left me-2"),
                t("chat.back"),
                href="/",
                cls="vibe-back-link",
            ),
            cls="me-5",
        ),
        Div(*step_elements, cls="vibe-stepper"),
        id="workflow-header",
        hx_swap_oob="true",
        cls="d-flex align-items-center mb-8",
    )


def get_file_icon(filename: str) -> str:
    ext = filename.split(".")[-1].lower() if "." in filename else ""
    icons = {
        "pdf": "bi bi-file-earmark-pdf",
        "xlsx": "bi bi-file-earmark-spreadsheet",
        "xls": "bi bi-file-earmark-spreadsheet",
        "csv": "bi bi-file-earmark-text",
        "png": "bi bi-file-earmark-image",
        "jpg": "bi bi-file-earmark-image",
        "jpeg": "bi bi-file-earmark-image",
        "gif": "bi bi-file-earmark-image",
        "webp": "bi bi-file-earmark-image",
    }
    return icons.get(ext, "bi bi-file-earmark")


def ConfidenceSummary(items, job_id):
    high = sum(
        1
        for i in items
        if getattr(i, "classification_confidence", None) == "high"
        or (isinstance(i, dict) and i.get("classification_confidence") == "high")
    )
    medium = sum(
        1
        for i in items
        if getattr(i, "classification_confidence", None) == "medium"
        or (isinstance(i, dict) and i.get("classification_confidence") == "medium")
    )
    low = sum(
        1
        for i in items
        if getattr(i, "classification_confidence", None) == "low"
        or (isinstance(i, dict) and i.get("classification_confidence") == "low")
    )
    return Div(
        Span(
            I(cls="bi bi-check-circle me-1"),
            f"HIGH {high}",
            cls="summary-badge summary-badge-clickable summary-high",
            onclick=f"filterTableByConfidence('{job_id}', 'high')",
        ),
        Span(
            I(cls="bi bi-exclamation-triangle me-1"),
            f"MEDIUM {medium}",
            cls="summary-badge summary-badge-clickable summary-medium",
            onclick=f"filterTableByConfidence('{job_id}', 'medium')",
        ),
        Span(
            I(cls="bi bi-x-circle me-1"),
            f"LOW {low}",
            cls="summary-badge summary-badge-clickable summary-low",
            onclick=f"filterTableByConfidence('{job_id}', 'low')",
        ),
        cls="d-flex gap-2 flex-wrap",
    )


def ItemDetailPanel(
    job_id: str, idx: int, item, show_add_details: bool = False
) -> object:
    """Inline side panel for batch item details (replaces Bootstrap offcanvas).

    Args:
        job_id: The batch job ID
        idx: Index of the item in the job
        item: The item data
        show_add_details: Whether to show the chat input interface
    """
    d = (
        item
        if isinstance(item, dict)
        else (item.model_dump() if hasattr(item, "model_dump") else item.dict())
    )

    conf = d.get("classification_confidence", "medium")
    if hasattr(conf, "name"):
        conf = conf.name.lower()
    elif hasattr(conf, "value"):
        conf = conf.value.lower()

    taric_code = d.get("taric_code", "N/A")
    taric_desc = d.get("description", "")

    if taric_code and len(taric_code) >= 10:
        chapter = taric_code[:2]
        heading = taric_code[:4]
        subheading = taric_code[:6]
        cn_code = taric_code[:8]

        hierarchy_items = [
            ("Chapter", chapter, f"Chapter {chapter}"),
            ("Heading", heading, f"Heading {heading}"),
            ("Subheading", subheading, f"Subheading {subheading}"),
            ("CN Code", cn_code, f"CN Code {cn_code}"),
            ("TARIC Code", taric_code, f"TARIC Code {taric_code}"),
        ]

    needs_clarification = conf in ("low", "medium")
    clarification_text = d.get(
        "clarification", d.get("clarification_needed", "Item requires review.")
    )

    invoice_value = d.get("invoice_value", 0)
    duty_rate = d.get("duty_rate", 0)
    duty_amount = d.get("duty_amount", 0)
    origin_country = d.get("origin_country", "N/A")

    is_reviewed = d.get("status") == "reviewed" or d.get("reviewed_at") is not None
    is_resolved = d.get("resolution_status") == "resolved"
    is_approved = d.get("approved", False)

    def make_flush_accordion(title, content, acc_id):
        toggle_js = (
            f"var b=document.getElementById('{acc_id}');"
            f"var i=this.querySelector('i');"
            f"if(b.style.display==='none'){{b.style.display='';i.classList.replace('bi-chevron-down','bi-chevron-up');}}"
            f"else{{b.style.display='none';i.classList.replace('bi-chevron-up','bi-chevron-down');}}"
        )
        return Div(
            Button(
                Span(title, style="font-size:0.8125rem; font-weight:600; color:#1E293B;"),
                I(cls="bi bi-chevron-down", style="font-size:0.75rem; color:#94A3B8; flex-shrink:0;"),
                type="button",
                onclick=toggle_js,
                style=(
                    "width:100%; display:flex; justify-content:space-between; align-items:center;"
                    "padding:0.75rem 1rem; background:transparent;"
                    "border:none; border-bottom:1px solid #E2E8F0; cursor:pointer;"
                    "outline:none; box-shadow:none;"
                )
            ),
            Div(content, id=acc_id, style="display:none;"),
            style="background:#F8F9FA; border-radius:8px; overflow:hidden; margin-bottom:1rem;"
        )

    def _hierarchy_item(label, code, description, is_last=False):
        """Render a single hierarchy level with Chat UI styling (vertical tree layout)."""
        line_color = "#93c5fd" if is_last else "#CBD5E1"
        label_style = "font-size:0.875rem; font-weight:600; color:#1d4ed8;" if is_last else "font-size:0.875rem; font-weight:600; color:#1E293B;"
        box_style = "padding:0.125rem 0.375rem;"
        if is_last:
            box_style += " background:#eff6ff; border-radius:4px;"

        desc_el = (
            Span(f" — {description}", style="color:#64748B; font-weight:400; font-size:0.875rem;")
            if description else None
        )

        return Div(
            Div(style=f"width: 1.5rem; height: 1px; margin-top: 0.6rem; flex-shrink: 0; background-color: {line_color};"),
            Div(
                Span(label, style=label_style),
                desc_el,
                style=box_style
            ),
            style="display: flex; align-items: flex-start; gap: 1rem;"
        )

    hierarchy_content = None
    if hierarchy_items:
        # Build hierarchy with descriptions from JSON
        hier_descs = {}
        try:
            from app.pages.chat.fasthtml_routes import _get_hierarchy_descriptions
            clean_taric = "".join(filter(str.isdigit, taric_code))
            hier_descs = _get_hierarchy_descriptions(clean_taric)
        except Exception:
            pass

        hierarchy_levels = []
        if len(taric_code) >= 2:
            hierarchy_levels.append(_hierarchy_item(f"Chapter {taric_code[:2]}", taric_code[:2], hier_descs.get('chapter'), is_last=False))
        if len(taric_code) >= 4:
            hierarchy_levels.append(_hierarchy_item(f"Heading {taric_code[:2]}.{taric_code[2:4]}", taric_code[:4], hier_descs.get('heading'), is_last=False))
        if len(taric_code) >= 6:
            hierarchy_levels.append(_hierarchy_item(f"Subheading {taric_code[:4]}.{taric_code[4:6]}", taric_code[:6], hier_descs.get('subheading'), is_last=False))
        if len(taric_code) >= 8:
            hierarchy_levels.append(_hierarchy_item(f"CN Code {taric_code[:4]}.{taric_code[4:6]}.{taric_code[6:8]}", taric_code[:8], taric_desc, is_last=len(taric_code) < 10))
        if len(taric_code) >= 10:
            hierarchy_levels.append(_hierarchy_item(f"TARIC {taric_code}", taric_code, taric_desc, is_last=True))

        hierarchy_content = Div(
            *hierarchy_levels,
            style="padding: 1rem 1rem 1.25rem 1.25rem; border-left: 2px solid #E2E8F0; margin-left: 1rem; display: flex; flex-direction: column; gap: 0.75rem;"
        )

    valuation_content = Div(
        Div(
            Div("Invoice Value", style="font-size:12px; font-weight:500; color:#64748B;"),
            Div(f"€ {invoice_value}", style="font-size:14px; font-weight:400; color:#334155; font-family:'JetBrains Mono', monospace;"),
            style="display:flex; justify-content:space-between; align-items:center; padding:0.5rem 0; border-bottom:1px solid #F1F5F9;"
        ),
        Div(
            Div("Duty Rate", style="font-size:12px; font-weight:500; color:#64748B;"),
            Div(f"{duty_rate}%", style="font-size:14px; font-weight:400; color:#334155; font-family:'JetBrains Mono', monospace;"),
            style="display:flex; justify-content:space-between; align-items:center; padding:0.5rem 0; border-bottom:1px solid #F1F5F9;"
        ),
        Div(
            Div("Duty Amount", style="font-size:12px; font-weight:500; color:#64748B;"),
            Div(f"€ {duty_amount:.2f}", style="font-size:14px; font-weight:400; color:#334155; font-family:'JetBrains Mono', monospace;"),
            style="display:flex; justify-content:space-between; align-items:center; padding:0.5rem 0;"
        ),
        style="padding:0.25rem 0;"
    )

    # Origin accordion content
    origin_preference = d.get("origin_preference", "")
    origin_status = d.get("origin_status", "")
    origin_confidence = d.get("origin_confidence", "medium")

    # Determine origin status display
    if origin_status == "likely_qualifies":
        qual_text, qual_cls = "✓ LIKELY QUALIFIES", "vibe-origin-qualifies"
    elif origin_status == "likely_does_not_qualify":
        qual_text, qual_cls = "✗ LIKELY DOES NOT QUALIFY", "vibe-origin-not-qualifies"
    elif origin_status == "requires_more_info":
        qual_text, qual_cls = "? REQUIRES MORE INFORMATION", "vibe-origin-unknown"
    else:
        qual_text, qual_cls = "PENDING", "vibe-origin-unknown"

    origin_content = Div(
        Div(
            Div(
                Div(qual_text, cls=f"vibe-origin-badge {qual_cls}"),
                cls="mb-3"
            ) if origin_status else Div(
                Div("No origin analysis available", style="font-size:14px; color:#64748B;"),
                cls="mb-3"
            ),
            Div(
                Div("Origin Country", style="font-size:12px; font-weight:500; color:#64748B;"),
                Div(origin_country, style="font-size:14px; font-weight:400; color:#334155;"),
                style="display:flex; justify-content:space-between; align-items:center; padding:0.5rem 0; border-bottom:1px solid #F1F5F9;"
            ) if origin_country and origin_country != "N/A" else None,
            Div(
                Div("Preference Status", style="font-size:12px; font-weight:500; color:#64748B;"),
                Div(origin_preference or "Not determined", style="font-size:14px; font-weight:400; color:#334155;"),
                style="display:flex; justify-content:space-between; align-items:center; padding:0.5rem 0; border-bottom:1px solid #F1F5F9;"
            ) if origin_preference else None,
            Div(
                Div("Confidence", style="font-size:12px; font-weight:500; color:#64748B;"),
                Div(origin_confidence.upper(), style="font-size:14px; font-weight:400; color:#334155; font-family:'JetBrains Mono', monospace;"),
                style="display:flex; justify-content:space-between; align-items:center; padding:0.5rem 0;"
            ) if origin_status else None,
            style="padding:0.25rem 0;"
        )
    )

    return Div(
        Div(
            Div(
                H5("Item Details", cls="vibe-batch-detail-title"),
                Button(
                    I(cls="bi bi-x"),
                    cls="vibe-batch-detail-close",
                    hx_get="/batch/item/clear-detail",
                    hx_target="#detail-panel-container",
                ),
                cls="vibe-batch-detail-header",
            ),
            Div(
                Div(
                    Div(
                        taric_code,
                        style=(
                            "display:inline-block; padding:0.5rem 0.875rem;"
                            "background:#F8FAFC; border:1px solid #E2E8F0;"
                            "border-radius:6px; font-size:14px;"
                            "font-family:'JetBrains Mono', monospace;"
                            "color:#334155;"
                        )
                    ),
                    Div(taric_desc, style="font-size:0.8125rem; color:#64748B; margin-top:0.5rem;"),
                    cls="mb-4"
                )
                if taric_code != "N/A"
                else None,
                Div(
                    Div(
                        Span(
                            I(cls="bi bi-shield-check me-1"),
                            f"{conf.upper()} Confidence",
                            cls=f"vibe-conf-pill vibe-conf-{conf}",
                        ),
                        cls="mb-3"
                    )
                    if not is_reviewed
                    else None
                ),
                Div(
                    Div(
                        P(clarification_text),
                        Div(
                            Button(
                                I(cls="bi bi-check-circle me-1"),
                                "Accept as-is",
                                cls="vibe-batch-action-btn vibe-batch-action-secondary",
                                hx_post=f"/batch/item/{job_id}/{idx}/accept",
                                hx_target="#detail-panel-container",
                            ),
                            Button(
                                I(cls="bi bi-plus-circle me-1"),
                                "Add Details",
                                cls="vibe-batch-action-btn vibe-batch-action-warning-primary",
                                hx_post=f"/batch/item/{job_id}/{idx}/add-details",
                                hx_target="#detail-panel-container",
                            ),
                            cls="d-flex gap-0.5rem"
                        ),
                        cls="vibe-batch-clarification-alert"
                    )
                    if needs_clarification
                    and not is_reviewed
                    and not is_resolved
                    and not show_add_details
                    else None
                ),
                Div(
                    Div(
                        P(
                            "Provide additional details to clarify this item:",
                        ),
                        Textarea(
                            name="additional_details",
                            placeholder="Describe the product material, function, intended use, or any other relevant details...",
                            cls="vibe-batch-details-textarea",
                            rows="4",
                        ),
                        Div(
                            Button(
                                "Cancel",
                                cls="vibe-batch-action-btn vibe-batch-action-ghost",
                                hx_post=f"/batch/item/{job_id}/{idx}/detail",
                                hx_target="#detail-panel-container",
                            ),
                            Button(
                                I(cls="bi bi-check-circle me-1"),
                                "Submit",
                                cls="vibe-batch-action-btn vibe-batch-action-warning-primary",
                                hx_post=f"/batch/item/{job_id}/{idx}/submit-details",
                                hx_target="#detail-panel-container",
                            ),
                            cls="d-flex gap-0.5rem mt-3"
                        ),
                        cls="vibe-batch-add-details-alert"
                    ),
                    cls="mb-4"
                )
                if needs_clarification
                and not is_reviewed
                and not is_resolved
                and show_add_details
                else None,
                Div(
                    Div(
                        Div(
                            I(cls="bi bi-check-circle-fill me-2"),
                            Span("Resolved", cls="fw-semibold"),
                            style="color:#166534; font-weight:600;"
                        ),
                        P(
                            "This item has been accepted as-is.",
                            style="font-size:0.8125rem; color:#64748B; margin:0;"
                        ),
                        cls="text-center py-3"
                    ),
                    style="background:#DCFCE7; border:1px solid #bbf7d0; border-radius:8px; padding:1rem; margin-bottom:1rem;"
                )
                if is_resolved
                else None,
                make_flush_accordion("Classification Hierarchy", hierarchy_content, f"hierarchy-{job_id}-{idx}")
                if hierarchy_content
                else None,
                make_flush_accordion("Valuation & Duty", valuation_content, f"valuation-{job_id}-{idx}"),
                make_flush_accordion("Origin", origin_content, f"origin-{job_id}-{idx}"),
                Div(
                    Div(
                        I(cls="bi bi-check-circle-fill me-1"),
                        "Reviewed",
                        cls="vibe-batch-reviewed-badge",
                    ),
                    cls="mb-3"
                )
                if is_reviewed
                else None,
                Div(
                    Button(
                        I(cls="bi bi-check-circle me-1"),
                        "Mark as Reviewed",
                        cls="vibe-batch-action-btn vibe-batch-action-primary w-100",
                        hx_post=f"/batch/item/{job_id}/{idx}/review",
                        hx_target="#detail-panel-container",
                    )
                    if not is_reviewed
                    else None,
                    Button(
                        I(cls="bi bi-check-all me-1"),
                        "Approved" if is_approved else "Approve",
                        cls=f"vibe-batch-action-btn {'vibe-batch-action-approved' if is_approved else 'vibe-batch-action-approve'} w-100 mt-2",
                        hx_post=f"/batch/item/{job_id}/{idx}/approve",
                        hx_target="#detail-panel-container",
                        disabled=is_approved,
                    ),
                    style="margin-top: 24px;"
                ),
                cls="vibe-batch-detail-body",
            ),
            cls="vibe-batch-detail-panel",
        ),
        id="detail-panel-container",
        hx_swap_oob="true",
    )


def SkeletonRow():
    """Generate a skeleton loader row for pending items."""
    return Tr(
        Td(style="width:40px;"),
        Td(Div(cls="table-skeleton-text table-skeleton-text-lg")),
        Td(Div(cls="table-skeleton-text table-skeleton-text-md")),
        Td(Div(cls="table-skeleton-text table-skeleton-text-lg")),
        Td(Div(cls="table-skeleton-badge")),
        Td(Div(cls="table-skeleton-text table-skeleton-text-sm")),
        Td(Div(cls="table-skeleton-text table-skeleton-text-xs"), cls="text-end"),
        Td(Div(cls="table-skeleton-text table-skeleton-text-xs"), cls="text-end"),
        cls="skeleton-row",
    )


def ConfidencePill(conf, is_skeleton=False):
    """Generate confidence pill or skeleton."""
    if is_skeleton:
        return Span(cls="skeleton-badge")
    cls = (
        f"conf-pill conf-{conf}"
        if conf in ["high", "medium", "low"]
        else "badge bg-secondary"
    )
    return Span(conf.upper() if isinstance(conf, str) else "N/A", cls=cls)


def _build_review_rows(job_id: str, items: list, active_idx: int | None = None) -> list:
    """Build table row elements from items — skeleton for pending, real data for done."""
    rows = []
    for idx, item in enumerate(items):
        d = (
            item
            if isinstance(item, dict)
            else (item.model_dump() if hasattr(item, "model_dump") else item.dict())
        )
        status = d.get("status", ItemStatus.PENDING)
        if hasattr(status, "value"):
            status = status.value
        elif hasattr(status, "name"):
            status = status.name

        if status in ["pending", ItemStatus.PENDING]:
            rows.append(
                Tr(
                    Td(style="width:40px;"),
                    Td(
                        Div(cls="table-skeleton-text table-skeleton-text-lg"),
                        cls="text-truncate",
                        style="max-width: 250px;",
                    ),
                    Td(Div(cls="table-skeleton-text table-skeleton-text-md")),
                    Td(Div(cls="table-skeleton-text table-skeleton-text-lg")),
                    Td(Div(cls="table-skeleton-badge")),
                    Td(Div(cls="table-skeleton-text table-skeleton-text-sm")),
                    Td(
                        Div(cls="table-skeleton-text table-skeleton-text-xs"),
                        cls="text-end",
                    ),
                    Td(
                        Div(cls="table-skeleton-text table-skeleton-text-xs"),
                        cls="text-end",
                    ),
                    cls="skeleton-row",
                )
            )
        else:
            conf = d.get("classification_confidence", "medium")
            if hasattr(conf, "name"):
                conf = conf.name.lower()
            elif hasattr(conf, "value"):
                conf = conf.value.lower()

            is_approved = d.get("approved", False)

            # Determine row classes based on active/approved state
            row_cls = "review-table-row"
            if active_idx == idx:
                row_cls += " review-table-row-active"
            if is_approved:
                row_cls += " review-table-row-approved"

            # Check if item is resolved (accepted as-is or details submitted)
            is_resolved = d.get("resolution_status") == "resolved"

            # Clarification column - muted when resolved
            clarification_val = d.get("clarification") or d.get("clarification_needed")
            if is_resolved:
                clarification_cell = Td(
                    Div(
                        I(cls="bi bi-check-circle-fill me-1 text-emerald-600"),
                        Span("Resolved", cls="text-emerald-700 fw-medium"),
                        cls="d-flex align-items-center gap-1",
                    ),
                    cls="text-truncate",
                    style="max-width: 300px;",
                )
            elif clarification_val:
                clarification_cell = Td(
                    clarification_val,
                    cls="text-amber-600 text-truncate",
                    style="max-width: 300px; color: #d97706; font-size: 0.75rem;",
                )
            else:
                clarification_cell = Td(
                    "—", cls="text-truncate", style="max-width: 300px;"
                )

            rows.append(
                Tr(
                    Td(
                        Input(
                            type="checkbox",
                            cls="row-approve-checkbox",
                            data_idx=str(idx),
                            checked=is_approved,
                            onclick="event.stopPropagation(); updateApproveButton()",
                        ),
                        style="width:40px; text-align:center; vertical-align:middle;",
                    ),
                    Td(
                        d.get("description", ""),
                        cls="text-truncate",
                        style="max-width: 250px; font-weight: 500;",
                    ),
                    Td(
                        d.get("taric_code", ""),
                        style='font-family: "JetBrains Mono", "SF Mono", monospace; color: #4b5563;',
                    ),
                    clarification_cell,
                    Td(ConfidencePill(conf)),
                    Td(d.get("origin_country") or "—"),
                    Td(
                        f"{d.get('invoice_value'):.2f}" if isinstance(d.get("invoice_value"), (int, float)) else (str(d.get("invoice_value") or "—")),
                        cls="text-end",
                    ),
                    Td(
                        f"{d.get('duty_amount'):.2f}" if isinstance(d.get("duty_amount"), (int, float)) else (str(d.get("duty_amount") or "—")),
                        cls="text-end",
                        style="font-weight: 600;",
                    ),
                    hx_get=f"/batch/item/{job_id}/{idx}/detail",
                    hx_target="#detail-panel-container",
                    cls=row_cls,
                )
            )
    return rows


def _build_progress_header(
    total: int,
    processed: int,
    is_complete: bool,
    progress_pct: int,
    oob: bool = False,
) -> object:
    """Build the progress header div, optionally marked for OOB swap."""
    if is_complete:
        heading = f"Review {total} Extracted Items"
        progress_bar = None
    else:
        heading = f"{total} docs to process"
        bar_style = f"width: {progress_pct}%; height: 8px;"
        bar_cls = "progress-bar-fill animated"
        progress_bar = Div(
            Div(cls=bar_cls, style=bar_style), cls="progress-bar-container w-100 mb-0"
        )

    return Div(
        Div(
            H3(heading, cls="h5 font-semibold mb-1"),
            cls="mb-3 d-flex justify-content-between align-items-center",
        ),
        progress_bar,
        cls="p-4 border-bottom bg-slate-50/50",
        id="review-table-header",
        hx_swap_oob="outerHTML:#review-table-header" if oob else None,
    )


def ReviewProgressOob(job_id: str, job) -> tuple:
    """Return OOB fragments that update only the header and tbody — no full page re-render."""
    items = job.items or []
    total = job.total_items or len(items)
    processed = getattr(job, "processed_items", 0) or 0
    is_complete = job.status == JobStatus.COMPLETE
    progress_pct = int((processed / max(total, 1)) * 100)

    header = _build_progress_header(
        total, processed, is_complete, progress_pct, oob=True
    )
    tbody = Tbody(
        *_build_review_rows(job_id, items),
        id="review-table-body",
        hx_swap_oob="outerHTML:#review-table-body",
    )

    if is_complete:
        # Stop polling; trigger a clean final load via the review endpoint
        poller = Div(
            id="progress-poller",
            hx_get=f"/batch/review/{job_id}",
            hx_trigger="load",
            hx_target="#batch-view",
            hx_swap="innerHTML",
            style="display:none",
        )
    else:
        poller = Div(
            id="progress-poller",
            hx_get=f"/batch/progress/{job_id}",
            hx_trigger="every 1s",
            hx_swap="outerHTML",
            style="display:none",
        )

    # HTMX 2.0: oobSwap() removes the hx-swap-oob attribute but does NOT remove
    # the element from the primary fragment. wrapping OOB elements in <template>
    # makes HTMX process their OOB swaps and then discard the template entirely
    # before the main swap — preventing header/tbody from being injected at the
    # poller's DOM position on every poll cycle.
    return poller, Template(header, tbody)


def ReviewTable(
    job_id: str,
    items: list,
    filter_mode: str = "all",
    is_progressive: bool = False,
    total_items: int | None = None,
    processed_items: int | None = None,
    active_idx: int | None = None,
) -> object:
    """Modern version of the review table with inline side panel layout."""
    total = total_items or len(items)
    processed = processed_items or sum(
        1
        for item in items
        if (
            item.get("status")
            if isinstance(item, dict)
            else getattr(item, "status", None)
        )
        in [
            "success",
            "warning",
            "error",
            ItemStatus.SUCCESS,
            ItemStatus.WARNING,
            ItemStatus.ERROR,
        ]
    )
    is_complete = processed >= total and not is_progressive
    progress_pct = int((processed / max(total, 1)) * 100)

    rows = _build_review_rows(job_id, items, active_idx=active_idx)

    poller = (
        Div(
            id="progress-poller",
            hx_get=f"/batch/progress/{job_id}",
            hx_trigger="every 1s",
            hx_swap="outerHTML",
            style="display:none",
        )
        if is_progressive
        else None
    )

    return Div(
        WorkflowHeader("review"),
        Div(
            _build_progress_header(total, processed, is_complete, progress_pct),
            # Header with progress — replaced inline for initial render only
            # Main layout: table + detail panel
            Div(
                Div(
                    # Summary header with Approve Selected + export buttons
                    Div(
                        Div(
                            Span("Summary:", cls="small fw-bold text-slate-700 me-2"),
                            ConfidenceSummary(items, job_id)
                            if is_complete
                            else Div("Processing...", cls="text-slate-500 small"),
                            cls="summary-bar-left",
                        ),
                        Div(
                            Button(
                                I(cls="bi bi-check-all me-1"),
                                "Approve Selected",
                                id="approve-selected-btn",
                                cls="vibe-approve-selected-btn",
                                disabled=True,
                                hx_post=f"/batch/item/{job_id}/approve-selected",
                                hx_target="#review-table-body",
                                hx_swap="outerHTML",
                                hx_include="[name='approve_idx']",
                            ),
                            A(
                                I(cls="bi bi-download me-1"),
                                "CSV",
                                cls="vibe-batch-export-btn",
                                href=f"/batch/export/{job_id}/csv",
                                download=True,
                            )
                            if is_complete
                            else None,
                            A(
                                I(cls="bi bi-download me-1"),
                                "Excel",
                                cls="vibe-batch-export-btn",
                                href=f"/batch/export/{job_id}/excel",
                                download=True,
                            )
                            if is_complete
                            else None,
                            A(
                                I(cls="bi bi-download me-1"),
                                "XML",
                                cls="vibe-batch-export-btn",
                                href=f"/batch/export/{job_id}/xml",
                                download=True,
                            )
                            if is_complete
                            else None,
                            cls="summary-bar-right",
                        ),
                        cls="summary-bar",
                    ),
                    # AG Grid Table
                    Div(
                        Div(id="review-ag-grid", cls="ag-theme-alpine", style="height: 100%; width: 100%;"),
                        Script(f"""
(function() {{
    // Column definitions with flex layout and resizable columns
    const columnDefs = [
        {{
            headerName: '',
            field: 'select',
            width: 40,
            checkboxSelection: true,
            headerCheckboxSelection: true,
            resizable: false,
            sortable: false,
            filter: false,
            pinned: 'left'
        }},
        {{
            headerName: 'DESCRIPTION',
            field: 'description',
            flex: 3,
            minWidth: 250,
            resizable: true,
            sortable: true,
            filter: true,
            tooltipField: 'description',
            cellClass: 'cell-description'
        }},
        {{
            headerName: 'TARIC',
            field: 'taric_code',
            width: 120,
            resizable: true,
            sortable: true,
            filter: true,
            cellClass: 'cell-monospace'
        }},
        {{
            headerName: 'CLARIFICATION NEEDED',
            field: 'clarification',
            width: 200,
            resizable: true,
            sortable: true,
            filter: true,
            tooltipField: 'clarification',
            cellRenderer: function(params) {{
                if (params.value === 'Resolved') {{
                    return '<span class="text-emerald-700 fw-medium"><i class=\"bi bi-check-circle-fill me-1\"></i>Resolved</span>';
                }}
                return params.value || '—';
            }}
        }},
        {{
            headerName: 'CONFIDENCE',
            field: 'classification_confidence',
            width: 120,
            resizable: true,
            sortable: true,
            filter: true,
            cellRenderer: function(params) {{
                const conf = (params.value || 'medium').toLowerCase();
                const cls = 'conf-pill conf-' + conf;
                return '<span class="' + cls + '">' + conf.toUpperCase() + '</span>';
            }}
        }},
        {{
            headerName: 'ORIGIN',
            field: 'origin_country',
            width: 100,
            resizable: true,
            sortable: true,
            filter: true
        }},
        {{
            headerName: 'VALUE',
            field: 'invoice_value',
            width: 100,
            resizable: true,
            sortable: true,
            filter: 'agNumberColumnFilter',
            type: 'numericColumn',
            cellClass: 'cell-numeric',
            valueFormatter: function(params) {{
                if (params.value === null || params.value === undefined) return '—';
                return params.value.toFixed(2);
            }}
        }},
        {{
            headerName: 'DUTY €',
            field: 'duty_amount',
            width: 100,
            resizable: true,
            sortable: true,
            filter: 'agNumberColumnFilter',
            type: 'numericColumn',
            cellClass: 'cell-numeric font-weight-semibold',
            valueFormatter: function(params) {{
                if (params.value === null || params.value === undefined) return '—';
                return params.value.toFixed(2);
            }}
        }}
    ];

    // Row data
    const rowData = {json.dumps([
        {{
            'select': False,
            'description': d.get('description', ''),
            'taric_code': d.get('taric_code', ''),
            'clarification': 'Resolved' if d.get('resolution_status') == 'resolved' else (d.get('clarification') or d.get('clarification_needed') or ''),
            'classification_confidence': (d.get('classification_confidence', 'medium').name if hasattr(d.get('classification_confidence'), 'name') else d.get('classification_confidence', 'medium')).lower(),
            'origin_country': d.get('origin_country') or '—',
            'invoice_value': d.get('invoice_value'),
            'duty_amount': d.get('duty_amount'),
            'approved': d.get('approved', False),
            'idx': idx
        }} for idx, item in enumerate(items)
        for d in [item if isinstance(item, dict) else (item.model_dump() if hasattr(item, "model_dump") else item.dict())]
    ])};

    // Grid options
    const gridOptions = {{
        columnDefs: columnDefs,
        rowData: rowData,
        rowHeight: 48,
        headerHeight: 40,
        defaultColDef: {{
            resizable: true,
            sortable: true,
            filter: true,
            menuTabs: ['filterMenuTab', 'generalMenuTab', 'columnsMenuTab']
        }},
        enableBrowserTooltips: true,
        tooltipShowDelay: 0,
        tooltipHideDelay: 2000,
        rowSelection: 'multiple',
        suppressRowClickSelection: false,
        onRowClicked: function(event) {{
            const idx = event.data.idx;
            htmx.ajax('GET', '/batch/item/{job_id}/' + idx + '/detail', '#detail-panel-container');
        }},
        onSelectionChanged: function(event) {{
            const selectedRows = gridOptions.api.getSelectedRows();
            const btn = document.getElementById('approve-selected-btn');
            if (btn) {{
                btn.disabled = selectedRows.length === 0;
            }}
            // Update hidden inputs for HTMX
            document.querySelectorAll('input[name="approve_idx"]').forEach(function(el) {{
                el.remove();
            }});
            selectedRows.forEach(function(row) {{
                const hidden = document.createElement('input');
                hidden.type = 'hidden';
                hidden.name = 'approve_idx';
                hidden.value = row.idx;
                if (btn && btn.parentNode) {{
                    btn.parentNode.appendChild(hidden);
                }}
            }});
        }},
        onGridReady: function(params) {{
            params.api.sizeColumnsToFit();
        }},
        onRowDataUpdated: function(params) {{
            params.api.sizeColumnsToFit();
        }}
    }};

    // Initialize grid
    const gridDiv = document.getElementById('review-ag-grid');
    if (gridDiv && typeof agGrid !== 'undefined') {{
        new agGrid.Grid(gridDiv, gridOptions);
    }}

    // Expose filter function globally
    window.filterTableByConfidence = function(jobId, confidence) {{
        if (!gridOptions.api) return;
        const filterInstance = gridOptions.api.getFilterInstance('classification_confidence');
        if (confidence === 'all') {{
            filterInstance.setModel(null);
        }} else {{
            filterInstance.setModel({{
                type: 'equals',
                filter: confidence
            }});
        }}
        gridOptions.api.onFilterChanged();
    }};
}})();
"""),
                        cls="flex-1 overflow-auto ag-grid-container",
                    ),
                    cls="vibe-batch-table-col",
                ),
                # Detail panel container (inline side panel)
                Div(id="detail-panel-container", cls="vibe-batch-detail-col"),
                cls="vibe-batch-review-layout",
            ),
            cls="review-table-card animate-in workflow-content",
            id="review-table-container",
        ),
        poller,
        Script("""
            // Confidence filter — confidence pill is now col index 4 (after checkbox col)
            window.filterTableByConfidence = function(jobId, confidence) {
                const tbody = document.getElementById('review-table-body');
                if (!tbody) return;
                const rows = tbody.querySelectorAll('tr');
                rows.forEach(function(row) {
                    const confCell = row.children[4];
                    if (!confCell) return;
                    const confText = confCell.textContent.trim().toLowerCase();
                    var shouldShow = false;
                    if (confidence === 'all') {
                        shouldShow = true;
                    } else if (confidence === 'high' && confText.includes('high')) {
                        shouldShow = true;
                    } else if (confidence === 'medium' && confText.includes('medium')) {
                        shouldShow = true;
                    } else if (confidence === 'low' && confText.includes('low')) {
                        shouldShow = true;
                    }
                    row.style.display = shouldShow ? '' : 'none';
                });
                // Update active state on badges
                document.querySelectorAll('.summary-badge').forEach(function(badge) {
                    badge.classList.remove('summary-badge-active');
                });
                event.target.closest('.summary-badge').classList.add('summary-badge-active');
            };

            // Enable/disable "Approve Selected" button based on checked checkboxes
            window.updateApproveButton = function() {
                var checked = document.querySelectorAll('.row-approve-checkbox:checked');
                var btn = document.getElementById('approve-selected-btn');
                if (!btn) return;
                btn.disabled = checked.length === 0;
                // Rebuild hidden inputs so HTMX carries the selected indices
                document.querySelectorAll('input[name="approve_idx"]').forEach(function(el) {
                    el.remove();
                });
                checked.forEach(function(cb) {
                    var hidden = document.createElement('input');
                    hidden.type = 'hidden';
                    hidden.name = 'approve_idx';
                    hidden.value = cb.dataset.idx;
                    btn.parentNode.appendChild(hidden);
                });
            };
        """),
    )


def OcrTextPanel(ocr_text: str) -> object:
    """Right-panel OCR text content.

    Returned standalone by the tab-switch route so only this panel is swapped
    (no full-page blink).  Also used inline by OcrVerificationPanel on initial render.
    """
    return Div(
        Div(
            Div(
                I(cls="bi bi-file-text me-2"),
                "EXTRACTED TEXT",
                cls="fw-bold small text-slate-500",
            ),
            Div(
                Div(
                    Button(
                        "Formatted",
                        cls="seg-btn active",
                        onclick="(function(btn){document.getElementById('structured-view').style.display='';document.getElementById('raw-view').style.display='none';btn.parentNode.querySelectorAll('.seg-btn').forEach(b=>b.classList.remove('active'));btn.classList.add('active')})(this)",
                    ),
                    Button(
                        "Raw",
                        cls="seg-btn",
                        onclick="(function(btn){document.getElementById('structured-view').style.display='none';document.getElementById('raw-view').style.display='';btn.parentNode.querySelectorAll('.seg-btn').forEach(b=>b.classList.remove('active'));btn.classList.add('active')})(this)",
                    ),
                    cls="segmented-control",
                ),
                Div(
                    I(cls="bi bi-pencil-square", style="color: #64748B; cursor: pointer;", onclick="document.getElementById('ocr-markdown-preview').focus()"),
                    cls="d-flex align-items-center ms-3",
                ),
                cls="d-flex align-items-center",
            ),
            cls="extracted-text-header",
        ),
        # Formatted Markdown View — rendered but contenteditable
        Div(
            # Content area with markdown preview
            Div(
                Div(
                    id="ocr-markdown-preview",
                    cls="ocr-markdown-preview",
                    contenteditable="true",
                    spellcheck="false",
                ),
                # Hidden textarea carries the canonical text for form submission
                Textarea(
                    ocr_text,
                    name="ocr_text",
                    id="ocr-text-hidden",
                    style="display:none;",
                    aria_hidden="true",
                ),
                cls="ocr-text-content",
            ),
            # Action Bar with persistent Save Button (disabled by default)
            Div(
                Button(
                    I(cls="bi bi-check-circle me-1"),
                    "Save Changes",
                    cls="ocr-save-btn",
                    id="ocr-save-btn",
                    type="button",
                    disabled=True,
                ),
                cls="ocr-action-bar",
            ),
            cls="ocr-text-container",
            id="structured-view",
            style="display: flex; flex-direction: column; flex: 1;",
        ),
        Script("""
(function() {
    var preview = document.getElementById('ocr-markdown-preview');
    var hidden  = document.getElementById('ocr-text-hidden');
    var container = document.getElementById('structured-view');
    var saveBtn = document.getElementById('ocr-save-btn');
    var editIndicator = document.getElementById('edit-indicator');

    function renderMd(source) {
        if (!preview) return;
        if (typeof marked !== 'undefined') {
            preview.innerHTML = marked.parse(source || '');
        } else {
            preview.style.whiteSpace = 'pre-wrap';
            preview.textContent = source || '';
        }
    }

    function init() {
        if (typeof marked !== 'undefined') {
            renderMd(hidden ? hidden.value : '');
        } else {
            window.addEventListener('load', function() { renderMd(hidden ? hidden.value : ''); });
        }
    }
    init();

    function updateSaveButton(enabled) {
        if (saveBtn) {
            saveBtn.disabled = !enabled;
        }
    }

    function showFocusState() {
        if (container) container.classList.add('focused');
        if (editIndicator) editIndicator.classList.add('active');
    }

    function hideFocusState() {
        if (container) container.classList.remove('focused');
        if (editIndicator) editIndicator.classList.remove('active');
    }

    if (preview) {
        preview.addEventListener('focus', showFocusState);
        preview.addEventListener('input', function() {
            if (hidden) hidden.value = preview.innerText;
            updateSaveButton(true);
        });
        preview.addEventListener('blur', hideFocusState);
    }

    if (saveBtn) {
        saveBtn.addEventListener('click', function() {
            saveBtn.classList.add('saving');
            setTimeout(function() {
                updateSaveButton(false);
                saveBtn.classList.remove('saving');
            }, 500);
        });
    }

    document.addEventListener('input', function(e) {
        if (e.target && e.target.id === 'ocr-text-raw') {
            if (hidden) hidden.value = e.target.value;
            renderMd(e.target.value);
            updateSaveButton(true);
        }
    });
})();
"""),
        # Raw View (editable textarea — full markdown source)
        Div(
            # Content area with textarea
            Div(
                Textarea(
                    ocr_text or "Loading extracted text...",
                    id="ocr-text-raw",
                    name="ocr_text_raw",
                    cls="extracted-text-area",
                ),
                # Hidden textarea for form submission
                Textarea(
                    ocr_text,
                    name="ocr_text",
                    id="ocr-text-hidden-raw",
                    style="display:none;",
                    aria_hidden="true",
                ),
                cls="ocr-text-content",
            ),
            # Action Bar with persistent Save Button (disabled by default)
            Div(
                Button(
                    I(cls="bi bi-check-circle me-1"),
                    "Save Changes",
                    cls="ocr-save-btn",
                    id="ocr-save-btn-raw",
                    type="button",
                    disabled=True,
                ),
                cls="ocr-action-bar",
            ),
            cls="ocr-text-container",
            id="raw-view",
            style="display: none; flex-direction: column; flex: 1;",
        ),
        Script("""
(function() {
    var rawTextarea = document.getElementById('ocr-text-raw');
    var container = document.getElementById('raw-view');
    var saveBtn = document.getElementById('ocr-save-btn-raw');
    var hidden = document.getElementById('ocr-text-hidden-raw');
    var preview = document.getElementById('ocr-markdown-preview');
    var editIndicator = document.getElementById('edit-indicator');

    function updateSaveButton(enabled) {
        if (saveBtn) {
            saveBtn.disabled = !enabled;
        }
    }

    function showFocusState() {
        if (container) container.classList.add('focused');
        if (editIndicator) editIndicator.classList.add('active');
    }

    function hideFocusState() {
        if (container) container.classList.remove('focused');
        if (editIndicator) editIndicator.classList.remove('active');
    }

    if (rawTextarea) {
        rawTextarea.addEventListener('focus', showFocusState);
        rawTextarea.addEventListener('input', function() {
            if (hidden) hidden.value = rawTextarea.value;
            if (preview && typeof marked !== 'undefined') {
                preview.innerHTML = marked.parse(rawTextarea.value);
            }
            updateSaveButton(true);
        });
        rawTextarea.addEventListener('blur', hideFocusState);
    }

    if (saveBtn) {
        saveBtn.addEventListener('click', function() {
            saveBtn.classList.add('saving');
            setTimeout(function() {
                updateSaveButton(false);
                saveBtn.classList.remove('saving');
            }, 500);
        });
    }
})();
"""),
        cls="verification-right",
        id="verification-right",
    )


def OcrVerificationPanel(active_file_id: int, extracted_text: str = "") -> object:
    """Side-by-side verification panel with file tabs.

    PDF viewers for ALL files are pre-rendered (hidden) so tab switches are
    instant client-side show/hide — no full panel re-render, no blink.
    OCR text for non-active files is pre-warmed in the background so the
    right-panel HTMX swap is served from cache.
    """
    files = list(batch_files())
    if not files:
        return Div("No files to verify")

    # Build file tabs — onclick handles instant PDF switch in JS;
    # HTMX swaps only the right (OCR text) panel, not the whole page.
    tabs = []
    for idx, f in enumerate(files):
        is_active = f["id"] == active_file_id
        badge_cls = (
            "vibe-verify-tab-badge primary"
            if f["is_primary"]
            else "vibe-verify-tab-badge supporting"
        )
        badge_text = "Primary" if f["is_primary"] else "Supporting"

        tabs.append(
            Button(
                Span(f["filename"]),
                Span(badge_text, cls=badge_cls),
                onclick=f"switchVerifyTab({f['id']},{idx + 1},{len(files)})",
                # HTMX fires in parallel: swaps only the OCR text panel
                hx_get=f"/batch/verify/{f['id']}",
                hx_target="#verification-right",
                hx_swap="outerHTML",
                hx_trigger="click",
                cls=f"vibe-verify-tab{' active' if is_active else ''}",
                data_fid=str(f["id"]),
            )
        )

    # Get the active file
    active_file = next((f for f in files if f["id"] == active_file_id), files[0])

    # Build one PDF pane per file.  All are rendered into the DOM; non-active panes
    # are hidden via display:none and their PDF.js viewer is lazily initialised on
    # first show, avoiding any network round-trips when the user switches tabs.
    pdf_panes = []
    for f in files:
        is_active_pane = f["id"] == active_file_id
        fid = f["id"]
        ext = f["filename"].split(".")[-1].lower()
        pane_style = "" if is_active_pane else "display:none;"

        if ext == "pdf":
            pdf_url = f"/batch/file/{fid}/stream"
            pane = Div(
                Div(
                    Span(f["filename"], cls="pdf-viewer-filename"),
                    Div(
                        Button(
                            "‹",
                            cls="pdf-zoom-btn",
                            type="button",
                            data_file_id=str(fid),
                            data_action="prev-page",
                            title="Previous page",
                        ),
                        Span("1", id=f"pdf-page-num-{fid}"),
                        Span(" / ", cls="text-slate-400 mx-1"),
                        Span("—", id=f"pdf-page-count-{fid}"),
                        Button(
                            "›",
                            cls="pdf-zoom-btn",
                            type="button",
                            data_file_id=str(fid),
                            data_action="next-page",
                            title="Next page",
                        ),
                        cls="pdf-viewer-pagination",
                    ),
                    Div(
                        Button(
                            "−",
                            cls="pdf-zoom-btn",
                            type="button",
                            data_file_id=str(fid),
                            data_action="zoom-out",
                        ),
                        Span("100%", id=f"pdf-zoom-level-{fid}", cls="pdf-zoom-level"),
                        Button(
                            "+",
                            cls="pdf-zoom-btn",
                            type="button",
                            data_file_id=str(fid),
                            data_action="zoom-in",
                        ),
                        cls="pdf-zoom-controls",
                    ),
                    cls="pdf-viewer-toolbar",
                ),
                Div(
                    Div(
                        Canvas(id=f"pdf-canvas-{fid}"),
                        id=f"pdf-canvas-inner-{fid}",
                    ),
                    cls="pdf-canvas-container",
                    id=f"pdf-canvas-wrapper-{fid}",
                    data_pdf_zoom="1",
                ),
                Script(f"""
// Global viewer registry — survives HTMX swaps, one entry per file_id
window.__pdfViewers = window.__pdfViewers || {{}};

(function() {{
    var fid = {fid};
    var pdfUrl = '{pdf_url}';
    var currentPage = 1;
    var pdfDoc = null;
    var rendering = false;
    var dpr = window.devicePixelRatio || 1;
    // fitScale: scale that fits the full page in the viewer at 100% zoom
    var fitScale = 1.0;
    // zoomFactor: user zoom multiplier (1.0 = fit-to-screen)
    var zoomFactor = 1.0;

    function getScale() {{ return fitScale * zoomFactor; }}

    function updateZoomLabel() {{
        var el = document.getElementById('pdf-zoom-level-' + fid);
        if (el) el.textContent = Math.round(zoomFactor * 100) + '%';
    }}

    function renderPage(num) {{
        if (!pdfDoc) return;
        if (rendering) {{ setTimeout(function() {{ renderPage(num); }}, 50); return; }}
        rendering = true;
        pdfDoc.getPage(num).then(function(page) {{
            var canvas = document.getElementById('pdf-canvas-' + fid);
            if (!canvas) {{ rendering = false; return; }}
            var ctx = canvas.getContext('2d');
            // Render at display scale × dpr for crisp HiDPI output
            var scale = getScale() * dpr;
            var viewport = page.getViewport({{ scale: scale }});
            canvas.width = viewport.width;
            canvas.height = viewport.height;
            // CSS size = visual size (without dpr factor)
            canvas.style.width  = Math.round(viewport.width  / dpr) + 'px';
            canvas.style.height = Math.round(viewport.height / dpr) + 'px';
            page.render({{ canvasContext: ctx, viewport: viewport }}).promise.then(function() {{
                rendering = false;
                var numEl = document.getElementById('pdf-page-num-' + fid);
                if (numEl) numEl.textContent = num;
                updateZoomLabel();
            }}).catch(function() {{ rendering = false; }});
        }}).catch(function() {{ rendering = false; }});
    }}

    function initViewer() {{
        if (typeof pdfjsLib === 'undefined') {{ setTimeout(initViewer, 100); return; }}
        pdfjsLib.GlobalWorkerOptions.workerSrc =
            'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.worker.min.js';
        pdfjsLib.getDocument(pdfUrl).promise.then(function(pdf) {{
            pdfDoc = pdf;
            var pageCountEl = document.getElementById('pdf-page-count-' + fid);
            if (pageCountEl) pageCountEl.textContent = pdf.numPages;
            pdf.getPage(1).then(function(page) {{
                var wrapper = document.getElementById('pdf-canvas-wrapper-' + fid);
                var cw = (wrapper && wrapper.clientWidth  > 0) ? wrapper.clientWidth  - 32 : 600;
                var ch = (wrapper && wrapper.clientHeight > 0) ? wrapper.clientHeight - 32 : 800;
                var natural = page.getViewport({{ scale: 1.0 }});
                // Fit the full page (both dimensions) in the visible pane
                fitScale = Math.min(cw / natural.width, ch / natural.height);
                fitScale = Math.max(fitScale, 0.1);
                renderPage(1);
            }}).catch(function() {{ renderPage(1); }});
        }}).catch(function(err) {{ console.error('PDF.js error:', err); }});
    }}

    // Register this viewer instance
    window.__pdfViewers[fid] = {{
        zoomIn:   function() {{ zoomFactor = Math.min(+(zoomFactor + 0.05).toFixed(2), 5.0); renderPage(currentPage); }},
        zoomOut:  function() {{ zoomFactor = Math.max(+(zoomFactor - 0.05).toFixed(2), 0.05); renderPage(currentPage); }},
        prevPage: function() {{ if (currentPage > 1) {{ currentPage--; renderPage(currentPage); }} }},
        nextPage: function() {{ if (pdfDoc && currentPage < pdfDoc.numPages) {{ currentPage++; renderPage(currentPage); }} }}
    }};

    // Active pane: defer via setTimeout(0) so the DOM is fully laid out before
    // PDF.js measures clientWidth/clientHeight and loads the document.
    // Inactive panes: lazy-init on first tab click (avoid sizing a display:none canvas).
    if ({"true" if is_active_pane else "false"}) {{
        setTimeout(function() {{ initViewer(); }}, 0);
    }} else {{
        window.__pdfLazyInits = window.__pdfLazyInits || {{}};
        window.__pdfLazyInits[{fid}] = function() {{ initViewer(); }};
    }}
}})();

// Single persistent delegation handler — registered once globally.
if (!window.__pdfClickHandlerRegistered) {{
    window.__pdfClickHandlerRegistered = true;
    document.addEventListener('click', function(e) {{
        var btn = e.target.closest('[data-action="zoom-in"],[data-action="zoom-out"],[data-action="prev-page"],[data-action="next-page"]');
        if (!btn) return;
        var fid = parseInt(btn.getAttribute('data-file-id'));
        var viewer = window.__pdfViewers && window.__pdfViewers[fid];
        if (!viewer) return;
        var action = btn.getAttribute('data-action');
        if (action === 'zoom-in') viewer.zoomIn();
        else if (action === 'zoom-out') viewer.zoomOut();
        else if (action === 'prev-page') viewer.prevPage();
        else if (action === 'next-page') viewer.nextPage();
    }}, false);
}}

// Drag-to-pan — registered once per file-id.
window.__pdfDragHandlers = window.__pdfDragHandlers || {{}};
if (!window.__pdfDragHandlers[{fid}]) {{
    window.__pdfDragHandlers[{fid}] = true;
    (function() {{
        var fid = {fid};
        var innerId = 'pdf-canvas-inner-' + fid;
        var isDragging = false;
        var dragStartX = 0, dragStartY = 0;
        var scrollLeftStart = 0, scrollTopStart = 0;

        document.addEventListener('mousedown', function(e) {{
            var el = e.target.closest('#' + innerId);
            if (!el) return;
            var wrapper = document.getElementById('pdf-canvas-wrapper-' + fid);
            if (!wrapper) return;
            isDragging = true;
            dragStartX = e.clientX;
            dragStartY = e.clientY;
            scrollLeftStart = wrapper.scrollLeft;
            scrollTopStart = wrapper.scrollTop;
            e.preventDefault();
        }}, false);

        document.addEventListener('mousemove', function(e) {{
            if (!isDragging) return;
            var dx = dragStartX - e.clientX;
            var dy = dragStartY - e.clientY;
            var wrapper = document.getElementById('pdf-canvas-wrapper-' + fid);
            if (wrapper) {{ wrapper.scrollLeft = scrollLeftStart + dx; wrapper.scrollTop = scrollTopStart + dy; }}
        }}, false);

        document.addEventListener('mouseup', function() {{ isDragging = false; }}, false);
        document.addEventListener('mouseleave', function() {{ isDragging = false; }}, false);
    }})();
}}
"""),
                cls="pdf-viewer-wrapper verify-pdf-pane",
                id=f"verify-pdf-pane-{fid}",
                style=pane_style,
            )
        else:
            pane = Div(
                Img(
                    src=f"/batch/file/{fid}/stream",
                    style="max-width: 100%; max-height: 100%; object-fit: contain;",
                ),
                cls="d-flex justify-content-center align-items-center h-100 verify-pdf-pane",
                id=f"verify-pdf-pane-{fid}",
                style=pane_style,
            )
        pdf_panes.append(pane)

    ocr_text = extracted_text or ""

    return Div(
        WorkflowHeader("verify"),
        Div(
            Div(
                Div(
                    H3("Verify Documents", cls="h5 font-semibold mb-0"),
                    Span(
                        f"{files.index(active_file) + 1}/{len(files)}",
                        cls="badge bg-indigo-100 text-primary ms-2 fw-bold",
                        id="verify-doc-counter",
                    ),
                    cls="d-flex align-items-center",
                ),
                Button(
                    I(cls="bi bi-check-circle me-2"),
                    "Confirm & Process",
                    hx_post=f"/batch/process/confirmed",
                    hx_target="#batch-view",
                    hx_include="[name='ocr_text']",
                    cls="vibe-btn-action fw-semibold",
                ),
                cls="verification-header",
            ),
            # File tabs
            Div(*tabs, cls="vibe-verify-tabs"),
            # Toolbar
            Div(
                Div(
                    Button(
                        "Side by Side",
                        cls="seg-btn active",
                        onclick="(function(btn){document.querySelectorAll('.seg-btn').forEach(function(b){b.classList.remove('active')});btn.classList.add('active');var l=document.getElementById('verification-left'),r=document.getElementById('verification-right');l.style.removeProperty('display');r.style.removeProperty('display')})(this)",
                    ),
                    Button(
                        "Document Only",
                        cls="seg-btn",
                        onclick="(function(btn){document.querySelectorAll('.seg-btn').forEach(function(b){b.classList.remove('active')});btn.classList.add('active');var l=document.getElementById('verification-left'),r=document.getElementById('verification-right');l.style.removeProperty('display');r.style.setProperty('display','none','important')})(this)",
                    ),
                    Button(
                        "Text Only",
                        cls="seg-btn",
                        onclick="(function(btn){document.querySelectorAll('.seg-btn').forEach(function(b){b.classList.remove('active')});btn.classList.add('active');var l=document.getElementById('verification-left'),r=document.getElementById('verification-right');l.style.setProperty('display','none','important');r.style.removeProperty('display')})(this)",
                    ),
                    cls="segmented-control",
                ),
                Div(
                    Span(
                        I(cls="bi bi-check-circle-fill me-1"),
                        "OCR Complete",
                        cls="badge bg-emerald-100 text-emerald-700",
                    ),
                    cls="ms-auto",
                ),
                cls="verification-toolbar",
            ),
            # Split View — left holds all pre-rendered PDF panes; JS shows/hides them
            # instantly on tab click. Only the right (OCR text) panel is swapped via HTMX.
            Div(
                Div(*pdf_panes, cls="verification-left", id="verification-left"),
                OcrTextPanel(ocr_text),
                cls="verification-split",
            ),
            cls="verification-container animate-in workflow-content",
            id="verification-container",
        ),
        # Pre-warm the server-side OCR cache for non-active files in the background.
        Script(
            "(function(){var ids=["
            + ",".join(str(f["id"]) for f in files if f["id"] != active_file_id)
            + "];ids.forEach(function(id){fetch('/batch/verify/'+id,{priority:'low'}).catch(function(){})});})();"
        ),
        id="batch-view",
    )


def OcrLoadingContainer():
    """Loading container shown before OCR processing starts."""
    return Div(
        Div(
            Div(cls="vibe-batch-spinner"),
            H3("Running OCR...", cls="h4 font-semibold mb-2"),
            P("Extracting text from documents", cls="text-slate-500 mb-5"),
            Div(
                Div(cls="vibe-batch-progress-fill animated", style="width: 30%"),
                cls="vibe-batch-progress-track",
            ),
            # animate-in omitted — same flicker fix as UploadProgressContainer
            cls="vibe-batch-processing-card",
        ),
        id="upload-progress-container",
        hx_get="/batch/ocr/run",
        hx_trigger="every 1s",
        hx_swap="outerHTML",
    )


def UploadProgressContainer(
    job_id, progress=0, status_text="Starting...", completed=False, success=False
):
    """Vibe-styled processing screen with centered spinner and pulsing progress.

    When success=True: renders a green checkmark (Ticket 3.2) and auto-routes
    to the review table after 600 ms via HTMX load trigger.
    """
    if success:
        # Auto-route to the review table 600 ms after this element is inserted
        poll_attrs = {
            "hx_get": f"/batch/review/{job_id}",
            "hx_trigger": "load delay:600ms",
            "hx_target": "#batch-view",
            "hx_swap": "innerHTML",
        }
    elif not completed:
        poll_attrs = {
            "hx_get": f"/batch/status/{job_id}",
            "hx_trigger": "every 1s",
            "hx_swap": "outerHTML",
        }
    else:
        poll_attrs = {}

    # Icon: spinning circle while in-progress; static checkmark on success
    if success:
        icon = I(cls="bi bi-check-circle-fill vibe-batch-success-icon")
        title = "Complete!"
        title_style = "color: #166534;"
        fill_cls = "vibe-batch-progress-fill success"
        progress = 100
    else:
        icon = Div(cls="vibe-batch-spinner")
        title = "Processing documents..."
        title_style = ""
        fill_cls = (
            "vibe-batch-progress-fill animated"
            if not completed
            else "vibe-batch-progress-fill"
        )

    return Div(
        Div(
            icon,
            H3(title, cls="h4 font-semibold mb-2", style=title_style),
            P(status_text, cls="text-slate-500 mb-5"),
            Div(
                Div(cls=fill_cls, style=f"width: {progress}%"),
                cls="vibe-batch-progress-track",
            ),
            # animate-in intentionally omitted — it re-fires on every poll swap
            # and causes a visible flicker (Ticket 3.1).
            cls="vibe-batch-processing-card",
        ),
        id="upload-progress-container",
        **poll_attrs,
    )


def FileQueueItem(f):
    """Component for a single file in the queue."""
    icon = get_file_icon(f["filename"])
    is_primary = f["is_primary"]

    badge_cls = "file-badge-primary" if is_primary else "file-badge-supporting"
    badge_text = (
        t("upload.primary_invoice") if is_primary else t("upload.supporting_doc")
    )

    return Div(
        Div(
            Div(I(cls=icon), cls="file-icon"),
            Div(
                Div(f["filename"], cls="fw-medium text-slate-900 small"),
                Div(
                    Span(badge_text, cls=f"file-badge {badge_cls} me-2"),
                    Span("2.4 MB", cls="text-muted small"),
                    cls="d-flex align-items-center mt-1",
                ),
            ),
            cls="file-info",
        ),
        Div(
            Div(
                Button(
                    t("upload.set_primary"),
                    cls="file-set-primary-btn",
                    type="button",
                    hx_post=f"/batch/file/{f['id']}/primary",
                    hx_target="#file-queue-container",
                    hx_swap="outerHTML",
                ),
                cls="d-flex align-items-center",
            )
            if not is_primary
            else None,
            Button(
                I(cls="bi bi-x", style="font-size: 1rem;"),
                cls="file-delete-btn",
                type="button",
                hx_delete=f"/batch/file/{f['id']}/delete",
                hx_target="#file-queue-container",
                hx_swap="outerHTML",
            ),
            cls="d-flex align-items-center",
        ),
        cls="file-item",
        id=f"file-item-{f['id']}",
    )


def FileQueueList():
    """Component rendering the entire queue of uploaded files."""
    files = list(batch_files())
    submit_disabled = len(files) == 0

    if not files:
        return Div(id="file-queue-container")

    return Div(
        Div(
            Div(
                Div(
                    H4("Uploaded Files", cls="h6 font-bold mb-0 text-slate-900"),
                    Span(
                        f"1 invoice + {len(files) - 1} supporting doc(s)"
                        if len(files) > 1
                        else "1 invoice",
                        cls="small text-slate-500",
                    ),
                    cls="file-list-header",
                ),
                Div(*[FileQueueItem(f) for f in files], id="file-queue-list"),
                # Additional context
                Div(
                    Label(t("upload.add_context"), cls="upload-context-label"),
                    Textarea(
                        id="batch-context-input",
                        name="context",
                        placeholder="Add any specific instructions or context for these documents...",
                        cls="upload-context-textarea",
                        defaultValue="This is additional text plus multiple documents for extra usage",
                    ),
                    Div(
                        Button(
                            t("upload.start_processing"),
                            I(cls="bi bi-arrow-right ms-2"),
                            id="batch-submit-btn",
                            cls="vibe-btn-primary mt-4 ms-auto",
                            style="height: 40px; padding: 8px 16px; font-size: 14px; font-weight: 500; width: auto !important;",
                            disabled=submit_disabled,
                            hx_post="/batch/process",
                            hx_target="#batch-view",
                        ),
                        cls="d-flex",
                    ),
                    cls="p-4 bg-slate-50/50 border-top mt-0",
                ),
                cls="file-list-card animate-in",
            ),
            cls="mt-4",
        ),
        id="file-queue-container",
    )


def UploadZone():
    """The main Drag & Drop style upload Form."""
    return Form(
        Input(
            type="file",
            name="files",
            id="file-input",
            multiple=True,
            cls="d-none",
            onchange="this.form.dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }))",
        ),
        Div(
            Div(
                I(cls="bi bi-cloud-upload", style="font-size: 2rem;"),
                cls="upload-icon-wrapper",
            ),
            H3(t("upload.drag_drop"), cls="h5 font-bold mb-2 text-slate-900"),
            P(t("upload.supports_formats"), cls="text-slate-500 small mb-5"),
            Span(
                "Select Files",
                cls="vibe-btn-primary px-6 py-3",
                style="cursor: pointer;",
                onclick="event.stopPropagation(); document.getElementById('file-input').click()",
            ),
            cls="w-100 p-10 text-center",
        ),
        cls="upload-zone w-100 mb-0",
        style="cursor: pointer;",
        ondrop="event.preventDefault(); const files = event.dataTransfer.files; const input = document.getElementById('file-input'); input.files = files; input.dispatchEvent(new Event('change'));",
        ondragover="event.preventDefault(); this.classList.add('dragover');",
        ondragleave="event.preventDefault(); this.classList.remove('dragover');",
        onclick="event.stopPropagation(); document.getElementById('file-input').click()",
        hx_post="/batch/upload",
        hx_encoding="multipart/form-data",
        hx_target="#file-queue-container",
        hx_swap="outerHTML",
    )


def ProgressiveReviewTable(job_id: str, job: BatchJob) -> object:
    """Render the review table with progressive loading enabled via SSE.

    This immediately renders the table structure with skeleton rows for pending items,
    then uses Server-Sent Events to stream updates as items are processed in real-time.
    """
    total_items = job.total_items
    items = job.items if job.items else []
    is_processing = job.status == JobStatus.PROCESSING

    # Calculate initial progress
    processed_count = job.processed_items
    progress_pct = int((processed_count / max(total_items, 1)) * 100) if total_items > 0 else 0

    # Build initial rows - real data for processed items, skeleton for pending
    rows = []
    for idx, item in enumerate(items):
        d = item.model_dump() if hasattr(item, "model_dump") else item.dict()
        status = d.get("status", ItemStatus.PENDING)
        if hasattr(status, "value"):
            status = status.value
        elif hasattr(status, "name"):
            status = status.name

        if status in ["pending", ItemStatus.PENDING] and is_processing:
            # Skeleton row for pending items
            rows.append(
                Tr(
                    Td(style="width:40px;"),
                    Td(
                        Div(cls="table-skeleton-text table-skeleton-text-lg"),
                        cls="text-truncate",
                        style="max-width: 250px;",
                    ),
                    Td(Div(cls="table-skeleton-text table-skeleton-text-md")),
                    Td(Div(cls="table-skeleton-text table-skeleton-text-lg")),
                    Td(Div(cls="table-skeleton-badge")),
                    Td(Div(cls="table-skeleton-text table-skeleton-text-sm")),
                    Td(
                        Div(cls="table-skeleton-text table-skeleton-text-xs"),
                        cls="text-end",
                    ),
                    Td(
                        Div(cls="table-skeleton-text table-skeleton-text-xs"),
                        cls="text-end",
                    ),
                    cls="skeleton-row",
                    id=f"skeleton-row-{idx}",
                )
            )
        else:
            # Real data row
            conf = d.get("classification_confidence", "medium")
            if hasattr(conf, "name"):
                conf = conf.name.lower()
            elif hasattr(conf, "value"):
                conf = conf.value.lower()

            is_approved = d.get("approved", False)
            row_cls = "review-table-row"
            if is_approved:
                row_cls += " review-table-row-approved"

            # Check if item is resolved
            is_resolved = d.get("resolution_status") == "resolved"
            clarification_val = d.get("clarification") or d.get("clarification_needed")
            if is_resolved:
                clarification_cell = Td(
                    Div(
                        I(cls="bi bi-check-circle-fill me-1 text-emerald-600"),
                        Span("Resolved", cls="text-emerald-700 fw-medium"),
                        cls="d-flex align-items-center gap-1",
                    ),
                    cls="text-truncate",
                    style="max-width: 300px;",
                )
            elif clarification_val:
                clarification_cell = Td(
                    clarification_val,
                    cls="text-amber-600 text-truncate",
                    style="max-width: 300px; color: #d97706; font-size: 0.75rem;",
                )
            else:
                clarification_cell = Td(
                    "—", cls="text-truncate", style="max-width: 300px;"
                )

            rows.append(
                Tr(
                    Td(
                        Input(
                            type="checkbox",
                            cls="row-approve-checkbox",
                            data_idx=str(idx),
                            checked=is_approved,
                            onclick="event.stopPropagation(); updateApproveButton()",
                        ),
                        style="width:40px; text-align:center; vertical-align:middle;",
                    ),
                    Td(
                        d.get("description", ""),
                        cls="text-truncate",
                        style="max-width: 250px; font-weight: 500;",
                    ),
                    Td(
                        d.get("taric_code", ""),
                        style='font-family: "JetBrains Mono", "SF Mono", monospace; color: #4b5563;',
                    ),
                    clarification_cell,
                    Td(ConfidencePill(conf)),
                    Td(d.get("origin_country") or "—"),
                    Td(
                        f"{d.get('invoice_value'):.2f}" if isinstance(d.get("invoice_value"), (int, float)) else (str(d.get("invoice_value") or "—")),
                        cls="text-end",
                    ),
                    Td(
                        f"{d.get('duty_amount'):.2f}" if isinstance(d.get("duty_amount"), (int, float)) else (str(d.get("duty_amount") or "—")),
                        cls="text-end",
                        style="font-weight: 600;",
                    ),
                    hx_get=f"/batch/item/{job_id}/{idx}/detail",
                    hx_target="#detail-panel-container",
                    cls=row_cls,
                    id=f"row-{idx}",
                )
            )

    # Build summary section
    if is_processing:
        summary_section = Div(
            Span("Summary:", cls="small fw-bold text-slate-700 me-2"),
            Span(f"Processing item {processed_count + 1} of {total_items}...", cls="text-slate-500 small"),
            cls="d-flex align-items-center",
        )
    else:
        summary_section = ConfidenceSummary(items, job_id) if items else Span("No items", cls="text-slate-500 small")

    # Progress header content
    if is_processing:
        heading_text = f"Processing {total_items} items..."
        progress_bar = Div(
            Div(
                cls="progress-bar-fill animated" if processed_count == 0 else "progress-bar-fill",
                style=f"width: {progress_pct}%; height: 8px;",
            ),
            cls="progress-bar-container w-100 mb-0",
        )
        status_text = Div(
            Span(
                I(cls="bi bi-arrow-repeat me-1 spin"),
                f"Processed {processed_count} of {total_items}",
                cls="text-blue-600 fw-medium small",
            )
        )
    else:
        heading_text = f"Review {total_items} Extracted Items"
        progress_bar = None
        status_text = None

    # SSE-powered progressive loading script
    sse_script = Script(f"""
(function() {{
    const jobId = '{job_id}';
    const isProcessing = {'true' if is_processing else 'false'};
    const totalItems = {total_items};
    
    if (!isProcessing) return; // Don't connect if already complete
    
    let eventSource = null;
    let reconnectAttempts = 0;
    const maxReconnectAttempts = 5;
    
    function connectSSE() {{
        eventSource = new EventSource(`/batch/stream/${{jobId}}`);
        
        eventSource.addEventListener('item', function(e) {{
            const data = JSON.parse(e.data);
            const item = data.item;
            const index = data.index;
            
            // Update AG Grid row data using the API
            if (window.reviewGridApi) {{
                const rowNode = window.reviewGridApi.getRowNode(index.toString());
                if (rowNode) {{
                    // Prepare the row data
                    const rowData = {{
                        select: item.approved || false,
                        description: item.description || '',
                        taric_code: item.taric_code || '',
                        clarification: item.resolution_status === 'resolved' ? 'Resolved' : (item.clarification || item.clarification_needed || ''),
                        classification_confidence: (item.classification_confidence || 'medium').toLowerCase(),
                        origin_country: item.origin_country || '—',
                        invoice_value: item.invoice_value,
                        duty_amount: item.duty_amount,
                        approved: item.approved || false,
                        idx: index
                    }};
                    
                    // Update the row
                    rowNode.setData(rowData);
                    
                    // Flash the row for visual feedback
                    window.reviewGridApi.flashCells({{ rowNodes: [rowNode] }});
                }}
            }}
        }});
        
        eventSource.addEventListener('progress', function(e) {{
            const data = JSON.parse(e.data);
            const processed = data.processed;
            const total = data.total;
            const percent = data.percent || Math.round((processed / total) * 100);
            const etaSeconds = data.eta_seconds;
            
            // Update progress bar
            const progressFill = document.querySelector('.progress-bar-fill');
            if (progressFill) {{
                progressFill.style.width = percent + '%';
                progressFill.classList.remove('animated');
            }}
            
            // Update status text with ETA
            const statusSpan = document.querySelector('.review-status-dynamic');
            if (statusSpan) {{
                let statusText = `Processing item ${{processed + 1}} of ${{total}}`;
                if (etaSeconds && etaSeconds > 0) {{
                    const mins = Math.floor(etaSeconds / 60);
                    const secs = etaSeconds % 60;
                    if (mins > 0) {{
                        statusText += ` (~${{mins}}m ${{secs}}s remaining)`;
                    }} else {{
                        statusText += ` (~${{secs}}s remaining)`;
                    }}
                }}
                statusSpan.textContent = statusText;
            }}
            
            // Update header count
            const headerTitle = document.querySelector('#review-table-header h3');
            if (headerTitle) {{
                headerTitle.textContent = `Processing ${{total}} items...`;
            }}
        }});
        
        eventSource.addEventListener('complete', function(e) {{
            eventSource.close();
            // Swap just the review table via htmx to show the complete state with export buttons
            htmx.ajax('GET', `/batch/review/${{jobId}}`, {{
                target: '#review-table-container',
                swap: 'outerHTML'
            }});
        }});

        eventSource.addEventListener('error', function(e) {{
            console.error('SSE error:', e);
            eventSource.close();

            // Attempt reconnection with exponential backoff
            if (reconnectAttempts < maxReconnectAttempts) {{
                const delay = Math.min(1000 * Math.pow(2, reconnectAttempts), 10000);
                reconnectAttempts++;
                setTimeout(connectSSE, delay);
            }}
        }});
    }}
    
    // Start SSE connection
    connectSSE();
    
    // Cleanup on page unload
    window.addEventListener('beforeunload', function() {{
        if (eventSource) {{
            eventSource.close();
        }}
    }});
}})();
""") if is_processing else None

    return Div(
        WorkflowHeader("review"),
        Div(
            Div(
                Div(
                    H3(heading_text, cls="h5 font-semibold mb-1"),
                    status_text if status_text else None,
                    cls="mb-3 d-flex justify-content-between align-items-center",
                ),
                progress_bar if progress_bar else None,
                cls="p-4 border-bottom bg-slate-50/50",
                id="review-table-header",
            ),
            Div(
                Div(
                    Div(
                        Span("Summary:", cls="small fw-bold text-slate-700 me-2"),
                        Span(
                            f"Processing item {processed_count + 1} of {total_items}...",
                            cls="text-slate-500 small review-status-dynamic"
                        ) if is_processing else summary_section,
                        cls="d-flex align-items-center",
                    ),
                    Div(
                        Button(
                            I(cls="bi bi-check-all me-1"),
                            "Approve Selected",
                            id="approve-selected-btn",
                            cls="vibe-approve-selected-btn",
                            disabled=True,
                            hx_post=f"/batch/item/{job_id}/approve-selected",
                            hx_target="#review-table-body",
                            hx_swap="outerHTML",
                            hx_include="[name='approve_idx']",
                        ) if not is_processing else None,
                        cls="d-flex gap-2 align-items-center",
                    ),
                    cls="d-flex justify-content-between align-items-center px-4 py-3 border-bottom",
                ),
                # AG Grid Table with progressive loading
                Div(
                    Div(id="review-ag-grid", cls="ag-theme-alpine", style="height: 100%; width: 100%;"),
                    Script(f"""
(function() {{
    // Column definitions with flex layout and resizable columns
    const columnDefs = [
        {{
            headerName: '',
            field: 'select',
            width: 40,
            checkboxSelection: true,
            headerCheckboxSelection: true,
            resizable: false,
            sortable: false,
            filter: false,
            pinned: 'left'
        }},
        {{
            headerName: 'DESCRIPTION',
            field: 'description',
            flex: 3,
            minWidth: 250,
            resizable: true,
            sortable: true,
            filter: true,
            tooltipField: 'description',
            cellClass: 'cell-description'
        }},
        {{
            headerName: 'TARIC',
            field: 'taric_code',
            width: 120,
            resizable: true,
            sortable: true,
            filter: true,
            cellClass: 'cell-monospace'
        }},
        {{
            headerName: 'CLARIFICATION NEEDED',
            field: 'clarification',
            width: 200,
            resizable: true,
            sortable: true,
            filter: true,
            tooltipField: 'clarification',
            cellRenderer: function(params) {{
                if (params.value === 'Resolved') {{
                    return '<span class="text-emerald-700 fw-medium"><i class="bi bi-check-circle-fill me-1"></i>Resolved</span>';
                }}
                return params.value || '—';
            }}
        }},
        {{
            headerName: 'CONFIDENCE',
            field: 'classification_confidence',
            width: 120,
            resizable: true,
            sortable: true,
            filter: true,
            cellRenderer: function(params) {{
                const conf = (params.value || 'medium').toLowerCase();
                const cls = 'conf-pill conf-' + conf;
                return '<span class="' + cls + '">' + conf.toUpperCase() + '</span>';
            }}
        }},
        {{
            headerName: 'ORIGIN',
            field: 'origin_country',
            width: 100,
            resizable: true,
            sortable: true,
            filter: true
        }},
        {{
            headerName: 'VALUE',
            field: 'invoice_value',
            width: 100,
            resizable: true,
            sortable: true,
            filter: 'agNumberColumnFilter',
            type: 'numericColumn',
            cellClass: 'cell-numeric',
            valueFormatter: function(params) {{
                if (params.value === null || params.value === undefined) return '—';
                return params.value.toFixed(2);
            }}
        }},
        {{
            headerName: 'DUTY €',
            field: 'duty_amount',
            width: 100,
            resizable: true,
            sortable: true,
            filter: 'agNumberColumnFilter',
            type: 'numericColumn',
            cellClass: 'cell-numeric font-weight-semibold',
            valueFormatter: function(params) {{
                if (params.value === null || params.value === undefined) return '—';
                return params.value.toFixed(2);
            }}
        }}
    ];

    // Row data from items
    const rowData = {json.dumps([
        {
            'select': False,
            'description': d.get('description', ''),
            'taric_code': d.get('taric_code', ''),
            'clarification': 'Resolved' if d.get('resolution_status') == 'resolved' else (d.get('clarification') or d.get('clarification_needed') or ''),
            'classification_confidence': (d.get('classification_confidence', 'medium').name if hasattr(d.get('classification_confidence'), 'name') else d.get('classification_confidence', 'medium')).lower(),
            'origin_country': d.get('origin_country') or '—',
            'invoice_value': d.get('invoice_value'),
            'duty_amount': d.get('duty_amount'),
            'approved': d.get('approved', False),
            'idx': idx
        } for idx, item in enumerate(items)
        for d in [item if isinstance(item, dict) else (item.model_dump() if hasattr(item, "model_dump") else item.dict())]
    ])};

    // Grid options
    const gridOptions = {{
        columnDefs: columnDefs,
        rowData: rowData,
        rowHeight: 48,
        headerHeight: 40,
        defaultColDef: {{
            resizable: true,
            sortable: true,
            filter: true
        }},
        enableBrowserTooltips: true,
        tooltipShowDelay: 0,
        tooltipHideDelay: 2000,
        rowSelection: 'multiple',
        suppressRowClickSelection: false,
        getRowId: function(params) {{
            return params.data.idx.toString();
        }},
        onRowClicked: function(event) {{
            const idx = event.data.idx;
            htmx.ajax('GET', '/batch/item/{job_id}/' + idx + '/detail', '#detail-panel-container');
        }},
        onSelectionChanged: function(event) {{
            const selectedRows = gridOptions.api.getSelectedRows();
            const btn = document.getElementById('approve-selected-btn');
            if (btn) {{
                btn.disabled = selectedRows.length === 0;
            }}
            document.querySelectorAll('input[name="approve_idx"]').forEach(function(el) {{
                el.remove();
            }});
            selectedRows.forEach(function(row) {{
                const hidden = document.createElement('input');
                hidden.type = 'hidden';
                hidden.name = 'approve_idx';
                hidden.value = row.idx;
                if (btn && btn.parentNode) {{
                    btn.parentNode.appendChild(hidden);
                }}
            }});
        }},
        onGridReady: function(params) {{
            params.api.sizeColumnsToFit();
        }}
    }};

    // Initialize grid
    const gridDiv = document.getElementById('review-ag-grid');
    if (gridDiv && typeof agGrid !== 'undefined') {{
        new agGrid.Grid(gridDiv, gridOptions);
        
        // Store reference for SSE updates
        window.reviewGridApi = gridOptions.api;
    }}

    // Expose filter function globally
    window.filterTableByConfidence = function(jobId, confidence) {{
        if (!window.reviewGridApi) return;
        const filterInstance = window.reviewGridApi.getFilterInstance('classification_confidence');
        if (confidence === 'all') {{
            filterInstance.setModel(null);
        }} else {{
            filterInstance.setModel({{
                type: 'equals',
                filter: confidence
            }});
        }}
        window.reviewGridApi.onFilterChanged();
    }};
}})();
"""),
                    cls="flex-1 overflow-auto ag-grid-container",
                ),
                cls="vibe-batch-table-col",
            ),
            Div(id="detail-panel-container", cls="vibe-batch-detail-col"),
            cls="vibe-batch-review-layout",
        ),
        sse_script if sse_script else None,
        cls="review-table-card animate-in workflow-content",
        id="review-table-container",
    )


def render_batch_page():
    return Div(
        WorkflowHeader("upload"),
        Div(
            Div(UploadZone(), id="upload-section"),
            FileQueueList(),
            id="batch-view",
            cls="workflow-content",
        ),
        cls="batch-container animate-in",
    )
